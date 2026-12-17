"""多物理场联合分析模块：热-电结温 (Tj)、PDN 电源阻抗 Z(f) 与开关节点 EMI FFT 频谱。

全部计算均基于真实嘉立创 EDA 原理图/PCB 解析数据与真实 ngspice 仿真结果，
严禁预设或伪造任何诊断结论；所有面向用户的文案、图表与离线 HTML 报告均为简体中文。
"""
from __future__ import annotations

import html
import math
import re
from typing import TYPE_CHECKING, Literal

import numpy as np
from pydantic import BaseModel, Field

from qingpingdiao.eda.epcb2_parser import PcbParasiticModel
from qingpingdiao.eda.eprj3_parser import is_ground_net, parse_engineering_value
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.parasitics import estimate_cap_esr
from qingpingdiao.spice.schemas import (
    BranchStress,
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)

if TYPE_CHECKING:
    from qingpingdiao.spice.runner import NgspiceRunner

DomainStatus = Literal["PASS", "WARN", "FAIL", "N/A"]
ThermalCategory = Literal["ldo", "mosfet", "diode", "resistor"]

# ---------------------------------------------------------------------------
# Package R_theta_JA (°C/W) and Capacitor ESL (nH) lookup tables
# ---------------------------------------------------------------------------

_UUID_HEX_RE = re.compile(r"^[0-9a-fA-F]{16}$|^[0-9a-fA-F]{32}$")

# Ordered from more-specific to more-general tokens so SOT-223 matches before SOT-23
_RTHJA_PATTERNS: tuple[tuple[re.Pattern[str], str, float], ...] = (
    (re.compile(r"SOT[-_\s]?223", re.IGNORECASE), "SOT-223", 60.0),
    (re.compile(r"(?:TO[-_\s]?252|DPAK|D-PAK)", re.IGNORECASE), "TO-252/DPAK", 50.0),
    (re.compile(r"(?:TO[-_\s]?263|D2PAK)", re.IGNORECASE), "TO-263/D2PAK", 40.0),
    (re.compile(r"TO[-_\s]?220", re.IGNORECASE), "TO-220", 62.0),
    (re.compile(r"SOT[-_\s]?89", re.IGNORECASE), "SOT-89", 110.0),
    (re.compile(r"SOT[-_\s]?23(?:[-_\s]?[356])?", re.IGNORECASE), "SOT-23", 250.0),
    (re.compile(r"(?:SOIC[-_\s]?8|SOP[-_\s]?8|SO[-_\s]?8)", re.IGNORECASE), "SOIC-8", 120.0),
    (re.compile(r"(?:DFN|QFN)", re.IGNORECASE), "DFN/QFN", 45.0),
    (re.compile(r"2512", re.IGNORECASE), "2512", 70.0),
    (re.compile(r"1210", re.IGNORECASE), "1210", 110.0),
    (re.compile(r"1206", re.IGNORECASE), "1206", 140.0),
    (re.compile(r"0805", re.IGNORECASE), "0805", 200.0),
    (re.compile(r"0603", re.IGNORECASE), "0603", 280.0),
    (re.compile(r"0402", re.IGNORECASE), "0402", 350.0),
    (re.compile(r"(?:SMC|DO[-_\s]?214AB)", re.IGNORECASE), "SMC", 55.0),
    (re.compile(r"(?:SMB|DO[-_\s]?214AA)", re.IGNORECASE), "SMB", 70.0),
    (re.compile(r"(?:SMA|DO[-_\s]?214AC)", re.IGNORECASE), "SMA", 90.0),
    (re.compile(r"SOD[-_\s]?123", re.IGNORECASE), "SOD-123", 200.0),
)

_DEFAULT_UNKNOWN_RTHJA = 150.0

_LDO_RE = re.compile(
    r"(?:AMS1117|LM1117|LD1117|TLV1117|CJ78M?\d+|LM78\d+|LM79\d+|LM317|"
    r"ME6211|XC6206|RT9193|AP2112|SGM20\d+|TPS7\d+|MIC52\d+|HT73\d+|"
    r"LP2985|MCP1700|LDO)",
    re.IGNORECASE,
)

_MOSFET_RE = re.compile(
    r"(?:NCE\w+|AO34\d+|AO44\d+|IRF\w+|IRL\w+|SI23\d+|BSS138|2N7002|"
    r"CSD\w+|BSC\w+|IPD\w+|FDS\w+|CJ34\d+|MOSFET|NMOS|PMOS)",
    re.IGNORECASE,
)

_DIODE_RE = re.compile(
    r"(?:1N\d+|SS1[46]|SS2[46]|SS3[46]|SS5[46]|B5819|MBR\w+|BAT54|"
    r"M7\b|ES1J|US1M|SMBJ|SMAJ|SCHOTTKY|DIODE)",
    re.IGNORECASE,
)

_ELECTROLYTIC_RE = re.compile(
    r"(?:elec|electrolytic|alum|tant|radial|cp_|c_pol|pol|can|smd_cap_d|d6\.3|d8|d10)",
    re.IGNORECASE,
)

from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES as _DNP_VALUES

_CORE_RAIL_RE = re.compile(
    r"(?:^|[_\-\s+])(?:"
    r"3V3|3\.3V|5V0?|12V|24V|15V|9V|1V8|1\.8V|2V5|2\.5V|1V2|1\.2V|1V5|1\.5V|1V0|"
    r"VCC\w*|VDD\w*|VREG\w*|PVDD\w*|AVDD\w*|DVDD\w*|VCORE\w*|VDDIO\w*|"
    r"DCBUS\w*|VBUS\w*|VIN\w*|VBAT\w*|VSYS\w*|VMOT\w*|VOUT\w*|PWR\w*|POWER\w*"
    r")(?:$|[_\-\s])",
    re.IGNORECASE,
)

_NON_RAIL_SIGNAL_RE = re.compile(
    r"(?:^|[_\-\s])(?:"
    r"SW\d*|LX\d*|PWM\d*|GATE\d*|PHASE\d*|PH\d*|CLK\w*|SCL\w*|SDA\w*|"
    r"TX\w*|RX\w*|UART\w*|SPI\w*|MOSI\w*|MISO\w*|SCLK\w*|CAN\w*|USB[_\-]?D[PM]|"
    r"RST\w*|NRST\w*|RESET\w*|BOOT\d*|FB\d*|COMP\d*|ADC\w*|DAC\w*|LED\d*|KEY\d*|BTN\d*"
    r")(?:$|[_\-\s])",
    re.IGNORECASE,
)

_AUTO_NET_RE = re.compile(r"^(?:NET[_\-$]?\d+|N\$\d+|\$N\d+|UNCONNECTED\w*|NC\d*)$", re.IGNORECASE)

_SWITCH_NODE_RE = re.compile(
    r"(?:^|[_\-\s])(?:"
    r"SW\d*|SW[_\-]?NODE\d*|LX\d*|PH\d*|PHASE\d*|PWM\d*|GATE\d*|"
    r"MOS[_\-]?D\d*|DR[VH]\d*|HO\d*|LO\d*|SWITCH\d*"
    r")(?:$|[_\-\s])",
    re.IGNORECASE,
)

_GATE_DRIVE_NET_RE = re.compile(
    r"(?:^|[_\-\s])(?:PWM\d*|GATE\d*|HIN\d*|LIN\d*|DR[VH]\d*|G[_\-]?DRV\d*|CTRL\d*)(?:$|[_\-\s])",
    re.IGNORECASE,
)

_SWITCHING_IC_RE = re.compile(
    r"(?:BUCK|BOOST|DCDC|DC[-_\s]?DC|SMPS|PWM|HALF[-_\s]?BRIDGE|GATE[-_\s]?DRIV|"
    r"MP\d{4}|TPS5\d+|TPS6\d+|LM25\d+|LM26\d+|XL\d{4}|SY8\d+|MT3608|"
    r"EG2104|IR21\d+|FD6288|DRV83\d+|UCC27\d+|LTC3\d+|RT8\d+)",
    re.IGNORECASE,
)

_SWITCH_PIN_NAMES = frozenset({"SW", "LX", "PH", "PHASE", "HO", "LO", "D", "DRAIN", "PWM", "OUT"})

_MULTIRAIL_PALETTE: tuple[str, ...] = (
    "#38bdf8",
    "#f472b6",
    "#34d399",
    "#fbbf24",
    "#a78bfa",
    "#fb7185",
    "#2dd4bf",
    "#f97316",
)


# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------


class ThermalComponentResult(BaseModel):
    """单个发热器件的真实功耗与结温评估结果。"""

    designator: str
    category: ThermalCategory
    part_name: str = ""
    package: str = "未知封装"
    package_known: bool = True
    r_theta_ja_c_per_w: float
    voltage_drop_v: float
    current_a: float
    power_w: float
    ambient_temp_c: float
    junction_temp_c: float
    margin_to_125c: float
    status: DomainStatus
    recommendation: str = ""


class ThermalAuditResult(BaseModel):
    """全板/子电路热-电结温审计汇总结果。"""

    ambient_temp_c: float = 85.0
    max_junction_temp_c: float | None = None
    hottest_designator: str | None = None
    total_power_w: float = 0.0
    status: DomainStatus = "N/A"
    fail_count: int = 0
    warn_count: int = 0
    pass_count: int = 0
    components: list[ThermalComponentResult] = Field(default_factory=list)
    skipped_unparsed: list[str] = Field(default_factory=list)
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


class DecouplingCapInfo(BaseModel):
    """电源轨上单颗去耦电容的寄生 RLC 与自谐振参数。"""

    designator: str
    value_str: str
    capacitance_f: float
    package: str
    esr_ohm: float
    esl_nh: float
    srf_hz: float


class PdnImpedanceResult(BaseModel):
    """电源分配网络 (PDN) 频域阻抗 Z(f) 分析结果。"""

    rail_net: str
    target_z_ohm: float = 0.5
    f_start_hz: float = 1e3
    f_stop_hz: float = 1e8
    cap_count: int = 0
    total_capacitance_uf: float = 0.0
    capacitors: list[DecouplingCapInfo] = Field(default_factory=list)
    pcb_r_ohm: float = 0.0
    pcb_l_nh: float = 0.0
    pcb_c_pf: float = 0.0
    frequencies_hz: list[float] = Field(default_factory=list)
    impedance_ohm: list[float] = Field(default_factory=list)
    z_min_ohm: float = 0.0
    f_min_hz: float = 0.0
    z_peak_ohm: float = 0.0
    f_peak_hz: float = 0.0
    has_anti_resonance: bool = False
    status: DomainStatus = "PASS"
    svg_chart: str = ""
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


class MultiRailPdnResult(BaseModel):
    """多电源轨 PDN 阻抗联合扫描与对比汇总结果。"""

    rails_scanned: list[str] = Field(default_factory=list)
    target_z_ohm: float = 0.5
    results: list[PdnImpedanceResult] = Field(default_factory=list)
    worst_rail: str | None = None
    worst_z_peak_ohm: float = 0.0
    worst_f_peak_hz: float = 0.0
    fail_count: int = 0
    warn_count: int = 0
    pass_count: int = 0
    status: DomainStatus = "PASS"
    svg_overlay_chart: str = ""
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


class EmiPeak(BaseModel):
    """EMI FFT 频谱中检测到的单个谐波或高频振铃峰值。"""

    frequency_hz: float
    amplitude_dbuv: float
    amplitude_v: float
    classification: str
    is_hf_ringing: bool = False


class EmiSpectrumResult(BaseModel):
    """开关节点瞬态波形的真实 NumPy FFT 传导/辐射 EMI 频谱分析结果。"""

    node_name: str
    fundamental_hz: float | None = None
    sample_count: int = 0
    sample_rate_hz: float = 0.0
    frequencies_hz: list[float] = Field(default_factory=list)
    spectrum_dbuv: list[float] = Field(default_factory=list)
    peaks: list[EmiPeak] = Field(default_factory=list)
    has_hf_ringing: bool = False
    worst_hf_freq_hz: float | None = None
    worst_hf_dbuv: float | None = None
    status: DomainStatus = "PASS"
    svg_chart: str = ""
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _sanitize_node_name(node: str) -> str:
    cleaned = (node or "").strip()
    if not cleaned or is_ground_net(cleaned):
        return "0"
    cleaned = cleaned.replace("+", "_P").replace("-", "_N")
    sanitized = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    sanitized = re.sub(r"_+", "_", sanitized).strip("_")
    return sanitized or "0"


def _comp_haystack(comp: SchematicComponent) -> str:
    return " ".join(
        part
        for part in (
            comp.designator,
            comp.value,
            comp.manufacturer_part,
            comp.footprint,
            comp.attributes.get("Name", ""),
            comp.attributes.get("Manufacturer Part", ""),
            comp.attributes.get("Package", ""),
            comp.attributes.get("Footprint", ""),
        )
        if part
    )


def _lookup_package_rthja(comp: SchematicComponent) -> tuple[str, float, bool]:
    """Return ``(package_label, r_theta_ja_c_per_w, is_known)``.

    Falls back to ``manufacturer_part`` and component attributes when ``footprint``
    is empty or a ``.epro2`` hex UUID.
    """
    candidates: list[str] = []
    fp = (comp.footprint or comp.attributes.get("Footprint", "")).strip()
    if fp and not _UUID_HEX_RE.fullmatch(fp):
        candidates.append(fp)

    for fallback in (
        comp.attributes.get("Package", ""),
        comp.manufacturer_part,
        comp.attributes.get("Manufacturer Part", ""),
        comp.attributes.get("MPN", ""),
        comp.value,
    ):
        text = (fallback or "").strip()
        if text and not _UUID_HEX_RE.fullmatch(text):
            candidates.append(text)

    for text in candidates:
        for pat, label, rth in _RTHJA_PATTERNS:
            if pat.search(text):
                return label, rth, True

    raw_label = fp if (fp and not _UUID_HEX_RE.fullmatch(fp)) else "未知封装"
    return raw_label, _DEFAULT_UNKNOWN_RTHJA, False


