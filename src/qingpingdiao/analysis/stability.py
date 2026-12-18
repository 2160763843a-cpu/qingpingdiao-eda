"""Real ngspice AC loop-breaking stability analysis (Bode plot, Phase/Gain Margin).

Injects a classic SPICE AC loop-breaker (``L_LOOP_BREAK = 1GH`` DC-short/AC-open,
``C_LOOP_INJ = 1TF`` DC-open/AC-short, ``V_LOOP_AC = AC 1``) into an op-amp or
regulator feedback loop so the exact DC operating point is 100% preserved while
opening the AC feedback loop for genuine ``ngspice`` ``.ac`` sweep measurement.
"""
from __future__ import annotations

import html
import math
import re
from collections import deque
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from qingpingdiao.analysis.audit.html_report import _format_snapshot_display
from qingpingdiao.analysis.board_audit import (
    _infer_rail_voltage,
    _is_capacitor,
    _is_opamp_ic,
    _is_power_ic,
    _is_resistor,
    _two_pin_nets,
)
from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES
from qingpingdiao.eda.eprj3_parser import (
    is_ground_net,
    is_power_net,
    parse_engineering_value,
)
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.models import decode_lcsc_passive_value, resolve_models
from qingpingdiao.spice.runner import NgspiceRunner, _sanitize_node
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec
from qingpingdiao.spice.subcircuit import (
    extract_analog_subcircuit,
    is_digital_boundary_component,
)

StabilityStatus = Literal["PASS", "WARN", "FAIL", "UNCONVERGED"]
BreakMode = Literal["feedback_input", "output_pin", "custom_node"]
IcKind = Literal["opamp", "regulator", "unknown"]

_INJ_NODE = "QPD_LOOP_INJ"
_RET_NODE = "QPD_LOOP_RET"
_SRC_NODE = "QPD_LOOP_SRC"

_INV_PIN_NAMES = frozenset({"IN-", "INN", "IN1-", "INA-", "IN2-", "INB-", "-", "FB", "VFB", "ADJ", "VSENSE"})
_NONINV_PIN_NAMES = frozenset({"IN+", "INP", "IN1+", "INA+", "IN2+", "INB+", "+"})
_OUT_PIN_NAMES = frozenset({"OUT", "VOUT", "OUT1", "OUTA", "OUT2", "OUTB", "SW", "VREG"})
_VPOS_PIN_NAMES = frozenset({"VCC", "VDD", "V+", "VCC+", "VS+", "VIN", "IN"})
_VNEG_PIN_NAMES = frozenset({"VEE", "VSS", "GND", "V-", "VCC-", "VS-"})

_LMV321_PINOUT_RE = re.compile(r"(?:LMV321|LM321|NCS20071)", re.IGNORECASE)
_SINGLE_8PIN_OPAMP_RE = re.compile(
    r"(?:OP07|OP27|OP37|LM741|UA741|TL071|TL081|NE5534|OPA134|OPA627|AD797|LM318|LF356|AD8628)",
    re.IGNORECASE,
)
_CONTROL_SIGNAL_SUFFIX_RE = re.compile(
    r"(?:^|_)(?:KEY|BTN|BUTTON|SW|EN|ENABLE|DIS|SHDN|ON|OFF|OK|GOOD|PGOOD|PG|"
    r"DET|DETECT|SENS|SENSE|MON|LED|IND|CTRL|CTL|INT|IRQ|RST|RESET|STAT|FLAG|"
    r"FAULT|FLT|PWM|CLK|TX|RX|SDA|SCL)$|^PWR(?:KEY|EN|ON|BTN|OK|DET|LED|SW|STAT)$",
    re.IGNORECASE,
)
_NEG_V_SHORT_RE = re.compile(r"(?:^|_)-(\d+)V(\d+)(?:_|$)", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_NGSPICE_ERROR_MAP: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"no\s+simulations?\s+run|run\s+simulation\(s\)\s+aborted|simulation\(s\)\s+aborted", re.IGNORECASE),
        "SPICE 网表语法或重复激励源名称导致仿真未执行，请检查供电轨与器件网表定义",
    ),
    (
        re.compile(r"duplicate|already\s+defined|redefined", re.IGNORECASE),
        "网表中存在重复定义的器件或激励源名称，导致仿真中止",
    ),
    (
        re.compile(r"singular\s+matrix|nearly\s+singular|check\s+nodes?|no\s+dc\s+path|floating", re.IGNORECASE),
        "电路存在悬空节点、无直流通路或奇异矩阵，直流工作点求解失败",
    ),
    (
        re.compile(r"timestep\s+too\s+small", re.IGNORECASE),
        "仿真步长过小导致收敛失败，请检查反馈环路强非线性器件或寄生参数",
    ),
    (
        re.compile(
            r"gmin\s+stepping\s+failed|source\s+stepping\s+failed|operating\s+point|"
            r"dc\s+solution|doanalyses|not\s+converge|convergence|failed\s+after\s+all",
            re.IGNORECASE,
        ),
        "直流工作点或 AC 线性化未能收敛，请检查芯片供电轨与直流偏置回路",
    ),
    (
        re.compile(r"timed?\s*out|timeout", re.IGNORECASE),
        "SPICE 仿真执行超时，子电路规模过大或反馈环路存在剧烈振荡",
    ),
    (
        re.compile(r"unknown\s+subckt|could\s+not\s+find|unable\s+to\s+find|undefined\s+model", re.IGNORECASE),
        "目标器件或子电路缺少可用的 SPICE 模型定义，无法完成仿真",
    ),
    (
        re.compile(r"ngspice\s+executable\s+not\s+found|not\s+ready", re.IGNORECASE),
        "未检测到可用的 ngspice 仿真引擎，请先配置或初始化仿真环境",
    ),
)


@dataclass(frozen=True)
class _OpampPinout:
    """Resolved functional pins and package channel metadata for an op-amp IC."""

    inv_pin: PinConnection | None
    out_pin: PinConnection | None
    noninv_pin: PinConnection | None
    vpos_pin: PinConnection | None
    vneg_pin: PinConnection | None
    is_multi_channel: bool = False
    has_named_pins: bool = False
    channel_count: int = 1


class LoopStabilityResult(BaseModel):
    """Structured result of a real ngspice AC loop-breaking stability analysis."""

    ok: bool = False
    status: StabilityStatus = "UNCONVERGED"
    target_ic: str = ""
    target_ic_value: str = ""
    ic_kind: IcKind = "unknown"
    break_node: str = ""
    break_pin: str = ""
    break_mode: BreakMode = "feedback_input"
    dc_loop_gain_db: float | None = None
    crossover_hz: float | None = None
    phase_margin_deg: float | None = None
    gain_margin_db: float | None = None
    phase_crossover_hz: float | None = None
    f_start_hz: float = 1.0
    f_stop_hz: float = 1e7
    points_per_dec: int = 30
    frequencies_hz: list[float] = Field(default_factory=list)
    magnitude_db: list[float] = Field(default_factory=list)
    phase_deg: list[float] = Field(default_factory=list)
    recommendation_zh: str = ""
    summary_zh: str = ""
    svg_bode: str = ""
    netlist: str = ""
    error: str | None = None


def _fmt_freq_zh(freq_hz: float | None) -> str:
    """Format frequency in human-readable Hz/kHz/MHz."""
    if freq_hz is None or not math.isfinite(freq_hz) or freq_hz <= 0:
        return "—"
    if freq_hz >= 1e6:
        return f"{freq_hz / 1e6:.3g} MHz"
    if freq_hz >= 1e3:
        return f"{freq_hz / 1e3:.3g} kHz"
    return f"{freq_hz:.3g} Hz"


def _fmt_cap_zh(farads: float) -> str:
    """Format capacitance in pF/nF/uF."""
    if farads < 1e-9:
        return f"{farads * 1e12:.3g} pF"
    if farads < 1e-6:
        return f"{farads * 1e9:.3g} nF"
    return f"{farads * 1e6:.3g} µF"


def _translate_ngspice_error_zh(raw_error: str | None) -> str:
    """Translate raw English ngspice failure diagnostics into concise Chinese explanations."""
    if not raw_error or not raw_error.strip():
        return "ngspice AC 环路仿真未能收敛或未输出有效频响数据。"
    msg = raw_error.strip()
    if _CJK_RE.search(msg):
        return msg
    compact = re.sub(r"\s+", " ", msg)
    if len(compact) > 100:
        compact = compact[:97] + "..."
    for pattern, zh_desc in _NGSPICE_ERROR_MAP:
        if pattern.search(compact):
            return f"{zh_desc}（原始引擎信息：{compact}）"
    return f"ngspice 环路仿真执行失败，请检查网表连接与供电偏置（原始引擎信息：{compact}）"


def _make_vsource_name(net_name: str, *, suffix: str = "") -> str:
    """Build a polarity-safe SPICE voltage source name (preserving ``+ -> _P``, ``- -> _N``)."""
    cleaned = net_name.strip().replace("+", "_P").replace("-", "_N")
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    base = cleaned or "RAIL"
    if suffix:
        return f"V_{base}{suffix}"
    return f"V_{base}"


def _infer_stability_rail_voltage(net_name: str, *, default_vin: float = 5.0) -> float | None:
    """Infer nominal DC voltage for analog/dual-supply power rails, excluding control signals."""
    raw = net_name.strip()
    if not raw or is_ground_net(raw):
        return None
    if _CONTROL_SIGNAL_SUFFIX_RE.search(raw):
        return None
    inferred = _infer_rail_voltage(raw, default_vin=default_vin)
    if inferred is not None:
        return inferred
    up = raw.upper()
    m_neg = _NEG_V_SHORT_RE.search(up)
    if m_neg:
        val = float(f"{int(m_neg.group(1))}.{m_neg.group(2)}")
        if 0.5 <= val <= 60.0:
            return -val
    if up in {"V_NEG", "VNEG", "AVEE", "DVEE", "VSS_NEG", "-V", "V_EE"}:
        return -5.0
    if up in {"V_POS", "VPOS", "AVDD_OPA", "VCC_OPA", "+V"}:
        return 5.0
    return None


def _is_rail_net(net_name: str) -> bool:
    """Return True if ``net_name`` is a supply rail (including ``5V+``/``5V-``/``+12V_OPA``/``3V3A``)."""
    if not net_name or is_ground_net(net_name):
        return False
    if _CONTROL_SIGNAL_SUFFIX_RE.search(net_name.strip()):
        return False
    return is_power_net(net_name) or _infer_stability_rail_voltage(net_name) is not None


def _passive_numeric_value(comp: SchematicComponent) -> float | None:
    """Return the parsed numeric value of a passive R/C/L if simulatable in SPICE, else None."""
    raw_val = (comp.value or "").strip()
    if raw_val.upper() in DNP_COMPONENT_VALUES:
        return None
    if comp.numeric_value is not None and comp.numeric_value > 0:
        return float(comp.numeric_value)
    if comp.spice_value:
        try:
            val = parse_engineering_value(comp.spice_value)
            if val is not None and val > 0:
                return float(val)
        except ValueError:
            pass
    prefix = comp.designator.strip()[:1].upper()
    for cand in (comp.value, comp.manufacturer_part):
        s = (cand or "").strip()
        if not s:
            continue
        try:
            val = parse_engineering_value(s)
            if val is not None and val > 0:
                return float(val)
        except ValueError:
            decoded = decode_lcsc_passive_value(s, prefix)
            if decoded:
                try:
                    val = parse_engineering_value(decoded)
                    if val is not None and val > 0:
                        return float(val)
                except ValueError:
                    pass
    return None


