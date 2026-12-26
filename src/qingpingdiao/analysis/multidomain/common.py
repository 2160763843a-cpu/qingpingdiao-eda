"""多物理场分析公共常量、器件封装热阻表与通用网络/格式化辅助函数。"""
from __future__ import annotations

import re

from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES as _DNP_VALUES
from qingpingdiao.eda.eprj3_parser import is_ground_net, parse_engineering_value
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel
from qingpingdiao.spice.schemas import BranchStress

from .schemas import ThermalCategory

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
    r"ME6211|XC6206|RT9193|RT9013|AP2112|SGM20\d+|TPS7\d+|MIC52\d+|HT73\d+|"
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

_CORE_RAIL_RE = re.compile(
    r"(?:^|[_\-\s+])(?:"
    r"3V3|3\.3V|5V0?|12V|24V|15V|9V|8V|4V|36V|48V|1V8|1\.8V|2V5|2\.5V|1V2|1\.2V|1V5|1\.5V|1V0|"
    r"VCC\w*|VDD\w*|VEE\w*|AVEE\w*|DVEE\w*|VNEG\w*|VREG\w*|PVDD\w*|AVDD\w*|DVDD\w*|VCORE\w*|VDDIO\w*|"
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
    r"MP\d{4}|TPS5\d+|TPS6\d+|LM25\d+|LM26\d+|XL\d{4}|SY8\d+|MT3608|SX1308|FP6291|\bB628\d*|"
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