def _lookup_node_voltage(op_voltages: dict[str, float], pin: PinConnection) -> float | None:
    """Resolve a pin's DC voltage from ``sim_result.op_voltages``."""
    if pin.spice_node == "0" or is_ground_net(pin.net_name):
        return 0.0

    # Build case-insensitive lookup once per call (op_voltages is small)
    lower_map = {k.strip().lower(): float(v) for k, v in op_voltages.items()}
    cand_names = [
        pin.spice_node,
        pin.net_name,
        _sanitize_node_name(pin.net_name),
    ]
    for raw in cand_names:
        if not raw:
            continue
        low = raw.strip().lower()
        for key in (low, f"v({low})"):
            if key in lower_map:
                return lower_map[key]
    return None


def _lookup_branch_current(op_voltages: dict[str, float], designator: str) -> float | None:
    """Look up a component's branch current from ``op_voltages`` if recorded by ngspice."""
    des_low = designator.strip().lower()
    lower_map = {k.strip().lower(): float(v) for k, v in op_voltages.items()}
    for key in (
        f"i({des_low})",
        f"@{des_low}[i]",
        f"@{des_low}[id]",
        f"@{des_low}[ic]",
        f"i(v_{des_low})",
        f"i(v{des_low})",
    ):
        if key in lower_map:
            return abs(lower_map[key])
    return None


def _is_resistor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return des_up.startswith("R") and not des_up.startswith(("RP", "RN", "RLY", "REG")) and len(comp.pins) >= 2


def _is_capacitor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return des_up.startswith("C") and not des_up.startswith(("CN", "CON", "CONN")) and len(comp.pins) >= 2


def _classify_thermal_component(comp: SchematicComponent) -> ThermalCategory | None:
    des_up = comp.designator.strip().upper()
    hay = _comp_haystack(comp)
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}

    if des_up.startswith(("U", "IC", "VR", "REG")):
        if _LDO_RE.search(hay) or {"VIN", "VOUT", "GND"} <= pin_names or {"IN", "OUT", "GND"} <= pin_names:
            return "ldo"
        return None

    if des_up.startswith(("Q", "M")):
        if _MOSFET_RE.search(hay) or {"D", "G", "S"} <= pin_names or {"DRAIN", "GATE", "SOURCE"} <= pin_names:
            return "mosfet"
        # General power transistor/MOSFET Q*
        if len(comp.pins) >= 3:
            return "mosfet"
        return None

    if des_up.startswith("D") and not des_up.startswith(("DZ",)):
        if len(comp.pins) >= 2:
            return "diode"
        return None
    if des_up.startswith("D") and _DIODE_RE.search(hay) and len(comp.pins) >= 2:
        return "diode"

    if _is_resistor(comp):
        return "resistor"

    return None


def _get_resistance_ohm(comp: SchematicComponent) -> float | None:
    if comp.numeric_value is not None and comp.numeric_value > 0:
        return float(comp.numeric_value)
    raw = (comp.value or "").strip()
    if not raw or raw.upper() in _DNP_VALUES:
        return None
    try:
        val = parse_engineering_value(raw)
        return float(val) if val is not None and val > 0 else None
    except ValueError:
        return None


def _get_capacitance_f(comp: SchematicComponent) -> float | None:
    if comp.numeric_value is not None and comp.numeric_value > 0:
        return float(comp.numeric_value)
    raw = (comp.value or "").strip()
    if not raw or raw.upper() in _DNP_VALUES:
        return None
    try:
        val = parse_engineering_value(raw)
        return float(val) if val is not None and val > 0 else None
    except ValueError:
        return None


def _estimate_net_load_current(
    schematic: SchematicModel,
    target_net: str,
    v_target: float,
    op_voltages: dict[str, float],
    stress_map: dict[str, BranchStress],
    *,
    exclude_designator: str,
) -> float:
    """Estimate DC load current leaving ``target_net`` via KCL on real connected resistors/stresses."""
    target_up = target_net.strip().upper()
    total_i = 0.0
    for comp in schematic.components:
        if comp.designator.upper() == exclude_designator.upper():
            continue
        if not _is_resistor(comp):
            continue
        if len(comp.pins) < 2:
            continue
        p0, p1 = comp.pins[0], comp.pins[1]
        n0, n1 = p0.net_name.strip().upper(), p1.net_name.strip().upper()
        if n0 == target_up and n1 != target_up:
            other_pin = p1
        elif n1 == target_up and n0 != target_up:
            other_pin = p0
        else:
            continue

        # Prefer branch stress current if present
        st = stress_map.get(comp.designator.upper())
        if st is not None and st.rms_current_a is not None:
            v_other = _lookup_node_voltage(op_voltages, other_pin)
            if v_other is None or (v_target >= 0 and v_target > v_other) or (v_target < 0 and v_target < v_other):
                total_i += abs(st.rms_current_a)
            continue

        r_val = _get_resistance_ohm(comp)
        v_other = _lookup_node_voltage(op_voltages, other_pin)
        if r_val is None or r_val <= 0 or v_other is None:
            continue
        # Count current leaving the rail toward lower potential (or toward GND for negative rail)
        if (v_target >= 0 and v_target > v_other) or (v_target < 0 and v_target < v_other):
            total_i += abs(v_target - v_other) / r_val

    return total_i


def _find_ldo_in_out_pins(comp: SchematicComponent) -> tuple[PinConnection | None, PinConnection | None]:
    pin_in: PinConnection | None = None
    pin_out: PinConnection | None = None
    for p in comp.pins:
        name = p.pin_name.strip().upper()
        if pin_in is None and name in ("VIN", "IN", "VI", "INPUT", "VCC", "VDD"):
            pin_in = p
        elif pin_out is None and name in ("VOUT", "OUT", "VO", "OUTPUT"):
            pin_out = p

    if pin_in is not None and pin_out is not None:
        return pin_in, pin_out

    # Fallback: pick two non-ground pins
    non_gnd = [p for p in comp.pins if not is_ground_net(p.net_name) and p.spice_node != "0"]
    if len(non_gnd) >= 2:
        return non_gnd[0], non_gnd[1]
    return pin_in, pin_out


def _find_mosfet_ds_pins(comp: SchematicComponent) -> tuple[PinConnection | None, PinConnection | None]:
    pin_d: PinConnection | None = None
    pin_s: PinConnection | None = None
    for p in comp.pins:
        name = p.pin_name.strip().upper()
        if pin_d is None and name in ("D", "DRAIN", "C", "COLLECTOR"):
            pin_d = p
        elif pin_s is None and name in ("S", "SOURCE", "E", "EMITTER"):
            pin_s = p

    if pin_d is not None and pin_s is not None:
        return pin_d, pin_s

    # Fallback by standard pin numbering if names absent
    if len(comp.pins) >= 3:
        return comp.pins[0], comp.pins[2]
    return pin_d, pin_s


def _format_freq_zh(freq_hz: float) -> str:
    if freq_hz >= 1e9:
        return f"{freq_hz / 1e9:.2f} GHz"
    if freq_hz >= 1e6:
        return f"{freq_hz / 1e6:.2f} MHz"
    if freq_hz >= 1e3:
        return f"{freq_hz / 1e3:.2f} kHz"
    return f"{freq_hz:.1f} Hz"


def _format_cap_zh(cap_f: float) -> str:
    if cap_f >= 1e-3:
        return f"{cap_f * 1e3:.2g} mF"
    if cap_f >= 1e-6:
        return f"{cap_f * 1e6:.3g} uF"
    if cap_f >= 1e-9:
        return f"{cap_f * 1e9:.3g} nF"
    return f"{cap_f * 1e12:.3g} pF"


def _format_ohm_zh(z_ohm: float) -> str:
    if z_ohm >= 1e3:
        return f"{z_ohm / 1e3:.2f} kΩ"
    if z_ohm >= 1.0:
        return f"{z_ohm:.3f} Ω"
    return f"{z_ohm * 1e3:.1f} mΩ"


# ---------------------------------------------------------------------------
# 1. Thermal Junction Temperature Analysis
# ---------------------------------------------------------------------------


def run_multidomain_op_with_fallback(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    op_req: SimulationRequest,
    runner: NgspiceRunner,
) -> tuple[SimulationResult, SchematicModel]:
    """Run DC OP for thermal analysis, falling back to an analog/power subcircuit if huge boards fail."""
    sim_res = runner.run_schematic(schematic, resolved, op_req)
    if sim_res.ok or len(schematic.components) <= 40:
        return sim_res, schematic

    # Filter out unmodeled/digital ICs to keep power rails & passive/discrete devices convergent
    from qingpingdiao.spice.models import resolve_models as _resolve_models

    keep_des = {
        m.designator
        for m in resolved.models
        if m.part_type in {"resistor", "capacitor", "inductor", "diode", "bjt", "mosfet"}
        and m.confidence != "unknown"
    }
    if not keep_des:
        return sim_res, schematic

    sub_comps = [c for c in schematic.components if c.designator in keep_des]
    used_nets = {p.net_name for c in sub_comps for p in c.pins if p.net_name}
    sub_nets = {k: v for k, v in schematic.nets.items() if k in used_nets}
    sub_model = schematic.model_copy(update={"components": sub_comps, "nets": sub_nets})
    sub_resolved = _resolve_models(sub_model)
    fallback_res = runner.run_schematic(sub_model, sub_resolved, op_req)
    if fallback_res.ok:
        return fallback_res, sub_model
    return sim_res, schematic