def _is_simulatable_passive(comp: SchematicComponent) -> bool:
    """Return True if a two-pin R/C/L passive has a valid, non-DNP SPICE value."""
    return _passive_numeric_value(comp) is not None


def _resolve_opamp_pins(
    comp: SchematicComponent,
    schematic: SchematicModel | None = None,
) -> _OpampPinout:
    """Resolve ``(inv, out, noninv, vpos, vneg)`` and channel metadata for an op-amp IC."""
    inv_pin: PinConnection | None = None
    out_pin: PinConnection | None = None
    noninv_pin: PinConnection | None = None
    vpos_pin: PinConnection | None = None
    vneg_pin: PinConnection | None = None

    named_out_pins: dict[str, PinConnection] = {}
    named_inv_pins: dict[str, PinConnection] = {}
    named_noninv_pins: dict[str, PinConnection] = {}

    for pin in comp.pins:
        pn = pin.pin_name.strip().upper()
        if not pn:
            continue
        if pn in _INV_PIN_NAMES:
            named_inv_pins.setdefault(pn, pin)
        elif pn in _OUT_PIN_NAMES:
            named_out_pins.setdefault(pn, pin)
        elif pn in _NONINV_PIN_NAMES:
            named_noninv_pins.setdefault(pn, pin)
        elif pn in _VPOS_PIN_NAMES and vpos_pin is None:
            vpos_pin = pin
        elif pn in _VNEG_PIN_NAMES and vneg_pin is None:
            vneg_pin = pin

    has_named = bool(named_inv_pins or named_out_pins)
    if has_named:
        for key in ("OUT", "VOUT", "OUTA", "OUT1", "OUTB", "OUT2"):
            if key in named_out_pins:
                out_pin = named_out_pins[key]
                break
        for key in ("IN-", "INN", "INA-", "IN1-", "-", "INB-", "IN2-"):
            if key in named_inv_pins:
                inv_pin = named_inv_pins[key]
                break
        for key in ("IN+", "INP", "INA+", "IN1+", "+", "INB+", "IN2+"):
            if key in named_noninv_pins:
                noninv_pin = named_noninv_pins[key]
                break

        has_ch_b_names = bool(
            {"OUT2", "OUTB", "IN2-", "INB-", "IN2+", "INB+"}
            & {p.pin_name.strip().upper() for p in comp.pins}
        )
        num_pins = len(comp.pins)
        if num_pins >= 12:
            ch_count = 4
            multi = True
        elif has_ch_b_names or num_pins >= 7:
            ch_count = 2
            multi = True
        else:
            ch_count = 1
            multi = False
        return _OpampPinout(
            inv_pin=inv_pin,
            out_pin=out_pin,
            noninv_pin=noninv_pin,
            vpos_pin=vpos_pin,
            vneg_pin=vneg_pin,
            is_multi_channel=multi,
            has_named_pins=True,
            channel_count=ch_count,
        )

    # Numeric / unnamed pin fallback (typical in .epro2 PCB-mode netlists)
    by_num = {p.pin_number.strip(): p for p in comp.pins}
    numeric_keys = [int(k) for k in by_num if k.isdigit()]
    max_pin_num = max(numeric_keys, default=len(comp.pins))
    hay = f"{comp.value} {comp.manufacturer_part} {comp.footprint}".upper()

    def _pick_channel(
        channels: tuple[tuple[str, str, str], ...],
    ) -> tuple[PinConnection | None, PinConnection | None, PinConnection | None]:
        """Select the first channel with valid closed passive feedback, defaulting to Channel A."""
        first_valid: tuple[PinConnection | None, PinConnection | None, PinConnection | None] | None = None
        for out_n, inv_n, noninv_n in channels:
            p_out = by_num.get(out_n)
            p_inv = by_num.get(inv_n)
            p_noninv = by_num.get(noninv_n)
            if first_valid is None and (p_out is not None or p_inv is not None):
                first_valid = (p_inv, p_out, p_noninv)
            if (
                schematic is not None
                and p_out is not None
                and p_inv is not None
                and p_out.net_name
                and p_inv.net_name
                and not is_ground_net(p_out.net_name)
                and not _is_rail_net(p_out.net_name)
                and _has_passive_path(
                    schematic,
                    p_out.net_name,
                    p_inv.net_name,
                    require_valid_values=True,
                )
            ):
                return p_inv, p_out, p_noninv
        return first_valid if first_valid is not None else (None, None, None)

    # 1. 14-pin quad op-amp (e.g. RS624, TLV2374, LM324, TL074)
    # Standard pinout: ChA(1=OUT,2=IN-,3=IN+), 4=V+, ChB(7=OUT,6=IN-,5=IN+),
    # ChC(8=OUT,9=IN-,10=IN+), 11=V-, ChD(14=OUT,13=IN-,12=IN+)
    if max_pin_num >= 12 or len(comp.pins) >= 12:
        inv_pin, out_pin, noninv_pin = _pick_channel(
            (("1", "2", "3"), ("7", "6", "5"), ("8", "9", "10"), ("14", "13", "12"))
        )
        return _OpampPinout(
            inv_pin=inv_pin,
            out_pin=out_pin,
            noninv_pin=noninv_pin,
            vpos_pin=by_num.get("4"),
            vneg_pin=by_num.get("11"),
            is_multi_channel=True,
            has_named_pins=False,
            channel_count=4,
        )

    # 2. 8-pin op-amp (dual NE5532/LM358/TL072/TL082 or single OP07/LM741/TL071)
    if max_pin_num >= 7 or len(comp.pins) >= 7:
        p7 = by_num.get("7")
        p8 = by_num.get("8")
        is_single_8 = bool(_SINGLE_8PIN_OPAMP_RE.search(hay)) or (
            p8 is None and p7 is not None and _is_rail_net(p7.net_name)
        )
        if is_single_8:
            return _OpampPinout(
                inv_pin=by_num.get("2"),
                out_pin=by_num.get("6"),
                noninv_pin=by_num.get("3"),
                vpos_pin=by_num.get("7"),
                vneg_pin=by_num.get("4"),
                is_multi_channel=False,
                has_named_pins=False,
                channel_count=1,
            )
        has_ch_b = any(k in by_num for k in ("5", "6", "7"))
        channels_8 = (("1", "2", "3"), ("7", "6", "5")) if has_ch_b else (("1", "2", "3"),)
        inv_pin, out_pin, noninv_pin = _pick_channel(channels_8)
        return _OpampPinout(
            inv_pin=inv_pin,
            out_pin=out_pin,
            noninv_pin=noninv_pin,
            vpos_pin=by_num.get("8"),
            vneg_pin=by_num.get("4"),
            is_multi_channel=has_ch_b,
            has_named_pins=False,
            channel_count=2 if has_ch_b else 1,
        )

    # 3. 5-pin / 6-pin single op-amp:
    #    (a) SPICE 5-pin subcircuit order (e.g. generic LM358 symbol: 1=IN+, 2=IN-, 3=V+, 4=V-, 5=OUT)
    #    (b) TI DBV / National MF SOT-23-5 (LMV321/LM321: 1=IN+, 2=V-, 3=IN-, 4=OUT, 5=V+)
    #    (c) Standard SOT-23-5 (OPA197/MCP6001/TLV9001: 1=OUT, 2=V-, 3=IN+, 4=IN-, 5=V+)
    p1 = by_num.get("1")
    p2 = by_num.get("2")
    p3 = by_num.get("3")
    p4 = by_num.get("4")
    p5 = by_num.get("5")
    p6 = by_num.get("6")

    p2_is_vneg = bool(
        p2
        and p2.net_name
        and (
            is_ground_net(p2.net_name)
            or (_infer_stability_rail_voltage(p2.net_name, default_vin=-5.0) or 0.0) < 0.0
        )
    )
    p4_is_vneg = bool(
        p4
        and p4.net_name
        and (
            is_ground_net(p4.net_name)
            or (_infer_stability_rail_voltage(p4.net_name, default_vin=-5.0) or 0.0) < 0.0
        )
    )
    p3_is_vpos = bool(p3 and p3.net_name and _is_rail_net(p3.net_name))
    p5_is_vpos = bool(p5 and p5.net_name and _is_rail_net(p5.net_name))

    if p4_is_vneg and not p2_is_vneg and (p3_is_vpos or not p5_is_vpos):
        return _OpampPinout(
            inv_pin=p2,
            out_pin=p5,
            noninv_pin=p1,
            vpos_pin=p3,
            vneg_pin=p4,
            is_multi_channel=False,
            has_named_pins=False,
            channel_count=1,
        )

    use_lmv321_pinout = bool(_LMV321_PINOUT_RE.search(hay))
    if not use_lmv321_pinout and p1 and p3 and p4:
        p34_short_or_fb = bool(
            p3.net_name
            and p4.net_name
            and not is_ground_net(p4.net_name)
            and not _is_rail_net(p4.net_name)
            and (
                p3.net_name == p4.net_name
                or (
                    schematic is not None
                    and _has_passive_path(schematic, p4.net_name, p3.net_name, require_valid_values=True)
                )
            )
        )
        p14_fb = bool(
            p1.net_name
            and p4.net_name
            and not is_ground_net(p1.net_name)
            and not _is_rail_net(p1.net_name)
            and (
                p1.net_name == p4.net_name
                or (
                    schematic is not None
                    and _has_passive_path(schematic, p1.net_name, p4.net_name, require_valid_values=True)
                )
            )
        )
        if p34_short_or_fb and not p14_fb:
            use_lmv321_pinout = True

    vpos_5 = p5 if (p5 and (p6 is None or p5_is_vpos)) else (p6 or p5)
    if use_lmv321_pinout:
        return _OpampPinout(
            inv_pin=p3,
            out_pin=p4,
            noninv_pin=p1,
            vpos_pin=vpos_5,
            vneg_pin=p2,
            is_multi_channel=False,
            has_named_pins=False,
            channel_count=1,
        )
    return _OpampPinout(
        inv_pin=p4,
        out_pin=p1,
        noninv_pin=p3,
        vpos_pin=vpos_5,
        vneg_pin=p2,
        is_multi_channel=False,
        has_named_pins=False,
        channel_count=1,
    )


def _find_ic_pins(
    comp: SchematicComponent,
    ic_kind: IcKind,
    schematic: SchematicModel | None = None,
) -> tuple[PinConnection | None, PinConnection | None, PinConnection | None]:
    """Return ``(inv_or_fb_pin, out_pin, noninv_pin)`` for an op-amp or regulator IC."""
    if ic_kind == "opamp":
        pinout = _resolve_opamp_pins(comp, schematic=schematic)
        return pinout.inv_pin, pinout.out_pin, pinout.noninv_pin

    inv_pin: PinConnection | None = None
    out_pin: PinConnection | None = None
    noninv_pin: PinConnection | None = None

    for pin in comp.pins:
        pn = pin.pin_name.strip().upper()
        if not pn:
            continue
        if inv_pin is None and pn in _INV_PIN_NAMES:
            inv_pin = pin
        elif out_pin is None and pn in _OUT_PIN_NAMES:
            out_pin = pin
        elif noninv_pin is None and pn in _NONINV_PIN_NAMES:
            noninv_pin = pin

    if ic_kind == "regulator":
        by_num = {p.pin_number.strip(): p for p in comp.pins}
        if out_pin is None:
            p = by_num.get("3") or by_num.get("2")
            if p and p.net_name and not is_ground_net(p.net_name):
                out_pin = p
        if inv_pin is None:
            p = by_num.get("4")
            if p and p.net_name and not is_ground_net(p.net_name):
                inv_pin = p

    return inv_pin, out_pin, noninv_pin


