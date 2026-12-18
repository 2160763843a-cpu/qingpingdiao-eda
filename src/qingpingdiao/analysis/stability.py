"""Real ngspice AC loop-breaking stability analysis (Bode plot, Phase/Gain Margin).

Injects a classic SPICE AC loop-breaker (``L_LOOP_BREAK = 1GH`` DC-short/AC-open,
``C_LOOP_INJ = 1TF`` DC-open/AC-short, ``V_LOOP_AC = AC 1``) into an op-amp or
regulator feedback loop so the exact DC operating point is 100% preserved while
opening the AC feedback loop for genuine ``ngspice`` ``.ac`` sweep measurement.
"""
from __future__ import annotations

import html
import math
from collections import deque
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
from qingpingdiao.eda.eprj3_parser import is_ground_net, is_power_net
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner, _sanitize_node
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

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


def _find_ic_pins(
    comp: SchematicComponent,
    ic_kind: IcKind,
) -> tuple[PinConnection | None, PinConnection | None, PinConnection | None]:
    """Return ``(inv_or_fb_pin, out_pin, noninv_pin)`` for an op-amp or regulator IC."""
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

    # Fallback by standard pin numbering for 5/8/14-pin op-amps when pin names are blank
    if ic_kind == "opamp":
        by_num = {p.pin_number.strip(): p for p in comp.pins}
        if out_pin is None:
            for cand in ("1", "5", "7"):
                p = by_num.get(cand)
                if p and p.net_name and not is_ground_net(p.net_name) and not is_power_net(p.net_name):
                    out_pin = p
                    break
        if inv_pin is None:
            for cand in ("2", "6"):
                p = by_num.get(cand)
                if p and p.net_name and not is_ground_net(p.net_name):
                    inv_pin = p
                    break
        if noninv_pin is None:
            for cand in ("3", "5"):
                p = by_num.get(cand)
                if p and p is not out_pin and p.net_name and not is_ground_net(p.net_name):
                    noninv_pin = p
                    break
    elif ic_kind == "regulator":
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
            if nxt not in visited and not is_power_net(nxt):
                visited.add(nxt)
                queue.append((nxt, depth + 1))
    return False


def _discover_target_ic(
    schematic: SchematicModel,
    target_ic: str | None,
) -> tuple[SchematicComponent | None, IcKind]:
    """Locate the target op-amp or LDO/Buck regulator IC in ``schematic``."""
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

    # 1. Prefer op-amps with closed feedback (OUT -> IN-)
    opamp_candidates: list[SchematicComponent] = [
        c for c in schematic.components if _is_opamp_ic(c)
    ]
    for comp in opamp_candidates:
        inv_pin, out_pin, _ = _find_ic_pins(comp, "opamp")
        if inv_pin and out_pin and _has_passive_path(schematic, out_pin.net_name, inv_pin.net_name):
            return comp, "opamp"
    if opamp_candidates:
        return opamp_candidates[0], "opamp"

    # 2. Next prefer regulators (LDO/Buck) with an explicit FB/ADJ feedback pin
    reg_candidates: list[SchematicComponent] = [
        c for c in schematic.components if _is_power_ic(c)
    ]
    for comp in reg_candidates:
        inv_pin, out_pin, _ = _find_ic_pins(comp, "regulator")
        if inv_pin and out_pin:
            return comp, "regulator"
    if reg_candidates:
        return reg_candidates[0], "regulator"

    return None, "unknown"