def analyze_junction_thermal(
    schematic: SchematicModel,
    sim_result: SimulationResult,
    *,
    ambient_temp_c: float = 85.0,
) -> ThermalAuditResult:
    """基于真实 ngspice 工作点电压/支路电流与封装热阻 RθJA 计算器件结温 Tj。"""
    if not sim_result.ok:
        return ThermalAuditResult(
            ambient_temp_c=ambient_temp_c,
            max_junction_temp_c=None,
            hottest_designator=None,
            total_power_w=0.0,
            status="N/A",
            fail_count=0,
            warn_count=0,
            pass_count=0,
            components=[],
            skipped_unparsed=list(sim_result.skipped_unparsed or []),
            summary=(
                f"直流工作点仿真未收敛，无法计算有效器件功耗与结温（环温 {ambient_temp_c:g}°C）。"
            ),
            recommendations=[],
        )
    op_v = sim_result.op_voltages or {}
    stress_map: dict[str, BranchStress] = {
        s.designator.strip().upper(): s for s in (sim_result.branch_stresses or [])
    }

    items: list[ThermalComponentResult] = []

    for comp in schematic.components:
        cat = _classify_thermal_component(comp)
        if cat is None:
            continue

        des_up = comp.designator.strip().upper()
        stress = stress_map.get(des_up)

        v_drop: float | None = None
        i_branch: float | None = None
        power_w: float | None = None

        if stress is not None:
            if stress.peak_voltage_v is not None:
                v_drop = abs(float(stress.peak_voltage_v))
            if stress.rms_current_a is not None:
                i_branch = abs(float(stress.rms_current_a))
            if stress.power_w is not None:
                power_w = abs(float(stress.power_w))
            elif v_drop is not None and i_branch is not None:
                power_w = abs(v_drop * i_branch)

        if cat == "resistor":
            if power_w is None:
                r_val = _get_resistance_ohm(comp)
                if r_val is not None and r_val > 0 and len(comp.pins) >= 2:
                    va = _lookup_node_voltage(op_v, comp.pins[0])
                    vb = _lookup_node_voltage(op_v, comp.pins[1])
                    if va is not None and vb is not None:
                        v_drop = abs(va - vb)
                        i_branch = v_drop / r_val
                        power_w = v_drop * i_branch
            # Skip unpowered/micro-watt signal resistors unless explicitly stressed
            if power_w is None or (stress is None and power_w < 1e-4):
                continue

        elif cat == "ldo":
            if power_w is None:
                p_in, p_out = _find_ldo_in_out_pins(comp)
                if p_in is not None and p_out is not None:
                    vin = _lookup_node_voltage(op_v, p_in)
                    vout = _lookup_node_voltage(op_v, p_out)
                    if vin is not None and vout is not None:
                        # Ensure higher magnitude pin is treated as input if pin names were ambiguous
                        if abs(vout) > abs(vin):
                            vin, vout = vout, vin
                            p_in, p_out = p_out, p_in
                        v_drop = abs(vin - vout)
                        i_branch = _lookup_branch_current(op_v, comp.designator)
                        if i_branch is None:
                            i_branch = _estimate_net_load_current(
                                schematic,
                                p_out.net_name,
                                vout,
                                op_v,
                                stress_map,
                                exclude_designator=comp.designator,
                            )
                        power_w = abs(v_drop * i_branch)
            if power_w is None:
                continue

        elif cat == "mosfet":
            if power_w is None:
                p_d, p_s = _find_mosfet_ds_pins(comp)
                if p_d is not None and p_s is not None:
                    vd = _lookup_node_voltage(op_v, p_d)
                    vs = _lookup_node_voltage(op_v, p_s)
                    if vd is not None and vs is not None:
                        v_drop = abs(vd - vs)
                        i_branch = _lookup_branch_current(op_v, comp.designator)
                        if i_branch is None:
                            i_s = _estimate_net_load_current(
                                schematic, p_s.net_name, vs, op_v, stress_map, exclude_designator=comp.designator
                            )
                            i_d = _estimate_net_load_current(
                                schematic, p_d.net_name, vd, op_v, stress_map, exclude_designator=comp.designator
                            )
                            i_branch = max(i_s, i_d)
                        power_w = abs(v_drop * i_branch)
            if power_w is None:
                continue

        elif cat == "diode":
            if power_w is None and len(comp.pins) >= 2:
                va = _lookup_node_voltage(op_v, comp.pins[0])
                vk = _lookup_node_voltage(op_v, comp.pins[1])
                if va is not None and vk is not None:
                    v_drop = abs(va - vk)
                    i_branch = _lookup_branch_current(op_v, comp.designator)
                    if i_branch is None:
                        # Check cathode/anode connected load current
                        if va >= vk:
                            i_branch = _estimate_net_load_current(
                                schematic, comp.pins[1].net_name, vk, op_v, stress_map, exclude_designator=comp.designator
                            )
                        else:
                            i_branch = 0.0
                    power_w = abs(v_drop * i_branch)
            if power_w is None:
                continue

        v_val = round(v_drop if v_drop is not None else 0.0, 6)
        i_val = round(i_branch if i_branch is not None else 0.0, 6)
        p_val = round(power_w, 6)

        pkg_label, rth_ja, pkg_known = _lookup_package_rthja(comp)
        tj_c = round(ambient_temp_c + p_val * rth_ja, 2)
        margin_c = round(125.0 - tj_c, 2)

        if tj_c > 125.0:
            status: DomainStatus = "FAIL"
        elif tj_c > 105.0 or not pkg_known:
            status = "WARN"
        else:
            status = "PASS"

        rec = _build_thermal_recommendation(
            comp.designator, cat, pkg_label, pkg_known, rth_ja, p_val, tj_c, ambient_temp_c, status
        )

        items.append(
            ThermalComponentResult(
                designator=comp.designator,
                category=cat,
                part_name=(comp.manufacturer_part or comp.value or comp.designator).strip(),
                package=pkg_label,
                package_known=pkg_known,
                r_theta_ja_c_per_w=rth_ja,
                voltage_drop_v=v_val,
                current_a=i_val,
                power_w=p_val,
                ambient_temp_c=ambient_temp_c,
                junction_temp_c=tj_c,
                margin_to_125c=margin_c,
                status=status,
                recommendation=rec,
            )
        )

    items.sort(key=lambda x: (-x.junction_temp_c, x.designator))

    fail_n = sum(1 for x in items if x.status == "FAIL")
    warn_n = sum(1 for x in items if x.status == "WARN")
    pass_n = sum(1 for x in items if x.status == "PASS")
    total_p = round(sum(x.power_w for x in items), 6)
    max_tj: float | None = items[0].junction_temp_c if items else None
    hottest = items[0].designator if items else None

    overall: DomainStatus = "N/A" if not items else "PASS"
    if fail_n > 0:
        overall = "FAIL"
    elif warn_n > 0:
        overall = "WARN"

    recs = [x.recommendation for x in items if x.status in ("FAIL", "WARN")]
    if not items:
        summary = f"在 {ambient_temp_c:g}°C 环温下未检测到具备有效功耗数据的发热器件（LDO/MOSFET/二极管/功率电阻）。"
    elif overall == "FAIL":
        summary = (
            f"热-电结温审计不通过（环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，"
            f"最高结温 {max_tj:.1f}°C（{hottest}，超过 125°C 红线），不达标 {fail_n} 项、告警 {warn_n} 项，总功耗 {total_p:.3f} W。"
        )
    elif overall == "WARN":
        summary = (
            f"热-电结温存在告警（环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，"
            f"最高结温 {max_tj:.1f}°C（{hottest}），告警 {warn_n} 项，总功耗 {total_p:.3f} W。"
        )
    else:
        summary = (
            f"热-电结温审计通过（环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，"
            f"最高结温 {max_tj:.1f}°C（{hottest}，距 125°C 裕量 {125.0 - max_tj:.1f}°C），总功耗 {total_p:.3f} W。"
        )

    return ThermalAuditResult(
        ambient_temp_c=ambient_temp_c,
        max_junction_temp_c=max_tj,
        hottest_designator=hottest,
        total_power_w=total_p,
        status=overall,
        fail_count=fail_n,
        warn_count=warn_n,
        pass_count=pass_n,
        components=items,
        skipped_unparsed=list(sim_result.skipped_unparsed or []),
        summary=summary,
        recommendations=recs,
    )


def _build_thermal_recommendation(
    designator: str,
    category: ThermalCategory,
    package: str,
    pkg_known: bool,
    rth_ja: float,
    power_w: float,
    tj_c: float,
    ta_c: float,
    status: DomainStatus,
) -> str:
    if status == "FAIL":
        if category == "ldo":
            return (
                f"{designator}（{package}，RθJA={rth_ja:g}°C/W）在 {ta_c:g}°C 环温下功耗 {power_w:.3f}W、"
                f"结温达 {tj_c:.1f}°C（超出 125°C 安全限值）。建议更换为高效率 Buck 降压芯片，或升级至 TO-252/TO-220 封装并加大底层铺铜与散热过孔阵列。"
            )
        if category == "mosfet":
            return (
                f"{designator}（{package}）结温达 {tj_c:.1f}°C（功耗 {power_w:.3f}W）。"
                "建议选用更低 Rds(on) 的 MOSFET、改用 DFN/QFN 或 TO-252 散热封装并增加散热铜皮。"
            )
        if category == "resistor":
            return (
                f"{designator}（{package}）功耗 {power_w:.3f}W、估算温升后结温 {tj_c:.1f}°C 超限。"
                "建议升级封装（如 0805→1206/2512）或采用多颗电阻串联/并联分担功耗。"
            )
        return (
            f"{designator}（{package}）功耗 {power_w:.3f}W、结温 {tj_c:.1f}°C 超出 125°C。"
            "建议更换低正向压降肖特基二极管或更大散热封装。"
        )
    if status == "WARN":
        if not pkg_known:
            return (
                f"{designator} 封装未识别（{package}），已按保守热阻 {rth_ja:g}°C/W 估算结温 {tj_c:.1f}°C；"
                "请在原理图中补全标准封装名称（如 SOT-223、TO-252、0603、0805）以便精确核查。"
            )
        return (
            f"{designator}（{package}）在 {ta_c:g}°C 环温下结温 {tj_c:.1f}°C（超过 105°C 预警线，裕量不足）。"
            "建议在 PCB 上增加散热铺铜与热过孔，或适当降低器件压降/电流。"
        )
    return f"{designator}（{package}）结温 {tj_c:.1f}°C，距 125°C 具备 {125.0 - tj_c:.1f}°C 安全裕量。"


# ---------------------------------------------------------------------------
# 2. PDN Impedance Z(f) Analysis
# ---------------------------------------------------------------------------


def _estimate_cap_package_and_esl(comp: SchematicComponent, cap_f: float) -> tuple[str, float]:
    """Return ``(package_label, esl_nh)`` for a decoupling capacitor."""
    candidates: list[str] = []
    fp = (comp.footprint or comp.attributes.get("Footprint", "")).strip()
    if fp and not _UUID_HEX_RE.fullmatch(fp):
        candidates.append(fp)
    for fb in (
        comp.attributes.get("Package", ""),
        comp.manufacturer_part,
        comp.attributes.get("Manufacturer Part", ""),
        comp.value,
    ):
        txt = (fb or "").strip()
        if txt and not _UUID_HEX_RE.fullmatch(txt):
            candidates.append(txt)

    joined = " ".join(candidates)
    if _ELECTROLYTIC_RE.search(joined) or cap_f >= 47e-6:
        return "电解/钽电容", 3.0
    if re.search(r"0402", joined):
        return "0402", 0.4
    if re.search(r"0603", joined):
        return "0603", 0.6
    if re.search(r"0805", joined):
        return "0805", 0.8
    if re.search(r"1206", joined):
        return "1206", 1.0
    if re.search(r"1210", joined):
        return "1210", 1.2
    if re.search(r"0201", joined):
        return "0201", 0.3
    return (fp if (fp and not _UUID_HEX_RE.fullmatch(fp)) else "SMD(默认0603)"), 0.6


def _render_pdn_svg(
    rail_net: str,
    freqs_hz: list[float],
    z_ohm: list[float],
    target_z_ohm: float,
    f_peak_hz: float,
    z_peak_ohm: float,
    has_anti_resonance: bool,
) -> str:
    """Render an offline dark-theme Chinese SVG log-log PDN impedance chart."""
    w, h = 760, 360
    pad_l, pad_r, pad_t, pad_b = 76, 36, 46, 56
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    if not freqs_hz or not z_ohm:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
            f'<text x="{w // 2}" y="{h // 2}" fill="#94a3b8" font-size="14" text-anchor="middle">'
            f"电源轨 {html.escape(rail_net)} 无有效阻抗曲线数据</text></svg>"
        )

    f_min = max(min(freqs_hz), 1.0)
    f_max = max(max(freqs_hz), f_min * 10.0)
    log_f_min = math.log10(f_min)
    log_f_max = math.log10(f_max)

    z_pos = [max(z, 1e-4) for z in z_ohm]
    z_lo = min(min(z_pos), target_z_ohm * 0.2, 1e-2)
    z_hi = max(max(z_pos), target_z_ohm * 3.0, 1.0)
    log_z_min = math.floor(math.log10(z_lo))
    log_z_max = math.ceil(math.log10(z_hi))
    if log_z_max <= log_z_min:
        log_z_max = log_z_min + 2

    def x_px(f: float) -> float:
        lf = math.log10(max(f, 1.0))
        return pad_l + (lf - log_f_min) / max(log_f_max - log_f_min, 1e-9) * plot_w

    def y_px(z: float) -> float:
        lz = math.log10(max(z, 1e-5))
        return pad_t + (log_z_max - lz) / max(log_z_max - log_z_min, 1e-9) * plot_h

    grid_lines: list[str] = []
    # Vertical decade grid lines
    for exp in range(math.floor(log_f_min), math.ceil(log_f_max) + 1):
        fv = 10.0 ** exp
        if f_min * 0.99 <= fv <= f_max * 1.01:
            xp = x_px(fv)
            grid_lines.append(
                f'<line x1="{xp:.1f}" y1="{pad_t}" x2="{xp:.1f}" y2="{pad_t + plot_h}" '
                f'stroke="#1e293b" stroke-width="1"/>'
            )
            grid_lines.append(
                f'<text x="{xp:.1f}" y="{pad_t + plot_h + 18}" fill="#94a3b8" font-size="11" '
                f'text-anchor="middle">{html.escape(_format_freq_zh(fv))}</text>'
            )

    # Horizontal decade grid lines
    for exp in range(log_z_min, log_z_max + 1):
        zv = 10.0 ** exp
        yp = y_px(zv)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" '
            f'stroke="#1e293b" stroke-width="1"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{yp + 4:.1f}" fill="#94a3b8" font-size="11" '
            f'text-anchor="end">{html.escape(_format_ohm_zh(zv))}</text>'
        )

    # Target Z horizontal dashed line
    yt = y_px(target_z_ohm)
    target_line = (
        f'<line x1="{pad_l}" y1="{yt:.1f}" x2="{pad_l + plot_w}" y2="{yt:.1f}" '
        f'stroke="#f87171" stroke-width="1.5" stroke-dasharray="6,4"/>'
        f'<text x="{pad_l + plot_w - 4}" y="{yt - 6:.1f}" fill="#fca5a5" font-size="11" '
        f'text-anchor="end">目标阻抗限值 {_format_ohm_zh(target_z_ohm)}</text>'
    )

    # Impedance polyline
    pts = " ".join(f"{x_px(f):.1f},{y_px(z):.1f}" for f, z in zip(freqs_hz, z_pos))
    curve = f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.4" points="{pts}"/>'

    # Peak marker
    px = x_px(f_peak_hz)
    py = y_px(z_peak_ohm)
    peak_color = "#f87171" if z_peak_ohm > target_z_ohm else "#34d399"
    peak_label = "反谐振峰" if has_anti_resonance else "最大阻抗点"
    anchor = "end" if px > pad_l + plot_w * 0.62 else "start"
    dx = -10 if anchor == "end" else 10
    label_y = max(pad_t + 14, py - 10)
    peak_marker = (
        f'<circle cx="{px:.1f}" cy="{py:.1f}" r="5" fill="{peak_color}" stroke="#0f172a" stroke-width="1.5"/>'
        f'<text x="{px + dx:.1f}" y="{label_y:.1f}" fill="{peak_color}" font-size="11" font-weight="bold" '
        f'text-anchor="{anchor}">{peak_label}: {_format_ohm_zh(z_peak_ohm)} @ {_format_freq_zh(f_peak_hz)}</text>'
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'role="img" aria-label="PDN 电源阻抗频响曲线">'
        f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
        f'<text x="{pad_l}" y="26" fill="#f8fafc" font-size="14" font-weight="bold">'
        f"PDN 电源阻抗曲线 |Z(f)| — 电源轨 {html.escape(rail_net)}</text>"
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        f"{''.join(grid_lines)}"
        f"{target_line}"
        f"{curve}"
        f"{peak_marker}"
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{h - 14}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle">频率 (Hz，对数坐标)</text>'
        f'<text x="18" y="{pad_t + plot_h / 2:.1f}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle" transform="rotate(-90 18 {pad_t + plot_h / 2:.1f})">阻抗 |Z(f)| (Ω，对数坐标)</text>'
        f"</svg>"
    )