def _has_passive_path(
    schematic: SchematicModel,
    start_net: str,
    target_net: str,
    *,
    max_hops: int = 3,
    require_valid_values: bool = False,
) -> bool:
    """Return True if a passive (R/C/L) AC path connects ``start_net`` to ``target_net``."""
    if not start_net or not target_net:
        return False
    if start_net == target_net:
        return True

    adj: dict[str, set[str]] = {}
    for comp in schematic.components:
        if not (_is_resistor(comp) or _is_capacitor(comp) or comp.designator.strip().upper().startswith("L")):
            continue
        if require_valid_values and not _is_simulatable_passive(comp):
            continue
        pair = _two_pin_nets(comp)
        if not pair:
            continue
        n1, n2 = pair
        if is_ground_net(n1) or is_ground_net(n2):
            continue
        adj.setdefault(n1, set()).add(n2)
        adj.setdefault(n2, set()).add(n1)

    visited: set[str] = {start_net}
    queue: deque[tuple[str, int]] = deque([(start_net, 0)])
    while queue:
        cur, depth = queue.popleft()
        if depth >= max_hops:
            continue
        for nxt in adj.get(cur, ()):
            if nxt == target_net:
                return True
            if nxt not in visited and not _is_rail_net(nxt):
                visited.add(nxt)
                queue.append((nxt, depth + 1))
    return False


def _has_resolvable_spice_model(comp: SchematicComponent) -> bool:
    """Return True if ``comp`` resolves to a Tier-0/1/2 SPICE model (not ``tier3_missing``)."""
    probe = SchematicModel(project_name="_probe", components=[comp])
    rep = resolve_models(probe)
    return bool(rep.models and rep.models[0].confidence != "tier3_missing")


def _score_candidate_ic(
    schematic: SchematicModel,
    comp: SchematicComponent,
    ic_kind: IcKind,
    order_idx: int,
) -> tuple[int, int, int, int, int, int, int]:
    """Compute a deterministic priority score tuple (higher is better) for loop stability targets.

    Ranking order:
    1. Resolvable SPICE model (never prefer an unmodeled ``tier3_missing`` IC over a modeled one).
    2. Identifiable simulatable closed feedback loop (``OUT`` -> valid passive / short -> ``IN-``/``FB``).
    3. Op-amps with closed feedback ahead of regulators; single-channel / named-pin op-amps
       (5-pin / 6-pin / named-pin) ahead of 8-pin dual ahead of 14-pin quad unnamed-pin chips.
    4. Clean, recognizable analog supply rails connected to the IC.
    5. Fallback unparsed passive feedback path presence.
    6. Original schematic order (deterministic tie-breaker).
    """
    has_model = 1 if _has_resolvable_spice_model(comp) else 0
    if ic_kind == "opamp":
        pinout = _resolve_opamp_pins(comp, schematic=schematic)
        inv_pin, out_pin = pinout.inv_pin, pinout.out_pin
        has_valid_fb = int(
            bool(
                inv_pin
                and out_pin
                and inv_pin.net_name
                and out_pin.net_name
                and not is_ground_net(out_pin.net_name)
                and not _is_rail_net(out_pin.net_name)
                and _has_passive_path(
                    schematic, out_pin.net_name, inv_pin.net_name, require_valid_values=True
                )
            )
        )
        has_any_fb = int(
            bool(
                inv_pin
                and out_pin
                and inv_pin.net_name
                and out_pin.net_name
                and not is_ground_net(out_pin.net_name)
                and _has_passive_path(
                    schematic, out_pin.net_name, inv_pin.net_name, require_valid_values=False
                )
            )
        )
        # Single-channel / named-pin single op-amps rank ahead of 8-pin dual & 14-pin quad chips
        if not pinout.is_multi_channel and pinout.channel_count == 1:
            channel_rank = 4 if pinout.has_named_pins else 3
        elif pinout.channel_count == 2:
            channel_rank = 2
        else:
            channel_rank = 1

        rail_score = 0
        if pinout.vpos_pin and pinout.vpos_pin.net_name:
            rail_score += 2 if _infer_stability_rail_voltage(pinout.vpos_pin.net_name) is not None else 1
        if pinout.vneg_pin and pinout.vneg_pin.net_name:
            if (
                is_ground_net(pinout.vneg_pin.net_name)
                or _infer_stability_rail_voltage(pinout.vneg_pin.net_name, default_vin=-5.0) is not None
            ):
                rail_score += 2
            else:
                rail_score += 1

        kind_rank = 2  # Op-amps preferred over regulators when both have valid closed loops
        return (has_model, has_valid_fb, kind_rank, channel_rank, rail_score, has_any_fb, -order_idx)

    # Regulator candidate
    inv_pin, out_pin, _ = _find_ic_pins(comp, "regulator", schematic=schematic)
    has_valid_fb = int(
        bool(
            inv_pin
            and out_pin
            and inv_pin.net_name
            and out_pin.net_name
            and _has_passive_path(
                schematic, out_pin.net_name, inv_pin.net_name, require_valid_values=True
            )
        )
    )
    has_any_fb = int(bool(inv_pin and out_pin and inv_pin.net_name and out_pin.net_name))
    kind_rank = 1
    return (has_model, has_valid_fb, kind_rank, 1, 1, has_any_fb, -order_idx)


def _auto_select_target(
    schematic: SchematicModel,
    target_ic: str | None = None,
) -> tuple[SchematicComponent | None, IcKind]:
    """Locate and rank the best target op-amp or LDO/Buck regulator IC in ``schematic``."""
    if target_ic:
        want = target_ic.strip().upper()
        for comp in schematic.components:
            if comp.designator.strip().upper() == want:
                if _is_opamp_ic(comp):
                    return comp, "opamp"
                if _is_power_ic(comp):
                    return comp, "regulator"
                return comp, "opamp"
        return None, "unknown"

    candidates: list[tuple[tuple[int, int, int, int, int, int, int], SchematicComponent, IcKind]] = []
    for idx, comp in enumerate(schematic.components):
        if _is_opamp_ic(comp):
            score = _score_candidate_ic(schematic, comp, "opamp", idx)
            candidates.append((score, comp, "opamp"))
        elif _is_power_ic(comp):
            score = _score_candidate_ic(schematic, comp, "regulator", idx)
            candidates.append((score, comp, "regulator"))

    if not candidates:
        return None, "unknown"

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_comp, best_kind = candidates[0]
    return best_comp, best_kind


def _discover_target_ic(
    schematic: SchematicModel,
    target_ic: str | None,
) -> tuple[SchematicComponent | None, IcKind]:
    """Locate the target op-amp or LDO/Buck regulator IC in ``schematic``."""
    return _auto_select_target(schematic, target_ic=target_ic)


def _extract_stability_subcircuit(
    schematic: SchematicModel,
    target_comp: SchematicComponent,
    ic_kind: IcKind,
    *,
    max_hops: int = 3,
) -> SchematicModel:
    """Extract a focused analog subcircuit around ``target_comp``, stopping at all supply rails.

    Unlike generic BFS that only stops on ``is_power_net``, this also stops on inferred dual/analog
    rails (``5V+``, ``5V-``, ``+12V_OPA``, ``3V3A``, ``VCC_3.3V``) so unrelated power-stage LC
    filters and other board subsystems are never pulled into the loop-stability netlist.
    """
    if len(schematic.components) <= 25:
        return schematic

    comp_by_des = {c.designator: c for c in schematic.components}
    net_to_comps: dict[str, list[str]] = {}
    for comp in schematic.components:
        for pin in comp.pins:
            if pin.net_name:
                net_to_comps.setdefault(pin.net_name, []).append(comp.designator)

    inv_pin, out_pin, _ = _find_ic_pins(target_comp, ic_kind, schematic=schematic)
    loop_nets: set[str] = set()
    if out_pin and out_pin.net_name:
        loop_nets.add(out_pin.net_name)
    if inv_pin and inv_pin.net_name:
        loop_nets.add(inv_pin.net_name)

    visited_comps: set[str] = {target_comp.designator}
    queue: deque[tuple[str, int]] = deque([(target_comp.designator, 0)])

    while queue:
        des, depth = queue.popleft()
        if depth >= max_hops:
            continue
        comp = comp_by_des[des]
        for pin in comp.pins:
            nn = pin.net_name
            if not nn or is_ground_net(nn):
                continue
            # Allow regulator output/FB nets to expand into the feedback divider,
            # but stop at all other supply/reference rails (5V+, 5V-, +12V_OPA, 3V3A, etc.).
            if _is_rail_net(nn) and not (ic_kind == "regulator" and nn in loop_nets):
                continue
            for nb in net_to_comps.get(nn, ()):
                if nb in visited_comps:
                    continue
                nb_comp = comp_by_des[nb]
                if is_digital_boundary_component(nb_comp):
                    continue
                visited_comps.add(nb)
                queue.append((nb, depth + 1))

    sub_comps: list[SchematicComponent] = []
    sub_nets: dict[str, SchematicNet] = {}
    for comp in schematic.components:
        if comp.designator not in visited_comps:
            continue
        sub_comps.append(comp.model_copy(deep=True))
        for pin in comp.pins:
            nn = pin.net_name
            if nn not in sub_nets and nn in schematic.nets:
                orig = schematic.nets[nn]
                sub_nets[nn] = SchematicNet(
                    name=orig.name,
                    spice_node=orig.spice_node,
                    is_ground=orig.is_ground,
                    normalized_ground_domain=orig.normalized_ground_domain,
                    is_power=orig.is_power,
                    is_global=orig.is_global,
                    members=[],
                )
            if nn in sub_nets:
                ref = f"{comp.designator}.{pin.pin_number}"
                if ref not in sub_nets[nn].members:
                    sub_nets[nn].members.append(ref)

    if not sub_comps:
        return extract_analog_subcircuit(schematic, seed_designators=[target_comp.designator], max_hops=max_hops)

    return SchematicModel(
        project_name=f"{schematic.project_name}_subckt",
        project_path=schematic.project_path,
        sheets=list(schematic.sheets),
        components=sub_comps,
        nets=sub_nets,
    )


def _has_dc_path_to_ground(
    schematic: SchematicModel,
    start_net: str,
    *,
    blocked_nets: set[str],
    max_hops: int = 3,
) -> bool:
    """Return True if ``start_net`` has a resistive/inductive DC path to ground."""
    if not start_net:
        return False
    if is_ground_net(start_net):
        return True
    adj: dict[str, set[str]] = {}
    for comp in schematic.components:
        if not (_is_resistor(comp) or comp.designator.strip().upper().startswith("L")):
            continue
        if not _is_simulatable_passive(comp):
            continue
        pair = _two_pin_nets(comp)
        if not pair:
            continue
        n1, n2 = pair
        adj.setdefault(n1, set()).add(n2)
        adj.setdefault(n2, set()).add(n1)

    visited: set[str] = {start_net}
    queue: deque[tuple[str, int]] = deque([(start_net, 0)])
    while queue:
        cur, depth = queue.popleft()
        if depth >= max_hops:
            continue
        for nxt in adj.get(cur, ()):
            if is_ground_net(nxt):
                return True
            if nxt not in visited and nxt not in blocked_nets and not _is_rail_net(nxt):
                visited.add(nxt)
                queue.append((nxt, depth + 1))
    return False


