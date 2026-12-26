"""Topology-level defect diagnosis and safe SPICE netlist patching."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable

from qingpingdiao.analysis.schemas import TopologyFinding
from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES as _DNP_VALUES
from qingpingdiao.eda.eprj3_parser import (
    format_spice_value,
    is_ground_net,
    parse_engineering_value,
)
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
    StaticIssue,
)
from qingpingdiao.spice.schemas import SimulationResult

_GROUND_NAMES = frozenset({"0", "gnd", "agnd", "dgnd", "pgnd", "vss", "gnd_earth", "earth"})
_SUPPLY_RAIL_RE = re.compile(
    r"^(?:\+|-)?(?:vcc|vdd|vin|vbus|vbat|avcc|dvcc|avdd|dvdd|3v3|3\.3v|5v|12v|24v|1v8|1\.8v|2v5|2\.5v)(?:_.*)?$",
    re.IGNORECASE,
)
_CRITICAL_PIN_RE = re.compile(
    r"^(?:vcc|vdd|vss|gnd|vin|v\+|v-|in\+|in-|out|vout|fb|en|enable|gate|base|clk|rst|reset)$",
    re.IGNORECASE,
)
_DIGITAL_MONITOR_IC_RE = re.compile(
    r"(?:INA219|INA226|INA228|INA230|INA231|INA260|INA3221|ACS7\d+)",
    re.IGNORECASE,
)
_OPAMP_HINT_RE = re.compile(
    r"(?:opamp|op[-_\s]?amp|comparator|lm358|lm324|lm741|ua741|lm393|lm339|lm311|"
    r"lm290[134]|tl0[678][124]|opa\d+|ne553[24]|mcp6\d+|ad8\d+|ad62\d|op07|op27|op37|"
    r"ina1\d+|ina3\d+|ina8\d+|lmv\d+|lmc6\d+|tlv237\d|tlv27\d|tlv350\d|tlv9\d+|"
    r"rs62\d|gs8\d+|tp15\d+|sgm8\d+|sgm321(?!\d)|tsv\d+|njm45\d+|rc4558|lf35[136]|lf41[12]|max4\d+|ca3140)",
    re.IGNORECASE,
)
_DUAL_OPAMP_8PIN_RE = re.compile(
    r"(?:lm358|tl0[678]2|ne5532|lm393|lm2903|opa2\d+|mcp600?2|ad80\d2|tlv2372|"
    r"gs8552|tp1542|sgm8552|njm4558|rc4558|lf353|lf412)",
    re.IGNORECASE,
)
_QUAD_OPAMP_14PIN_RE = re.compile(
    r"(?:lm324|tl0[678]4|lm339|lm290[12]|opa4\d+|mcp600?4|tlv2374|gs8554|tp1544|sgm8554)",
    re.IGNORECASE,
)
_SINGLE_OPAMP_8PIN_RE = re.compile(
    r"(?:op07|op27|op37|lm741|ua741|tl0[678]1|ne5534|lm311|lf35[16]|lf411|ca3140)",
    re.IGNORECASE,
)
_POWER_IC_HINT_RE = re.compile(
    r"(?:AMS1117|LM1117|LD1117|TLV1117|AZ1117|(?:LM|L|MC|UA|KA|CJ|WS)7[89][LM]?\d{2}|"
    r"(?<![A-Z0-9])7[89][LM]?(?:05|06|08|09|10|12|15|18|24|33)\b|"
    r"LM317|LM337|ME62\d+|XC6206|RT9193|RT9013|AP2112|SGM20\d+|SGM32\d{2}|SGM6\d+|"
    r"TPS5\d+|TPS6\d+|TPS7\d+|TPS228\d+|TPS25\d+|TLV7\d+|MIC52\d+|HT7[35]\d+|"
    r"LP2985|MCP170\d|LDLN0\d+|SE8550|SPX3819|SY628\d|SY7\d+|SY8\d+|"
    r"LM25\d+|LM26\d+|LM50\d+|LM51\d+|LM34[0789]\d|LMR\d+|"
    r"MP14\d{2}|MP15\d{2}|MP23\d{2}|MP24\d{2}|MP28\d{2}|MP45\d{2}|MP87\d{2}|MP99\d{2}|"
    r"XL15\d+|XL40\d+|XL60\d+|MT3608|SX1308|FP6291|\bB628\d*|ETA14\d+|ETA28\d+|ETA34\d+|BL85\d+|"
    r"LTC3\d+|LT8\d+|RT6\d+|RT8\d+|RY8\d+|RY9\d+|SC8[789]\d+|"
    r"BQ24\d+|BQ25\d+|TP405\d|TP5\d{3}|IP53\d+|IP23\d+|AXP\d+|"
    r"REF30\d+|TL431|LM4040|LDO|BUCK|BOOST|DCDC|DC[-_\s]?DC|SMPS|PMIC|VREG|REGULATOR)",
    re.IGNORECASE,
)
_POWER_MOSFET_IC_RE = re.compile(
    r"(?:AGM\d+|WSD\d+|AO44\d+|AO34\d+|SI44\d+|BSC\d+|IPD\d+|CSD\d+|FDS\d+|IRF\w+|IRL\w+|MOSFET|NMOS|PMOS)",
    re.IGNORECASE,
)
_EXPLICIT_VOLTAGE_TOKEN_RE = re.compile(
    r"(?:^|[_\-\s+])(?:"
    r"[+-]?(?:3V3|3\.3V|5V0?|12V|24V|15V|9V|8V|6V|4V|18V|28V|30V|36V|48V|"
    r"1V8|1\.8V|2V5|2\.5V|1V2|1\.2V|1V5|1\.5V|1V0|1\.0V|0V9|0\.9V)|"
    r"V(?:3V3|5V0?|12V?|24V?|15V?|9V?|8V?|1V8|2V5|1V2|1V5)"
    r")(?:[+\-_\s]|$)",
    re.IGNORECASE,
)
_EXPLICIT_SUPPLY_NAME_RE = re.compile(
    r"(?:^|[_\-\s+])(?:"
    r"VCC\w*|VDD\w*|VEE\w*|AVCC\w*|DVCC\w*|AVDD\w*|DVDD\w*|PVDD\w*|PVCC\w*|"
    r"AVEE\w*|DVEE\w*|VCORE\w*|VDDIO\w*|VREG\w*|VBAT\w*|VBUS\w*|VSYS\w*|"
    r"VMOT\w*|DCBUS\w*|VNEG\w*|VPP\w*|PWR\w*|POWER\w*|DC_?IN\w*"
    r")(?:$|[_\-\s+])",
    re.IGNORECASE,
)
_EXPLICIT_QUALIFIED_IO_RAIL_RE = re.compile(
    r"^(?:V_?IN|V_?OUT)[_\-\s](?:DC|PWR|POWER|BAT|BUS|REG|LDO|BUCK|BOOST|SYS|MOT|MAIN|SUP(?:PLY)?)\b",
    re.IGNORECASE,
)
_CONTROL_SIGNAL_CORE_TOKENS = (
    r"KEY|BTN|BUTTON|SW|EN|ENABLE|DIS|SHDN|SHUTDOWN|"
    r"ON|OFF|OK|GOOD|PGOOD|PG|"
    r"DET|DETECT|SENS|SENSE|MON|LED|IND|"
    r"CTRL|CTL|INT|IRQ|RST|RESET|"
    r"STAT|STATUS|FLAG|FAULT|FLT|"
    r"PWM|CLK|TX|RX|SDA|SCL"
)
_POWER_CONTROL_TOKEN_RE = re.compile(
    rf"(?:^|[_\-\s/+~!])(?:(?:{_CONTROL_SIGNAL_CORE_TOKENS})|"
    r"N(?:RST|RESET|EN|SHDN|FAULT|FLT|IRQ|INT|PG|PGOOD|DET))"
    r"\d*(?:$|[_\-\s/#~])",
    re.IGNORECASE,
)
_POWER_CONTROL_GLUED_RAIL = (
    r"(?:PWR|POWER|VCC|VDD|AVCC|DVCC|AVDD|DVDD|PVDD|PVCC|"
    r"VBUS|VBAT|VSYS|VREG|DCBUS|VIN|VOUT|LDO|BUCK|BOOST|PMIC|"
    r"3V3|3\.3V|5V0?|12V|24V|15V|9V|8V|6V|4V|1V8|1\.8V|2V5|2\.5V|1V2|1V5)"
)
_POWER_CONTROL_GLUED_PREFIX = (
    r"KEY|BTN|BUTTON|EN|ENABLE|DIS|SHDN|SHUTDOWN|"
    r"OK|GOOD|PGOOD|PG|DET|DETECT|SENS|SENSE|MON|LED|"
    r"CTRL|CTL|IRQ|RST|RESET|STAT|STATUS|FLAG|FAULT|FLT|PWM|CLK"
)
_POWER_CONTROL_GLUED_RE = re.compile(
    rf"(?:^|[_\-\s/+~!])(?:"
    rf"{_POWER_CONTROL_GLUED_RAIL}(?:{_CONTROL_SIGNAL_CORE_TOKENS})\d*|"
    rf"(?:{_POWER_CONTROL_GLUED_PREFIX}){_POWER_CONTROL_GLUED_RAIL}"
    r")(?:$|[_\-\s/#~])",
    re.IGNORECASE,
)
_EXPLICIT_SIGNAL_NET_RE = re.compile(
    r"(?:^|[_\-\s])(?:"
    r"SW\d*|LX\d*|PWM\d*|GATE\d*|PHASE\d*|PH\d*|CLK\w*|SCL\w*|SDA\w*|"
    r"TX\w*|RX\w*|UART\w*|SPI\w*|MOSI\w*|MISO\w*|SCLK\w*|CAN\w*|USB[_\-]?D[PM]|"
    r"RST\w*|NRST\w*|RESET\w*|BOOT\d*|FB\d*|COMP\d*|ADC\w*|DAC\w*|LED\d*|KEY\d*|BTN\d*"
    r")(?:$|[_\-\s])",
    re.IGNORECASE,
)
_AMBIGUOUS_INPUT_NET_RE = re.compile(
    r"^(?:V_?IN(?:[_\-\s]?(?:[A-Z0-9]+|[+-]))*|V_?SIG_?IN\w*|SIG_?IN\w*|AC_?IN\w*|AUDIO_?IN\w*|IN_?SIG\w*)$",
    re.IGNORECASE,
)
_AMBIGUOUS_OUTPUT_NET_RE = re.compile(
    r"^(?:V_?OUT(?:[_\-\s]?(?:[A-Z0-9]+|[+-]))*|V_?O\d*|OUT(?:[_\-\s]?[A-Z0-9]+)*|SIG_?OUT\w*|AMP_?OUT\w*)$",
    re.IGNORECASE,
)
_AMP_OUT_PIN_RE = re.compile(
    r"^(?:OUT\d*[A-D]?|VOUT\d*[A-D]?|OUTPUT\d*|VO\d*|[1-4]OUT|OUT_[A-D1-4]|O)$",
    re.IGNORECASE,
)
_POWER_IC_IN_PINS = frozenset(
    {
        "IN",
        "VIN",
        "PVIN",
        "VINA",
        "VI",
        "INPUT",
        "VCC",
        "VDD",
        "PVDD",
        "AVDD",
        "DVDD",
        "AVCC",
        "DVCC",
        "VBUS",
        "VBAT",
        "VSYS",
        "BAT",
        "PWR",
        "PWR_IN",
        "DC_IN",
        "LINE",
    }
)
_POWER_IC_OUT_PINS = frozenset(
    {
        "OUT",
        "VOUT",
        "VO",
        "OUTPUT",
        "VREG",
        "SW",
        "LX",
        "PH",
        "PHASE",
        "L1",
        "L2",
        "BAT",
        "SYS",
        "VSYS",
        "OUT1",
        "OUT2",
        "VOUT1",
        "VOUT2",
        "REG_OUT",
    }
)
_IC_SUPPLY_PIN_RE = re.compile(
    r"^(?:VCC\w*|VDD\w*|PVDD\w*|PVCC\w*|AVCC\w*|DVCC\w*|AVDD\w*|DVDD\w*|"
    r"V\+|VS\+|VCC\+|VDD\+|VBUS\w*|VBAT\w*|VSYS\w*|PVIN\w*|3V3|5V)$",
    re.IGNORECASE,
)
_MOSFET_GATE_PINS = frozenset({"G", "GATE", "G1", "G2", "B", "BASE"})
_INDUCTOR_DES_RE = re.compile(r"^L(?:\d+|_)", re.IGNORECASE)
_FERRITE_DES_RE = re.compile(r"^FB(?:\d+|_)", re.IGNORECASE)
_FUSE_DES_RE = re.compile(r"^(?:F|PTC)(?:\d+|_)", re.IGNORECASE)
_SWITCH_NODE_NAME_RE = re.compile(r"(?:^|[_\-\s])(?:SW\d*|LX\d*|PH\d*|PHASE\d*)(?:$|[_\-\s])", re.IGNORECASE)
_POWER_INDUCTOR_HINT_RE = re.compile(
    r"(?:power|buck|boost|emi|pwr|avdd|1210|7x7|smms|fxl|swpa|aps|ftc|cdrh)",
    re.IGNORECASE,
)
_BULK_DECAP_MIN_F = 0.99e-6  # >= 1 uF (with float rounding margin)
_POLARIZED_CAP_HINT_RE = re.compile(
    r"(?:electrolytic|tantalum|polar|c_pol|cp_|cap_pol|al_elec|smd_elec)",
    re.IGNORECASE,
)
_CONTROL_RE = re.compile(r"^\s*\.control\b", re.IGNORECASE)
_END_RE = re.compile(r"^\s*\.end\b", re.IGNORECASE)


def _sanitize_node(node: str) -> str:
    cleaned = node.strip()
    if not cleaned or cleaned.lower() in _GROUND_NAMES:
        return "0"
    sanitized = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    return sanitized or "0"


def _is_ground_name(name: str) -> bool:
    return name.strip().lower() in _GROUND_NAMES or is_ground_net(name)


def _comp_metadata_text(comp: SchematicComponent) -> str:
    return " ".join(
        part
        for part in (
            comp.value,
            comp.manufacturer_part,
            comp.footprint,
            comp.attributes.get("Name", ""),
            comp.attributes.get("Manufacturer Part", ""),
            comp.attributes.get("Footprint", ""),
            comp.attributes.get("Package", ""),
            " ".join(comp.attributes.values()),
        )
        if part
    )


def _is_capacitor_component(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return (
        des_up.startswith("C")
        and not des_up.startswith(("CN", "CON", "CONN"))
        and len(comp.pins) >= 2
    )


def _is_resistor_component(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return (
        des_up.startswith("R")
        and not des_up.startswith(("RP", "RN", "RLY", "REG", "RV"))
        and len(comp.pins) >= 2
    )


def _is_inductor_component(comp: SchematicComponent) -> bool:
    return bool(_INDUCTOR_DES_RE.match(comp.designator.strip())) and len(comp.pins) >= 2


def _parse_component_value(comp: SchematicComponent, *, allow_zero: bool = False) -> float | None:
    if comp.numeric_value is not None and (
        comp.numeric_value > 0 or (allow_zero and comp.numeric_value == 0)
    ):
        return float(comp.numeric_value)
    raw = (comp.value or "").strip()
    if not raw or raw.upper() in _DNP_VALUES:
        return None
    if allow_zero and re.fullmatch(r"0+(?:\.0+)?\s*(?:R|OHM|Ω)?", raw, re.IGNORECASE):
        return 0.0
    try:
        val = parse_engineering_value(raw)
    except ValueError:
        return None
    if val is None:
        return None
    if val > 0 or (allow_zero and val == 0):
        return float(val)
    return None


def _is_power_ic_component(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if not des_up.startswith(("U", "IC", "VR", "REG", "PS", "PMIC")):
        return False
    text = _comp_metadata_text(comp)
    if _POWER_IC_HINT_RE.search(text):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    if {"IN+", "IN-"} <= pin_names or {"+", "-"} <= pin_names:
        return False
    return bool(
        {"VIN", "VOUT", "GND"} <= pin_names
        or {"IN", "OUT", "GND"} <= pin_names
        or {"VI", "VO", "GND"} <= pin_names
        or {"VIN", "SW", "GND"} <= pin_names
        or {"PVIN", "SW"} <= pin_names
        or {"VIN", "LX"} <= pin_names
        or {"VIN", "VREG"} <= pin_names
    )


def _is_opamp_component(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if des_up.startswith(("R", "C", "L", "D", "Q", "M", "J", "SW", "F", "TP", "H", "X", "Y")):
        return False
    text = _comp_metadata_text(comp)
    if _DIGITAL_MONITOR_IC_RE.search(text):
        return False
    if _OPAMP_HINT_RE.search(text):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    if {"SDA", "SCL"} <= pin_names or {"MOSI", "MISO"} <= pin_names:
        return False
    has_diff_in = (
        {"IN+", "IN-"} <= pin_names
        or {"+", "-"} <= pin_names
        or {"INP", "INN"} <= pin_names
        or {"VIN+", "VIN-"} <= pin_names
    )
    has_out = any(_AMP_OUT_PIN_RE.match(pn) for pn in pin_names)
    return bool(has_diff_in and has_out and not _is_power_ic_component(comp))


def _is_amp_output_pin(comp: SchematicComponent, pin: PinConnection) -> bool:
    if not _is_opamp_component(comp):
        return False
    pname = (pin.pin_name or "").strip().upper()
    pnum = (pin.pin_number or "").strip()
    if pname and not pname.isdigit():
        return bool(_AMP_OUT_PIN_RE.match(pname))

    # If any pin on this IC carries descriptive alphabetic pin names, do not guess by number
    has_named_pins = any(
        bool((p.pin_name or "").strip()) and not (p.pin_name or "").strip().isdigit()
        for p in comp.pins
    )
    if has_named_pins:
        return False

    # Unnamed 5-pin SPICE macro convention (1=IN+, 2=IN-, 3=V+, 4=V-, 5=OUT)
    if len(comp.pins) == 5 and all(not (p.pin_name or "").strip() for p in comp.pins):
        return pnum == "5"

    text = _comp_metadata_text(comp)
    if len(comp.pins) == 8:
        if _DUAL_OPAMP_8PIN_RE.search(text):
            return pnum in {"1", "7"}
        if _SINGLE_OPAMP_8PIN_RE.search(text):
            return pnum == "6"
    elif len(comp.pins) == 14 and _QUAD_OPAMP_14PIN_RE.search(text):
        return pnum in {"1", "7", "8", "14"}
    return False


def _is_power_ic_pin(comp: SchematicComponent, pin: PinConnection, *, role: str) -> bool:
    if not _is_power_ic_component(comp):
        return False
    pname = (pin.pin_name or "").strip().upper()
    if pname and not pname.isdigit():
        if role == "in":
            return pname in _POWER_IC_IN_PINS
        return pname in _POWER_IC_OUT_PINS
    # Unnamed / numeric-only pin names on a confirmed power IC (e.g. .epro2 pin numbers)
    return not _is_ground_name(pin.net_name) and pin.spice_node != "0"


def is_power_control_signal_name(net_name: str) -> bool:
    """Return True when ``net_name`` names a power-control/button/enable/status/bus signal."""
    clean = (net_name or "").strip()
    if not clean or _is_ground_name(clean):
        return False
    return bool(
        _POWER_CONTROL_TOKEN_RE.search(clean)
        or _POWER_CONTROL_GLUED_RE.search(clean)
    )


def _is_explicit_power_rail_name(name: str) -> bool:
    clean = name.strip()
    if not clean or _is_ground_name(clean) or is_power_control_signal_name(clean):
        return False
    return bool(
        _EXPLICIT_VOLTAGE_TOKEN_RE.search(clean)
        or _EXPLICIT_SUPPLY_NAME_RE.search(clean)
        or _EXPLICIT_QUALIFIED_IO_RAIL_RE.match(clean)
    )


def _pins_on_net(
    schematic: SchematicModel,
    net_name: str,
) -> list[tuple[SchematicComponent, PinConnection]]:
    target_up = net_name.strip().upper()
    net_obj = schematic.nets.get(net_name)
    if net_obj is None:
        for k, v in schematic.nets.items():
            if k.strip().upper() == target_up:
                net_obj = v
                break
    target_spice_up = (
        net_obj.spice_node.strip().upper()
        if (net_obj is not None and net_obj.spice_node and not _is_ground_name(net_obj.spice_node))
        else ""
    )

    attached: list[tuple[SchematicComponent, PinConnection]] = []
    for comp in schematic.components:
        for pin in comp.pins:
            if not pin.connected:
                continue
            pnet_up = (pin.net_name or "").strip().upper()
            pspice_up = (pin.spice_node or "").strip().upper()
            if pnet_up == target_up or (
                target_spice_up and pspice_up == target_spice_up and not _is_ground_name(pin.net_name)
            ):
                attached.append((comp, pin))
    return attached


def _other_pin_nets(comp: SchematicComponent, pin: PinConnection) -> list[str]:
    out: list[str] = []
    for other in comp.pins:
        if other is pin or not other.connected:
            continue
        raw = (other.net_name or other.spice_node or "").strip()
        if raw:
            out.append(raw)
    return out


def _is_bulk_decap_to_gnd(comp: SchematicComponent, pin: PinConnection) -> bool:
    if not _is_capacitor_component(comp):
        return False
    has_gnd_other = any(
        other is not pin
        and other.connected
        and (_is_ground_name(other.net_name) or other.spice_node == "0")
        for other in comp.pins
    )
    if not has_gnd_other:
        return False
    cap_f = _parse_component_value(comp)
    if cap_f is not None:
        return cap_f >= _BULK_DECAP_MIN_F
    return _is_polarized_cap(comp)


def _is_power_stage_inductor(
    schematic: SchematicModel,
    comp: SchematicComponent,
    pin: PinConnection,
) -> bool:
    if not _is_inductor_component(comp):
        return False
    ind_h = _parse_component_value(comp)
    if ind_h is not None and ind_h >= 1e-6:
        return True
    if _POWER_INDUCTOR_HINT_RE.search(f"{comp.designator} {_comp_metadata_text(comp)}"):
        return True
    for other_net in _other_pin_nets(comp, pin):
        if _is_ground_name(other_net):
            continue
        if _is_explicit_power_rail_name(other_net) or _SWITCH_NODE_NAME_RE.search(other_net):
            return True
        for ocomp, opin in _pins_on_net(schematic, other_net):
            if ocomp is comp:
                continue
            if _is_power_ic_component(ocomp) or _is_bulk_decap_to_gnd(ocomp, opin):
                return True
            odes = ocomp.designator.strip().upper()
            if odes.startswith(("Q", "M", "D")) and "LED" not in f"{odes} {ocomp.value}".upper():
                return True
    return False


def _has_direct_power_input_evidence(
    schematic: SchematicModel,
    attached: list[tuple[SchematicComponent, PinConnection]],
    *,
    allow_shunt_hop: bool = True,
) -> bool:
    for comp, pin in attached:
        des_up = comp.designator.strip().upper()
        pname = (pin.pin_name or "").strip().upper()
        text = _comp_metadata_text(comp)

        # 1. Power regulator / LDO / Buck / Boost / PMIC input/supply pin
        if _is_power_ic_pin(comp, pin, role="in"):
            return True

        # 2. Any IC explicit power supply pin (VCC/VDD/V+/PVIN/etc.)
        if (
            des_up.startswith(("U", "IC", "VR", "REG", "PS", "PMIC"))
            and pname
            and not pname.isdigit()
            and _IC_SUPPLY_PIN_RE.match(pname)
        ):
            return True

        # 3. Power MOSFET / diode / inductor / ferrite / fuse input
        if des_up.startswith(("Q", "M")) and pname not in _MOSFET_GATE_PINS:
            return True
        if des_up.startswith(("U", "IC")) and _POWER_MOSFET_IC_RE.search(text):
            return True
        if (
            des_up.startswith("D")
            and "LED" not in des_up
            and "LED" not in text.upper()
            and len(comp.pins) >= 2
        ):
            return True
        if _is_inductor_component(comp) or _FERRITE_DES_RE.match(des_up) or _FUSE_DES_RE.match(des_up):
            return True

        # 4. Power connector pin explicitly labeled as power (e.g. USB VBUS / PWR)
        if (
            des_up.startswith(("J", "CN", "CON", "USB", "P", "H", "X"))
            and pname in _POWER_IC_IN_PINS
        ):
            return True

        # 5. Existing bulk decoupling capacitor to GND (>= 1 uF)
        if _is_bulk_decap_to_gnd(comp, pin):
            return True

        # 6. Low-ohm power shunt / 0-ohm jumper resistor into a power stage
        if allow_shunt_hop and _is_resistor_component(comp):
            r_ohm = _parse_component_value(comp, allow_zero=True)
            if r_ohm is not None and 0.0 <= r_ohm <= 1.0:
                for other_net in _other_pin_nets(comp, pin):
                    if _is_ground_name(other_net):
                        continue
                    if _is_explicit_power_rail_name(other_net):
                        return True
                    other_attached = [
                        (oc, op) for oc, op in _pins_on_net(schematic, other_net) if oc is not comp
                    ]
                    if _has_direct_power_input_evidence(
                        schematic, other_attached, allow_shunt_hop=False
                    ):
                        return True

    return False


def has_power_ic_connection(schematic: SchematicModel, net_name: str) -> bool:
    """Return True if ``net_name`` connects directly to a power IC input/output pin or power inductor."""
    for comp, pin in _pins_on_net(schematic, net_name):
        if _is_power_ic_pin(comp, pin, role="in") or _is_power_ic_pin(comp, pin, role="out"):
            return True
        if _is_power_stage_inductor(schematic, comp, pin):
            return True
    return False


def is_signal_net_by_topology(schematic: SchematicModel, net_name: str) -> bool:
    """Return True when schematic topology shows ``net_name`` is a signal net, not a power rail.

    Explicit voltage-named and unambiguous supply rails (``VCC``, ``VDD``, ``3V3``, ``5V``,
    ``12V``, ``VBAT``, ``VBUS``, ``VREG_3V3``, ``VOUT_5V``, ``VIN_12V``, etc.) are always
    preserved as power rails. Generic names such as ``VIN`` and ``VOUT`` (plus explicit
    signal names like ``PWM_IN``) are disambiguated from connected component topology:

    - Ambiguous output names (``VOUT``, ``V_OUT``, ``VOUT1``, ``VOUT_FILT``, ...):
      classified as signal nets when driven by an op-amp/comparator/amplifier ``OUT`` pin
      and NOT connected to any power regulator/LDO/Buck/Boost/PMIC output pin or
      power-stage inductor (``L*``).
    - Ambiguous input names (``VIN``, ``V_IN``, ``VIN1``, ``VIN_AC``, ...):
      classified as signal nets when connected to passive signal-chain elements or signal
      inputs and NOT connected to any power IC input/supply pin, IC power pin, power
      MOSFET/diode/inductor/fuse, or bulk decoupling capacitor to GND (``>= 1 uF``).
    """
    clean = (net_name or "").strip()
    if not clean or _is_ground_name(clean):
        return False

    if is_power_control_signal_name(clean):
        return True

    if _is_explicit_power_rail_name(clean):
        return False

    if _EXPLICIT_SIGNAL_NET_RE.search(clean):
        return True

    if _AMBIGUOUS_OUTPUT_NET_RE.match(clean):
        attached = _pins_on_net(schematic, clean)
        if not attached:
            return False
        driven_by_amp_out = any(_is_amp_output_pin(comp, pin) for comp, pin in attached)
        if not driven_by_amp_out:
            return False
        has_power_source = any(
            _is_power_ic_pin(comp, pin, role="out")
            or _is_power_stage_inductor(schematic, comp, pin)
            for comp, pin in attached
        )
        return not has_power_source

    if _AMBIGUOUS_INPUT_NET_RE.match(clean):
        attached = _pins_on_net(schematic, clean)
        if not attached:
            return False
        return not _has_direct_power_input_evidence(schematic, attached)

    return False


def _is_supply_rail(
    net: SchematicNet,
    schematic: SchematicModel | None = None,
) -> bool:
    if net.is_ground or _is_ground_name(net.name) or _is_ground_name(net.spice_node):
        return False
    name = net.name.strip()
    if is_power_control_signal_name(name):
        return False
    if schematic is not None and is_signal_net_by_topology(schematic, name):
        return False
    if net.is_power or _SUPPLY_RAIL_RE.match(name):
        return True
    if schematic is not None and _AMBIGUOUS_OUTPUT_NET_RE.match(name):
        attached = _pins_on_net(schematic, name)
        return any(
            _is_power_ic_pin(comp, pin, role="out")
            or _is_power_stage_inductor(schematic, comp, pin)
            for comp, pin in attached
        )
    return False


def _extract_waveform_node(key: str) -> str:
    """Extract bare node name from ngspice vector keys like ``v(vout)`` or ``vout``."""
    stripped = key.strip()
    match = re.match(r"^[vi]\((.+)\)$", stripped, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return stripped


def _is_voltage_waveform(key: str) -> bool:
    low = key.strip().lower()
    return not (low.startswith("i(") or low.endswith("#branch"))


def _get_static_issues(schematic: SchematicModel) -> list[StaticIssue]:
    issues = getattr(schematic, "issues", None)
    if issues:
        return list(issues)
    legacy = getattr(schematic, "static_issues", None)
    if legacy:
        return list(legacy)
    return []


def _is_polarized_cap(comp: SchematicComponent) -> bool:
    if not comp.designator.strip().upper().startswith("C"):
        return False
    text = " ".join(
        [
            comp.value,
            comp.footprint,
            comp.manufacturer_part,
            " ".join(f"{k}:{v}" for k, v in comp.attributes.items()),
        ]
    )
    if _POLARIZED_CAP_HINT_RE.search(text):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return bool({"+" , "-"} <= pin_names or {"ANODE", "CATHODE"} <= pin_names)


def _check_fatal_wiring(schematic: SchematicModel) -> list[TopologyFinding]:
    """Convert fatal static issues and reversed-polarity defects into non-auto-fixable findings."""
    findings: list[TopologyFinding] = []
    power_nodes = {
        net.spice_node.lower() for net in schematic.nets.values() if _is_supply_rail(net, schematic)
    } | {
        net.name.lower() for net in schematic.nets.values() if _is_supply_rail(net, schematic)
    }

    for issue in _get_static_issues(schematic):
        code_upper = issue.code.strip().upper()
        if code_upper == "POWER_GND_SHORT":
            findings.append(
                TopologyFinding(
                    code="POWER_GND_SHORT",
                    severity="fatal",
                    title="Power-to-Ground Short Circuit",
                    affected_designators=[issue.component] if issue.component else [],
                    affected_nets=[issue.net] if issue.net else [],
                    root_cause=issue.message or "Power rail is directly shorted to ground.",
                    safe_to_auto_fix=False,
                    proposed_patch=(
                        "Auto-fix refused: inspect schematic wiring and remove the short "
                        "between the power rail and ground."
                    ),
                )
            )
        elif code_upper == "FLOATING_PIN":
            pin_label = (issue.pin or "").strip()
            comp_obj = schematic.get_component(issue.component) if issue.component else None
            pin_name = ""
            is_nc_pin = False
            if comp_obj and pin_label:
                for p in comp_obj.pins:
                    if p.pin_number == pin_label or p.pin_name == pin_label:
                        pin_name = p.pin_name
                        is_nc_pin = bool(p.no_connect) or bool(
                            re.fullmatch(
                                r"(?:NC\d*|N\.?C\.?\d*|DNC\d*|NO[_\s-]?CONN(?:ECT)?)",
                                (p.pin_name or "").strip(),
                                re.IGNORECASE,
                            )
                        )
                        break
            if is_nc_pin:
                continue
            is_severe = (
                issue.severity == "error"
                or bool(_CRITICAL_PIN_RE.match(pin_name))
                or bool(_CRITICAL_PIN_RE.match(pin_label))
            )
            findings.append(
                TopologyFinding(
                    code="FLOATING_PIN",
                    severity="fatal" if is_severe else "warning",
                    title=(
                        "Severe Floating Critical Pin"
                        if is_severe
                        else "Floating Unconnected Pin"
                    ),
                    affected_designators=[issue.component] if issue.component else [],
                    affected_nets=[issue.net] if issue.net else [],
                    root_cause=issue.message or f"Pin {pin_label} is floating.",
                    safe_to_auto_fix=False,
                    proposed_patch=(
                        "Auto-fix refused: connect the floating pin to its intended net or "
                        "explicitly terminate it in the schematic."
                    ),
                )
            )

    # Check reversed diode / polarized capacitor polarity
    for comp in schematic.components:
        des_upper = comp.designator.strip().upper()
        attrs_lower = {k.strip().lower(): v.strip().lower() for k, v in comp.attributes.items()}

        explicit_reversed = (
            attrs_lower.get("polarity") in {"reversed", "reverse", "inverted"}
            or attrs_lower.get("polarity_reversed") in {"true", "1", "yes"}
            or attrs_lower.get("reversed") in {"true", "1", "yes"}
        )

        inferred_reversed = False
        affected_nets: list[str] = []
        reason = ""

        if _is_polarized_cap(comp) and len(comp.pins) >= 2:
            pos_pin = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"+", "POS", "ANODE", "P", "1"}),
                None,
            )
            neg_pin = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"-", "NEG", "CATHODE", "N", "2"}),
                None,
            )
            if pos_pin and neg_pin:
                pos_is_gnd = _is_ground_name(pos_pin.spice_node) or _is_ground_name(pos_pin.net_name)
                neg_is_pwr = (
                    neg_pin.spice_node.lower() in power_nodes
                    or neg_pin.net_name.lower() in power_nodes
                    or (
                        bool(_SUPPLY_RAIL_RE.match(neg_pin.net_name.strip()))
                        and not is_signal_net_by_topology(schematic, neg_pin.net_name)
                    )
                )
                if pos_is_gnd and neg_is_pwr:
                    inferred_reversed = True
                    affected_nets = [neg_pin.net_name, pos_pin.net_name]
                    reason = (
                        f"Polarized capacitor {comp.designator} has positive terminal on "
                        f"'{pos_pin.net_name}' (GND) and negative terminal on positive rail "
                        f"'{neg_pin.net_name}'."
                    )

        elif des_upper.startswith("D") and len(comp.pins) >= 2:
            anode = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"A", "ANODE", "+", "1"}),
                None,
            )
            cathode = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"K", "C", "CATHODE", "-", "2"}),
                None,
            )
            if anode and cathode:
                anode_is_pwr = (
                    anode.spice_node.lower() in power_nodes
                    or anode.net_name.lower() in power_nodes
                    or (
                        bool(_SUPPLY_RAIL_RE.match(anode.net_name.strip()))
                        and not is_signal_net_by_topology(schematic, anode.net_name)
                    )
                )
                cathode_is_gnd = _is_ground_name(cathode.spice_node) or _is_ground_name(
                    cathode.net_name
                )
                if anode_is_pwr and cathode_is_gnd:
                    inferred_reversed = True
                    affected_nets = [anode.net_name, cathode.net_name]
                    reason = (
                        f"Diode {comp.designator} is forward-biased directly from power rail "
                        f"'{anode.net_name}' to ground '{cathode.net_name}' (likely reversed)."
                    )

        if explicit_reversed or inferred_reversed:
            if not affected_nets:
                affected_nets = [p.net_name for p in comp.pins if p.net_name]
            if not reason:
                reason = (
                    f"Component {comp.designator} ({comp.value or 'polarized part'}) is "
                    "annotated with reversed polarity."
                )
            findings.append(
                TopologyFinding(
                    code="REVERSED_POLARITY",
                    severity="fatal",
                    title=f"Reversed Polarity on {comp.designator}",
                    affected_designators=[comp.designator],
                    affected_nets=affected_nets,
                    root_cause=reason,
                    safe_to_auto_fix=False,
                    proposed_patch=(
                        f"Auto-fix refused: flip component {comp.designator} polarity in "
                        "the schematic before re-simulating."
                    ),
                )
            )

    return findings


def _find_supply_node_name(schematic: SchematicModel) -> str:
    for net in schematic.nets.values():
        if _is_supply_rail(net, schematic):
            return _sanitize_node(net.spice_node or net.name)
    return "vcc"


def _check_opamp_clipping(
    schematic: SchematicModel,
    sim_result: SimulationResult | None,
    supply_v: float,
) -> list[TopologyFinding]:
    """Detect single-supply op-amp output clipping near 0 V or supply_v."""
    if (
        sim_result is None
        or not sim_result.ok
        or sim_result.sim_type == "ac"
        or not sim_result.waveforms
    ):
        return []

    opamps = [c for c in schematic.components if _is_opamp_component(c)]
    opamp_out_nodes: dict[str, list[str]] = {}
    for comp in opamps:
        for pin in comp.pins:
            if pin.pin_name.strip().upper() in {"OUT", "VOUT", "O", "OUTPUT"}:
                node_key = _sanitize_node(pin.spice_node or pin.net_name).lower()
                opamp_out_nodes.setdefault(node_key, []).append(comp.designator)

    supply_node = _find_supply_node_name(schematic)
    findings: list[TopologyFinding] = []
    seen_nodes: set[str] = set()

    for wf_key, samples in sim_result.waveforms.items():
        if not _is_voltage_waveform(wf_key) or len(samples) < 5:
            continue
        raw_node = _extract_waveform_node(wf_key)
        node_norm = _sanitize_node(raw_node).lower()
        if node_norm in seen_nodes or _is_ground_name(node_norm):
            continue

        matched_opamps = opamp_out_nodes.get(node_norm, [])
        is_known_opamp_out = bool(matched_opamps)

        # Skip static power rails unless explicitly mapped to an op-amp output pin
        if (
            not is_known_opamp_out
            and _SUPPLY_RAIL_RE.match(raw_node)
            and not is_signal_net_by_topology(schematic, raw_node)
        ):
            continue

        y_min = min(samples)
        y_max = max(samples)
        ptp = y_max - y_min

        # If not explicitly mapped to an op-amp output pin, require dynamic swing so DC rails don't trigger
        if not is_known_opamp_out and ptp < 0.1:
            continue

        # Also skip waveforms when no op-amp exists and node isn't an output-like name
        if not opamps and not is_known_opamp_out:
            low_name = raw_node.lower()
            if not any(tok in low_name for tok in ("out", "amp", "op", "vo")):
                continue

        n = len(samples)
        low_clip_ratio = sum(1 for y in samples if y <= 0.05) / n
        high_clip_ratio = sum(1 for y in samples if y >= supply_v - 0.05) / n

        if low_clip_ratio > 0.10 or high_clip_ratio > 0.10:
            seen_nodes.add(node_norm)
            reasons: list[str] = []
            if low_clip_ratio > 0.10:
                reasons.append(f"{low_clip_ratio * 100:.1f}% of samples clipped near 0 V")
            if high_clip_ratio > 0.10:
                reasons.append(
                    f"{high_clip_ratio * 100:.1f}% of samples clipped near {supply_v:g} V"
                )
            affected_des = matched_opamps or [c.designator for c in opamps]
            mid_v = supply_v / 2.0
            patch_lines = [
                f"* Topology patch: mid-rail bias divider ({mid_v:g}V) for single-supply op-amp",
                f"R_QPD_BIAS_TOP {supply_node} vref_mid 100k",
                "R_QPD_BIAS_BOT vref_mid 0 100k",
                "C_QPD_BIAS_BYP vref_mid 0 10u",
            ]
            findings.append(
                TopologyFinding(
                    code="OPAMP_RAIL_CLIPPING",
                    severity="error",
                    title=f"Single-Supply Op-Amp Rail Clipping on {raw_node}",
                    affected_designators=affected_des,
                    affected_nets=[raw_node],
                    root_cause=(
                        f"Waveform '{wf_key}' exhibits rail clipping ({'; '.join(reasons)}) "
                        f"under a {supply_v:g} V single supply; AC signal lacks mid-rail DC bias."
                    ),
                    safe_to_auto_fix=True,
                    proposed_patch=(
                        f"Inject a 100k/100k mid-rail bias divider (vref_mid = {mid_v:g} V) "
                        "with 10uF bypass capacitor to center the op-amp operating point."
                    ),
                    patch_spice_lines=patch_lines,
                )
            )

    return findings


def _estimate_snubber_values(
    schematic: SchematicModel,
    node_name: str,
) -> tuple[str, str, list[str]]:
    """Estimate RC snubber R and C values from schematic L/C on node_name, with safe defaults."""
    node_norm = _sanitize_node(node_name).lower()
    l_val: float | None = None
    c_val: float | None = None
    designators: list[str] = []

    for comp in schematic.components:
        des_upper = comp.designator.strip().upper()
        connected = any(
            _sanitize_node(p.spice_node or p.net_name).lower() == node_norm for p in comp.pins
        )
        if not connected:
            continue
        if des_upper.startswith(("L", "C", "Q", "M")):
            designators.append(comp.designator)
        if des_upper.startswith("L") and comp.numeric_value and comp.numeric_value > 0:
            l_val = comp.numeric_value
        elif des_upper.startswith("C") and comp.numeric_value and comp.numeric_value > 0:
            c_val = comp.numeric_value

    if l_val is not None and c_val is not None:
        z0 = math.sqrt(l_val / c_val)
        # Middlebrook optimal parallel RC damper (n = C_d / C = 5 => R_d ~= 0.65 * Z0)
        r_snub = max(0.5, min(1000.0, 0.65 * z0))
        c_snub = max(1e-9, min(220e-6, 5.0 * c_val))
        return format_spice_value(r_snub), format_spice_value(c_snub), designators

    return "10", "4.7u", designators


def _check_excessive_ringing(
    schematic: SchematicModel,
    sim_result: SimulationResult | None,
) -> list[TopologyFinding]:
    """Detect transient overshoot >20% or sustained oscillation and propose an RC snubber."""
    if (
        sim_result is None
        or not sim_result.ok
        or sim_result.sim_type not in ("tran", "temp_sweep", "monte_carlo")
        or not sim_result.waveforms
    ):
        return []

    findings: list[TopologyFinding] = []
    seen_nodes: set[str] = set()

    for wf_key, samples in sim_result.waveforms.items():
        if not _is_voltage_waveform(wf_key) or len(samples) < 12:
            continue
        raw_node = _extract_waveform_node(wf_key)
        node_clean = _sanitize_node(raw_node)
        node_norm = node_clean.lower()
        if node_norm in seen_nodes or _is_ground_name(node_norm):
            continue

        tail_start = max(1, int(len(samples) * 0.8))
        v_init = samples[0]
        v_steady = sum(samples[tail_start:]) / len(samples[tail_start:])
        step_amp = abs(v_steady - v_init)

        overshoot_pct = 0.0
        if step_amp > 0.05:
            if v_steady > v_init:
                overshoot_pct = max(0.0, (max(samples) - v_steady) / step_amp * 100.0)
            else:
                overshoot_pct = max(0.0, (v_steady - min(samples)) / step_amp * 100.0)

        # Count zero-crossings around v_steady across the settled/ringing window
        mid_idx = max(1, len(samples) // 5)
        ring_window = samples[mid_idx:]
        amp_thresh = max(0.05, 0.10 * max(step_amp, abs(v_steady), 0.5))
        crossings = 0
        prev_sign = 0
        for y in ring_window:
            diff = y - v_steady
            if abs(diff) < amp_thresh * 0.25:
                continue
            sign = 1 if diff > 0 else -1
            if prev_sign != 0 and sign != prev_sign:
                crossings += 1
            prev_sign = sign
        window_ptp = max(ring_window) - min(ring_window)
        sustained_osc = crossings >= 4 and window_ptp > amp_thresh

        if overshoot_pct > 20.0 or sustained_osc:
            seen_nodes.add(node_norm)
            r_str, c_str, des_list = _estimate_snubber_values(schematic, raw_node)
            snub_node = f"qpd_snub_{node_clean}"
            patch_lines = [
                f"* Topology patch: RC snubber damping network on {node_clean}",
                f"R_QPD_SNUB_{node_clean} {node_clean} {snub_node} {r_str}",
                f"C_QPD_SNUB_{node_clean} {snub_node} 0 {c_str}",
            ]
            details: list[str] = []
            if overshoot_pct > 20.0:
                details.append(f"overshoot={overshoot_pct:.1f}% (>20%)")
            if sustained_osc:
                details.append(
                    f"sustained oscillation ({crossings} crossings, Vpp={window_ptp:.3f} V)"
                )
            findings.append(
                TopologyFinding(
                    code="EXCESSIVE_RINGING",
                    severity="error" if overshoot_pct > 35.0 else "warning",
                    title=f"Excessive Transient Ringing on {raw_node}",
                    affected_designators=des_list,
                    affected_nets=[raw_node],
                    root_cause=(
                        f"Node '{raw_node}' exhibits underdamped transient ringing "
                        f"({', '.join(details)})."
                    ),
                    safe_to_auto_fix=True,
                    proposed_patch=(
                        f"Add RC snubber (R={r_str}, C={c_str}) from {node_clean} to GND "
                        "or insert a series gate damping resistor to damp LC resonance."
                    ),
                    patch_spice_lines=patch_lines,
                )
            )

    return findings


def _check_missing_decoupling(schematic: SchematicModel) -> list[TopologyFinding]:
    """Check that every non-ground supply rail has at least one decoupling capacitor to ground."""
    findings: list[TopologyFinding] = []
    caps = [c for c in schematic.components if c.designator.strip().upper().startswith("C")]

    for net in schematic.nets.values():
        if not _is_supply_rail(net, schematic):
            continue
        rail_keys = {
            _sanitize_node(net.name).lower(),
            _sanitize_node(net.spice_node).lower(),
        }
        has_decap = False
        for cap in caps:
            pin_nodes = {
                _sanitize_node(p.spice_node or p.net_name).lower() for p in cap.pins
            }
            if (pin_nodes & rail_keys) and ("0" in pin_nodes):
                has_decap = True
                break

        if not has_decap:
            node_clean = _sanitize_node(net.spice_node or net.name)
            findings.append(
                TopologyFinding(
                    code="MISSING_DECOUPLING",
                    severity="warning",
                    title=f"Missing Decoupling Capacitance on {net.name}",
                    affected_designators=[],
                    affected_nets=[net.name],
                    root_cause=(
                        f"Supply rail '{net.name}' has no decoupling or bulk capacitor "
                        "connected to ground."
                    ),
                    safe_to_auto_fix=True,
                    proposed_patch=(
                        f"Place a 100nF ceramic decoupling capacitor between {net.name} and GND."
                    ),
                    patch_spice_lines=[
                        f"* Topology patch: 100nF decoupling capacitor on {node_clean}",
                        f"C_QPD_DECAP_{node_clean} {node_clean} 0 100n",
                    ],
                )
            )

    return findings


def diagnose_topology(
    schematic: SchematicModel,
    sim_result: SimulationResult | None = None,
    supply_v: float = 5.0,
) -> list[TopologyFinding]:
    """Run topology-level defect rules across static schematic data and simulation waveforms."""
    findings: list[TopologyFinding] = []
    findings.extend(_check_fatal_wiring(schematic))
    findings.extend(_check_opamp_clipping(schematic, sim_result, supply_v=supply_v))
    findings.extend(_check_excessive_ringing(schematic, sim_result))
    findings.extend(_check_missing_decoupling(schematic))
    return findings


def apply_topology_patch_to_netlist(
    netlist: str,
    findings: Iterable[TopologyFinding],
) -> tuple[str, list[str]]:
    """Safely inject ``safe_to_auto_fix=True`` patches before ``.control`` / ``.end``.

    If any ``fatal`` finding is present, auto-patching is explicitly refused and the
    original netlist is returned unchanged alongside the refusal messages.
    """
    finding_list = list(findings)
    fatal_findings = [f for f in finding_list if f.severity == "fatal"]
    if fatal_findings:
        refusals = [
            f"REFUSED (fatal): {f.code} - {f.title}" for f in fatal_findings
        ]
        return netlist, refusals

    patch_lines: list[str] = []
    notes: list[str] = []
    for finding in finding_list:
        if not finding.safe_to_auto_fix:
            notes.append(f"REFUSED (unsafe): {finding.code} - {finding.title}")
            continue
        if not finding.patch_spice_lines:
            continue
        patch_lines.extend(finding.patch_spice_lines)
        notes.append(f"APPLIED: {finding.code} ({len(finding.patch_spice_lines)} lines)")

    if not patch_lines:
        return netlist, notes

    lines = netlist.splitlines()
    insert_idx: int | None = None
    for idx, line in enumerate(lines):
        if _CONTROL_RE.match(line):
            insert_idx = idx
            break
    if insert_idx is None:
        for idx, line in enumerate(lines):
            if _END_RE.match(line):
                insert_idx = idx
                break

    if insert_idx is None:
        patched_lines = lines + patch_lines
    else:
        patched_lines = lines[:insert_idx] + patch_lines + lines[insert_idx:]

    trailing_nl = "\n" if netlist.endswith("\n") else ""
    return "\n".join(patched_lines) + trailing_nl, notes