def analyze_pdn_impedance(
    schematic: SchematicModel,
    rail_net: str,
    *,
    pcb_model: PcbParasiticModel | None = None,
    target_z_ohm: float = 0.5,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 1e8,
) -> PdnImpedanceResult:
    """提取电源轨真实去耦电容与 PCB 走线寄生参数，计算对数频域 PDN 阻抗 |Z(f)|。"""
    rail_clean = rail_net.strip()
    rail_up = rail_clean.upper()
    rail_san = _sanitize_node_name(rail_clean).upper()

    caps: list[DecouplingCapInfo] = []
    for comp in schematic.components:
        if not _is_capacitor(comp):
            continue
        p0, p1 = comp.pins[0], comp.pins[1]
        n0_raw, n1_raw = p0.net_name.strip(), p1.net_name.strip()
        n0_up, n1_up = n0_raw.upper(), n1_raw.upper()
        n0_san, n1_san = _sanitize_node_name(n0_raw).upper(), _sanitize_node_name(n1_raw).upper()

        p0_is_rail = n0_up == rail_up or n0_san == rail_san
        p1_is_rail = n1_up == rail_up or n1_san == rail_san
        p0_is_gnd = is_ground_net(n0_raw) or p0.spice_node == "0"
        p1_is_gnd = is_ground_net(n1_raw) or p1.spice_node == "0"

        if not ((p0_is_rail and p1_is_gnd) or (p1_is_rail and p0_is_gnd)):
            continue

        cap_f = _get_capacitance_f(comp)
        if cap_f is None or cap_f <= 0:
            continue

        pkg, esl_nh = _estimate_cap_package_and_esl(comp, cap_f)
        esr_ohm = estimate_cap_esr(cap_f, footprint=pkg)
        esl_h = esl_nh * 1e-9
        srf_hz = 1.0 / (2.0 * math.pi * math.sqrt(esl_h * cap_f))

        caps.append(
            DecouplingCapInfo(
                designator=comp.designator,
                value_str=(comp.value or _format_cap_zh(cap_f)).strip(),
                capacitance_f=cap_f,
                package=pkg,
                esr_ohm=round(esr_ohm, 6),
                esl_nh=round(esl_nh, 4),
                srf_hz=round(srf_hz, 2),
            )
        )

    caps.sort(key=lambda c: (-c.capacitance_f, c.designator))

    pcb_r_ohm = 0.0
    pcb_l_nh = 0.0
    pcb_c_pf = 0.0
    if pcb_model is not None:
        net_para = pcb_model.get_net(rail_clean)
        if net_para is not None:
            pcb_r_ohm = round(float(net_para.r_trace_ohm), 6)
            pcb_l_nh = round(float(net_para.total_l_nh), 4)
            pcb_c_pf = round(float(net_para.c_trace_pf), 4)

    f_lo = max(float(f_start_hz), 1.0)
    f_hi = max(float(f_stop_hz), f_lo * 10.0)
    n_pts = 200
    freqs = np.geomspace(f_lo, f_hi, n_pts)
    omega = 2.0 * np.pi * freqs

    # Realistic VRM output impedance branch (R_vrm = 50 mOhm, L_vrm = 200 nH)
    z_vrm = 0.05 + 1j * omega * 200e-9
    y_total = 1.0 / z_vrm

    for cap in caps:
        z_c = cap.esr_ohm + 1j * omega * (cap.esl_nh * 1e-9) + 1.0 / (1j * omega * cap.capacitance_f)
        y_total = y_total + (1.0 / z_c)

    if pcb_c_pf > 0.0:
        y_total = y_total + 1j * omega * (pcb_c_pf * 1e-12)

    z_parallel = 1.0 / y_total
    z_pcb_series = pcb_r_ohm + 1j * omega * (pcb_l_nh * 1e-9)
    z_pdn = z_parallel + z_pcb_series
    z_mag = np.abs(z_pdn)

    # Detect interior local maxima (parallel anti-resonance peaks)
    local_peak_indices: list[int] = []
    for idx in range(1, n_pts - 1):
        if z_mag[idx] > z_mag[idx - 1] and z_mag[idx] >= z_mag[idx + 1]:
            # Require at least 5% prominence over nearby valley to ignore numerical noise
            left_min = float(np.min(z_mag[max(0, idx - 8) : idx]))
            right_min = float(np.min(z_mag[idx + 1 : min(n_pts, idx + 9)]))
            if z_mag[idx] > 1.05 * min(left_min, right_min):
                local_peak_indices.append(idx)

    has_anti_res = len(local_peak_indices) > 0
    if has_anti_res:
        peak_idx = max(local_peak_indices, key=lambda i: float(z_mag[i]))
    else:
        peak_idx = int(np.argmax(z_mag))

    min_idx = int(np.argmin(z_mag))
    z_peak = float(z_mag[peak_idx])
    f_peak = float(freqs[peak_idx])
    z_min = float(z_mag[min_idx])
    f_min = float(freqs[min_idx])
    z_band_max = float(np.max(z_mag))

    total_c_uf = round(sum(c.capacitance_f for c in caps) * 1e6, 4)

    recs: list[str] = []
    if not caps:
        status: DomainStatus = "FAIL"
        recs.append(
            f"电源轨 {rail_clean} 未检测到任何对地去耦电容，高频阻抗将急剧抬升；"
            "建议至少配置 10uF 储能电容 + 100nF (0402/0603) 高频去耦电容紧贴芯片电源引脚放置。"
        )
    elif z_peak > target_z_ohm:
        status = "FAIL"
        # Suggest an intermediate capacitance whose SRF with 0603 ESL (0.6 nH) lands near f_peak
        c_ideal = 1.0 / ((2.0 * math.pi * f_peak) ** 2 * 0.6e-9)
        recs.append(
            f"在 {_format_freq_zh(f_peak)} 处检测到{'反谐振峰' if has_anti_res else '阻抗超标'} "
            f"|Z|={_format_ohm_zh(z_peak)}（超过目标限值 {_format_ohm_zh(target_z_ohm)}）。"
            f"建议在该频段附近并联约 {_format_cap_zh(c_ideal)}（0402/0603 低 ESL MLCC）以压低反谐振峰。"
        )
        if pcb_l_nh > 2.0:
            recs.append(
                f"PCB 走线寄生电感达 {pcb_l_nh:.2f} nH（直流电阻 {pcb_r_ohm:.3f} Ω），显著抬升了高频阻抗；"
                "建议加宽电源走线、改用电源平面层并增加多颗并联回流过孔。"
            )
    elif z_band_max > target_z_ohm * 1.2 or z_peak > target_z_ohm * 0.8:
        status = "WARN"
        recs.append(
            f"电源轨 {rail_clean} 阻抗峰值 {_format_ohm_zh(z_peak)}（@{_format_freq_zh(f_peak)}）接近目标限值 "
            f"{_format_ohm_zh(target_z_ohm)}，或高频末端上升较快；建议增加 10nF/100nF 小封装（0402）去耦电容提升高频裕量。"
        )
    else:
        status = "PASS"
        recs.append(
            f"电源轨 {rail_clean} 去耦网络配置合理，峰值阻抗 {_format_ohm_zh(z_peak)}（@{_format_freq_zh(f_peak)}）"
            f"低于目标限值 {_format_ohm_zh(target_z_ohm)}。"
        )

    freqs_list = [round(float(f), 2) for f in freqs]
    z_list = [round(float(z), 6) for z in z_mag]

    svg_chart = _render_pdn_svg(
        rail_clean, freqs_list, z_list, target_z_ohm, f_peak, z_peak, has_anti_res
    )

    pcb_note = (
        f"，含 PCB 寄生 R={pcb_r_ohm:.3f} Ω / L={pcb_l_nh:.2f} nH"
        if (pcb_r_ohm > 0 or pcb_l_nh > 0)
        else ""
    )
    summary = (
        f"电源轨 {rail_clean} 共提取 {len(caps)} 颗真实去耦电容（总容值 {total_c_uf:g} uF{pcb_note}），"
        f"{'最坏反谐振峰' if has_anti_res else '最大阻抗'}为 {_format_ohm_zh(z_peak)} @ {_format_freq_zh(f_peak)}，"
        f"目标限值 {_format_ohm_zh(target_z_ohm)}，判定：{status}。"
    )

    return PdnImpedanceResult(
        rail_net=rail_clean,
        target_z_ohm=target_z_ohm,
        f_start_hz=f_lo,
        f_stop_hz=f_hi,
        cap_count=len(caps),
        total_capacitance_uf=total_c_uf,
        capacitors=caps,
        pcb_r_ohm=pcb_r_ohm,
        pcb_l_nh=pcb_l_nh,
        pcb_c_pf=pcb_c_pf,
        frequencies_hz=freqs_list,
        impedance_ohm=z_list,
        z_min_ohm=round(z_min, 6),
        f_min_hz=round(f_min, 2),
        z_peak_ohm=round(z_peak, 6),
        f_peak_hz=round(f_peak, 2),
        has_anti_resonance=has_anti_res,
        status=status,
        svg_chart=svg_chart,
        summary=summary,
        recommendations=recs,
    )


def discover_power_rails(
    schematic: SchematicModel,
    *,
    max_rails: int = 6,
) -> list[str]:
    """扫描原理图网络，自动发现真实供电电源轨（优先具备去耦电容与负载的核心电源轨，自动排除地网与信号线）。"""
    if max_rails <= 0:
        return []

    # Map canonical net name by sanitized uppercase key
    canonical_names: dict[str, str] = {}
    is_power_map: dict[str, bool] = {}

    for net_name, net_obj in schematic.nets.items():
        clean = net_name.strip()
        if not clean or net_obj.is_ground or net_obj.spice_node == "0" or is_ground_net(clean):
            continue
        key = _sanitize_node_name(clean).upper()
        if key == "0":
            continue
        if key not in canonical_names:
            canonical_names[key] = clean
        is_power_map[key] = is_power_map.get(key, False) or bool(net_obj.is_power)

    # Also inspect pins in case schematic.nets is partially populated
    cap_counts: dict[str, int] = {}
    attached_comps: dict[str, set[str]] = {}

    for comp in schematic.components:
        des = comp.designator.strip()
        is_cap = _is_capacitor(comp)
        cap_f = _get_capacitance_f(comp) if is_cap else None

        pin_keys: list[tuple[str, str, bool]] = []
        for pin in comp.pins:
            if not pin.connected:
                continue
            raw_net = (pin.net_name or "").strip()
            if not raw_net:
                continue
            is_gnd = is_ground_net(raw_net) or pin.spice_node == "0"
            key = "0" if is_gnd else _sanitize_node_name(raw_net).upper()
            pin_keys.append((key, raw_net, is_gnd))
            if not is_gnd and key != "0":
                canonical_names.setdefault(key, raw_net)
                attached_comps.setdefault(key, set()).add(des)

        if is_cap and cap_f is not None and cap_f > 0 and len(pin_keys) >= 2:
            has_gnd = any(is_gnd for _, _, is_gnd in pin_keys)
            if has_gnd:
                for key, _, is_gnd in pin_keys:
                    if not is_gnd and key != "0":
                        cap_counts[key] = cap_counts.get(key, 0) + 1

    scored: list[tuple[int, int, int, int, int, str]] = []
    for key, name in canonical_names.items():
        if _AUTO_NET_RE.fullmatch(name) and not (is_power_map.get(key, False) and cap_counts.get(key, 0) > 0):
            continue

        is_pwr = is_power_map.get(key, False)
        is_core = bool(_CORE_RAIL_RE.search(name))
        is_signal = bool(_NON_RAIL_SIGNAL_RE.search(name))
        caps_n = cap_counts.get(key, 0)
        loads_n = len(attached_comps.get(key, set()))

        if is_signal and not is_core:
            continue
        if not (is_pwr or is_core):
            continue
        # Require real attached capacitors or loads (or explicit power net with >=1 component)
        if caps_n == 0 and loads_n < 2 and not (is_pwr and loads_n >= 1):
            continue

        scored.append(
            (
                1 if caps_n > 0 else 0,
                1 if is_core else 0,
                1 if is_pwr else 0,
                caps_n,
                loads_n,
                name,
            )
        )

    scored.sort(key=lambda row: (-row[0], -row[1], -row[2], -row[3], -row[4], row[5]))
    return [row[5] for row in scored[:max_rails]]