def _estimate_noninv_dc_gain(
    schematic: SchematicModel,
    out_net: str,
    inv_net: str,
    driven_nets: set[str],
) -> float:
    """Estimate closed-loop non-inverting DC gain ``1 + Rf / Rg`` to keep ``OUT`` in linear region."""
    if not out_net or not inv_net or out_net == inv_net:
        return 1.0

    rf_ohm: float | None = None
    rg_conductance = 0.0
    blocked = {out_net, inv_net} | driven_nets

    for comp in schematic.components:
        if not _is_resistor(comp):
            continue
        ohms = _passive_numeric_value(comp)
        if ohms is None or ohms <= 0:
            continue
        pair = _two_pin_nets(comp)
        if not pair:
            continue
        n1, n2 = pair
        if {n1, n2} == {out_net, inv_net}:
            rf_ohm = ohms if rf_ohm is None else min(rf_ohm, ohms)
        elif inv_net in (n1, n2):
            other = n2 if n1 == inv_net else n1
            if (
                other != out_net
                and other not in driven_nets
                and _has_dc_path_to_ground(schematic, other, blocked_nets=blocked)
            ):
                rg_conductance += 1.0 / ohms

    if rf_ohm is not None and rg_conductance > 0.0:
        rg_eq = 1.0 / rg_conductance
        return min(max(1.0 + rf_ohm / rg_eq, 1.0), 1000.0)
    return 1.0


def _net_has_rail_divider_bias(
    schematic: SchematicModel,
    net_name: str,
    driven_nets: set[str],
) -> bool:
    """Return True if ``net_name`` already has a resistor divider between a driven rail and ground."""
    if not net_name or is_ground_net(net_name):
        return False
    has_to_rail = False
    has_to_gnd = False
    for comp in schematic.components:
        if not _is_resistor(comp) or not _is_simulatable_passive(comp):
            continue
        pair = _two_pin_nets(comp)
        if not pair or net_name not in pair:
            continue
        other = pair[1] if pair[0] == net_name else pair[0]
        if is_ground_net(other):
            has_to_gnd = True
        elif other in driven_nets:
            has_to_rail = True
    return has_to_rail and has_to_gnd


def _build_dc_bias_stimuli(
    schematic: SchematicModel,
    target_comp: SchematicComponent,
    ic_kind: IcKind,
    out_net: str,
    *,
    inv_net: str = "",
    noninv_net: str = "",
    vpos_pin: PinConnection | None = None,
    vneg_pin: PinConnection | None = None,
    has_pos_fb: bool = False,
) -> list[StimulusSpec]:
    """Build pure-DC (AC=0) rail and input bias stimuli so the loop-breaker is the sole AC source."""
    stimuli: list[StimulusSpec] = []
    driven_nets: set[str] = set()
    driven_spice_nodes: set[str] = set()
    used_v_names: set[str] = set()
    opamp_rails: dict[str, float] = {}
    excluded_signal_nets = {n for n in (out_net, inv_net) if n}

    def _add_dc_source(net_name: str, spice_node: str, volts: float, *, suffix: str = "") -> bool:
        if not net_name or is_ground_net(net_name) or net_name in driven_nets:
            return False
        san_node = _sanitize_node(spice_node or net_name)
        if san_node == "0" or san_node.lower() in driven_spice_nodes:
            return False
        base_name = _make_vsource_name(net_name, suffix=suffix)
        cand_name = base_name
        idx_dup = 2
        while cand_name.lower() in used_v_names:
            cand_name = f"{base_name}_{idx_dup}"
            idx_dup += 1
        used_v_names.add(cand_name.lower())
        driven_nets.add(net_name)
        driven_spice_nodes.add(san_node.lower())
        stimuli.append(
            StimulusSpec(
                name=cand_name,
                node_pos=san_node,
                node_neg="0",
                kind="dc",
                params={"dc": volts},
            )
        )
        return True

    # 1. Target IC supply pins (both named pins and resolved numeric package supply pins)
    vpos_pins: list[PinConnection] = []
    vneg_pins: list[PinConnection] = []
    if vpos_pin is not None:
        vpos_pins.append(vpos_pin)
    if vneg_pin is not None:
        vneg_pins.append(vneg_pin)
    for pin in target_comp.pins:
        pn = pin.pin_name.strip().upper()
        if pn in _VPOS_PIN_NAMES and pin not in vpos_pins:
            vpos_pins.append(pin)
        elif pn in _VNEG_PIN_NAMES and pin not in vneg_pins:
            vneg_pins.append(pin)

    for pin in vpos_pins:
        nn = pin.net_name
        if not nn or is_ground_net(nn) or nn in excluded_signal_nets:
            continue
        default_v = 12.0 if ic_kind == "regulator" else 5.0
        v_val = _infer_stability_rail_voltage(nn, default_vin=default_v)
        volts = v_val if (v_val is not None and v_val > 0) else default_v
        opamp_rails[nn] = volts
        _add_dc_source(nn, pin.spice_node or nn, volts)

    for pin in vneg_pins:
        nn = pin.net_name
        if not nn or is_ground_net(nn) or nn in excluded_signal_nets:
            continue
        v_val = _infer_stability_rail_voltage(nn, default_vin=-5.0)
        volts = v_val if (v_val is not None and v_val < 0) else -5.0
        opamp_rails[nn] = volts
        _add_dc_source(nn, pin.spice_node or nn, volts)

    # 2. Other supply-like nets in the schematic (excluding output, feedback, & control nets)
    default_vin = 12.0 if ic_kind == "regulator" else 5.0
    for net_name, net_obj in sorted(schematic.nets.items()):
        if net_obj.is_ground or net_name in driven_nets or net_name in excluded_signal_nets:
            continue
        if ic_kind == "opamp" and net_name.upper() in {"VIN", "VSIG_IN", "IN", "SIG_IN"}:
            continue
        inferred_volts = _infer_stability_rail_voltage(net_name, default_vin=default_vin)
        if inferred_volts is not None:
            _add_dc_source(net_name, net_obj.spice_node or net_name, inferred_volts)

    # 3. Signal input DC bias for op-amp stages (so the op-amp sits cleanly in its linear region)
    if ic_kind == "opamp":
        has_neg = any(v < 0 for v in opamp_rails.values())
        v_pos = max((v for v in opamp_rails.values() if v > 0), default=5.0)
        v_neg = min((v for v in opamp_rails.values() if v < 0), default=0.0)

        if has_neg:
            v_out_target = round(0.5 * (v_pos + v_neg), 3)
        else:
            # Keep single-supply output comfortably inside both rail-to-rail and LM358/NE5532 headroom
            v_out_target = round(min(v_pos * 0.4, max(1.5, v_pos - 1.8)), 3)

        eff_noninv_net = noninv_net
        if not eff_noninv_net:
            _, _, found_noninv = _find_ic_pins(target_comp, "opamp", schematic=schematic)
            if found_noninv and found_noninv.net_name:
                eff_noninv_net = found_noninv.net_name

        in_net: str | None = None
        for pref in ("VIN", "VSIG_IN", "IN", "SIG_IN"):
            for nn in schematic.nets:
                if nn.upper() == pref and nn not in excluded_signal_nets and nn not in driven_nets:
                    in_net = nn
                    break
            if in_net:
                break

        if (
            in_net is None
            and eff_noninv_net
            and not is_ground_net(eff_noninv_net)
            and eff_noninv_net not in driven_nets
            and eff_noninv_net not in excluded_signal_nets
            and not _net_has_rail_divider_bias(schematic, eff_noninv_net, driven_nets)
        ):
            if not has_pos_fb:
                in_net = eff_noninv_net
            else:
                # Avoid AC-shorting a positive-feedback bootstrap node; bias an upstream input resistor
                for comp in schematic.components:
                    if not _is_resistor(comp) or not _is_simulatable_passive(comp):
                        continue
                    pair = _two_pin_nets(comp)
                    if not pair or eff_noninv_net not in pair:
                        continue
                    other = pair[1] if pair[0] == eff_noninv_net else pair[0]
                    if (
                        other not in excluded_signal_nets
                        and other not in driven_nets
                        and not is_ground_net(other)
                    ):
                        in_net = other
                        break

        if in_net and in_net not in driven_nets and not is_ground_net(in_net):
            dc_gain_est = _estimate_noninv_dc_gain(schematic, out_net, inv_net, driven_nets)
            dc_bias = round(v_out_target / dc_gain_est, 4)
            in_spice = schematic.nets[in_net].spice_node if in_net in schematic.nets else in_net
            _add_dc_source(in_net, in_spice, dc_bias, suffix="_BIAS")

    return stimuli


def _unwrap_phase_deg(raw_phases: list[float]) -> list[float]:
    """Continuously unwrap phase in degrees without artificial ±180° wrap discontinuities."""
    if not raw_phases:
        return []
    unwrapped: list[float] = [raw_phases[0]]
    for idx in range(1, len(raw_phases)):
        delta = raw_phases[idx] - raw_phases[idx - 1]
        while delta > 180.0:
            delta -= 360.0
        while delta <= -180.0:
            delta += 360.0
        unwrapped.append(unwrapped[-1] + delta)
    return unwrapped


