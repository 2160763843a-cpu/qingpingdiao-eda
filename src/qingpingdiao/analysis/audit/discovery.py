"""Functional module discovery and rail/pin/stimuli inference for board audit."""
from __future__ import annotations

import re

from qingpingdiao.analysis.audit.schemas import DiscoveredModule, ModuleCategory
from qingpingdiao.eda.eprj3_parser import is_ground_net, is_power_net
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.schemas import StimulusSpec
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit, is_digital_boundary_component

_OPAMP_RE = re.compile(
    r"(?:NE553[24]|LM358|LM324|TLV237\d|RS62\d|OPA\d+|TL07[124]|TL08[124]|"
    r"MCP6\d+|AD8\d+|INA\d+|LMV\d+|LMC6\d+|GS8\d+|TP15\d+|TP2\d+|"
    r"SGM8\d+|SGM321(?!\d)|OPAMP|OP-AMP)",
    re.IGNORECASE,
)

_POWER_IC_RE = re.compile(
    r"(?:AMS1117|LM1117|CJ78M?\d+|LM78\d+|LM79\d+|LM2596|ME6211|XC6206|RT9193|RT9013|"
    r"TPS5\d+|TPS6\d+|TPS7\d+|MP1584|MP23\d+|MP24\d+|MP14\d+|SY8\d+|XL40\d+|"
    r"XL15\d+|MT3608|SX1308|FP6291|\bB628\d*|LM317|LD1117|AP2112|TLV1117|SGM20\d+|"
    r"HT73\d+|BL85\d+|MIC52\d+|LDO|BUCK|BOOST)",
    re.IGNORECASE,
)

_ADC_SENSE_NET_RE = re.compile(
    r"(?:ADC|SENSE|VSENSE|AIN\d*|AD_\w+|ISENSE|VBAT_DET|BAT_ADC|V_MON|VMON)",
    re.IGNORECASE,
)

_NEG_RAIL_PATTERNS: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"(?:^|[_+\-])(?:15V-|N15V|-15V)(?:$|_)", re.IGNORECASE), -15.0),
    (re.compile(r"(?:^|[_+\-])(?:12V-|N12V|-12V)(?:$|_)", re.IGNORECASE), -12.0),
    (re.compile(r"(?:^|[_+\-])(?:5V-|N5V|-5V|5V0-|VEE|V-)(?:$|_)", re.IGNORECASE), -5.0),
)

_POS_RAIL_PATTERNS: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"(?:^|[+_])(?:48V|V48)(?:[+_]|$)", re.IGNORECASE), 48.0),
    (re.compile(r"(?:^|[+_])(?:24V|V24)(?:[+_]|$)", re.IGNORECASE), 24.0),
    (re.compile(r"(?:^|[+_])(?:15V|V15)(?:[+_]|$)", re.IGNORECASE), 15.0),
    (re.compile(r"(?:^|[+_])(?:12V|V12)(?:[+_]|$)", re.IGNORECASE), 12.0),
    (re.compile(r"(?:^|[+_])(?:9V|V9)(?:[+_]|$)", re.IGNORECASE), 9.0),
    (re.compile(r"(?:^|[+_])(?:5V|5V0|V5V|V5|VBUS|USB_5V)(?:[+_]|$)", re.IGNORECASE), 5.0),
    (re.compile(r"(?:^|[+_])(?:3V3|3\.3V|V3V3|3V3A|3V3D)(?:[+_]|$)", re.IGNORECASE), 3.3),
    (re.compile(r"(?:^|[+_])(?:2V5|2\.5V|V2V5)(?:[+_]|$)", re.IGNORECASE), 2.5),
    (re.compile(r"(?:^|[+_])(?:1V8|1\.8V|V1V8)(?:[+_]|$)", re.IGNORECASE), 1.8),
    (re.compile(r"(?:^|[+_])(?:1V2|1\.2V|V1V2)(?:[+_]|$)", re.IGNORECASE), 1.2),
)


def _comp_haystack(comp: SchematicComponent) -> str:
    return " ".join(
        [
            comp.designator,
            comp.value,
            comp.manufacturer_part,
            comp.footprint,
            comp.attributes.get("Name", ""),
            comp.attributes.get("Manufacturer Part", ""),
        ]
    )