def _render_multirail_pdn_svg(
    results: list[PdnImpedanceResult],
    target_z_ohm: float,
) -> str:
    """Render an offline dark-theme Chinese SVG log-log overlay chart comparing multiple PDN rails."""
    w = 780
    legend_rows = max(1, math.ceil(len(results) / 2)) if results else 1
    legend_h = 22 * legend_rows + 14
    h = 340 + legend_h
    pad_l, pad_r, pad_t, pad_b = 76, 36, 46, 52 + legend_h
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    valid = [r for r in results if r.frequencies_hz and r.impedance_ohm]
    if not valid:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} 320" width="100%" height="320">'
            f'<rect width="{w}" height="320" fill="#0b1220" rx="8"/>'
            f'<text x="{w // 2}" y="160" fill="#94a3b8" font-size="14" text-anchor="middle">'
            f"未检测到可绘制的多轨 PDN 电源阻抗数据</text></svg>"
        )

    f_min = max(min(min(r.frequencies_hz) for r in valid), 1.0)
    f_max = max(max(max(r.frequencies_hz) for r in valid), f_min * 10.0)
    log_f_min = math.log10(f_min)
    log_f_max = math.log10(f_max)

    all_z = [max(z, 1e-4) for r in valid for z in r.impedance_ohm]
    z_lo = min(min(all_z), target_z_ohm * 0.2, 1e-2)
    z_hi = max(max(all_z), target_z_ohm * 3.0, 1.0)
    log_z_min = math.floor(math.log10(z_lo))
    log_z_max = math.ceil(math.log10(z_hi))
    if log_z_max <= log_z_min:
        log_z_max = log_z_min + 2

    def x_px(f: float) -> float:
        lf = math.log10(max(f, 1.0))
        return pad_l + (lf - log_f_min) / max(log_f_max - log_f_min, 1e-9) * plot_w

    def y_px(z: float) -> float:
        lz = math.log10(max(z, 1e-5))
        return pad_t + (log_z_max - lz) / max(log_z_max - log_z_min, 1e-9) * plot_h

    grid_lines: list[str] = []
    for exp in range(math.floor(log_f_min), math.ceil(log_f_max) + 1):
        fv = 10.0 ** exp
        if f_min * 0.99 <= fv <= f_max * 1.01:
            xp = x_px(fv)
            grid_lines.append(
                f'<line x1="{xp:.1f}" y1="{pad_t}" x2="{xp:.1f}" y2="{pad_t + plot_h}" '
                f'stroke="#1e293b" stroke-width="1"/>'
            )
            grid_lines.append(
                f'<text x="{xp:.1f}" y="{pad_t + plot_h + 18}" fill="#94a3b8" font-size="11" '
                f'text-anchor="middle">{html.escape(_format_freq_zh(fv))}</text>'
            )

    for exp in range(log_z_min, log_z_max + 1):
        zv = 10.0 ** exp
        yp = y_px(zv)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" '
            f'stroke="#1e293b" stroke-width="1"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{yp + 4:.1f}" fill="#94a3b8" font-size="11" '
            f'text-anchor="end">{html.escape(_format_ohm_zh(zv))}</text>'
        )

    yt = y_px(target_z_ohm)
    target_line = (
        f'<line x1="{pad_l}" y1="{yt:.1f}" x2="{pad_l + plot_w}" y2="{yt:.1f}" '
        f'stroke="#f87171" stroke-width="1.5" stroke-dasharray="6,4"/>'
        f'<text x="{pad_l + plot_w - 4}" y="{yt - 6:.1f}" fill="#fca5a5" font-size="11" '
        f'text-anchor="end">目标阻抗限值 {_format_ohm_zh(target_z_ohm)}</text>'
    )

    curves: list[str] = []
    markers: list[str] = []
    legends: list[str] = []
    legend_y0 = pad_t + plot_h + 44
    col_w = plot_w / 2.0

    for idx, res in enumerate(valid):
        color = _MULTIRAIL_PALETTE[idx % len(_MULTIRAIL_PALETTE)]
        pts = " ".join(
            f"{x_px(f):.1f},{y_px(max(z, 1e-4)):.1f}"
            for f, z in zip(res.frequencies_hz, res.impedance_ohm)
        )
        curves.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="2.1" points="{pts}"/>'
        )
        px = x_px(res.f_peak_hz)
        py = y_px(max(res.z_peak_ohm, 1e-4))
        markers.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.2" fill="{color}" '
            f'stroke="#0f172a" stroke-width="1.2"/>'
        )

        lx = pad_l + (idx % 2) * col_w
        ly = legend_y0 + (idx // 2) * 22
        legends.append(
            f'<line x1="{lx:.1f}" y1="{ly - 4:.1f}" x2="{lx + 18:.1f}" y2="{ly - 4:.1f}" '
            f'stroke="{color}" stroke-width="2.5"/>'
            f'<text x="{lx + 24:.1f}" y="{ly:.1f}" fill="#e2e8f0" font-size="11">'
            f"{html.escape(res.rail_net)}: 峰值 {_format_ohm_zh(res.z_peak_ohm)} "
            f"@ {_format_freq_zh(res.f_peak_hz)} [{res.status}]</text>"
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'role="img" aria-label="多轨 PDN 电源阻抗对比曲线">'
        f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
        f'<text x="{pad_l}" y="26" fill="#f8fafc" font-size="14" font-weight="bold">'
        f"多轨 PDN 电源阻抗对比曲线 |Z(f)|（共 {len(valid)} 条电源轨）</text>"
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        f"{''.join(grid_lines)}"
        f"{target_line}"
        f"{''.join(curves)}"
        f"{''.join(markers)}"
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{pad_t + plot_h + 34}" fill="#cbd5e1" font-size="11" '
        f'text-anchor="middle">频率 (Hz，对数坐标)</text>'
        f'<text x="18" y="{pad_t + plot_h / 2:.1f}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle" transform="rotate(-90 18 {pad_t + plot_h / 2:.1f})">阻抗 |Z(f)| (Ω，对数坐标)</text>'
        f"{''.join(legends)}"
        f"</svg>"
    )


def analyze_multirail_pdn(
    schematic: SchematicModel,
    *,
    rails: list[str] | None = None,
    pcb_model: PcbParasiticModel | None = None,
    target_z_ohm: float = 0.5,
    max_rails: int = 6,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 1e8,
) -> MultiRailPdnResult:
    """对原理图自动发现（或指定）的多条核心电源轨执行真实 PDN 阻抗扫描，按最坏峰值阻抗降序排列并生成中文对比 SVG。"""
    if rails is None:
        target_rails = discover_power_rails(schematic, max_rails=max_rails)
    else:
        seen_keys: set[str] = set()
        target_rails = []
        for raw in rails:
            clean = (raw or "").strip()
            if not clean or is_ground_net(clean):
                continue
            key = _sanitize_node_name(clean).upper()
            if key == "0" or key in seen_keys:
                continue
            seen_keys.add(key)
            target_rails.append(clean)

    if not target_rails:
        empty_svg = _render_multirail_pdn_svg([], target_z_ohm)
        return MultiRailPdnResult(
            rails_scanned=[],
            target_z_ohm=target_z_ohm,
            results=[],
            status="WARN",
            svg_overlay_chart=empty_svg,
            summary="未在原理图中自动识别到具备去耦电容或负载的有效电源轨，请通过 --rail 参数显式指定目标网络。",
            recommendations=["请检查电源网络命名（如 3V3、5V、12V、VCC、VDD）或通过 --rail 手动指定待分析电源轨。"],
        )

    per_rail: list[PdnImpedanceResult] = [
        analyze_pdn_impedance(
            schematic,
            rail_name,
            pcb_model=pcb_model,
            target_z_ohm=target_z_ohm,
            f_start_hz=f_start_hz,
            f_stop_hz=f_stop_hz,
        )
        for rail_name in target_rails
    ]
    per_rail.sort(key=lambda r: (-r.z_peak_ohm, r.rail_net))

    fail_n = sum(1 for r in per_rail if r.status == "FAIL")
    warn_n = sum(1 for r in per_rail if r.status == "WARN")
    pass_n = sum(1 for r in per_rail if r.status == "PASS")

    worst = per_rail[0]
    overall: DomainStatus = "PASS"
    if fail_n > 0:
        overall = "FAIL"
    elif warn_n > 0:
        overall = "WARN"

    svg_overlay = _render_multirail_pdn_svg(per_rail, target_z_ohm)

    recs: list[str] = []
    for r in per_rail:
        if r.status in ("FAIL", "WARN") and r.recommendations:
            recs.append(f"[{r.rail_net}] {r.recommendations[0]}")
    if not recs:
        recs.append(
            f"全部 {len(per_rail)} 条电源轨峰值阻抗均低于目标限值 {_format_ohm_zh(target_z_ohm)}，多轨去耦网络设计良好。"
        )

    summary = (
        f"多轨 PDN 联合扫描共覆盖 {len(per_rail)} 条电源轨（目标限值 {_format_ohm_zh(target_z_ohm)}）："
        f"不达标 {fail_n} 条、告警 {warn_n} 条、通过 {pass_n} 条；"
        f"最坏电源轨为 {worst.rail_net}（峰值阻抗 {_format_ohm_zh(worst.z_peak_ohm)} @ {_format_freq_zh(worst.f_peak_hz)}），"
        f"综合判定：{overall}。"
    )

    return MultiRailPdnResult(
        rails_scanned=[r.rail_net for r in per_rail],
        target_z_ohm=target_z_ohm,
        results=per_rail,
        worst_rail=worst.rail_net,
        worst_z_peak_ohm=worst.z_peak_ohm,
        worst_f_peak_hz=worst.f_peak_hz,
        fail_count=fail_n,
        warn_count=warn_n,
        pass_count=pass_n,
        status=overall,
        svg_overlay_chart=svg_overlay,
        summary=summary,
        recommendations=recs,
    )


# ---------------------------------------------------------------------------
# 3. Switching Node EMI FFT Spectrum Analysis
# ---------------------------------------------------------------------------


def _find_waveform_key(waveforms: dict[str, list[float]], node_name: str) -> str | None:
    if node_name in waveforms:
        return node_name
    low_map = {k.strip().lower(): k for k in waveforms}
    san = _sanitize_node_name(node_name).lower()
    raw_low = node_name.strip().lower()
    for cand in (raw_low, f"v({raw_low})", san, f"v({san})"):
        if cand in low_map:
            return low_map[cand]
    return None


def _render_emi_svg(
    node_name: str,
    freqs_hz: list[float],
    dbuv: list[float],
    peaks: list[EmiPeak],
) -> str:
    """Render an offline dark-theme Chinese SVG EMI FFT spectrum chart."""
    w, h = 760, 360
    pad_l, pad_r, pad_t, pad_b = 76, 36, 46, 56
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    if not freqs_hz or not dbuv:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
            f'<text x="{w // 2}" y="{h // 2}" fill="#94a3b8" font-size="14" text-anchor="middle">'
            f"节点 {html.escape(node_name)} 无有效瞬态频谱数据</text></svg>"
        )

    f_min = max(min(freqs_hz), 1.0)
    f_max = max(max(freqs_hz), f_min * 10.0)
    log_f_min = math.log10(f_min)
    log_f_max = math.log10(f_max)

    y_max = max(max(dbuv) + 10.0, 100.0)
    y_min = max(min(dbuv) - 5.0, 0.0)
    if y_max - y_min < 40.0:
        y_min = max(0.0, y_max - 60.0)

    def x_px(f: float) -> float:
        lf = math.log10(max(f, 1.0))
        return pad_l + (lf - log_f_min) / max(log_f_max - log_f_min, 1e-9) * plot_w

    def y_px(val: float) -> float:
        return pad_t + (y_max - val) / max(y_max - y_min, 1e-9) * plot_h

    # Downsample SVG polyline to <= 400 points (preserving local max per bin) for crisp rendering
    n = len(freqs_hz)
    if n > 400:
        step = n / 400.0
        svg_pts_list: list[tuple[float, float]] = []
        for i in range(400):
            s = int(i * step)
            e = max(s + 1, min(n, int((i + 1) * step)))
            best_j = max(range(s, e), key=lambda j: dbuv[j])
            svg_pts_list.append((freqs_hz[best_j], dbuv[best_j]))
    else:
        svg_pts_list = list(zip(freqs_hz, dbuv))

    # Shade >1 MHz high-frequency EMI zone
    hf_zone = ""
    if f_max > 1e6:
        x_1m = x_px(max(1e6, f_min))
        hf_zone = (
            f'<rect x="{x_1m:.1f}" y="{pad_t}" width="{pad_l + plot_w - x_1m:.1f}" height="{plot_h}" '
            f'fill="#7f1d1d" fill-opacity="0.18"/>'
            f'<text x="{x_1m + 6:.1f}" y="{pad_t + 16}" fill="#fca5a5" font-size="11">'
            f"高频振铃敏感区 (&gt;1 MHz)</text>"
        )

    grid_lines: list[str] = []
    for exp in range(math.floor(log_f_min), math.ceil(log_f_max) + 1):
        fv = 10.0 ** exp
        if f_min * 0.99 <= fv <= f_max * 1.01:
            xp = x_px(fv)
            grid_lines.append(
                f'<line x1="{xp:.1f}" y1="{pad_t}" x2="{xp:.1f}" y2="{pad_t + plot_h}" '
                f'stroke="#1e293b" stroke-width="1"/>'
            )
            grid_lines.append(
                f'<text x="{xp:.1f}" y="{pad_t + plot_h + 18}" fill="#94a3b8" font-size="11" '
                f'text-anchor="middle">{html.escape(_format_freq_zh(fv))}</text>'
            )

    y_step = 20.0
    y_tick = math.ceil(y_min / y_step) * y_step
    while y_tick <= y_max:
        yp = y_px(y_tick)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" '
            f'stroke="#1e293b" stroke-width="1"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{yp + 4:.1f}" fill="#94a3b8" font-size="11" '
            f'text-anchor="end">{y_tick:.0f}</text>'
        )
        y_tick += y_step

    # Reference 86 dBuV warning line if inside y range
    ref_line = ""
    if y_min <= 86.0 <= y_max:
        yr = y_px(86.0)
        ref_line = (
            f'<line x1="{pad_l}" y1="{yr:.1f}" x2="{pad_l + plot_w}" y2="{yr:.1f}" '
            f'stroke="#fb923c" stroke-width="1.3" stroke-dasharray="5,4"/>'
            f'<text x="{pad_l + plot_w - 4}" y="{yr - 5:.1f}" fill="#fdba74" font-size="10" '
            f'text-anchor="end">高频振铃高危参考线 (86 dBμV)</text>'
        )

    pts = " ".join(f"{x_px(f):.1f},{y_px(v):.1f}" for f, v in svg_pts_list)
    curve = f'<polyline fill="none" stroke="#a78bfa" stroke-width="1.8" points="{pts}"/>'

    # Annotate top 3 peaks (prioritizing HF ringing peak)
    markers: list[str] = []
    annotated = sorted(peaks, key=lambda p: (not p.is_hf_ringing, -p.amplitude_dbuv))[:3]
    for idx, pk in enumerate(annotated):
        px = x_px(pk.frequency_hz)
        py = y_px(pk.amplitude_dbuv)
        col = "#f87171" if pk.is_hf_ringing else "#38bdf8"
        anchor = "end" if px > pad_l + plot_w * 0.65 else "start"
        dx = -8 if anchor == "end" else 8
        ly = max(pad_t + 16 + idx * 14, py - 8)
        markers.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.5" fill="{col}" stroke="#0f172a" stroke-width="1.2"/>'
            f'<text x="{px + dx:.1f}" y="{ly:.1f}" fill="{col}" font-size="11" font-weight="bold" '
            f'text-anchor="{anchor}">{html.escape(pk.classification)} '
            f"{_format_freq_zh(pk.frequency_hz)} ({pk.amplitude_dbuv:.1f} dBμV)</text>"
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'role="img" aria-label="开关节点 EMI FFT 频谱图">'
        f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
        f'<text x="{pad_l}" y="26" fill="#f8fafc" font-size="14" font-weight="bold">'
        f"EMI 频谱分析 (Hann 窗 FFT) — 节点 {html.escape(node_name)}</text>"
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        f"{hf_zone}"
        f"{''.join(grid_lines)}"
        f"{ref_line}"
        f"{curve}"
        f"{''.join(markers)}"
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{h - 14}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle">频率 (Hz，对数坐标)</text>'
        f'<text x="18" y="{pad_t + plot_h / 2:.1f}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle" transform="rotate(-90 18 {pad_t + plot_h / 2:.1f})">幅值 (dBμV)</text>'
        f"</svg>"
    )