def _extract_stability_metrics(
    freqs: list[float],
    mag_db: list[float],
    phase_deg: list[float],
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """Extract ``(dc_gain_db, crossover_hz, phase_margin_deg, gain_margin_db, phase_crossover_hz)``."""
    if not freqs or len(freqs) != len(mag_db) or len(freqs) != len(phase_deg):
        return None, None, None, None, None

    dc_gain_db = round(mag_db[0], 3)

    # 1. Unity-gain (0 dB) downward crossover frequency fc and Phase Margin
    crossover_hz: float | None = None
    phase_margin_deg: float | None = None
    for i in range(len(freqs) - 1):
        m0, m1 = mag_db[i], mag_db[i + 1]
        if m0 >= 0.0 and m1 < 0.0 and freqs[i] > 0 and freqs[i + 1] > 0:
            frac = (0.0 - m0) / (m1 - m0) if m1 != m0 else 0.0
            log_f = math.log10(freqs[i]) + frac * (math.log10(freqs[i + 1]) - math.log10(freqs[i]))
            fc = 10.0 ** log_f
            ph_at_fc = phase_deg[i] + frac * (phase_deg[i + 1] - phase_deg[i])
            crossover_hz = round(fc, 3)
            phase_margin_deg = round(180.0 + ph_at_fc, 2)

    # 2. -180° phase crossing and Gain Margin
    gain_margin_db: float | None = None
    phase_crossover_hz: float | None = None
    for i in range(len(freqs) - 1):
        p0, p1 = phase_deg[i], phase_deg[i + 1]
        if p0 >= -180.0 and p1 < -180.0 and freqs[i] > 0 and freqs[i + 1] > 0:
            frac = (-180.0 - p0) / (p1 - p0) if p1 != p0 else 0.0
            log_f = math.log10(freqs[i]) + frac * (math.log10(freqs[i + 1]) - math.log10(freqs[i]))
            f180 = 10.0 ** log_f
            mag_at_180 = mag_db[i] + frac * (mag_db[i + 1] - mag_db[i])
            phase_crossover_hz = round(f180, 3)
            gain_margin_db = round(-mag_at_180, 2)
            break

    return dc_gain_db, crossover_hz, phase_margin_deg, gain_margin_db, phase_crossover_hz


def _detect_output_capacitive_load(
    schematic: SchematicModel,
    out_net: str,
) -> list[tuple[str, float]]:
    """Find shunt capacitors connected from ``out_net`` to ground."""
    caps: list[tuple[str, float]] = []
    if not out_net:
        return caps
    for comp in schematic.components:
        if not _is_capacitor(comp):
            continue
        pair = _two_pin_nets(comp)
        if not pair:
            continue
        n1, n2 = pair
        if (n1 == out_net and is_ground_net(n2)) or (n2 == out_net and is_ground_net(n1)):
            val = comp.numeric_value or 0.0
            caps.append((comp.designator, val))
    return caps


def _find_feedback_resistor(
    schematic: SchematicModel,
    out_net: str,
    fb_net: str,
) -> tuple[str, float] | None:
    """Find a feedback resistor directly bridging ``out_net`` and ``fb_net``."""
    if not out_net or not fb_net or out_net == fb_net:
        return None
    for comp in schematic.components:
        if not _is_resistor(comp):
            continue
        pair = _two_pin_nets(comp)
        if pair and set(pair) == {out_net, fb_net}:
            return comp.designator, (comp.numeric_value or 10_000.0)
    return None


def _build_chinese_diagnosis(
    *,
    status: StabilityStatus,
    target_ic: str,
    target_ic_value: str,
    break_node: str,
    dc_gain_db: float | None,
    crossover_hz: float | None,
    phase_margin_deg: float | None,
    gain_margin_db: float | None,
    cap_loads: list[tuple[str, float]],
    fb_resistor: tuple[str, float] | None,
    error: str | None = None,
) -> tuple[str, str]:
    """Build concise Chinese summary and actionable compensation advice."""
    ic_label = f"{target_ic}（{target_ic_value}）" if target_ic_value else target_ic
    if status == "UNCONVERGED" or phase_margin_deg is None:
        reason = (
            _translate_ngspice_error_zh(error)
            if error
            else "在扫频范围内未检测到有效 0 dB 环路增益穿越点（可能处于开环或直流偏置饱和状态）。"
        )
        summary = f"目标芯片 {ic_label} 在断点 {break_node or '未知'} 的 AC 环路稳定性仿真未获得有效裕度：{reason}"
        rec = (
            "请检查反馈闭环连线是否完整、芯片供电轨与直流工作点偏置是否处于线性区，"
            "或适当拓宽扫频区间（f_start_hz / f_stop_hz）后重新运行环路稳定性分析。"
        )
        return summary, rec

    gm_str = f"{gain_margin_db:.1f} dB" if gain_margin_db is not None else "∞（相位未达 -180°）"
    fc_str = _fmt_freq_zh(crossover_hz)
    dc_str = f"{dc_gain_db:.1f} dB" if dc_gain_db is not None else "—"

    if status == "PASS":
        summary = (
            f"{ic_label} 闭环稳定性达标：直流环路增益 {dc_str}，穿越频率 fc = {fc_str}，"
            f"相位裕度 PM = {phase_margin_deg:.1f}°（≥ 45°），增益裕度 GM = {gm_str}。"
        )
        rec = (
            f"当前反馈环路相位裕度充足（PM = {phase_margin_deg:.1f}°），瞬态响应无明显过冲振荡风险，"
            "无需额外相位补偿；建议结合温度与器件容差角（EVA）复核极端工况下的稳定性裕度。"
        )
        return summary, rec

    # Build targeted compensation recommendations for WARN / FAIL
    advice_parts: list[str] = []
    if cap_loads:
        cap_desc = "、".join(
            f"{des}（{_fmt_cap_zh(val)}）" if val > 0 else des for des, val in cap_loads
        )
        advice_parts.append(
            f"检测到输出端直接驱动容性负载 {cap_desc}，其与芯片输出阻抗形成次级极点导致相位急剧滞后；"
            "强烈建议在芯片输出端串联 10 Ω ~ 50 Ω 隔离电阻 R_iso（可配合双反馈回路），"
            "以隔离容性负载并引入零点恢复相位裕度"
        )

    if fb_resistor is not None and crossover_hz and crossover_hz > 0:
        r_des, r_ohm = fb_resistor
        # Target lead zero around 1.5 * fc -> Cf = 1 / (2*pi*Rf*1.5*fc)
        cf_est = 1.0 / (2.0 * math.pi * max(r_ohm, 100.0) * 1.5 * crossover_hz)
        cf_clamped = min(max(cf_est, 1e-12), 1e-7)
        advice_parts.append(
            f"建议在反馈电阻 {r_des} 两端并联超前相位补偿电容 C_f ≈ {_fmt_cap_zh(cf_clamped)}，"
            "在穿越频率附近引入超前零点以抬升相位裕度至 45° 以上"
        )
    else:
        advice_parts.append(
            "建议在负反馈回路并联超前相位补偿电容 C_f（典型值 10 pF ~ 100 pF），"
            "或在输出端串联隔离电阻 R_iso（10 Ω ~ 47 Ω）以提升相位裕度至 ≥ 45°"
        )

    if status == "WARN":
        summary = (
            f"{ic_label} 闭环相位裕度偏低（告警）：穿越频率 fc = {fc_str}，"
            f"相位裕度 PM = {phase_margin_deg:.1f}°（位于 30°~45° 警戒区），增益裕度 GM = {gm_str}，存在阶跃振铃风险。"
        )
    else:
        summary = (
            f"{ic_label} 闭环稳定性失稳（不达标）：穿越频率 fc = {fc_str}，"
            f"相位裕度 PM = {phase_margin_deg:.1f}°（< 30°），增益裕度 GM = {gm_str}，极易发生自激振荡或严重过冲。"
        )

    return summary, "；".join(advice_parts) + "。"


def _estimate_svg_text_width(text: str, font_size: float) -> float:
    """Roughly estimate rendered SVG text width in pixels for CJK + ASCII labels."""
    return sum(font_size * (1.02 if ord(ch) > 127 else 0.58) for ch in text)


def _svg_rects_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad: float = 3.0,
) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (
        ax + aw + pad <= bx
        or bx + bw + pad <= ax
        or ay + ah + pad <= by
        or by + bh + pad <= ay
    )


def _place_svg_box(
    candidates: list[tuple[float, float]],
    bw: float,
    bh: float,
    min_x: float,
    max_x: float,
    min_y: float,
    max_y: float,
    placed: list[tuple[float, float, float, float]],
) -> tuple[float, float, float, float]:
    """Select the first candidate box inside panel bounds that avoids ``placed`` boxes."""
    hi_x = max(min_x, max_x - bw)
    hi_y = max(min_y, max_y - bh)
    clamped_list: list[tuple[float, float, float, float]] = []
    for cx, cy in candidates:
        bx = min(max(cx, min_x), hi_x)
        by = min(max(cy, min_y), hi_y)
        rect = (bx, by, bw, bh)
        clamped_list.append(rect)
        if not any(_svg_rects_overlap(rect, other) for other in placed):
            placed.append(rect)
            return rect
    chosen = clamped_list[0]
    placed.append(chosen)
    return chosen