def _is_opamp_ic(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if not des_up.startswith(("U", "IC", "A")):
        return False
    if is_digital_boundary_component(comp):
        return False
    if _OPAMP_RE.search(_comp_haystack(comp)):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return ({"IN+", "IN-"} <= pin_names or {"+", "-"} <= pin_names) and (
        "OUT" in pin_names or "VOUT" in pin_names
    )


def _is_power_ic(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if not des_up.startswith(("U", "IC", "VR", "REG")):
        return False
    if is_digital_boundary_component(comp):
        return False
    if _POWER_IC_RE.search(_comp_haystack(comp)):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return bool({"VIN", "VOUT", "GND"} <= pin_names or {"VIN", "SW", "GND"} <= pin_names)


def _is_resistor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return (
        des_up.startswith("R")
        and not des_up.startswith(("RP", "RN", "RLY", "REG"))
        and len(comp.pins) >= 2
    )


def _is_capacitor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return (
        des_up.startswith("C")
        and not des_up.startswith(("CN", "CON", "CONN"))
        and len(comp.pins) >= 2
    )


def _two_pin_nets(comp: SchematicComponent) -> tuple[str, str] | None:
    nets = [p.net_name for p in comp.pins[:2] if p.net_name]
    if len(nets) != 2 or nets[0] == nets[1]:
        return None
    return nets[0], nets[1]


def _infer_rail_voltage(net_name: str, *, default_vin: float = 5.0) -> float | None:
    """Infer a physically grounded nominal DC voltage from a real schematic net name."""
    raw = net_name.strip()
    if not raw or is_ground_net(raw):
        return None
    up = raw.upper()

    for pat, val in _NEG_RAIL_PATTERNS:
        if pat.search(raw):
            return val
    for pat, val in _POS_RAIL_PATTERNS:
        if pat.search(raw):
            return val

    # Explicit numeric patterns like "+3.3V_A", "VDD_5V0", "12V_RAIL"
    m_v = re.search(r"([+-])?(\d+)(?:[V\.](\d+))?V(?:\b|_)", up)
    if m_v:
        sign = -1.0 if m_v.group(1) == "-" else 1.0
        whole = int(m_v.group(2))
        frac = m_v.group(3)
        val = float(f"{whole}.{frac}") if frac else float(whole)
        if 0.5 <= val <= 60.0:
            return sign * val

    if up in {"VIN", "V_IN", "DC_IN", "PWR_IN", "V_SUPPLY", "VSUPPLY"}:
        return default_vin
    if up in {"VCC", "VDD", "AVCC", "DVCC", "AVDD", "DVDD", "VSYS", "VBAT", "V+"}:
        return 5.0
    return None


def _is_supply_like_net(net_name: str) -> bool:
    if is_ground_net(net_name):
        return False
    return is_power_net(net_name) or _infer_rail_voltage(net_name) is not None


def discover_functional_modules(
    schematic: SchematicModel,
    *,
    max_modules: int = 6,
) -> list[DiscoveredModule]:
    """Inspect the real circuit graph and discover concrete analog/power sub-blocks.

    Discovery priority:
    1. Op-amp / amplifier / active filter stages
    2. LDO / DC-DC power rails
    3. Voltage divider / ADC sensing networks
    4. RC filter / timing / snubber stages
    """
    if max_modules <= 0 or not schematic.components:
        return []

    discovered: list[DiscoveredModule] = []
    used_ic_seeds: set[str] = set()
    covered_designators: set[str] = set()
    seen_signatures: set[frozenset[str]] = set()

    def _register_module(
        category: ModuleCategory,
        name: str,
        seeds: list[str],
        seed_nets: list[str],
        max_hops: int,
        summary: str,
    ) -> bool:
        if len(discovered) >= max_modules:
            return False
        sub = extract_analog_subcircuit(
            schematic,
            seed_designators=seeds or None,
            seed_nets=seed_nets or None,
            max_hops=max_hops,
        )
        if not sub.components:
            return False
        sig = frozenset(c.designator for c in sub.components)
        if sig in seen_signatures:
            return False
        seen_signatures.add(sig)
        idx = len(discovered) + 1
        discovered.append(
            DiscoveredModule(
                module_id=f"M{idx}_{category}",
                name=name,
                category=category,
                seed_designators=list(seeds),
                seed_nets=list(seed_nets),
                component_designators=sorted(sig),
                net_names=sorted(sub.nets.keys()),
                component_count=len(sub.components),
                net_count=len(sub.nets),
                summary=summary,
            )
        )
        covered_designators.update(sig)
        return True

    # 1. Op-amp / amplifier / active filter stages
    for comp in schematic.components:
        if len(discovered) >= max_modules:
            break
        if _is_opamp_ic(comp) and comp.designator not in used_ic_seeds:
            label = comp.value or comp.manufacturer_part or "运放"
            if _register_module(
                category="opamp_stage",
                name=f"运放放大/滤波级 ({comp.designator} {label})",
                seeds=[comp.designator],
                seed_nets=[],
                max_hops=2,
                summary=f"以 {comp.designator} ({label}) 为核心的有源模拟/滤波子电路。",
            ):
                used_ic_seeds.add(comp.designator)

    # 2. LDO / DC-DC power rails
    for comp in schematic.components:
        if len(discovered) >= max_modules:
            break
        if _is_power_ic(comp) and comp.designator not in used_ic_seeds:
            label = comp.value or comp.manufacturer_part or "稳压芯片"
            if _register_module(
                category="power_rail",
                name=f"电源稳压轨 ({comp.designator} {label})",
                seeds=[comp.designator],
                seed_nets=[],
                max_hops=2,
                summary=f"以 {comp.designator} ({label}) 为核心的电源稳压/供电轨子电路。",
            ):
                used_ic_seeds.add(comp.designator)

    # Build net -> passive maps for divider & RC discovery
    resistors_by_net: dict[str, list[SchematicComponent]] = {}
    caps_by_net: dict[str, list[SchematicComponent]] = {}
    for comp in schematic.components:
        if _is_resistor(comp):
            pair = _two_pin_nets(comp)
            if pair:
                resistors_by_net.setdefault(pair[0], []).append(comp)
                resistors_by_net.setdefault(pair[1], []).append(comp)
        elif _is_capacitor(comp):
            pair = _two_pin_nets(comp)
            if pair:
                caps_by_net.setdefault(pair[0], []).append(comp)
                caps_by_net.setdefault(pair[1], []).append(comp)

    # 3. Voltage divider / ADC sensing networks
    for net_name, res_list in sorted(resistors_by_net.items()):
        if len(discovered) >= max_modules:
            break
        if is_ground_net(net_name) or is_power_net(net_name) or len(res_list) < 2:
            continue

        top_r: SchematicComponent | None = None
        bot_r: SchematicComponent | None = None
        source_net = ""
        for r in res_list:
            pair = _two_pin_nets(r)
            if not pair:
                continue
            other = pair[1] if pair[0] == net_name else pair[0]
            if is_ground_net(other):
                bot_r = r
            elif (
                _is_supply_like_net(other)
                or _ADC_SENSE_NET_RE.search(net_name)
                or other.upper().startswith(("VFILT", "VREG", "VOUT", "VBUS", "VBAT"))
            ):
                top_r = r
                source_net = other
        if top_r is None or bot_r is None or top_r.designator == bot_r.designator:
            continue
        if {top_r.designator, bot_r.designator} <= covered_designators:
            continue

        _register_module(
            category="voltage_divider",
            name=f"分压/采样网络 ({net_name}: {top_r.designator}/{bot_r.designator})",
            seeds=[top_r.designator, bot_r.designator],
            seed_nets=[net_name],
            max_hops=1,
            summary=(
                f"电阻分压采样网络 {top_r.designator} ({top_r.value}) / "
                f"{bot_r.designator} ({bot_r.value})，采样链路：{source_net} -> {net_name}。"
            ),
        )

    # 4. RC filter / timing / snubber stages
    for net_name, res_list in sorted(resistors_by_net.items()):
        if len(discovered) >= max_modules:
            break
        if is_ground_net(net_name) or is_power_net(net_name):
            continue
        cap_list = caps_by_net.get(net_name)
        if not cap_list:
            continue
        r_comp = res_list[0]
        c_comp = cap_list[0]
        if {r_comp.designator, c_comp.designator} <= covered_designators:
            continue
        _register_module(
            category="rc_filter",
            name=f"RC 滤波/吸收级 ({net_name}: {r_comp.designator}/{c_comp.designator})",
            seeds=[r_comp.designator, c_comp.designator],
            seed_nets=[net_name],
            max_hops=1,
            summary=(
                f"网络 {net_name} 上的 RC 滤波/缓冲级，由 {r_comp.designator} ({r_comp.value}) "
                f"与 {c_comp.designator} ({c_comp.value}) 组成。"
            ),
        )

    return discovered


def _find_regulator_output_nets(sub_sch: SchematicModel) -> set[str]:
    """Identify nets driven by a regulator IC's output pin (so we never short them with Vsrc)."""
    driven: set[str] = set()
    for comp in sub_sch.components:
        if not _is_power_ic(comp):
            continue
        for pin in comp.pins:
            pname = pin.pin_name.strip().upper()
            pnum = pin.pin_number.strip()
            if (
                (pname in {"OUT", "VOUT", "SW", "VREG"} or (not pname and pnum == "3"))
                and pin.net_name
                and not is_ground_net(pin.net_name)
            ):
                driven.add(pin.net_name)
    # Also mark nets separated from regulator output only by a series inductor/ferrite
    changed = True
    while changed:
        changed = False
        for comp in sub_sch.components:
            if comp.designator.strip().upper().startswith(("L", "FB")) and len(comp.pins) >= 2:
                n1, n2 = comp.pins[0].net_name, comp.pins[1].net_name
                if n1 in driven and n2 and not is_ground_net(n2) and n2 not in driven:
                    driven.add(n2)
                    changed = True
                elif n2 in driven and n1 and not is_ground_net(n1) and n1 not in driven:
                    driven.add(n1)
                    changed = True
    return driven


def _find_opamp_io_and_rails(
    sub_sch: SchematicModel,
) -> tuple[list[tuple[SchematicComponent, str, str, str]], dict[str, float]]:
    """Return ``([(opamp, out_net, vpos_net, vneg_net), ...], inferred_rail_voltages)``."""
    opamp_info: list[tuple[SchematicComponent, str, str, str]] = []
    rail_volts: dict[str, float] = {}

    for comp in sub_sch.components:
        if not _is_opamp_ic(comp):
            continue
        out_net = ""
        vpos_net = ""
        vneg_net = ""
        for pin in comp.pins:
            pn = pin.pin_name.strip().upper()
            nn = pin.net_name
            if not nn:
                continue
            if pn in {"OUT", "VOUT", "OUTA", "OUT1"}:
                out_net = nn
            elif pn in {"VCC", "VDD", "V+", "VCC+", "VS+"}:
                vpos_net = nn
            elif pn in {"VEE", "VSS", "GND", "V-", "VCC-", "VS-"}:
                vneg_net = nn
        # Fallback when pin names are blank (e.g. generic 5-pin LM358 in case5)
        if not out_net or not vpos_net:
            for pin in comp.pins:
                nn = pin.net_name
                if not nn:
                    continue
                if is_ground_net(nn) and not vneg_net:
                    vneg_net = nn
                elif _is_supply_like_net(nn) and not vpos_net:
                    vpos_net = nn
            if not out_net:
                for pin in comp.pins:
                    if (
                        pin.pin_number in {"1", "5"}
                        and pin.net_name
                        and not is_ground_net(pin.net_name)
                        and pin.net_name != vpos_net
                    ):
                        out_net = pin.net_name
                        break
        if vpos_net:
            v_p = _infer_rail_voltage(vpos_net, default_vin=5.0)
            rail_volts[vpos_net] = v_p if v_p is not None else 5.0
        if vneg_net and not is_ground_net(vneg_net):
            v_n = _infer_rail_voltage(vneg_net, default_vin=-5.0)
            rail_volts[vneg_net] = v_n if v_n is not None else -5.0
        opamp_info.append((comp, out_net, vpos_net, vneg_net))

    return opamp_info, rail_volts


def _find_signal_input_and_output_nets(
    sub_sch: SchematicModel,
    module: DiscoveredModule,
    driven_supply_nets: set[str],
) -> tuple[str | None, str | None]:
    """Identify the primary signal input net and primary observation output net for a module."""
    out_net: str | None = None
    in_net: str | None = None

    if module.category == "opamp_stage":
        opamps, _ = _find_opamp_io_and_rails(sub_sch)
        if opamps and opamps[0][1]:
            out_net = opamps[0][1]
    elif module.category == "power_rail":
        reg_outs = _find_regulator_output_nets(sub_sch)
        if reg_outs:
            for pref in ("VFILT", "V3V3", "VOUT", "VREG"):
                match = next((n for n in sorted(reg_outs) if pref in n.upper()), None)
                if match:
                    out_net = match
                    break
            if out_net is None:
                out_net = max(reg_outs)
    elif module.category in ("voltage_divider", "rc_filter") and module.seed_nets:
        out_net = module.seed_nets[0]

    for pref in ("VSIG_IN", "VIN", "IN", "SIG_IN", "PWM_IN"):
        for nn in sub_sch.nets:
            if nn.upper() == pref and nn != out_net and nn not in driven_supply_nets:
                in_net = nn
                break
        if in_net:
            break

    if in_net is None:
        for comp in sub_sch.components:
            if _is_resistor(comp):
                pair = _two_pin_nets(comp)
                if pair and out_net in pair:
                    other = pair[1] if pair[0] == out_net else pair[0]
                    if not is_ground_net(other) and other != out_net:
                        in_net = other
                        break

    if in_net is None:
        candidates = [
            (len(net.members), nn)
            for nn, net in sub_sch.nets.items()
            if not net.is_ground and nn != out_net and nn not in driven_supply_nets
        ]
        if candidates:
            candidates.sort()
            in_net = candidates[0][1]

    return in_net, out_net


def _rail_stimulus_name(rail_net: str) -> str:
    """Build a polarity-preserving SPICE voltage source name for a supply rail net.

    Encodes ``+`` as ``_P`` and ``-`` as ``_N`` before stripping punctuation so
    dual-rail pairs such as ``5V+``/``5V-`` or ``+12V``/``-12V`` never collide.
    """
    cleaned = rail_net.strip().replace("+", "_P").replace("-", "_N")
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return f"V_{cleaned}" if cleaned else "V_RAIL"


def _build_module_stimuli(
    sub_sch: SchematicModel,
    module: DiscoveredModule,
    *,
    for_ac: bool = False,
) -> tuple[list[StimulusSpec], str | None, str | None]:
    """Infer physically grounded DC/AC stimuli for an extracted subcircuit."""
    stimuli: list[StimulusSpec] = []
    driven_nodes: set[str] = set()
    used_names: set[str] = set()
    reg_outputs = _find_regulator_output_nets(sub_sch)
    default_vin = 12.0 if (module.category == "power_rail" or reg_outputs) else 5.0

    def _add_vsrc(
        name: str, net_name: str, node_pos: str, dc_v: float, *, ac: bool = False
    ) -> None:
        cand = name
        suffix = 2
        while cand.upper() in used_names:
            cand = f"{name}_{suffix}"
            suffix += 1
        used_names.add(cand.upper())
        stimuli.append(
            StimulusSpec(
                name=cand,
                node_pos=node_pos,
                node_neg="0",
                kind="ac" if ac else "dc",
                params={"dc": dc_v, "mag": 1.0} if ac else {"dc": dc_v},
            )
        )
        driven_nodes.add(net_name)

    # 1. Power supply rails
    _opamp_info, opamp_rails = _find_opamp_io_and_rails(sub_sch)
    for rail_net, volts in opamp_rails.items():
        if rail_net not in driven_nodes and not is_ground_net(rail_net):
            node_pos = sub_sch.nets[rail_net].spice_node if rail_net in sub_sch.nets else rail_net
            _add_vsrc(_rail_stimulus_name(rail_net), rail_net, node_pos, volts)

    for net_name, net_obj in sorted(sub_sch.nets.items()):
        if net_obj.is_ground or net_name in driven_nodes or net_name in reg_outputs:
            continue
        if module.category in ("voltage_divider", "rc_filter") and net_name in module.seed_nets:
            continue
        inferred_volts = _infer_rail_voltage(net_name, default_vin=default_vin)
        if inferred_volts is None:
            continue
        if module.category in ("opamp_stage", "rc_filter") and net_name.upper() in {
            "VIN",
            "VSIG_IN",
            "IN",
        }:
            continue
        _add_vsrc(_rail_stimulus_name(net_name), net_name, net_obj.spice_node, inferred_volts)

    in_net, out_net = _find_signal_input_and_output_nets(sub_sch, module, driven_nodes)

    # 2. Signal input stimulus (for op-amp stages, RC filters, or dividers without explicit rail name)
    if (
        in_net
        and in_net not in driven_nodes
        and in_net not in reg_outputs
        and not is_ground_net(in_net)
    ):
        in_spice = sub_sch.nets[in_net].spice_node if in_net in sub_sch.nets else in_net
        inferred_in = _infer_rail_voltage(in_net, default_vin=default_vin)
        if module.category == "opamp_stage":
            has_neg = any(v < 0 for v in opamp_rails.values())
            v_pos = max((v for v in opamp_rails.values() if v > 0), default=5.0)
            dc_bias = 0.0 if has_neg else round(min(v_pos * 0.4, 1.5), 3)
            _add_vsrc("VSIG", in_net, in_spice, dc_bias, ac=for_ac)
        elif module.category == "rc_filter":
            _add_vsrc("VSIG", in_net, in_spice, inferred_in if inferred_in is not None else 3.3, ac=for_ac)
        elif module.category == "voltage_divider":
            _add_vsrc("VDIV_IN", in_net, in_spice, inferred_in if inferred_in is not None else 5.0)
        elif module.category == "power_rail" and not stimuli:
            _add_vsrc("VIN_PWR", in_net, in_spice, inferred_in if inferred_in is not None else 12.0)

    return stimuli, in_net, out_net