def analyze_emi_fft(
    sim_result: SimulationResult,
    node_name: str,
    *,
    fundamental_hz: float | None = None,
) -> EmiSpectrumResult:
    """对真实瞬态仿真波形进行等间隔重采样 + Hann 窗 NumPy FFT，输出 dBμV 频谱与高频振铃诊断。"""
    wf_key = _find_waveform_key(sim_result.waveforms, node_name)
    if wf_key is None:
        raise ValueError(f"在仿真波形中未找到节点 '{node_name}'，可用节点：{list(sim_result.waveforms.keys())}")

    t_raw = np.asarray(sim_result.x_values, dtype=float)
    v_raw = np.asarray(sim_result.waveforms[wf_key], dtype=float)
    n_raw = min(len(t_raw), len(v_raw))
    if n_raw < 8:
        raise ValueError(f"节点 '{node_name}' 瞬态采样点数不足（{n_raw} < 8），无法执行 FFT 频谱分析。")

    t_raw = t_raw[:n_raw]
    v_raw = v_raw[:n_raw]

    # Ensure strictly increasing timestamps for uniform interpolation
    order = np.argsort(t_raw)
    t_sorted = t_raw[order]
    v_sorted = v_raw[order]
    t_unique, unique_idx = np.unique(t_sorted, return_index=True)
    v_unique = v_sorted[unique_idx]
    if len(t_unique) < 8 or t_unique[-1] <= t_unique[0]:
        raise ValueError(f"节点 '{node_name}' 时间轴无效，无法执行 FFT。")

    span_s = float(t_unique[-1] - t_unique[0])
    diffs = np.diff(t_unique)
    median_dt = float(np.median(diffs[diffs > 0])) if np.any(diffs > 0) else span_s / len(t_unique)
    est_n = round(span_s / max(median_dt, 1e-12)) + 1
    # Pick a clean power-of-2 length bounded between 1024 and 65536
    target_n = 1024
    while target_n < est_n and target_n < 65536:
        target_n *= 2
    n_samples = min(max(target_n, 1024), 65536)

    t_uniform = np.linspace(t_unique[0], t_unique[-1], n_samples)
    dt = float(t_uniform[1] - t_uniform[0])
    fs = 1.0 / dt
    v_uniform = np.interp(t_uniform, t_unique, v_unique)

    # Remove DC offset and apply Hann window
    v_ac = v_uniform - float(np.mean(v_uniform))
    window = np.hanning(n_samples)
    coherent_gain = float(np.mean(window))
    spectrum = np.fft.rfft(v_ac * window)

    amp_v = (2.0 / (n_samples * coherent_gain)) * np.abs(spectrum)
    amp_v[0] *= 0.5
    if n_samples % 2 == 0:
        amp_v[-1] *= 0.5

    freqs = np.fft.rfftfreq(n_samples, d=dt)
    # Exclude DC bin (index 0)
    freqs_ac = freqs[1:]
    amp_v_ac = amp_v[1:]
    dbuv_ac = 20.0 * np.log10(np.maximum(amp_v_ac, 1e-12) * 1e6)

    # Peak detection with Hann main-lobe guard radius (3 bins)
    min_sep = 4
    cand_indices: list[int] = []
    n_bins = len(dbuv_ac)
    for i in range(1, n_bins - 1):
        if dbuv_ac[i] > dbuv_ac[i - 1] and dbuv_ac[i] >= dbuv_ac[i + 1]:
            lo = max(0, i - min_sep)
            hi = min(n_bins, i + min_sep + 1)
            if dbuv_ac[i] >= float(np.max(dbuv_ac[lo:hi])):
                cand_indices.append(i)

    cand_indices.sort(key=lambda idx: float(dbuv_ac[idx]), reverse=True)
    # Suppress adjacent duplicates within min_sep
    selected: list[int] = []
    for idx in cand_indices:
        if all(abs(idx - prev) >= min_sep for prev in selected):
            selected.append(idx)
        if len(selected) >= 8:
            break

    inferred_fund = fundamental_hz
    if inferred_fund is None:
        # Infer fundamental as strongest peak below 1 MHz (if any)
        lf_cands = [i for i in selected if freqs_ac[i] < 1e6]
        if lf_cands:
            inferred_fund = float(freqs_ac[lf_cands[0]])

    max_dbuv = float(np.max(dbuv_ac)) if len(dbuv_ac) else 0.0
    peaks: list[EmiPeak] = []
    for idx in selected:
        f_val = float(freqs_ac[idx])
        db_val = float(dbuv_ac[idx])
        v_val = float(amp_v_ac[idx])

        is_hf = f_val >= 1e6 and db_val >= 66.0 and db_val >= (max_dbuv - 45.0)
        label = "中低频分量"
        if inferred_fund is not None and inferred_fund > 0:
            ratio = f_val / inferred_fund
            nearest_k = round(ratio)
            if nearest_k == 1 and abs(ratio - 1.0) <= 0.08:
                label = "基波"
            elif 2 <= nearest_k <= 9 and abs(ratio - nearest_k) / nearest_k <= 0.06:
                label = f"{nearest_k}次谐波"
            elif f_val >= 1e6:
                label = "高频振铃"
        elif f_val >= 1e6:
            label = "高频振铃"

        peaks.append(
            EmiPeak(
                frequency_hz=round(f_val, 2),
                amplitude_dbuv=round(db_val, 2),
                amplitude_v=round(v_val, 6),
                classification=label,
                is_hf_ringing=is_hf,
            )
        )

    hf_peaks = [p for p in peaks if p.is_hf_ringing]
    has_hf_ringing = len(hf_peaks) > 0
    worst_hf = max(hf_peaks, key=lambda p: p.amplitude_dbuv) if hf_peaks else None

    recs: list[str] = []
    if worst_hf is not None and worst_hf.amplitude_dbuv >= 86.0:
        status: DomainStatus = "FAIL"
        f_ring = worst_hf.frequency_hz
        # Reference RC snubber sizing assuming typical ~100 pF switch-node parasitic capacitance
        c_snub_pf = 330.0
        r_snub_ohm = max(4.7, min(100.0, 1.0 / (2.0 * math.pi * f_ring * (c_snub_pf * 1e-12))))
        recs.append(
            f"在 {_format_freq_zh(f_ring)} 处检测到严重高频振铃（{worst_hf.amplitude_dbuv:.1f} dBμV，约 {worst_hf.amplitude_v * 1e3:.1f} mV 峰值），"
            f"存在较高辐射/传导 EMI 超标风险。"
        )
        recs.append(
            f"建议在开关节点对地（或续流二极管两端）并联 RC 吸收电路（RC Snubber）："
            f"推荐初始值 R_snub ≈ {r_snub_ohm:.1f} Ω（0805/1206 功率裕量）串联 C_snub ≈ {c_snub_pf:.0f} pF（C0G/NP0 耐压电容），"
            "并适当增大 MOSFET 栅极驱动电阻 Rg（如 4.7~22 Ω）同时缩短功率环路走线面积。"
        )
    elif worst_hf is not None:
        status = "WARN"
        recs.append(
            f"在 {_format_freq_zh(worst_hf.frequency_hz)} 处检测到中等高频振铃（{worst_hf.amplitude_dbuv:.1f} dBμV）。"
            "建议预留 RC Snubber（典型 10~33 Ω + 220~470 pF）焊盘并优化高频回流路径。"
        )
    else:
        status = "PASS"
        recs.append(
            f"节点 {node_name} 频谱干净，1 MHz 以上未检测到显著高频振铃能量，满足基础 EMI 裕量预期。"
        )

    # Store compact frequency/spectrum arrays (max 512 points preserving peaks) for clean JSON
    if len(freqs_ac) > 512:
        step = len(freqs_ac) / 512.0
        out_f: list[float] = []
        out_db: list[float] = []
        for i in range(512):
            s = int(i * step)
            e = max(s + 1, min(len(freqs_ac), int((i + 1) * step)))
            best_j = max(range(s, e), key=lambda j: float(dbuv_ac[j]))
            out_f.append(round(float(freqs_ac[best_j]), 2))
            out_db.append(round(float(dbuv_ac[best_j]), 2))
    else:
        out_f = [round(float(f), 2) for f in freqs_ac]
        out_db = [round(float(d), 2) for d in dbuv_ac]

    svg_chart = _render_emi_svg(node_name, out_f, out_db, peaks)

    if worst_hf is not None:
        summary = (
            f"节点 {node_name}（{n_samples} 点 Hann 窗 FFT，采样率 {_format_freq_zh(fs)}）"
            f"检测到高频振铃峰值 {worst_hf.amplitude_dbuv:.1f} dBμV @ {_format_freq_zh(worst_hf.frequency_hz)}，"
            f"判定：{status}。"
        )
    else:
        top_desc = (
            f"主峰 {peaks[0].amplitude_dbuv:.1f} dBμV @ {_format_freq_zh(peaks[0].frequency_hz)}"
            if peaks
            else "无显著交流分量"
        )
        summary = (
            f"节点 {node_name}（{n_samples} 点 Hann 窗 FFT，采样率 {_format_freq_zh(fs)}）"
            f"{top_desc}，1 MHz 以上无显著振铃，判定：{status}。"
        )

    return EmiSpectrumResult(
        node_name=node_name,
        fundamental_hz=round(inferred_fund, 2) if inferred_fund is not None else None,
        sample_count=n_samples,
        sample_rate_hz=round(fs, 2),
        frequencies_hz=out_f,
        spectrum_dbuv=out_db,
        peaks=peaks,
        has_hf_ringing=has_hf_ringing,
        worst_hf_freq_hz=worst_hf.frequency_hz if worst_hf is not None else None,
        worst_hf_dbuv=worst_hf.amplitude_dbuv if worst_hf is not None else None,
        status=status,
        svg_chart=svg_chart,
        summary=summary,
        recommendations=recs,
    )


def _is_inductor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return des_up.startswith("L") and not des_up.startswith(("LED", "LD", "LCD")) and len(comp.pins) >= 2