def render_bode_svg(result: LoopStabilityResult) -> str:
    """Render an inline dark-theme Chinese dual-panel SVG Bode plot."""
    width = 860
    height = 536
    pad_l = 76
    pad_r = 36
    plot_w = width - pad_l - pad_r

    title_y = 28

    mag_title_y = 56
    mag_top = 68
    mag_h = 180
    mag_bot = mag_top + mag_h

    ph_title_y = 282
    ph_top = 294
    ph_h = 180
    ph_bot = ph_top + ph_h

    freqs = result.frequencies_hz
    mags = result.magnitude_db
    phases = result.phase_deg

    title_ic = f"{result.target_ic} ({result.target_ic_value})" if result.target_ic_value else (result.target_ic or "未知芯片")
    title_text = f"开环波特图 (Bode) — {title_ic} · 断点: {result.break_node or '—'}"

    if not freqs or not mags or not phases:
        err_zh = _translate_ngspice_error_zh(result.error) if result.error else "仿真未收敛"
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 180" '
            'width="100%" style="max-width:860px;display:block;font-family:\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
            f'<rect x="0" y="0" width="{width}" height="180" rx="10" fill="#0b1220" stroke="#334155"/>'
            f'<text x="24" y="42" fill="#f8fafc" font-size="15" font-weight="700">{html.escape(title_text)}</text>'
            f'<text x="24" y="96" fill="#f87171" font-size="13">暂无有效 AC 波特图数据（{html.escape(err_zh)}）</text>'
            "</svg>"
        )

    f_min = max(min(freqs), 1e-3)
    f_max = max(max(freqs), f_min * 10.0)
    log_min = math.log10(f_min)
    log_max = math.log10(f_max)
    log_span = max(log_max - log_min, 1e-6)

    def _x(f_hz: float) -> float:
        lf = math.log10(max(f_hz, f_min))
        return pad_l + ((lf - log_min) / log_span) * plot_w

    # Magnitude Y-axis range (nice 20 dB steps, always including 0 dB)
    m_min_raw = min(min(mags), -20.0)
    m_max_raw = max(max(mags), 20.0)
    m_min = math.floor(m_min_raw / 20.0) * 20.0
    m_max = math.ceil(m_max_raw / 20.0) * 20.0
    if m_max - m_min < 40.0:
        m_min -= 20.0
        m_max += 20.0

    def _y_mag(db: float) -> float:
        clamped = min(max(db, m_min), m_max)
        return mag_bot - ((clamped - m_min) / (m_max - m_min)) * mag_h

    # Phase Y-axis range (nice 45° steps, always including 0° and -180°)
    p_min_raw = min(min(phases), -225.0)
    p_max_raw = max(max(phases), 45.0)
    p_min = max(math.floor(p_min_raw / 45.0) * 45.0, -360.0)
    p_max = min(math.ceil(p_max_raw / 45.0) * 45.0, 180.0)
    if p_min > -180.0:
        p_min = -225.0
    if p_max < 0.0:
        p_max = 45.0

    def _y_ph(deg: float) -> float:
        clamped = min(max(deg, p_min), p_max)
        return ph_bot - ((clamped - p_min) / (p_max - p_min)) * ph_h

    parts: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            'width="100%" style="max-width:860px;display:block;'
            'font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
        ),
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="10" fill="#0b1220" stroke="#334155"/>',
        f'<text x="{pad_l}" y="{title_y}" fill="#f8fafc" font-size="15" font-weight="700">{html.escape(title_text)}</text>',
        # Dedicated non-overlapping subplot headers strictly ABOVE each plot frame
        f'<text x="{pad_l}" y="{mag_title_y}" fill="#38bdf8" font-size="12" font-weight="700">幅频响应 |T(jω)| (dB)</text>',
        f'<text x="{pad_l}" y="{ph_title_y}" fill="#a78bfa" font-size="12" font-weight="700">相频响应 ∠T(jω) (°)</text>',
        # Panel backgrounds
        f'<rect x="{pad_l}" y="{mag_top}" width="{plot_w}" height="{mag_h}" fill="#111c33" stroke="#334155"/>',
        f'<rect x="{pad_l}" y="{ph_top}" width="{plot_w}" height="{ph_h}" fill="#111c33" stroke="#334155"/>',
    ]

    # Decade vertical gridlines
    dec_start = math.ceil(log_min)
    dec_end = math.floor(log_max)
    for dec in range(dec_start, dec_end + 1):
        f_dec = 10.0 ** dec
        gx = _x(f_dec)
        parts.append(f'<line x1="{gx:.1f}" y1="{mag_top}" x2="{gx:.1f}" y2="{mag_bot}" stroke="#1e293b" stroke-width="1"/>')
        parts.append(f'<line x1="{gx:.1f}" y1="{ph_top}" x2="{gx:.1f}" y2="{ph_bot}" stroke="#1e293b" stroke-width="1"/>')
        if f_dec >= 1e6:
            lbl = f"{f_dec / 1e6:g}MHz"
        elif f_dec >= 1e3:
            lbl = f"{f_dec / 1e3:g}kHz"
        else:
            lbl = f"{f_dec:g}Hz"
        parts.append(
            f'<text x="{gx:.1f}" y="{ph_bot + 18}" text-anchor="middle" fill="#94a3b8" font-size="11">{lbl}</text>'
        )

    # Magnitude horizontal gridlines
    mag_step = 20.0 if (m_max - m_min) <= 140.0 else 40.0
    m_tick = m_min
    drew_zero_line = False
    while m_tick <= m_max + 1e-6:
        gy = _y_mag(m_tick)
        is_zero = abs(m_tick) < 1e-6
        if is_zero:
            drew_zero_line = True
        stroke = "#f59e0b" if is_zero else "#1e293b"
        dash = ' stroke-dasharray="6,4"' if is_zero else ""
        sw = "1.4" if is_zero else "1"
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        lbl_color = "#fbbf24" if is_zero else "#94a3b8"
        parts.append(
            f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" fill="{lbl_color}" font-size="11">{m_tick:.0f}</text>'
        )
        m_tick += mag_step
    if not drew_zero_line and m_min <= 0.0 <= m_max:
        gy = _y_mag(0.0)
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="#f59e0b" stroke-width="1.4" stroke-dasharray="6,4"/>')

    # Phase horizontal gridlines
    p_step = 45.0 if (p_max - p_min) <= 270.0 else 90.0
    p_tick = p_min
    drew_m180_line = False
    while p_tick <= p_max + 1e-6:
        gy = _y_ph(p_tick)
        is_warn = abs(p_tick + 180.0) < 1e-6
        if is_warn:
            drew_m180_line = True
        stroke = "#f87171" if is_warn else "#1e293b"
        dash = ' stroke-dasharray="6,4"' if is_warn else ""
        sw = "1.5" if is_warn else "1"
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        lbl_color = "#f87171" if is_warn else "#94a3b8"
        parts.append(
            f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" fill="{lbl_color}" font-size="11">{p_tick:.0f}°</text>'
        )
        p_tick += p_step
    if not drew_m180_line and p_min <= -180.0 <= p_max:
        gy = _y_ph(-180.0)
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="#f87171" stroke-width="1.5" stroke-dasharray="6,4"/>')

    y_m180 = _y_ph(-180.0)
    y_0db = _y_mag(0.0)

    # X-axis label
    parts.append(
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{ph_bot + 42}" text-anchor="middle" fill="#cbd5e1" font-size="12">频率 (Hz，对数坐标)</text>'
    )

    # Curves
    mag_pts = " ".join(f"{_x(f):.1f},{_y_mag(m):.1f}" for f, m in zip(freqs, mags))
    ph_pts = " ".join(f"{_x(f):.1f},{_y_ph(p):.1f}" for f, p in zip(freqs, phases))
    parts.append(f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="{mag_pts}"/>')
    parts.append(f'<polyline fill="none" stroke="#a78bfa" stroke-width="2.2" points="{ph_pts}"/>')

    # Annotate crossover frequency fc, Phase Margin PM, Gain Margin GM, and reference labels without collisions
    status_color = {
        "PASS": "#34d399",
        "WARN": "#fbbf24",
        "FAIL": "#f87171",
        "UNCONVERGED": "#94a3b8",
    }[result.status]

    mag_placed: list[tuple[float, float, float, float]] = []
    ph_placed: list[tuple[float, float, float, float]] = []
    badge_h = 20.0

    def _emit_badge(
        rect: tuple[float, float, float, float],
        label: str,
        color: str,
        font_size: float = 11.0,
    ) -> None:
        bx, by, bw, bh = rect
        parts.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="4" '
            f'fill="#0b1220" fill-opacity="0.90" stroke="{color}" stroke-opacity="0.65" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{bx + 7.0:.1f}" y="{by + 14.0:.1f}" fill="{color}" '
            f'font-size="{font_size:g}" font-weight="700">{html.escape(label)}</text>'
        )

    if result.crossover_hz is not None and result.phase_margin_deg is not None:
        x_fc = _x(result.crossover_hz)
        y_fc_mag = _y_mag(0.0)
        ph_at_fc = result.phase_margin_deg - 180.0
        y_fc_ph = _y_ph(ph_at_fc)

        # Split vertical guide line so it stays strictly inside each panel and never crosses the phase title band
        parts.append(
            f'<line x1="{x_fc:.1f}" y1="{mag_top}" x2="{x_fc:.1f}" y2="{mag_bot}" '
            f'stroke="{status_color}" stroke-width="1.3" stroke-dasharray="4,4"/>'
        )
        parts.append(
            f'<line x1="{x_fc:.1f}" y1="{ph_top}" x2="{x_fc:.1f}" y2="{ph_bot}" '
            f'stroke="{status_color}" stroke-width="1.3" stroke-dasharray="4,4"/>'
        )
        # Dot at (fc, 0 dB)
        parts.append(f'<circle cx="{x_fc:.1f}" cy="{y_fc_mag:.1f}" r="4.5" fill="{status_color}" stroke="#0b1220" stroke-width="1.5"/>')
        fc_label = f"穿越频率 fc = {_fmt_freq_zh(result.crossover_hz)}"
        bw_fc = _estimate_svg_text_width(fc_label, 11.0) + 14.0
        # Magnitude curve descends top-left -> bottom-right, so top-right and bottom-left quadrants are curve-free
        if x_fc + 10.0 + bw_fc <= pad_l + plot_w - 6.0:
            fc_cands = [
                (x_fc + 10.0, y_fc_mag - badge_h - 8.0),
                (x_fc - 10.0 - bw_fc, y_fc_mag + 8.0),
                (x_fc - 10.0 - bw_fc, y_fc_mag - badge_h - 8.0),
                (x_fc + 10.0, y_fc_mag + 8.0),
            ]
        else:
            fc_cands = [
                (x_fc - 10.0 - bw_fc, y_fc_mag + 8.0),
                (x_fc - 10.0 - bw_fc, y_fc_mag - badge_h - 8.0),
                (x_fc + 10.0, y_fc_mag - badge_h - 8.0),
            ]
        fc_rect = _place_svg_box(
            fc_cands, bw_fc, badge_h, pad_l + 6.0, pad_l + plot_w - 6.0, mag_top + 6.0, mag_bot - 6.0, mag_placed
        )
        _emit_badge(fc_rect, fc_label, status_color, 11.0)

        # PM vertical span bar between -180° and ∠T(fc)
        parts.append(
            f'<line x1="{x_fc:.1f}" y1="{y_m180:.1f}" x2="{x_fc:.1f}" y2="{y_fc_ph:.1f}" '
            f'stroke="{status_color}" stroke-width="3.2"/>'
        )
        parts.append(f'<circle cx="{x_fc:.1f}" cy="{y_fc_ph:.1f}" r="4.5" fill="{status_color}" stroke="#0b1220" stroke-width="1.5"/>')
        pm_label = f"相位裕度 PM = {result.phase_margin_deg:.1f}°"
        bw_pm = _estimate_svg_text_width(pm_label, 11.0) + 14.0
        y_pm_mid = (y_m180 + y_fc_ph) / 2.0 - badge_h / 2.0
        # Left of the vertical PM bar sits below the descending phase curve and clear of right-side -180° label
        if x_fc - 10.0 - bw_pm >= pad_l + 6.0:
            pm_cands = [
                (x_fc - 10.0 - bw_pm, y_pm_mid),
                (x_fc + 10.0, y_pm_mid),
                (x_fc - 10.0 - bw_pm, min(y_m180, y_fc_ph) - badge_h - 6.0),
                (x_fc + 10.0, min(y_m180, y_fc_ph) - badge_h - 6.0),
            ]
        else:
            pm_cands = [
                (x_fc + 10.0, min(y_m180, y_fc_ph) - badge_h - 6.0),
                (x_fc + 10.0, y_pm_mid),
                (x_fc - 10.0 - bw_pm, y_pm_mid),
            ]
        pm_rect = _place_svg_box(
            pm_cands, bw_pm, badge_h, pad_l + 6.0, pad_l + plot_w - 6.0, ph_top + 6.0, ph_bot - 6.0, ph_placed
        )
        _emit_badge(pm_rect, pm_label, status_color, 11.0)

    # Annotate Gain Margin GM if -180° crossing exists
    if result.phase_crossover_hz is not None and result.gain_margin_db is not None:
        x_gm = _x(result.phase_crossover_hz)
        y_gm_mag = _y_mag(-result.gain_margin_db)
        parts.append(
            f'<line x1="{x_gm:.1f}" y1="{y_0db:.1f}" x2="{x_gm:.1f}" y2="{y_gm_mag:.1f}" '
            'stroke="#fb923c" stroke-width="2.6"/>'
        )
        parts.append(f'<circle cx="{x_gm:.1f}" cy="{y_gm_mag:.1f}" r="4" fill="#fb923c" stroke="#0b1220" stroke-width="1.2"/>')
        gm_label = f"增益裕度 GM = {result.gain_margin_db:.1f} dB"
        bw_gm = _estimate_svg_text_width(gm_label, 11.0) + 14.0
        y_gm_mid = (y_0db + y_gm_mag) / 2.0 - badge_h / 2.0
        y_gm_below = max(y_0db, y_gm_mag) + 6.0
        y_gm_above = min(y_0db, y_gm_mag) - badge_h - 6.0
        prefer_right = x_gm + 10.0 + bw_gm <= pad_l + plot_w - 6.0
        x_side1 = (x_gm + 10.0) if prefer_right else (x_gm - 10.0 - bw_gm)
        x_side2 = (x_gm - 10.0 - bw_gm) if prefer_right else (x_gm + 10.0)
        gm_cands = [
            (x_side1, y_gm_mid),
            (x_side2, y_gm_mid),
            (x_side1, y_gm_below),
            (x_side2, y_gm_below),
            (x_side1, y_gm_above),
            (x_side2, y_gm_above),
        ]
        gm_rect = _place_svg_box(
            gm_cands, bw_gm, badge_h, pad_l + 6.0, pad_l + plot_w - 6.0, mag_top + 6.0, mag_bot - 6.0, mag_placed
        )
        _emit_badge(gm_rect, gm_label, "#fb923c", 11.0)

    def _ref_line_candidates(
        y_line: float,
        label_w: float,
        panel_top: float,
        panel_bot: float,
        box_h: float,
    ) -> list[tuple[float, float]]:
        """Build non-clamping above/below candidate coordinates for a horizontal reference line label.

        When ``y_line`` sits near ``panel_top`` (e.g. all-negative magnitude curves where
        ``y_0db - mag_top < 22``), above-line placement would clamp back down onto the dashed line,
        so below-line candidates (text baseline at ``y_line + 14``) are emitted exclusively first.
        """
        x_right = pad_l + plot_w - 6.0 - label_w
        x_left = pad_l + 6.0
        y_above = y_line - box_h - 3.0
        y_below = y_line + 2.0  # text baseline = y_below + 12.0 = y_line + 14.0
        above_fits = y_above >= panel_top + 4.0 and (y_line - panel_top) >= 18.0
        below_fits = y_below + box_h <= panel_bot - 4.0

        cands: list[tuple[float, float]] = []
        if above_fits and below_fits:
            cands = [
                (x_right, y_above),
                (x_right, y_below),
                (x_left, y_below),
                (x_left, y_above),
            ]
        elif below_fits:
            cands = [(x_right, y_below), (x_left, y_below)]
        elif above_fits:
            cands = [(x_right, y_above), (x_left, y_above)]
        else:
            cands = [(x_right, y_below), (x_left, y_below)]
        return cands

    # Explicit 0 dB reference label (dodging placed fc/GM badges and never overlapping the dashed line)
    ref_0db = "0 dB 基准线"
    ref_0db_w = _estimate_svg_text_width(ref_0db, 11.0) + 4.0
    ref_h = 15.0
    ref_0db_rect = _place_svg_box(
        _ref_line_candidates(y_0db, ref_0db_w, mag_top, mag_bot, ref_h),
        ref_0db_w,
        ref_h,
        pad_l + 4.0,
        pad_l + plot_w - 4.0,
        mag_top + 4.0,
        mag_bot - 4.0,
        mag_placed,
    )
    parts.append(
        f'<text x="{ref_0db_rect[0] + 2.0:.1f}" y="{ref_0db_rect[1] + 12.0:.1f}" '
        f'fill="#fbbf24" font-size="11" font-weight="600">{ref_0db}</text>'
    )

    # Explicit -180° warning label (dodging placed PM badge and never overlapping the dashed line)
    ref_m180 = "-180° 警戒线"
    ref_m180_w = _estimate_svg_text_width(ref_m180, 11.0) + 4.0
    ref_m180_rect = _place_svg_box(
        _ref_line_candidates(y_m180, ref_m180_w, ph_top, ph_bot, ref_h),
        ref_m180_w,
        ref_h,
        pad_l + 4.0,
        pad_l + plot_w - 4.0,
        ph_top + 4.0,
        ph_bot - 4.0,
        ph_placed,
    )
    parts.append(
        f'<text x="{ref_m180_rect[0] + 2.0:.1f}" y="{ref_m180_rect[1] + 12.0:.1f}" '
        f'fill="#f87171" font-size="11" font-weight="600">{ref_m180}</text>'
    )

    parts.append("</svg>")
    return "\n".join(parts)