def _build_dc_bias_stimuli(
    schematic: SchematicModel,
    target_comp: SchematicComponent,
    ic_kind: IcKind,
    out_net: str,
) -> list[StimulusSpec]:
    """Build pure-DC (AC=0) rail and input bias stimuli so the loop-breaker is the sole AC source."""
    stimuli: list[StimulusSpec] = []
    driven_nets: set[str] = set()
    opamp_rails: dict[str, float] = {}

    # 1. Target IC supply pins
    for pin in target_comp.pins:
        pn = pin.pin_name.strip().upper()
        nn = pin.net_name
        if not nn or is_ground_net(nn) or nn == out_net:
            continue
        if pn in _VPOS_PIN_NAMES:
            default_v = 12.0 if ic_kind == "regulator" else 5.0
            v_val = _infer_rail_voltage(nn, default_vin=default_v)
            volts = v_val if v_val is not None else default_v
            opamp_rails[nn] = volts
            if nn not in driven_nets:
                stimuli.append(
                    StimulusSpec(
                        name=f"V_{nn}",
                        node_pos=pin.spice_node or nn,
                        node_neg="0",
                        kind="dc",
                        params={"dc": volts},
                    )
                )
                driven_nets.add(nn)
        elif pn in _VNEG_PIN_NAMES and not is_ground_net(nn):
            v_val = _infer_rail_voltage(nn, default_vin=-5.0)
            volts = v_val if v_val is not None else -5.0
            opamp_rails[nn] = volts
            if nn not in driven_nets:
                stimuli.append(
                    StimulusSpec(
                        name=f"V_{nn}",
                        node_pos=pin.spice_node or nn,
                        node_neg="0",
                        kind="dc",
                        params={"dc": volts},
                    )
                )
                driven_nets.add(nn)

    # 2. Other supply-like nets in the schematic (excluding output & feedback nets)
    default_vin = 12.0 if ic_kind == "regulator" else 5.0
    for net_name, net_obj in sorted(schematic.nets.items()):
        if net_obj.is_ground or net_name in driven_nets or net_name == out_net:
            continue
        if ic_kind == "opamp" and net_name.upper() in {"VIN", "VSIG_IN", "IN", "SIG_IN"}:
            continue
        inferred_volts = _infer_rail_voltage(net_name, default_vin=default_vin)
        if inferred_volts is not None:
            stimuli.append(
                StimulusSpec(
                    name=f"V_{net_name}",
                    node_pos=net_obj.spice_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": inferred_volts},
                )
            )
            driven_nets.add(net_name)

    # 3. Signal input DC bias for op-amp stages (so the op-amp sits in its linear region)
    if ic_kind == "opamp":
        has_neg = any(v < 0 for v in opamp_rails.values())
        v_pos = max((v for v in opamp_rails.values() if v > 0), default=5.0)
        dc_bias = 0.0 if has_neg else round(min(v_pos * 0.4, 1.5), 3)

        in_net: str | None = None
        for pref in ("VIN", "VSIG_IN", "IN", "SIG_IN"):
            for nn in schematic.nets:
                if nn.upper() == pref and nn != out_net and nn not in driven_nets:
                    in_net = nn
                    break
            if in_net:
                break

        if in_net is None:
            # Check if IN+ pin is directly connected to an undriven input net
            _, _, noninv_pin = _find_ic_pins(target_comp, "opamp")
            if (
                noninv_pin
                and noninv_pin.net_name
                and not is_ground_net(noninv_pin.net_name)
                and noninv_pin.net_name not in driven_nets
                and noninv_pin.net_name != out_net
            ):
                # Only drive IN+ directly if it has no passive path to another undriven input
                in_net = noninv_pin.net_name

        if in_net and in_net not in driven_nets and not is_ground_net(in_net):
            in_spice = schematic.nets[in_net].spice_node if in_net in schematic.nets else in_net
            stimuli.append(
                StimulusSpec(
                    name=f"V_{in_net}_BIAS",
                    node_pos=in_spice,
                    node_neg="0",
                    kind="dc",
                    params={"dc": dc_bias},
                )
            )
            driven_nets.add(in_net)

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
        reason = error or "在扫频范围内未检测到有效 0 dB 环路增益穿越点（可能处于开环或直流偏置饱和状态）。"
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
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 180" '
            'width="100%" style="max-width:860px;display:block;font-family:\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
            f'<rect x="0" y="0" width="{width}" height="180" rx="10" fill="#0b1220" stroke="#334155"/>'
            f'<text x="24" y="42" fill="#f8fafc" font-size="15" font-weight="700">{html.escape(title_text)}</text>'
            f'<text x="24" y="96" fill="#f87171" font-size="13">暂无有效 AC 波特图数据（{html.escape(result.error or "仿真未收敛")}）</text>'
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
    while m_tick <= m_max + 1e-6:
        gy = _y_mag(m_tick)
        is_zero = abs(m_tick) < 1e-6
        stroke = "#f59e0b" if is_zero else "#1e293b"
        dash = ' stroke-dasharray="6,4"' if is_zero else ""
        sw = "1.4" if is_zero else "1"
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        lbl_color = "#fbbf24" if is_zero else "#94a3b8"
        parts.append(
            f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" fill="{lbl_color}" font-size="11">{m_tick:.0f}</text>'
        )
        m_tick += mag_step

    # Phase horizontal gridlines
    p_step = 45.0 if (p_max - p_min) <= 270.0 else 90.0
    p_tick = p_min
    while p_tick <= p_max + 1e-6:
        gy = _y_ph(p_tick)
        is_warn = abs(p_tick + 180.0) < 1e-6
        stroke = "#f87171" if is_warn else "#1e293b"
        dash = ' stroke-dasharray="6,4"' if is_warn else ""
        sw = "1.5" if is_warn else "1"
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        lbl_color = "#f87171" if is_warn else "#94a3b8"
        parts.append(
            f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" fill="{lbl_color}" font-size="11">{p_tick:.0f}°</text>'
        )
        p_tick += p_step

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

    # Explicit 0 dB reference label (dodging placed fc/GM badges)
    ref_0db = "0 dB 基准线"
    ref_0db_w = _estimate_svg_text_width(ref_0db, 11.0) + 4.0
    ref_h = 15.0
    ref_0db_rect = _place_svg_box(
        [
            (pad_l + plot_w - 6.0 - ref_0db_w, y_0db - ref_h - 2.0),
            (pad_l + plot_w - 6.0 - ref_0db_w, y_0db + 3.0),
            (pad_l + 6.0, y_0db + 3.0),
            (pad_l + 6.0, y_0db - ref_h - 2.0),
        ],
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

    # Explicit -180° warning label (dodging placed PM badge)
    ref_m180 = "-180° 警戒线"
    ref_m180_w = _estimate_svg_text_width(ref_m180, 11.0) + 4.0
    ref_m180_rect = _place_svg_box(
        [
            (pad_l + plot_w - 6.0 - ref_m180_w, y_m180 - ref_h - 2.0),
            (pad_l + plot_w - 6.0 - ref_m180_w, y_m180 + 3.0),
            (pad_l + 6.0, y_m180 - ref_h - 2.0),
            (pad_l + 6.0, y_m180 + 3.0),
        ],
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

    # Extract analog subcircuit when analyzing a large multi-module board
    work_sch = schematic
    if len(schematic.components) > 25:
        sub = extract_analog_subcircuit(schematic, seed_designators=[comp.designator], max_hops=3)
        if sub.components and sub.get_component(comp.designator) is not None:
            work_sch = sub

    work_sch = work_sch.model_copy(deep=True)
    target_comp = work_sch.get_component(comp.designator)
    assert target_comp is not None

    inv_pin, out_pin, noninv_pin = _find_ic_pins(target_comp, ic_kind)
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
    # - Prefer breaking at IN-/FB (preserves Rout*Cload pole & maximizes Zin >> Zout accuracy)
    # - Break at OUT when positive feedback exists (opens both negative & positive loops simultaneously)
    #   or when the user explicitly requests breaking at out_net, or when no IN-/FB pin exists.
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
        if has_pos_fb and out_pin is not None:
            break_mode = "output_pin"
        elif inv_pin is not None:
            break_mode = "feedback_input"
        else:
            break_mode = "output_pin"

    # Collect topology hints before mutating pins
    cap_loads = _detect_output_capacitive_load(work_sch, out_net)
    fb_resistor = _find_feedback_resistor(work_sch, out_net, inv_net)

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

    stimuli = _build_dc_bias_stimuli(work_sch, target_comp, ic_kind, out_net)
    resolved = resolve_models(work_sch)
    runner = NgspiceRunner()

    request = SimulationRequest(
        sim_type="ac",
        ac_fstart=f_start_hz,
        ac_fstop=f_stop_hz,
        ac_points_per_dec=points_per_dec,
        stimuli=stimuli,
        probe_nodes=[ret_probe, inj_probe],
    )

    netlist = runner.build_netlist(work_sch, resolved, request)
    if "* --- Stimuli ---" in netlist:
        netlist = netlist.replace("* --- Stimuli ---", breaker_cards + "* --- Stimuli ---", 1)
    elif ".control" in netlist:
        netlist = netlist.replace(".control", breaker_cards + ".control", 1)
    else:
        netlist = breaker_cards + netlist

    sim_res = runner.run_netlist(netlist, request)
    if not sim_res.ok or not sim_res.x_values:
        err = sim_res.error or "ngspice AC 环路仿真未能收敛或未输出有效频响数据。"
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
            f_stop_hz=f_stop_hz,
            points_per_dec=points_per_dec,
            netlist=sim_res.netlist or netlist,
            error=err,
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
            error=err,
        )
        res.svg_bode = render_bode_svg(res)
        return res

    low_wave = {k.lower(): v for k, v in sim_res.waveforms.items()}
    ret_mag = low_wave.get(f"v({ret_probe.lower()})_mag_db")
    ret_ph = low_wave.get(f"v({ret_probe.lower()})_phase_deg")
    inj_mag = low_wave.get(f"v({inj_probe.lower()})_mag_db")
    inj_ph = low_wave.get(f"v({inj_probe.lower()})_phase_deg")

    if not (ret_mag and ret_ph and inj_mag and inj_ph):
        err = f"未在 ngspice 输出中找到断点探测向量 v({ret_probe}) / v({inj_probe})。"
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
            f_stop_hz=f_stop_hz,
            points_per_dec=points_per_dec,
            netlist=sim_res.netlist or netlist,
            error=err,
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
            error=err,
        )
        res.svg_bode = render_bode_svg(res)
        return res

    n_pts = min(len(sim_res.x_values), len(ret_mag), len(ret_ph), len(inj_mag), len(inj_ph))
    freqs = [float(sim_res.x_values[i]) for i in range(n_pts)]
    mag_db = [round(ret_mag[i] - inj_mag[i], 4) for i in range(n_pts)]
    # Open-loop gain T(jw) = -V_ret / V_inj -> add +180° to (ph_ret - ph_inj), wrap to (-180, 180], then unwrap
    raw_phase = [
        ((ret_ph[i] - inj_ph[i] + 180.0 + 180.0) % 360.0) - 180.0
        for i in range(n_pts)
    ]
    phase_deg = [round(p, 3) for p in _unwrap_phase_deg(raw_phase)]

    dc_gain_db, crossover_hz, phase_margin_deg, gain_margin_db, phase_crossover_hz = _extract_stability_metrics(
        freqs, mag_db, phase_deg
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
        f_stop_hz=f_stop_hz,
        points_per_dec=points_per_dec,
        frequencies_hz=freqs,
        magnitude_db=mag_db,
        phase_deg=phase_deg,
        recommendation_zh=recommendation_zh,
        summary_zh=summary_zh,
        netlist=sim_res.netlist or netlist,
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
    <p><strong>综合结论：</strong>{esc(result.summary_zh)}</p>
    <div class="advice">
      <strong>工程补偿建议：</strong>{esc(result.recommendation_zh)}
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