def _is_mosfet_component(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if des_up.startswith(("Q", "M")):
        return len(comp.pins) >= 3
    return bool(_MOSFET_RE.search(_comp_haystack(comp)))


def _is_switching_ic(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if not des_up.startswith(("U", "IC", "VR", "REG")):
        return False
    if _SWITCHING_IC_RE.search(_comp_haystack(comp)):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return bool(pin_names & {"SW", "LX", "PH", "PHASE", "HO", "LO", "BST", "BOOT"})


def _infer_supply_voltage(rail_name: str) -> float:
    upper = rail_name.upper()
    for pat, volt in (
        (r"48V", 48.0),
        (r"36V", 36.0),
        (r"24V", 24.0),
        (r"15V", 15.0),
        (r"12V", 12.0),
        (r"9V", 9.0),
        (r"5V", 5.0),
        (r"3V3|3\.3V", 3.3),
        (r"2V5|2\.5V", 2.5),
        (r"1V8|1\.8V", 1.8),
        (r"1V2|1\.2V", 1.2),
        (r"VBUS", 5.0),
        (r"VBAT|DCBUS|VMOT", 12.0),
    ):
        if re.search(pat, upper):
            return volt
    return 12.0


def _discover_switching_nodes(
    schematic: SchematicModel,
    *,
    max_nodes: int = 2,
) -> list[tuple[str, str]]:
    """Return up to ``max_nodes`` real switching nodes as ``(net_name, spice_node)``."""
    if max_nodes <= 0:
        return []

    net_inductors: dict[str, int] = {}
    net_mosfets: dict[str, int] = {}
    net_sw_ics: dict[str, int] = {}
    net_sw_pin_hits: dict[str, int] = {}
    canonical: dict[str, tuple[str, str]] = {}

    for net_name, net_obj in schematic.nets.items():
        clean = net_name.strip()
        if not clean or net_obj.is_ground or net_obj.spice_node == "0" or is_ground_net(clean):
            continue
        key = _sanitize_node_name(clean).upper()
        if key != "0":
            canonical[key] = (clean, _sanitize_node_name(net_obj.spice_node or clean))

    for comp in schematic.components:
        is_ind = _is_inductor(comp)
        is_mos = _is_mosfet_component(comp)
        is_sw_ic = _is_switching_ic(comp)
        if not (is_ind or is_mos or is_sw_ic):
            continue

        for pin in comp.pins:
            if not pin.connected:
                continue
            raw_net = (pin.net_name or "").strip()
            if not raw_net or is_ground_net(raw_net) or pin.spice_node == "0":
                continue
            key = _sanitize_node_name(raw_net).upper()
            if key == "0":
                continue
            canonical.setdefault(key, (raw_net, _sanitize_node_name(pin.spice_node or raw_net)))
            if is_ind:
                net_inductors[key] = net_inductors.get(key, 0) + 1
            if is_mos:
                net_mosfets[key] = net_mosfets.get(key, 0) + 1
            if is_sw_ic:
                net_sw_ics[key] = net_sw_ics.get(key, 0) + 1
            if pin.pin_name.strip().upper() in _SWITCH_PIN_NAMES:
                net_sw_pin_hits[key] = net_sw_pin_hits.get(key, 0) + 1

    candidates: list[tuple[int, int, int, str, str]] = []
    for key, (net_name, spice_node) in canonical.items():
        n_ind = net_inductors.get(key, 0)
        n_mos = net_mosfets.get(key, 0)
        n_ic = net_sw_ics.get(key, 0)
        if (n_ind + n_mos + n_ic) == 0:
            continue

        name_matches = bool(_SWITCH_NODE_RE.search(net_name))
        sw_pin_with_ind = n_ind > 0 and net_sw_pin_hits.get(key, 0) > 0
        if not (name_matches or sw_pin_with_ind):
            continue

        # Exclude pure DC power rails unless explicitly named as a switching node
        net_obj = schematic.nets.get(net_name)
        if (net_obj and net_obj.is_power) and not name_matches:
            continue

        is_gate_only = bool(_GATE_DRIVE_NET_RE.search(net_name)) and n_ind == 0
        # Priority: power SW node with inductor + active switch > inductor/MOSFET SW > gate drive
        tier = 3 if (n_ind > 0 and (n_mos > 0 or n_ic > 0)) else (2 if not is_gate_only else 1)
        candidates.append((tier, n_ind, n_mos + n_ic, net_name, spice_node))

    candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3]))
    return [(item[3], item[4]) for item in candidates[:max_nodes]]


def _build_switching_tran_stimuli(
    schematic: SchematicModel,
    sw_nodes: list[tuple[str, str]],
) -> list[StimulusSpec]:
    """Construct realistic DC supply + switching pulse stimuli for real ngspice `.tran` EMI probing."""
    sw_spice_set = {sp.upper() for _, sp in sw_nodes}
    driven_nodes: set[str] = set()
    stimuli: list[StimulusSpec] = []

    # 1. Identify gate/PWM drive nets connected to MOSFETs or switching ICs (if any)
    gate_candidates: list[tuple[str, str]] = []
    for comp in schematic.components:
        if not (_is_mosfet_component(comp) or _is_switching_ic(comp)):
            continue
        for pin in comp.pins:
            if not pin.connected:
                continue
            raw_net = (pin.net_name or "").strip()
            if not raw_net or is_ground_net(raw_net) or pin.spice_node == "0":
                continue
            pin_up = pin.pin_name.strip().upper()
            if pin_up in ("G", "GATE", "PWM", "HIN", "LIN", "IN") or _GATE_DRIVE_NET_RE.search(raw_net):
                sp = _sanitize_node_name(pin.spice_node or raw_net)
                if sp != "0" and sp.upper() not in driven_nodes:
                    gate_candidates.append((raw_net, sp))

    # 2. Identify primary input power rails (VIN / 12V / 24V / VBUS / VCC)
    supply_candidates: list[tuple[int, str, str]] = []
    for net_name, net_obj in schematic.nets.items():
        if net_obj.is_ground or net_obj.spice_node == "0" or is_ground_net(net_name):
            continue
        sp = _sanitize_node_name(net_obj.spice_node or net_name)
        if sp == "0" or sp.upper() in sw_spice_set:
            continue
        up = net_name.upper()
        if up in ("VIN", "VIN_12V", "V12_IN", "VBUS", "12V", "24V", "+12V", "+24V", "DCBUS", "PVDD"):
            supply_candidates.append((3, net_name, sp))
        elif net_obj.is_power or _CORE_RAIL_RE.search(net_name):
            supply_candidates.append((2, net_name, sp))

    supply_candidates.sort(key=lambda item: (-item[0], item[1]))

    if gate_candidates:
        # Power rails stay DC; gate/PWM net receives a realistic 200 kHz switching pulse
        if supply_candidates:
            _, rail_name, sp_node = supply_candidates[0]
            stimuli.append(
                StimulusSpec(
                    name="VSUP_EMI",
                    node_pos=sp_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": _infer_supply_voltage(rail_name)},
                )
            )
            driven_nodes.add(sp_node.upper())

        for idx, (_, g_sp) in enumerate(gate_candidates[:2], start=1):
            if g_sp.upper() in driven_nodes:
                continue
            stimuli.append(
                StimulusSpec(
                    name=f"VPWM_EMI{idx}",
                    node_pos=g_sp,
                    node_neg="0",
                    kind="pulse",
                    params={
                        "v1": 0.0,
                        "v2": 10.0,
                        "td": "100n",
                        "tr": "10n",
                        "tf": "10n",
                        "pw": "2.5u",
                        "per": "5u",
                    },
                )
            )
            driven_nodes.add(g_sp.upper())
    elif supply_candidates:
        # Passive LC/RLC switching stage (no separate gate pin): excite input rail with a switching pulse
        _, rail_name, sp_node = supply_candidates[0]
        v_hi = _infer_supply_voltage(rail_name)
        stimuli.append(
            StimulusSpec(
                name="VSW_EMI",
                node_pos=sp_node,
                node_neg="0",
                kind="pulse",
                params={
                    "v1": 0.0,
                    "v2": v_hi,
                    "td": "50n",
                    "tr": "5n",
                    "tf": "5n",
                    "pw": "500n",
                    "per": "2u",
                },
            )
        )
        driven_nodes.add(sp_node.upper())

    return stimuli


def auto_analyze_switching_emi(
    schematic: SchematicModel,
    runner: NgspiceRunner,
    resolved: ModelResolutionReport | None = None,
    *,
    max_nodes: int = 2,
) -> EmiSpectrumResult | None:
    """自动识别真实开关节点（挂载电感/MOSFET/开关 IC 的 SW/PWM/GATE/PHASE 等），运行真实 ngspice `.tran` 并执行 EMI FFT。

    若原理图不存在开关节点或瞬态仿真未收敛，则安全返回 ``None``，绝不伪造波形或频谱。
    """
    sw_nodes = _discover_switching_nodes(schematic, max_nodes=max_nodes)
    if not sw_nodes:
        return None

    stimuli = _build_switching_tran_stimuli(schematic, sw_nodes)
    if not stimuli:
        return None

    model_report = resolved if resolved is not None else resolve_models(schematic)
    probe_nodes = [sp for _, sp in sw_nodes]

    req = SimulationRequest(
        sim_type="tran",
        stimuli=stimuli,
        probe_nodes=probe_nodes,
        tran_step="20n",
        tran_stop="20u",
        timeout_s=20,
        include_parasitics=False,
    )

    try:
        sim = runner.run_schematic(schematic, model_report, req)
    except (RuntimeError, ValueError, OSError):
        return None

    if not sim.ok or not sim.x_values or not sim.waveforms:
        return None

    emi_results: list[EmiSpectrumResult] = []
    for net_name, spice_node in sw_nodes:
        target_key = spice_node if _find_waveform_key(sim.waveforms, spice_node) is not None else net_name
        if _find_waveform_key(sim.waveforms, target_key) is None:
            continue
        try:
            res = analyze_emi_fft(sim, target_key)
        except ValueError:
            continue
        # Preserve original readable net name
        if res.node_name != net_name:
            res = res.model_copy(update={"node_name": net_name})
        emi_results.append(res)

    if not emi_results:
        return None

    severity_rank = {"FAIL": 2, "WARN": 1, "PASS": 0}
    emi_results.sort(
        key=lambda r: (
            -severity_rank[r.status],
            -(r.worst_hf_dbuv if r.worst_hf_dbuv is not None else -1e9),
            -(r.peaks[0].amplitude_dbuv if r.peaks else -1e9),
        )
    )
    return emi_results[0]


# ---------------------------------------------------------------------------
# 4. Self-Contained Offline Chinese Multidomain HTML Report
# ---------------------------------------------------------------------------


def _status_badge_html(status: DomainStatus) -> str:
    styles: dict[DomainStatus, tuple[str, str, str]] = {
        "FAIL": ("#7f1d1d", "#fecaca", "不达标 (FAIL)"),
        "WARN": ("#78350f", "#fde68a", "告警 (WARN)"),
        "PASS": ("#064e3b", "#6ee7b7", "通过 (PASS)"),
        "N/A": ("#334155", "#cbd5e1", "未收敛 / 无数据 (N/A)"),
    }
    bg, fg, label = styles[status]
    return (
        f'<span style="background:{bg};color:{fg};padding:3px 9px;border-radius:6px;'
        f'font-size:12px;font-weight:700;display:inline-block;">{label}</span>'
    )