def analyze_loop_stability(
    schematic: SchematicModel,
    *,
    target_ic: str | None = None,
    break_node: str | None = None,
    f_start_hz: float = 1.0,
    f_stop_hz: float = 1e7,
    points_per_dec: int = 30,
) -> LoopStabilityResult:
    """Run real ngspice AC loop-breaking stability analysis on an op-amp or regulator feedback loop."""
    comp, ic_kind = _discover_target_ic(schematic, target_ic)
    if comp is None:
        err = (
            f"未在原理图中找到目标器件 {target_ic}。"
            if target_ic
            else "未在原理图中自动识别出带负反馈环路的运放或稳压器芯片。"
        )
        res = LoopStabilityResult(
            ok=False,
            status="UNCONVERGED",
            target_ic=target_ic or "",
            f_start_hz=f_start_hz,
            f_stop_hz=f_stop_hz,
            points_per_dec=points_per_dec,
            error=err,
        )
        res.summary_zh, res.recommendation_zh = _build_chinese_diagnosis(
            status="UNCONVERGED",
            target_ic=res.target_ic or "未知芯片",
            target_ic_value="",
            break_node=break_node or "",
            dc_gain_db=None,
            crossover_hz=None,
            phase_margin_deg=None,
            gain_margin_db=None,
            cap_loads=[],
            fb_resistor=None,
            error=err,
        )
        res.svg_bode = render_bode_svg(res)
        return res

    # Extract focused analog subcircuit when analyzing a large multi-module board
    work_sch = _extract_stability_subcircuit(schematic, comp, ic_kind, max_hops=3)

    work_sch = work_sch.model_copy(deep=True)
    target_comp = work_sch.get_component(comp.designator)
    assert target_comp is not None

    pinout: _OpampPinout | None = None
    if ic_kind == "opamp":
        pinout = _resolve_opamp_pins(target_comp, schematic=work_sch)
        inv_pin, out_pin, noninv_pin = pinout.inv_pin, pinout.out_pin, pinout.noninv_pin
    else:
        inv_pin, out_pin, noninv_pin = _find_ic_pins(target_comp, ic_kind, schematic=work_sch)
    if inv_pin is None and out_pin is None:
        err = f"芯片 {target_comp.designator} 缺少可识别的反馈输入引脚（IN-/FB）与输出引脚（OUT）。"
        res = LoopStabilityResult(
            ok=False,
            status="UNCONVERGED",
            target_ic=target_comp.designator,
            target_ic_value=target_comp.value,
            ic_kind=ic_kind,
            f_start_hz=f_start_hz,
            f_stop_hz=f_stop_hz,
            points_per_dec=points_per_dec,
            error=err,
        )
        res.summary_zh, res.recommendation_zh = _build_chinese_diagnosis(
            status="UNCONVERGED",
            target_ic=res.target_ic,
            target_ic_value=res.target_ic_value,
            break_node="",
            dc_gain_db=None,
            crossover_hz=None,
            phase_margin_deg=None,
            gain_margin_db=None,
            cap_loads=[],
            fb_resistor=None,
            error=err,
        )
        res.svg_bode = render_bode_svg(res)
        return res

    out_net = out_pin.net_name if out_pin else ""
    inv_net = inv_pin.net_name if inv_pin else ""
    noninv_net = noninv_pin.net_name if noninv_pin else ""

    # Detect positive feedback (e.g. Sallen-Key bootstrap C1 from OUT -> IN+)
    has_pos_fb = bool(
        ic_kind == "opamp"
        and out_net
        and noninv_net
        and out_net != noninv_net
        and _has_passive_path(work_sch, out_net, noninv_net, max_hops=3)
    )

    # Choose optimal break mode:
    # - Break at OUT when positive feedback exists (opens both negative & positive loops simultaneously),
    #   or for multi-channel (8-pin dual / 14-pin quad) op-amps with a valid closed feedback path
    #   (OUT -> passive feedback -> IN-), or when the user explicitly requests breaking at out_net,
    #   or when no IN-/FB pin exists.
    # - Otherwise prefer breaking at IN-/FB (preserves Rout*Cload pole & maximizes Zin >> Zout accuracy).
    break_mode: BreakMode = "feedback_input"
    if break_node:
        bn_up = break_node.strip().upper()
        if out_pin and bn_up in {out_pin.net_name.strip().upper(), out_pin.spice_node.strip().upper()}:
            if inv_pin and not has_pos_fb and bn_up in {inv_pin.net_name.strip().upper(), inv_pin.spice_node.strip().upper()}:
                break_mode = "feedback_input"
            else:
                break_mode = "output_pin"
        elif inv_pin:
            break_mode = "feedback_input"
        elif out_pin:
            break_mode = "output_pin"
    else:
        prefer_multi_out = (
            ic_kind == "opamp"
            and pinout is not None
            and pinout.is_multi_channel
            and out_pin is not None
            and inv_pin is not None
            and _has_passive_path(work_sch, out_net, inv_net, require_valid_values=True)
        )
        if (has_pos_fb and out_pin is not None) or prefer_multi_out:
            break_mode = "output_pin"
        elif inv_pin is not None:
            break_mode = "feedback_input"
        else:
            break_mode = "output_pin"

    # Collect topology hints before mutating pins
    cap_loads = _detect_output_capacitive_load(work_sch, out_net)
    fb_resistor = _find_feedback_resistor(work_sch, out_net, inv_net)

    # Build pure-DC bias stimuli before mutating the broken IC pin so closed-loop gain estimation
    # sees the true feedback network.
    stimuli = _build_dc_bias_stimuli(
        work_sch,
        target_comp,
        ic_kind,
        out_net,
        inv_net=inv_net,
        noninv_net=noninv_net,
        vpos_pin=pinout.vpos_pin if pinout else None,
        vneg_pin=pinout.vneg_pin if pinout else None,
        has_pos_fb=has_pos_fb,
    )

    # Mutate the chosen IC pin in the cloned schematic & prepare loop-breaker SPICE cards
    if break_mode == "feedback_input" and inv_pin is not None:
        chosen_break_net = inv_pin.net_name
        chosen_break_spice = _sanitize_node(inv_pin.spice_node or inv_pin.net_name)
        chosen_pin_label = inv_pin.pin_name or inv_pin.pin_number
        inv_pin.net_name = _INJ_NODE
        inv_pin.spice_node = _INJ_NODE
        ret_probe = chosen_break_spice
        inj_probe = _INJ_NODE
        breaker_cards = (
            "* --- Classic SPICE AC Loop-Breaker (DC-short / AC-open) ---\n"
            f"L_LOOP_BREAK {chosen_break_spice} {_INJ_NODE} 1G\n"
            f"C_LOOP_INJ {_INJ_NODE} {_SRC_NODE} 1T\n"
            f"V_LOOP_AC {_SRC_NODE} 0 DC 0 AC 1\n"
        )
    else:
        assert out_pin is not None
        chosen_break_net = out_pin.net_name
        chosen_break_spice = _sanitize_node(out_pin.spice_node or out_pin.net_name)
        chosen_pin_label = out_pin.pin_name or out_pin.pin_number
        out_pin.net_name = _RET_NODE
        out_pin.spice_node = _RET_NODE
        ret_probe = _RET_NODE
        inj_probe = chosen_break_spice
        breaker_cards = (
            "* --- Classic SPICE AC Loop-Breaker (DC-short / AC-open) ---\n"
            f"L_LOOP_BREAK {_RET_NODE} {chosen_break_spice} 1G\n"
            f"C_LOOP_INJ {chosen_break_spice} {_SRC_NODE} 1T\n"
            f"V_LOOP_AC {_SRC_NODE} 0 DC 0 AC 1\n"
        )

    resolved = resolve_models(work_sch)
    runner = NgspiceRunner()

    def _run_ac_sweep(
        stop_hz: float,
    ) -> tuple[
        str,
        str | None,
        list[float],
        list[float],
        list[float],
    ]:
        req = SimulationRequest(
            sim_type="ac",
            ac_fstart=f_start_hz,
            ac_fstop=stop_hz,
            ac_points_per_dec=points_per_dec,
            stimuli=stimuli,
            probe_nodes=[ret_probe, inj_probe],
        )
        built_nl = runner.build_netlist(work_sch, resolved, req)
        if "* --- Stimuli ---" in built_nl:
            built_nl = built_nl.replace("* --- Stimuli ---", breaker_cards + "* --- Stimuli ---", 1)
        elif ".control" in built_nl:
            built_nl = built_nl.replace(".control", breaker_cards + ".control", 1)
        else:
            built_nl = breaker_cards + built_nl

        sim_out = runner.run_netlist(built_nl, req)
        final_nl = sim_out.netlist or built_nl
        if not sim_out.ok or not sim_out.x_values:
            return final_nl, _translate_ngspice_error_zh(sim_out.error), [], [], []

        low_wave = {k.lower(): v for k, v in sim_out.waveforms.items()}
        ret_mag = low_wave.get(f"v({ret_probe.lower()})_mag_db")
        ret_ph = low_wave.get(f"v({ret_probe.lower()})_phase_deg")
        inj_mag = low_wave.get(f"v({inj_probe.lower()})_mag_db")
        inj_ph = low_wave.get(f"v({inj_probe.lower()})_phase_deg")
        if not (ret_mag and ret_ph and inj_mag and inj_ph):
            return (
                final_nl,
                f"未在 ngspice 输出中找到断点探测向量 v({ret_probe}) / v({inj_probe})。",
                [],
                [],
                [],
            )

        n_pts = min(len(sim_out.x_values), len(ret_mag), len(ret_ph), len(inj_mag), len(inj_ph))
        sw_freqs = [float(sim_out.x_values[i]) for i in range(n_pts)]
        sw_mag = [round(ret_mag[i] - inj_mag[i], 4) for i in range(n_pts)]
        # Open-loop gain T(jw) = -V_ret / V_inj -> add +180° to (ph_ret - ph_inj), wrap to (-180, 180], then unwrap
        raw_ph = [
            ((ret_ph[i] - inj_ph[i] + 180.0 + 180.0) % 360.0) - 180.0
            for i in range(n_pts)
        ]
        sw_ph = [round(p, 3) for p in _unwrap_phase_deg(raw_ph)]
        return final_nl, None, sw_freqs, sw_mag, sw_ph

    effective_f_stop = f_stop_hz
    netlist, sweep_err, freqs, mag_db, phase_deg = _run_ac_sweep(effective_f_stop)
    if sweep_err is not None:
        res = LoopStabilityResult(
            ok=False,
            status="UNCONVERGED",
            target_ic=target_comp.designator,
            target_ic_value=target_comp.value,
            ic_kind=ic_kind,
            break_node=chosen_break_net,
            break_pin=chosen_pin_label,
            break_mode=break_mode,
            f_start_hz=f_start_hz,
            f_stop_hz=effective_f_stop,
            points_per_dec=points_per_dec,
            netlist=netlist,
            error=sweep_err,
        )
        res.summary_zh, res.recommendation_zh = _build_chinese_diagnosis(
            status="UNCONVERGED",
            target_ic=res.target_ic,
            target_ic_value=res.target_ic_value,
            break_node=res.break_node,
            dc_gain_db=None,
            crossover_hz=None,
            phase_margin_deg=None,
            gain_margin_db=None,
            cap_loads=cap_loads,
            fb_resistor=fb_resistor,
            error=sweep_err,
        )
        res.svg_bode = render_bode_svg(res)
        return res

    dc_gain_db, crossover_hz, phase_margin_deg, gain_margin_db, phase_crossover_hz = _extract_stability_metrics(
        freqs, mag_db, phase_deg
    )

    # If a high-GBW op-amp (e.g. 10 MHz NE5532/OPA197) is rolling off cleanly toward 0 dB but
    # crosses slightly above f_stop_hz (e.g. 10.0002 MHz > 10 MHz), extend the sweep by 1 decade.
    if (
        phase_margin_deg is None
        and dc_gain_db is not None
        and dc_gain_db > 0.0
        and mag_db
        and mag_db[-1] >= 0.0
        and mag_db[-1] < dc_gain_db - 10.0
        and effective_f_stop < 1e8
    ):
        ext_stop = min(max(effective_f_stop * 10.0, 1e8), 1e9)
        ext_nl, ext_err, ext_freqs, ext_mag, ext_ph = _run_ac_sweep(ext_stop)
        if ext_err is None and ext_freqs:
            effective_f_stop = ext_stop
            netlist, freqs, mag_db, phase_deg = ext_nl, ext_freqs, ext_mag, ext_ph
            dc_gain_db, crossover_hz, phase_margin_deg, gain_margin_db, phase_crossover_hz = (
                _extract_stability_metrics(freqs, mag_db, phase_deg)
            )

    if phase_margin_deg is None:
        status: StabilityStatus = "UNCONVERGED"
    elif (gain_margin_db is not None and gain_margin_db <= 0.0) or phase_margin_deg < 30.0:
        status = "FAIL"
    elif phase_margin_deg < 45.0:
        status = "WARN"
    else:
        status = "PASS"

    summary_zh, recommendation_zh = _build_chinese_diagnosis(
        status=status,
        target_ic=target_comp.designator,
        target_ic_value=target_comp.value,
        break_node=chosen_break_net,
        dc_gain_db=dc_gain_db,
        crossover_hz=crossover_hz,
        phase_margin_deg=phase_margin_deg,
        gain_margin_db=gain_margin_db,
        cap_loads=cap_loads,
        fb_resistor=fb_resistor,
    )

    result = LoopStabilityResult(
        ok=(status != "UNCONVERGED"),
        status=status,
        target_ic=target_comp.designator,
        target_ic_value=target_comp.value,
        ic_kind=ic_kind,
        break_node=chosen_break_net,
        break_pin=chosen_pin_label,
        break_mode=break_mode,
        dc_loop_gain_db=dc_gain_db,
        crossover_hz=crossover_hz,
        phase_margin_deg=phase_margin_deg,
        gain_margin_db=gain_margin_db,
        phase_crossover_hz=phase_crossover_hz,
        f_start_hz=f_start_hz,
        f_stop_hz=effective_f_stop,
        points_per_dec=points_per_dec,
        frequencies_hz=freqs,
        magnitude_db=mag_db,
        phase_deg=phase_deg,
        recommendation_zh=recommendation_zh,
        summary_zh=summary_zh,
        netlist=netlist,
        error=None if status != "UNCONVERGED" else "未检测到 0 dB 环路增益穿越点",
    )
    result.svg_bode = render_bode_svg(result)
    return result


def render_stability_html(
    project_name: str,
    result: LoopStabilityResult,
    *,
    project_path: str | None = None,
) -> str:
    """Render a self-contained offline Chinese dark-theme HTML stability report (zero CDN)."""
    esc = html.escape
    is_snap, display_name, friendly_source = _format_snapshot_display(project_name, project_path)
    if is_snap:
        if project_path and display_name != "嘉立创EDA当前打开工程":
            project_meta_html = (
                f"工程名称：<strong>{esc(display_name)}</strong> · "
                f"工程来源：{esc(friendly_source)}"
            )
        else:
            project_meta_html = f"工程来源：<strong>{esc(friendly_source)}</strong>"
    elif project_path:
        project_meta_html = (
            f"工程名称：<strong>{esc(project_name)}</strong> · "
            f"工程路径：<code>{esc(project_path)}</code>"
        )
    else:
        project_meta_html = f"工程名称：<strong>{esc(project_name)}</strong>"
    status_meta = {
        "PASS": ("稳定通过 (PASS)", "#064e3b", "#6ee7b7"),
        "WARN": ("裕度偏低 (WARN)", "#78350f", "#fde68a"),
        "FAIL": ("失稳告警 (FAIL)", "#7f1d1d", "#fca5a5"),
        "UNCONVERGED": ("未收敛 (UNCONVERGED)", "#334155", "#cbd5e1"),
    }
    st_label, st_bg, st_fg = status_meta[result.status]

    pm_str = f"{result.phase_margin_deg:.1f}°" if result.phase_margin_deg is not None else "—"
    gm_str = (
        f"{result.gain_margin_db:.1f} dB"
        if result.gain_margin_db is not None
        else ("∞（未达 -180°）" if result.ok else "—")
    )
    fc_str = _fmt_freq_zh(result.crossover_hz)
    dc_str = f"{result.dc_loop_gain_db:.1f} dB" if result.dc_loop_gain_db is not None else "—"

    mode_zh = {
        "feedback_input": "反馈输入引脚断开（IN- / FB）",
        "output_pin": "芯片输出引脚断开（OUT）",
        "custom_node": "自定义断点断开",
    }.get(result.break_mode, result.break_mode)

    ic_kind_zh = {
        "opamp": "运算放大器 / 有源滤波级",
        "regulator": "线性稳压器 / 开关电源反馈环路",
        "unknown": "模拟闭环器件",
    }.get(result.ic_kind, "模拟闭环器件")

    svg_html = result.svg_bode or render_bode_svg(result)
    summary_text = result.summary_zh.strip()
    if not summary_text:
        summary_text = _translate_ngspice_error_zh(result.error)
    elif not _CJK_RE.search(summary_text):
        summary_text = _translate_ngspice_error_zh(summary_text)
    recommendation_text = result.recommendation_zh.strip() or (
        "请检查反馈闭环连线是否完整、芯片供电轨与直流工作点偏置是否处于线性区，"
        "或适当拓宽扫频区间后重新运行环路稳定性分析。"
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>清平调 · 闭环稳定性与波特图分析报告 — {esc(display_name)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.6; }}
  .wrap {{ max-width:1120px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  h1 {{ margin:0 0 6px 0; font-size:25px; color:#f8fafc; }}
  h2 {{ margin:26px 0 12px 0; font-size:18px; color:#f8fafc; border-left:4px solid var(--accent); padding-left:10px; }}
  .sub {{ font-size:13px; color:var(--muted); }}
  .badge {{ display:inline-block; padding:6px 14px; border-radius:999px; font-size:13px; font-weight:700; background:{st_bg}; color:{st_fg}; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:14px; margin-bottom:24px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi-val {{ font-size:24px; font-weight:800; color:#f8fafc; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:16px; }}
  .svg-box {{ background:#0b1220; border:1px solid var(--border); border-radius:10px; padding:12px; overflow-x:auto; }}
  .advice {{ background:#0b1220; border-left:4px solid {st_fg}; border-radius:8px; padding:14px 16px; margin-top:10px; font-size:14px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:12px; overflow:hidden; }}
  th, td {{ padding:10px 14px; text-align:left; border-bottom:1px solid var(--border); font-size:13px; }}
  th {{ background:#0b1220; color:#cbd5e1; width:220px; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; font-size:12px; }}
  footer {{ margin-top:30px; padding-top:14px; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>清平调 · 闭环稳定性与波特图分析报告</h1>
      <div class="sub">{project_meta_html} · 目标芯片：<code>{esc(result.target_ic or '未指定')}</code>（{esc(result.target_ic_value or '—')}） · 环路断点：<code>{esc(result.break_node or '—')}</code></div>
    </div>
    <div><span class="badge">{esc(st_label)}</span></div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="kpi-val" style="color:{st_fg};">{esc(pm_str)}</div><div class="kpi-lbl">相位裕度 (PM，达标线 ≥ 45°)</div></div>
    <div class="kpi"><div class="kpi-val">{esc(gm_str)}</div><div class="kpi-lbl">增益裕度 (GM，-180° 处)</div></div>
    <div class="kpi"><div class="kpi-val">{esc(fc_str)}</div><div class="kpi-lbl">单位增益穿越频率 (fc)</div></div>
    <div class="kpi"><div class="kpi-val">{esc(dc_str)}</div><div class="kpi-lbl">直流环路增益 (DC Loop Gain)</div></div>
  </section>

  <h2>1. 开环波特图（真实 ngspice AC 环路断开仿真）</h2>
  <div class="svg-box">
    {svg_html}
  </div>

  <h2>2. 稳定性诊断与工程补偿建议</h2>
  <div class="card">
    <p><strong>综合结论：</strong>{esc(summary_text)}</p>
    <div class="advice">
      <strong>工程补偿建议：</strong>{esc(recommendation_text)}
    </div>
  </div>

  <h2>3. 环路断开仿真参数（保持 100% 真实直流工作点）</h2>
  <table>
    <tbody>
      <tr><th>目标器件与类型</th><td><code>{esc(result.target_ic)}</code>（{esc(result.target_ic_value or '—')}） · {esc(ic_kind_zh)}</td></tr>
      <tr><th>环路断开节点与引脚</th><td>网络 <code>{esc(result.break_node or '—')}</code> · 引脚 <code>{esc(result.break_pin or '—')}</code> · {esc(mode_zh)}</td></tr>
      <tr><th>经典 SPICE 环路断开器</th><td><code>L_LOOP_BREAK = 1 GH</code>（直流短路 / 交流开路）、<code>C_LOOP_INJ = 1 TF</code>（直流开路 / 交流短路）、<code>V_LOOP_AC = AC 1</code></td></tr>
      <tr><th>AC 扫频配置</th><td>{_fmt_freq_zh(result.f_start_hz)} ~ {_fmt_freq_zh(result.f_stop_hz)}，每十倍频 {result.points_per_dec} 点（共 {len(result.frequencies_hz)} 个频点）</td></tr>
    </tbody>
  </table>

  <footer>
    由 清平调 (QingPingDiao) 离线生成 · 100% 真实 ngspice AC 环路断开物理仿真（零预设波形、零外部 CDN）。
  </footer>
</div>
</body>
</html>
"""


__all__ = [
    "BreakMode",
    "IcKind",
    "LoopStabilityResult",
    "StabilityStatus",
    "analyze_loop_stability",
    "render_bode_svg",
    "render_stability_html",
]