def render_multidomain_html(
    project_name: str,
    *,
    thermal: ThermalAuditResult | None = None,
    pdn: PdnImpedanceResult | None = None,
    multi_pdn: MultiRailPdnResult | None = None,
    emi: EmiSpectrumResult | None = None,
    skipped_unparsed: list[str] | None = None,
) -> str:
    """生成零 CDN、纯离线、深色工程主题的中文多物理场（热/多轨 PDN/EMI）分析报告 HTML。"""
    esc = html.escape

    cat_zh = {
        "ldo": "线性稳压器 (LDO)",
        "mosfet": "功率 MOSFET",
        "diode": "二极管",
        "resistor": "功率电阻",
    }

    # --- KPI cards ---
    kpis: list[str] = []
    if thermal is not None:
        tj_color = (
            "#f87171"
            if thermal.status == "FAIL"
            else ("#facc15" if thermal.status == "WARN" else ("#94a3b8" if thermal.status == "N/A" else "#34d399"))
        )
        tj_text = f"{thermal.max_junction_temp_c:.1f} °C" if thermal.max_junction_temp_c is not None else "—"
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{tj_color};">{tj_text}</div>'
            f'<div class="kpi-lbl">最高估算结温 Tj（环温 {thermal.ambient_temp_c:g}°C）</div></div>'
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val">{thermal.total_power_w:.3f} W</div>'
            f'<div class="kpi-lbl">发热器件总功耗（共 {len(thermal.components)} 颗）</div></div>'
        )
    if multi_pdn is not None:
        mp_color = "#f87171" if multi_pdn.status == "FAIL" else ("#facc15" if multi_pdn.status == "WARN" else "#34d399")
        worst_lbl = (
            f"{esc(multi_pdn.worst_rail)} @ {esc(_format_freq_zh(multi_pdn.worst_f_peak_hz))}"
            if multi_pdn.worst_rail
            else "未检测到电源轨"
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{mp_color};">{esc(_format_ohm_zh(multi_pdn.worst_z_peak_ohm))}</div>'
            f'<div class="kpi-lbl">多轨 PDN 最坏峰值阻抗（{worst_lbl}）</div></div>'
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val">{len(multi_pdn.results)} 条电源轨</div>'
            f'<div class="kpi-lbl">不达标 {multi_pdn.fail_count} / 告警 {multi_pdn.warn_count} / 通过 {multi_pdn.pass_count}</div></div>'
        )
    elif pdn is not None:
        pdn_color = "#f87171" if pdn.status == "FAIL" else ("#facc15" if pdn.status == "WARN" else "#34d399")
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{pdn_color};">{esc(_format_ohm_zh(pdn.z_peak_ohm))}</div>'
            f'<div class="kpi-lbl">PDN 峰值阻抗（{esc(pdn.rail_net)} @ {esc(_format_freq_zh(pdn.f_peak_hz))}）</div></div>'
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val">{pdn.cap_count} 颗 / {pdn.total_capacitance_uf:g} uF</div>'
            f'<div class="kpi-lbl">有效去耦电容数量与总容值</div></div>'
        )
    if emi is not None:
        emi_color = "#f87171" if emi.status == "FAIL" else ("#facc15" if emi.status == "WARN" else "#34d399")
        emi_val = (
            f"{emi.worst_hf_dbuv:.1f} dBμV"
            if emi.worst_hf_dbuv is not None
            else "无高频振铃"
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{emi_color};">{esc(emi_val)}</div>'
            f'<div class="kpi-lbl">EMI 高频振铃峰值（节点 {esc(emi.node_name)}）</div></div>'
        )

    # --- Section 1: Thermal ---
    thermal_section = ""
    if thermal is not None:
        t_rows: list[str] = []
        for item in thermal.components:
            t_rows.append(
                f"<tr>"
                f"<td><code>{esc(item.designator)}</code></td>"
                f"<td>{esc(cat_zh.get(item.category, item.category))}<div class='sub'>{esc(item.part_name)}</div></td>"
                f"<td>{esc(item.package)}<div class='sub'>RθJA = {item.r_theta_ja_c_per_w:g} °C/W</div></td>"
                f"<td>ΔV = {item.voltage_drop_v:.3f} V<br/>I = {item.current_a * 1e3:.1f} mA<br/><strong>Pd = {item.power_w:.4f} W</strong></td>"
                f"<td><strong>{item.junction_temp_c:.1f} °C</strong><div class='sub'>距 125°C 裕量 {item.margin_to_125c:+.1f} °C</div></td>"
                f"<td>{_status_badge_html(item.status)}</td>"
                f"<td>{esc(item.recommendation)}</td>"
                f"</tr>"
            )
        t_body = "".join(t_rows) or '<tr><td colspan="7" class="sub">当前仿真未检测到具备有效功耗数据的发热器件。</td></tr>'
        thermal_section = f"""
        <h2>1. 热-电结温审计（Tj = Ta + Pd × RθJA）</h2>
        <div class="card">
          <div class="card-head">
            <div><strong>评估结论：</strong>{esc(thermal.summary)}</div>
            <div>{_status_badge_html(thermal.status)}</div>
          </div>
          <table>
            <thead>
              <tr>
                <th>位号</th>
                <th>器件类型 / 型号</th>
                <th>封装与热阻</th>
                <th>实测压降 / 电流 / 功耗</th>
                <th>估算结温 Tj</th>
                <th>判定</th>
                <th>工程优化建议</th>
              </tr>
            </thead>
            <tbody>{t_body}</tbody>
          </table>
        </div>
        """

    # --- Section 2: PDN (Multi-Rail or Single-Rail) ---
    pdn_section = ""
    if multi_pdn is not None:
        mr_rows: list[str] = []
        for idx, r in enumerate(multi_pdn.results):
            swatch = _MULTIRAIL_PALETTE[idx % len(_MULTIRAIL_PALETTE)]
            pcb_str = (
                f"R={r.pcb_r_ohm:.3f} Ω / L={r.pcb_l_nh:.2f} nH"
                if (r.pcb_r_ohm > 0 or r.pcb_l_nh > 0)
                else "无 PCB 寄生"
            )
            anti_str = "是" if r.has_anti_resonance else "否"
            mr_rows.append(
                f"<tr>"
                f"<td><span style='display:inline-block;width:10px;height:10px;border-radius:50%;background:{swatch};margin-right:6px;'></span>"
                f"<code>{esc(r.rail_net)}</code></td>"
                f"<td>{r.cap_count} 颗 / {r.total_capacitance_uf:g} uF</td>"
                f"<td>{esc(pcb_str)}</td>"
                f"<td>{esc(_format_ohm_zh(r.z_min_ohm))} <div class='sub'>@ {esc(_format_freq_zh(r.f_min_hz))}</div></td>"
                f"<td><strong>{esc(_format_ohm_zh(r.z_peak_ohm))}</strong> <div class='sub'>@ {esc(_format_freq_zh(r.f_peak_hz))}</div></td>"
                f"<td>{anti_str}</td>"
                f"<td>{_status_badge_html(r.status)}</td>"
                f"</tr>"
            )
        mr_body = "".join(mr_rows) or '<tr><td colspan="7" class="sub">未扫描到有效电源轨。</td></tr>'
        mp_recs = "".join(f"<li>{esc(rec)}</li>" for rec in multi_pdn.recommendations)
        pdn_section = f"""
        <h2>2. 多轨 PDN 电源分配网络阻抗分析（共 {len(multi_pdn.results)} 条电源轨）</h2>
        <div class="card">
          <div class="card-head">
            <div>
              <strong>评估结论：</strong>{esc(multi_pdn.summary)}
              <div class="sub">目标阻抗限值：<strong>{esc(_format_ohm_zh(multi_pdn.target_z_ohm))}</strong> · 按峰值阻抗降序排列</div>
            </div>
            <div>{_status_badge_html(multi_pdn.status)}</div>
          </div>
          <div class="svg-box">{multi_pdn.svg_overlay_chart}</div>
          <h4>多电源轨 PDN 阻抗对比表</h4>
          <table>
            <thead>
              <tr>
                <th>电源轨</th>
                <th>去耦电容数 / 总容值</th>
                <th>PCB 寄生 (R / L)</th>
                <th>最低阻抗 Zmin</th>
                <th>峰值阻抗 Zpeak</th>
                <th>反谐振峰</th>
                <th>判定</th>
              </tr>
            </thead>
            <tbody>{mr_body}</tbody>
          </table>
          <h4>多轨 PDN 优化建议</h4>
          <ul class="kv">{mp_recs}</ul>
        </div>
        """
    elif pdn is not None:
        c_rows: list[str] = []
        for cap in pdn.capacitors:
            c_rows.append(
                f"<tr>"
                f"<td><code>{esc(cap.designator)}</code></td>"
                f"<td>{esc(cap.value_str)} ({esc(_format_cap_zh(cap.capacitance_f))})</td>"
                f"<td>{esc(cap.package)}</td>"
                f"<td>{cap.esr_ohm * 1e3:.1f} mΩ</td>"
                f"<td>{cap.esl_nh:.2f} nH</td>"
                f"<td>{esc(_format_freq_zh(cap.srf_hz))}</td>"
                f"</tr>"
            )
        c_body = "".join(c_rows) or '<tr><td colspan="6" class="sub">该电源轨未检测到对地去耦电容。</td></tr>'
        pdn_recs = "".join(f"<li>{esc(r)}</li>" for r in pdn.recommendations)
        pcb_meta = (
            f"PCB 走线寄生参数：R = <strong>{pdn.pcb_r_ohm:.4f} Ω</strong>，"
            f"L = <strong>{pdn.pcb_l_nh:.2f} nH</strong>，C = <strong>{pdn.pcb_c_pf:.2f} pF</strong>"
            if (pdn.pcb_r_ohm > 0 or pdn.pcb_l_nh > 0)
            else "未关联 PCB 走线寄生参数（仅基于原理图去耦网络与 VRM 模型计算）"
        )
        pdn_section = f"""
        <h2>2. PDN 电源分配网络阻抗分析 — {esc(pdn.rail_net)}</h2>
        <div class="card">
          <div class="card-head">
            <div>
              <strong>评估结论：</strong>{esc(pdn.summary)}
              <div class="sub">{pcb_meta}</div>
            </div>
            <div>{_status_badge_html(pdn.status)}</div>
          </div>
          <div class="svg-box">{pdn.svg_chart}</div>
          <h4>去耦电容清单（共 {pdn.cap_count} 颗，总容值 {pdn.total_capacitance_uf:g} uF）</h4>
          <table>
            <thead>
              <tr>
                <th>位号</th>
                <th>标称容值</th>
                <th>封装</th>
                <th>等效串联电阻 (ESR)</th>
                <th>等效串联电感 (ESL)</th>
                <th>自谐振频率 (SRF)</th>
              </tr>
            </thead>
            <tbody>{c_body}</tbody>
          </table>
          <h4>PDN 优化建议</h4>
          <ul class="kv">{pdn_recs}</ul>
        </div>
        """

    # --- Section 3: EMI ---
    emi_section = ""
    if emi is not None:
        p_rows: list[str] = []
        for pk in emi.peaks:
            pk_badge = _status_badge_html("FAIL" if pk.is_hf_ringing and pk.amplitude_dbuv >= 86.0 else ("WARN" if pk.is_hf_ringing else "PASS"))
            p_rows.append(
                f"<tr>"
                f"<td>{esc(_format_freq_zh(pk.frequency_hz))}</td>"
                f"<td><strong>{pk.amplitude_dbuv:.2f} dBμV</strong></td>"
                f"<td>{pk.amplitude_v * 1e3:.3f} mV</td>"
                f"<td>{esc(pk.classification)}</td>"
                f"<td>{pk_badge}</td>"
                f"</tr>"
            )
        p_body = "".join(p_rows) or '<tr><td colspan="5" class="sub">未检测到显著交流频谱峰值。</td></tr>'
        emi_recs = "".join(f"<li>{esc(r)}</li>" for r in emi.recommendations)
        emi_section = f"""
        <h2>3. 开关节点 EMI FFT 频谱分析 — {esc(emi.node_name)}</h2>
        <div class="card">
          <div class="card-head">
            <div><strong>评估结论：</strong>{esc(emi.summary)}</div>
            <div>{_status_badge_html(emi.status)}</div>
          </div>
          <div class="svg-box">{emi.svg_chart}</div>
          <h4>主要谐波与高频振铃峰值</h4>
          <table>
            <thead>
              <tr>
                <th>频率</th>
                <th>幅值 (dBμV)</th>
                <th>等效峰值电压</th>
                <th>频谱分类</th>
                <th>风险标识</th>
              </tr>
            </thead>
            <tbody>{p_body}</tbody>
          </table>
          <h4>RC 吸收电路 (Snubber) 与 EMI 抑制建议</h4>
          <ul class="kv">{emi_recs}</ul>
        </div>
        """

    all_skipped: list[str] = []
    for item in [*(skipped_unparsed or []), *(thermal.skipped_unparsed if thermal else [])]:
        if item and item not in all_skipped:
            all_skipped.append(item)
    skipped_banner = ""
    if all_skipped:
        preview = ", ".join(esc(x) for x in all_skipped[:12])
        more = f" 等共 {len(all_skipped)} 颗" if len(all_skipped) > 12 else f"（共 {len(all_skipped)} 颗）"
        skipped_banner = (
            '<div style="background:#451a03;border:1px solid #d97706;color:#fde68a;'
            'border-radius:10px;padding:12px 16px;margin-bottom:20px;font-size:13px;">'
            f"<strong>⚠ 零猜值提醒：</strong>以下无源阻容感器件因无法解码数值已被严格跳过、"
            f"未参与本次仿真（绝不以 10k/100n/10u 静默兜底）：<code>{preview}</code>{more}</div>"
        )

    empty_notice = (
        '<div class="card"><p>未传入任何热-电、PDN 或 EMI 分析结果。</p></div>'
        if not (thermal or pdn or multi_pdn or emi)
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>清平调 · 多物理场联合分析报告（热 / PDN / EMI）— {esc(project_name)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  h1 {{ margin:0 0 6px 0; font-size:26px; color:#f8fafc; }}
  h2 {{ margin:28px 0 12px 0; font-size:19px; color:#f8fafc; border-left:4px solid var(--accent); padding-left:10px; }}
  h4 {{ margin:14px 0 8px 0; font-size:13px; letter-spacing:0.03em; color:var(--accent); }}
  .sub {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .badge-offline {{ background:#064e3b; color:#6ee7b7; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; margin-bottom:24px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi-val {{ font-size:22px; font-weight:800; color:#f8fafc; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:18px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:12px; }}
  table {{ width:100%; border-collapse:collapse; background:#0f172a; border:1px solid var(--border); border-radius:10px; overflow:hidden; margin-top:10px; }}
  th, td {{ padding:10px 12px; text-align:left; border-bottom:1px solid var(--border); vertical-align:top; font-size:13px; }}
  th {{ background:#0b1220; color:#cbd5e1; font-size:12px; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; font-size:12px; }}
  ul.kv {{ margin:6px 0 0 0; padding-left:18px; font-size:13px; }}
  .svg-box {{ margin:12px 0; background:#0b1220; border:1px solid var(--border); border-radius:8px; padding:10px; overflow-x:auto; }}
  footer {{ margin-top:32px; padding-top:14px; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>清平调 · 多物理场联合分析报告</h1>
      <div class="sub">工程名称：<strong>{esc(project_name)}</strong> · 覆盖维度：热-电结温 (Tj) / PDN 电源阻抗 Z(f) / 开关节点 EMI FFT</div>
    </div>
    <div><span class="badge-offline">100% 离线物理仿真与频域计算（零 CDN）</span></div>
  </header>

  <section class="kpis">
    {''.join(kpis)}
  </section>

  {skipped_banner}
  {thermal_section}
  {pdn_section}
  {emi_section}
  {empty_notice}

  <footer>
    由 清平调 (QingPingDiao) 离线生成 · 全部热阻、PDN 阻抗与 EMI FFT 结果均由真实电路拓扑与仿真数据计算。
  </footer>
</div>
</body>
</html>
"""


__all__ = [
    "DecouplingCapInfo",
    "DomainStatus",
    "EmiPeak",
    "EmiSpectrumResult",
    "MultiRailPdnResult",
    "PdnImpedanceResult",
    "ThermalAuditResult",
    "ThermalCategory",
    "ThermalComponentResult",
    "analyze_emi_fft",
    "analyze_junction_thermal",
    "analyze_multirail_pdn",
    "analyze_pdn_impedance",
    "auto_analyze_switching_emi",
    "discover_power_rails",
    "render_multidomain_html",
]
