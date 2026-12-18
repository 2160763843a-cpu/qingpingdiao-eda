"""Zero-config Full-Board Proactive Audit powered by real JLCEDA parsing & ngspice simulation.

Discovers functional analog/power modules across any JLCEDA Pro ``.eprj3`` / ``.epro2`` / ``.esch2``
project, extracts isolated subcircuits, infers physically grounded stimuli from real rail names,
runs genuine ``ngspice`` DC/AC/SOA/EVA simulations (never mocked or preset findings), ranks
real electrical risks, and renders a self-contained offline HTML audit report.
"""
from __future__ import annotations

import html
import inspect
import logging
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

from qingpingdiao.analysis.metrics import (
    extract_ac_cutoff_hz,
    extract_ac_peaking_db,
)
from qingpingdiao.analysis.optimizer import check_soa_derating
from qingpingdiao.analysis.root_cause import hunt_worst_corners, rank_sensitivity
from qingpingdiao.analysis.schemas import CornerResult, MetricTarget, SoaCheckItem, TopologyFinding
from qingpingdiao.analysis.topology import diagnose_topology
from qingpingdiao.eda.epcb2_parser import PcbParasiticModel, find_project_pcb, parse_epcb2
from qingpingdiao.eda.eprj3_parser import (
    is_ground_net,
    is_power_net,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit, is_digital_boundary_component

try:
    from qingpingdiao.analysis.topology_svg import render_subcircuit_topology_svg
except ImportError:  # pragma: no cover - optional sibling module
    render_subcircuit_topology_svg = None  # type: ignore[assignment]

RiskSeverity = Literal["CRITICAL", "HIGH", "MEDIUM", "WARN", "INFO", "PASS"]
ModuleCategory = Literal["opamp_stage", "power_rail", "voltage_divider", "rc_filter"]

_SEVERITY_RANK: dict[RiskSeverity, int] = {
    "CRITICAL": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "WARN": 3,
    "INFO": 4,
    "PASS": 5,
}

_OPAMP_RE = re.compile(
    r"(?:NE553[24]|LM358|LM324|TLV237\d|RS62\d|OPA\d+|TL07[124]|TL08[124]|"
    r"MCP6\d+|AD8\d+|INA\d+|LMV\d+|LMC6\d+|GS8\d+|TP2\d+|OPAMP|OP-AMP)",
    re.IGNORECASE,
)

_POWER_IC_RE = re.compile(
    r"(?:AMS1117|LM1117|CJ78M?\d+|LM78\d+|LM79\d+|LM2596|ME6211|XC6206|RT9193|"
    r"TPS5\d+|TPS6\d+|TPS7\d+|MP1584|MP23\d+|MP24\d+|MP14\d+|SY8\d+|XL40\d+|"
    r"XL15\d+|MT3608|LM317|LD1117|AP2112|TLV1117|SGM20\d+|BL85\d+|MIC52\d+|LDO|BUCK|BOOST)",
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


class DiscoveredModule(BaseModel):
    """A functional analog or power sub-block discovered from the real circuit graph."""

    module_id: str
    name: str
    category: ModuleCategory
    seed_designators: list[str] = Field(default_factory=list)
    seed_nets: list[str] = Field(default_factory=list)
    component_designators: list[str] = Field(default_factory=list)
    net_names: list[str] = Field(default_factory=list)
    component_count: int = 0
    net_count: int = 0
    summary: str = ""


class AuditRisk(BaseModel):
    """A single real electrical risk or static ERC hazard ranked by severity."""

    risk_id: str
    severity: RiskSeverity
    code: str
    module_id: str
    module_name: str
    title: str
    measured_detail: str
    root_cause: str
    affected_designators: list[str] = Field(default_factory=list)
    affected_nets: list[str] = Field(default_factory=list)
    action_command: str = ""


class ModuleAuditResult(BaseModel):
    """Real ngspice simulation, SOA, EVA, and risk audit outcome for one discovered module."""

    module: DiscoveredModule
    status: Literal["PASS", "RISK_FOUND", "SIM_SKIPPED"] = "PASS"
    sim_skip_reason: str = ""
    stimuli_used: list[dict[str, Any]] = Field(default_factory=list)
    dc_voltages: dict[str, float] = Field(default_factory=dict)
    ac_metrics: dict[str, float] = Field(default_factory=dict)
    soa_checks: list[SoaCheckItem] = Field(default_factory=list)
    eva_corners: list[CornerResult] = Field(default_factory=list)
    eva_max_drift_pct: float | None = None
    risks: list[AuditRisk] = Field(default_factory=list)
    svg_topology: str = ""


class PcbAuditSummary(BaseModel):
    """Companion PCB parasitic summary when an .epcb2 or .epro2 PCB block is present."""

    pcb_file: str
    pcb_name: str = ""
    track_count: int = 0
    via_count: int = 0
    net_count: int = 0


class BoardAuditReport(BaseModel):
    """Complete zero-config Full-Board Proactive Audit report."""

    project_name: str
    project_path: str
    read_only: bool = True
    auto_fix_applied: bool = False
    total_components: int = 0
    total_nets: int = 0
    total_sheets: int = 0
    static_issue_count: int = 0
    pcb_summary: PcbAuditSummary | None = None
    modules: list[ModuleAuditResult] = Field(default_factory=list)
    risks: list[AuditRisk] = Field(default_factory=list)
    risk_counts: dict[str, int] = Field(default_factory=dict)
    html_path: str | None = None
    json_path: str | None = None
    notes: list[str] = Field(default_factory=list)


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
    return des_up.startswith("R") and not des_up.startswith(("RP", "RN", "RLY", "REG")) and len(comp.pins) >= 2


def _is_capacitor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return des_up.startswith("C") and not des_up.startswith(("CN", "CON", "CONN")) and len(comp.pins) >= 2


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
            elif _is_supply_like_net(other) or _ADC_SENSE_NET_RE.search(net_name) or other.upper().startswith(("VFILT", "VREG", "VOUT", "VBUS", "VBAT")):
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
            # Output pin is often pin 1 or pin 5 on 5-pin behavioral op-amp macro
            if not out_net:
                for pin in comp.pins:
                    if pin.pin_number in {"1", "5"} and pin.net_name and not is_ground_net(pin.net_name) and pin.net_name != vpos_net:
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
            # Prefer downstream filtered rail (e.g. VFILT / V3V3) over raw VREG
            for pref in ("VFILT", "V3V3", "VOUT", "VREG"):
                match = next((n for n in sorted(reg_outs) if pref in n.upper()), None)
                if match:
                    out_net = match
                    break
            if out_net is None:
                out_net = max(reg_outs)
    elif module.category in ("voltage_divider", "rc_filter") and module.seed_nets:
        out_net = module.seed_nets[0]

    # Pick signal input net (prefer explicit VIN/VSIG_IN/IN, else degree-1 non-ground non-output net)
    for pref in ("VSIG_IN", "VIN", "IN", "SIG_IN", "PWM_IN"):
        for nn in sub_sch.nets:
            if nn.upper() == pref and nn != out_net and nn not in driven_supply_nets:
                in_net = nn
                break
        if in_net:
            break

    if in_net is None:
        # For voltage divider / RC filter, the input net is the other side of the series resistor
        for comp in sub_sch.components:
            if _is_resistor(comp):
                pair = _two_pin_nets(comp)
                if not pair:
                    continue
                if out_net in pair:
                    other = pair[1] if pair[0] == out_net else pair[0]
                    if not is_ground_net(other) and other != out_net:
                        in_net = other
                        break

    if in_net is None:
        # Fallback: first non-ground, non-supply, non-output net with lowest pin degree
        candidates = [
            (len(net.members), nn)
            for nn, net in sub_sch.nets.items()
            if not net.is_ground and nn != out_net and nn not in driven_supply_nets
        ]
        if candidates:
            candidates.sort()
            in_net = candidates[0][1]

    return in_net, out_net


def _build_module_stimuli(
    sub_sch: SchematicModel,
    module: DiscoveredModule,
    *,
    for_ac: bool = False,
) -> tuple[list[StimulusSpec], str | None, str | None]:
    """Infer physically grounded DC/AC stimuli for an extracted subcircuit."""
    stimuli: list[StimulusSpec] = []
    driven_nodes: set[str] = set()
    reg_outputs = _find_regulator_output_nets(sub_sch)
    default_vin = 12.0 if (module.category == "power_rail" or reg_outputs) else 5.0

    # 1. Power supply rails
    _opamp_info, opamp_rails = _find_opamp_io_and_rails(sub_sch)
    for rail_net, volts in opamp_rails.items():
        if rail_net not in driven_nodes and not is_ground_net(rail_net):
            stimuli.append(
                StimulusSpec(
                    name=f"V_{rail_net}",
                    node_pos=sub_sch.nets[rail_net].spice_node if rail_net in sub_sch.nets else rail_net,
                    node_neg="0",
                    kind="dc",
                    params={"dc": volts},
                )
            )
            driven_nodes.add(rail_net)

    for net_name, net_obj in sorted(sub_sch.nets.items()):
        if net_obj.is_ground or net_name in driven_nodes or net_name in reg_outputs:
            continue
        if module.category == "voltage_divider" and net_name in module.seed_nets:
            continue
        if module.category == "rc_filter" and net_name in module.seed_nets:
            continue
        volts = _infer_rail_voltage(net_name, default_vin=default_vin)
        if volts is not None:
            # For opamp/rc stages, if VIN is the signal input, handle it in step 2
            if module.category in ("opamp_stage", "rc_filter") and net_name.upper() in {"VIN", "VSIG_IN", "IN"}:
                continue
            stimuli.append(
                StimulusSpec(
                    name=f"V_{net_name}",
                    node_pos=net_obj.spice_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": volts},
                )
            )
            driven_nodes.add(net_name)

    in_net, out_net = _find_signal_input_and_output_nets(sub_sch, module, driven_nodes)

    # 2. Signal input stimulus (for op-amp stages, RC filters, or dividers without explicit rail name)
    if in_net and in_net not in driven_nodes and in_net not in reg_outputs and not is_ground_net(in_net):
        in_spice = sub_sch.nets[in_net].spice_node if in_net in sub_sch.nets else in_net
        inferred_in = _infer_rail_voltage(in_net, default_vin=default_vin)
        if module.category == "opamp_stage":
            # Mid-rail DC bias for single-supply op-amps; 0V for dual-supply
            has_neg = any(v < 0 for v in opamp_rails.values())
            v_pos = max((v for v in opamp_rails.values() if v > 0), default=5.0)
            dc_bias = 0.0 if has_neg else round(min(v_pos * 0.4, 1.5), 3)
            if for_ac:
                stimuli.append(
                    StimulusSpec(
                        name="VSIG",
                        node_pos=in_spice,
                        node_neg="0",
                        kind="ac",
                        params={"dc": dc_bias, "mag": 1.0},
                    )
                )
            else:
                stimuli.append(
                    StimulusSpec(
                        name="VSIG",
                        node_pos=in_spice,
                        node_neg="0",
                        kind="dc",
                        params={"dc": dc_bias},
                    )
                )
            driven_nodes.add(in_net)
        elif module.category == "rc_filter":
            dc_v = inferred_in if inferred_in is not None else 3.3
            if for_ac:
                stimuli.append(
                    StimulusSpec(
                        name="VSIG",
                        node_pos=in_spice,
                        node_neg="0",
                        kind="ac",
                        params={"dc": dc_v, "mag": 1.0},
                    )
                )
            else:
                stimuli.append(
                    StimulusSpec(
                        name="VSIG",
                        node_pos=in_spice,
                        node_neg="0",
                        kind="dc",
                        params={"dc": dc_v},
                    )
                )
            driven_nodes.add(in_net)
        elif module.category == "voltage_divider":
            dc_v = inferred_in if inferred_in is not None else 5.0
            stimuli.append(
                StimulusSpec(
                    name="VDIV_IN",
                    node_pos=in_spice,
                    node_neg="0",
                    kind="dc",
                    params={"dc": dc_v},
                )
            )
            driven_nodes.add(in_net)
        elif module.category == "power_rail" and not stimuli:
            dc_v = inferred_in if inferred_in is not None else 12.0
            stimuli.append(
                StimulusSpec(
                    name="VIN_PWR",
                    node_pos=in_spice,
                    node_neg="0",
                    kind="dc",
                    params={"dc": dc_v},
                )
            )
            driven_nodes.add(in_net)

    return stimuli, in_net, out_net


def _make_action_command(
    project_path: Path,
    module: DiscoveredModule,
    *,
    kind: Literal["tune", "sim"] = "tune",
    node: str | None = None,
    tunables: list[str] | None = None,
    sim_type: str = "op",
) -> str:
    proj = project_path.as_posix()
    seed_arg = f" --seed {','.join(module.seed_designators)}" if module.seed_designators else ""
    if kind == "sim":
        probe_arg = f" --probe {node}" if node else ""
        return f'qpd sim "{proj}" --type {sim_type}{seed_arg}{probe_arg}'
    node_arg = f" --node {node}" if node else ""
    tunable_arg = "".join(f" --tunable {d}" for d in (tunables or [])[:2])
    return f'qpd tune "{proj}"{seed_arg}{node_arg}{tunable_arg}'


def _lookup_op_voltage(op_voltages: dict[str, float], net_name: str, sub_sch: SchematicModel) -> float | None:
    if not net_name:
        return None
    if is_ground_net(net_name):
        return 0.0
    spice_node = sub_sch.nets[net_name].spice_node if net_name in sub_sch.nets else net_name
    for key in (spice_node.lower(), net_name.lower()):
        if key in op_voltages:
            return op_voltages[key]
    return None


def _render_module_svg_safe(
    sub_sch: SchematicModel,
    soa_checks: list[SoaCheckItem],
    module_name: str,
    target_nodes: list[str] | None = None,
) -> str:
    """Render an inline SVG topology preview if topology_svg is installed, else graceful empty string."""
    if render_subcircuit_topology_svg is None:
        return ""
    try:
        sig = inspect.signature(render_subcircuit_topology_svg)
        kwargs: dict[str, Any] = {}
        if "soa_items" in sig.parameters:
            kwargs["soa_items"] = soa_checks
        elif "soa_checks" in sig.parameters:
            kwargs["soa_checks"] = soa_checks
        if "target_nodes" in sig.parameters and target_nodes:
            kwargs["target_nodes"] = target_nodes
        if "title" in sig.parameters:
            kwargs["title"] = module_name
        svg = render_subcircuit_topology_svg(sub_sch, **kwargs)
        return str(svg) if isinstance(svg, str) and "<svg" in svg else ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("子电路 %r 拓扑 SVG 渲染失败，已降级跳过: %s", module_name, exc)
        return ""


def _convert_static_and_topology_risks(
    schematic: SchematicModel,
    project_path: Path,
) -> list[AuditRisk]:
    """Convert real static ERC issues and topology defects into ranked AuditRisk entries."""
    risks: list[AuditRisk] = []
    findings: list[TopologyFinding] = diagnose_topology(schematic)
    proj = project_path.as_posix()

    seen_keys: set[tuple[str, str]] = set()
    for idx, f in enumerate(findings, start=1):
        key = (f.code, ",".join(sorted(f.affected_designators + f.affected_nets)))
        if key in seen_keys:
            continue
        seen_keys.add(key)

        sev: RiskSeverity
        if f.severity == "fatal" or f.code in {"POWER_GND_SHORT", "REVERSED_POLARITY"}:
            sev = "CRITICAL"
        elif f.severity == "error":
            sev = "HIGH"
        elif f.severity == "warning":
            sev = "WARN"
        else:
            sev = "INFO"

        code_zh_titles = {
            "POWER_GND_SHORT": "电源对地短路（致命故障）",
            "FLOATING_PIN": "关键引脚悬空未连接",
            "REVERSED_POLARITY": "有极性器件反接",
            "MISSING_DECOUPLING": "电源轨缺少去耦电容",
            "OPAMP_CLIPPING": "运放输出削波失真",
            "SWITCH_RINGING": "开关节点高频振铃",
        }
        nets_str = "、".join(f.affected_nets) if f.affected_nets else ""
        des_str = "、".join(f.affected_designators) if f.affected_designators else ""
        zh_title = code_zh_titles.get(f.code, f.title)
        if nets_str and nets_str not in zh_title:
            zh_title = f"{zh_title}（{nets_str}）"
        elif des_str and des_str not in zh_title:
            zh_title = f"{zh_title}（{des_str}）"

        zh_detail_map = {
            "MISSING_DECOUPLING": f"电源轨 {nets_str or '未知'} 附近未检测到对地去耦电容，建议就近并联 100 nF 陶瓷去耦电容。",
            "POWER_GND_SHORT": "已拒绝自动修复：请核查原理图连线并移除电源轨与地之间的短路。",
            "FLOATING_PIN": "已拒绝自动修复：请将悬空引脚连接至目标网络或显式端接。",
            "REVERSED_POLARITY": f"已拒绝自动修复：请翻转器件 {des_str or ''} 极性后再仿真。",
        }
        zh_root_map = {
            "MISSING_DECOUPLING": f"电源网络 {nets_str or '未知'} 缺少高频去耦回路，可能引入电源纹波与开关噪声。",
            "POWER_GND_SHORT": f"电源网络 {nets_str or '未知'} 与地网络直接短接。",
            "FLOATING_PIN": f"器件 {des_str or '未知'} 存在关键引脚悬空，导致电路工作点不确定。",
            "REVERSED_POLARITY": f"器件 {des_str or '未知'} 极性接反，上电可能损坏器件。",
        }

        seed_flag = f" --seed {f.affected_designators[0]}" if f.affected_designators else ""
        risks.append(
            AuditRisk(
                risk_id=f"ERC_{idx}",
                severity=sev,
                code=f.code,
                module_id="BOARD_ERC",
                module_name="整板静态 ERC 与拓扑检查",
                title=zh_title,
                measured_detail=zh_detail_map.get(
                    f.code,
                    f.proposed_patch or f"严重等级={f.severity}，允许自动修复={f.safe_to_auto_fix}",
                ),
                root_cause=zh_root_map.get(f.code, f.root_cause),
                affected_designators=list(f.affected_designators),
                affected_nets=list(f.affected_nets),
                action_command=f'qpd inspect "{proj}"{seed_flag}',
            )
        )

    # Also include any static schematic.issues not already surfaced by diagnose_topology
    for idx, issue in enumerate(schematic.issues, start=1):
        code_up = issue.code.strip().upper()
        key = (code_up, issue.component or issue.net or issue.message[:40])
        if any(r.code.upper() == code_up and (not issue.component or issue.component in r.affected_designators) for r in risks):
            continue
        if key in seen_keys:
            continue
        seen_keys.add(key)
        sev = "CRITICAL" if issue.severity == "error" and "SHORT" in code_up else (
            "HIGH" if issue.severity == "error" else ("WARN" if issue.severity == "warning" else "INFO")
        )
        risks.append(
            AuditRisk(
                risk_id=f"STATIC_{idx}",
                severity=sev,
                code=code_up,
                module_id="BOARD_ERC",
                module_name="整板静态 ERC 与拓扑检查",
                title=f"静态 ERC 告警：{code_up}",
                measured_detail=issue.message,
                root_cause=issue.message,
                affected_designators=[issue.component] if issue.component else [],
                affected_nets=[issue.net] if issue.net else [],
                action_command=f'qpd inspect "{proj}"',
            )
        )

    return risks


def _audit_single_module(
    schematic: SchematicModel,
    module: DiscoveredModule,
    project_path: Path,
    runner: NgspiceRunner,
    *,
    run_eva: bool = True,
    render_svg: bool = False,
    eva_time_budget_s: float = 8.0,
) -> ModuleAuditResult:
    """Extract, simulate in real ngspice, check SOA/EVA/clipping/ADC limits for one module."""
    max_hops = 2 if module.category in ("opamp_stage", "power_rail") else 1
    sub_sch = extract_analog_subcircuit(
        schematic,
        seed_designators=module.seed_designators or None,
        seed_nets=module.seed_nets or None,
        max_hops=max_hops,
    )
    resolved: ModelResolutionReport = resolve_models(sub_sch)

    stim_op, _in_net, out_net = _build_module_stimuli(sub_sch, module, for_ac=False)
    stimuli_payload = [s.model_dump(mode="json") for s in stim_op]

    if not runner.ready:
        skip_reason = "本机未检测到 ngspice 仿真引擎。"
        skip_risk = AuditRisk(
            risk_id=f"{module.module_id}_SKIP",
            severity="INFO",
            code="SIM_SKIPPED",
            module_id=module.module_id,
            module_name=module.name,
            title="跳过仿真（未安装 ngspice）",
            measured_detail=skip_reason,
            root_cause="本机未找到 ngspice 可执行文件，请先运行 `qpd setup-ngspice` 完成安装。",
            affected_designators=list(module.seed_designators),
            affected_nets=list(module.seed_nets),
            action_command="qpd setup-ngspice",
        )
        return ModuleAuditResult(
            module=module,
            status="SIM_SKIPPED",
            sim_skip_reason=skip_reason,
            stimuli_used=stimuli_payload,
            risks=[skip_risk],
            svg_topology=_render_module_svg_safe(sub_sch, [], module.name) if render_svg else "",
        )

    if not stim_op:
        skip_reason = "无法从子电路网络名称自动推断物理合理的直流电源/输入激励。"
        skip_risk = AuditRisk(
            risk_id=f"{module.module_id}_SKIP",
            severity="INFO",
            code="SIM_SKIPPED",
            module_id=module.module_id,
            module_name=module.name,
            title="跳过仿真（缺少可推断激励）",
            measured_detail=skip_reason,
            root_cause="该独立子电路中未识别到明确的电源轨或输入信号网络，建议手动指定激励后仿真。",
            affected_designators=list(module.seed_designators),
            affected_nets=list(module.seed_nets),
            action_command=_make_action_command(project_path, module, kind="sim", sim_type="op"),
        )
        return ModuleAuditResult(
            module=module,
            status="SIM_SKIPPED",
            sim_skip_reason=skip_reason,
            stimuli_used=[],
            risks=[skip_risk],
            svg_topology=_render_module_svg_safe(sub_sch, [], module.name) if render_svg else "",
        )

    probe_nodes = [sub_sch.nets[out_net].spice_node] if (out_net and out_net in sub_sch.nets) else []
    op_req = SimulationRequest(sim_type="op", stimuli=stim_op, probe_nodes=probe_nodes)
    op_res: SimulationResult = runner.run_schematic(sub_sch, resolved, op_req)

    if not op_res.ok:
        skip_reason = f"ngspice 直流工作点 (.op) 仿真未收敛：{op_res.error or '未知收敛错误'}"
        skip_risk = AuditRisk(
            risk_id=f"{module.module_id}_SKIP",
            severity="INFO",
            code="SIM_SKIPPED",
            module_id=module.module_id,
            module_name=module.name,
            title="直流工作点仿真未收敛",
            measured_detail=skip_reason,
            root_cause="ngspice 在该子电路上未能收敛，请检查边界网络悬空状态或器件 SPICE 模型映射。",
            affected_designators=list(module.seed_designators),
            affected_nets=list(module.seed_nets),
            action_command=_make_action_command(project_path, module, kind="sim", node=out_net, sim_type="op"),
        )
        return ModuleAuditResult(
            module=module,
            status="SIM_SKIPPED",
            sim_skip_reason=skip_reason,
            stimuli_used=stimuli_payload,
            risks=[skip_risk],
            svg_topology=_render_module_svg_safe(sub_sch, [], module.name) if render_svg else "",
        )

    risks: list[AuditRisk] = []
    tunable_resistors = [c.designator for c in sub_sch.components if _is_resistor(c)]

    # 1. SOA Power & Voltage Derating Check
    soa_checks = check_soa_derating(sub_sch, op_res)
    for s_idx, item in enumerate(soa_checks, start=1):
        if item.status == "FAIL":
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_SOA_{s_idx}",
                    severity="CRITICAL",
                    code="SOA_FAIL",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"SOA 过载超限：{item.designator} ({item.footprint})",
                    measured_detail=(
                        f"实测功耗 P={item.measured_power_w:.4g} W（额定 {item.rated_power_w} W），"
                        f"压降 V={item.measured_voltage_v:.4g} V"
                        if item.measured_power_w is not None and item.measured_voltage_v is not None
                        else item.recommendation
                    ),
                    root_cause=item.recommendation or "器件实际功耗或耐压超过封装额定值。",
                    affected_designators=[item.designator],
                    action_command=_make_action_command(
                        project_path, module, kind="tune", node=out_net, tunables=[item.designator]
                    ),
                )
            )
        elif item.status == "WARN" and item.rated_power_w is not None:
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_SOA_{s_idx}",
                    severity="MEDIUM",
                    code="SOA_DERATING_WARN",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"SOA 降额裕量告警：{item.designator} ({item.footprint})",
                    measured_detail=(
                        f"实测功耗 P={item.measured_power_w:.4g} W，降额上限 {item.derated_power_w:.4g} W"
                        if item.measured_power_w is not None and item.derated_power_w is not None
                        else item.recommendation
                    ),
                    root_cause=item.recommendation,
                    affected_designators=[item.designator],
                    action_command=_make_action_command(
                        project_path, module, kind="tune", node=out_net, tunables=[item.designator]
                    ),
                )
            )

    # 2. Op-Amp Rail Saturation / Clipping Check
    if module.category == "opamp_stage":
        opamp_info, rail_volts = _find_opamp_io_and_rails(sub_sch)
        for comp, op_out, vpos_net, vneg_net in opamp_info:
            v_out = _lookup_op_voltage(op_res.op_voltages, op_out, sub_sch)
            v_pos = _lookup_op_voltage(op_res.op_voltages, vpos_net, sub_sch)
            if v_pos is None and vpos_net in rail_volts:
                v_pos = rail_volts[vpos_net]
            v_neg = _lookup_op_voltage(op_res.op_voltages, vneg_net, sub_sch)
            if v_neg is None:
                v_neg = rail_volts.get(vneg_net, 0.0)
            if (
                v_out is not None
                and v_pos is not None
                and v_neg is not None
                and (v_pos - v_neg) > 1.0
                and (v_out >= v_pos - 0.25 or v_out <= v_neg + 0.25)
            ):
                    risks.append(
                        AuditRisk(
                            risk_id=f"{module.module_id}_SAT_{comp.designator}",
                            severity="HIGH",
                            code="OPAMP_RAIL_SATURATION",
                            module_id=module.module_id,
                            module_name=module.name,
                            title=f"运放输出饱和/削波风险（{comp.designator} 节点 {op_out}）",
                            measured_detail=f"直流工作点 V({op_out})={v_out:.3f} V，供电轨范围 [{v_neg:.2f} V, {v_pos:.2f} V]",
                            root_cause=(
                                f"运放 {comp.designator} 输出节点 {op_out} 距离供电轨不足 0.25 V，"
                                "存在直流偏置削波或闭环增益过大的风险。"
                            ),
                            affected_designators=[comp.designator, *tunable_resistors[:2]],
                            affected_nets=[op_out],
                            action_command=_make_action_command(
                                project_path, module, kind="tune", node=op_out, tunables=tunable_resistors[:2]
                            ),
                        )
                    )

    # 3. ADC / Sense Input Over-Range Check (> 3.35V or < -0.1V)
    adc_checked: set[str] = set()
    for net_name in sub_sch.nets:
        is_adc_candidate = bool(_ADC_SENSE_NET_RE.search(net_name)) or (
            module.category == "voltage_divider" and net_name == out_net
        )
        if not is_adc_candidate or net_name in adc_checked:
            continue
        adc_checked.add(net_name)
        v_meas = _lookup_op_voltage(op_res.op_voltages, net_name, sub_sch)
        if v_meas is not None and (v_meas > 3.35 or v_meas < -0.1):
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_ADC_{net_name}",
                    severity="HIGH",
                    code="ADC_OVERRANGE",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"ADC / 采样节点超量程风险（{net_name}）",
                    measured_detail=f"直流电压 V({net_name})={v_meas:.3f} V（超出 0–3.3 V MCU ADC 安全量程）",
                    root_cause=(
                        f"节点 {net_name} 实测直流电压为 {v_meas:.3f} V，超出常见 3.3 V MCU ADC 输入耐压范围，"
                        "可能导致钳位二极管导通或采样饱和失真。"
                    ),
                    affected_designators=tunable_resistors[:2] or list(module.seed_designators),
                    affected_nets=[net_name],
                    action_command=_make_action_command(
                        project_path, module, kind="tune", node=net_name, tunables=tunable_resistors[:2]
                    ),
                )
            )

    # 4. AC Small-Signal Sweep for Op-Amp Stages & RC Filters
    ac_metrics: dict[str, float] = {}
    ac_req: SimulationRequest | None = None
    if module.category in ("opamp_stage", "rc_filter") and out_net:
        stim_ac, _, _ = _build_module_stimuli(sub_sch, module, for_ac=True)
        if any(s.kind == "ac" for s in stim_ac):
            out_spice = sub_sch.nets[out_net].spice_node if out_net in sub_sch.nets else out_net
            ac_req = SimulationRequest(
                sim_type="ac",
                stimuli=stim_ac,
                probe_nodes=[out_spice],
                ac_points_per_dec=30,
            )
            ac_res = runner.run_schematic(sub_sch, resolved, ac_req)
            if ac_res.ok:
                fc: float | None = None
                pk: float | None = None
                try:
                    fc = extract_ac_cutoff_hz(ac_res, out_spice)
                except ValueError:
                    fc = None
                try:
                    pk = extract_ac_peaking_db(ac_res, out_spice)
                except ValueError:
                    pk = None
                if fc is not None and math.isfinite(fc):
                    ac_metrics["cutoff_hz"] = round(fc, 3)
                if pk is not None and math.isfinite(pk):
                    ac_metrics["peaking_db"] = round(pk, 3)
                    if pk > 3.0:
                        risks.append(
                            AuditRisk(
                                risk_id=f"{module.module_id}_PEAK",
                                severity="HIGH",
                                code="AC_PEAKING_INSTABILITY",
                                module_id=module.module_id,
                                module_name=module.name,
                                title=f"高频 AC 增益尖峰超标（节点 {out_net}）",
                                measured_detail=f"增益尖峰={pk:.2f} dB（截止频率 fc={fc:.1f} Hz）" if fc else f"增益尖峰={pk:.2f} dB",
                                root_cause="电路品质因数 Q 过高或相位裕度不足，导致频响出现超过 3 dB 的谐振尖峰。",
                                affected_designators=tunable_resistors[:2] or list(module.seed_designators),
                                affected_nets=[out_net],
                                action_command=_make_action_command(
                                    project_path, module, kind="tune", node=out_net, tunables=tunable_resistors[:2]
                                ),
                            )
                        )
                    elif pk > 1.5:
                        risks.append(
                            AuditRisk(
                                risk_id=f"{module.module_id}_PEAK",
                                severity="MEDIUM",
                                code="AC_PEAKING_WARN",
                                module_id=module.module_id,
                                module_name=module.name,
                                title=f"AC 通带增益尖峰偏高（节点 {out_net}）",
                                measured_detail=f"增益尖峰={pk:.2f} dB",
                                root_cause="通带谐振尖峰超过 1.5 dB，建议复核阻尼电阻与电容配比。",
                                affected_designators=tunable_resistors[:2] or list(module.seed_designators),
                                affected_nets=[out_net],
                                action_command=_make_action_command(
                                    project_path, module, kind="tune", node=out_net, tunables=tunable_resistors[:2]
                                ),
                            )
                        )

    # 5. Optional EVA Worst-Case Corner Check (real ngspice temperature + tolerance corners)
    eva_corners: list[CornerResult] = []
    eva_max_drift_pct: float | None = None
    if run_eva and out_net:
        out_spice = sub_sch.nets[out_net].spice_node if out_net in sub_sch.nets else out_net
        eva_req: SimulationRequest | None = None
        eva_target: MetricTarget | None = None
        base_val: float | None = None
        eva_base_sim: SimulationResult | None = None

        if ac_req is not None and "cutoff_hz" in ac_metrics and ac_metrics["cutoff_hz"] > 0:
            eva_req = ac_req.model_copy(
                update={"temperatures": [-40.0, 25.0, 85.0], "timeout_s": 4.0}
            )
            base_val = ac_metrics["cutoff_hz"]
            eva_base_sim = ac_res
            eva_target = MetricTarget(
                name="cutoff_hz",
                node=out_spice,
                target_value=base_val,
                unit="Hz",
                tolerance_pct=15.0,
            )
        else:
            v_dc = _lookup_op_voltage(op_res.op_voltages, out_net, sub_sch)
            if v_dc is not None and abs(v_dc) >= 0.05:
                eva_req = op_req.model_copy(
                    update={"temperatures": [-40.0, 25.0, 85.0], "timeout_s": 4.0}
                )
                base_val = v_dc
                eva_base_sim = op_res
                eva_target = MetricTarget(
                    name="dc_voltage",
                    node=out_spice,
                    target_value=base_val,
                    unit="V",
                    tolerance_pct=10.0,
                )

        if eva_req is not None and eva_target is not None and base_val is not None:
            sens = rank_sensitivity(
                sub_sch,
                resolved,
                eva_req,
                eva_target,
                runner,
                max_params=10,
                time_budget_s=eva_time_budget_s,
                base_sim=eva_base_sim,
                max_workers=min(4, max(1, os.cpu_count() or 2)),
            )
            eva_corners = hunt_worst_corners(
                sub_sch,
                resolved,
                eva_req,
                [eva_target],
                runner,
                sensitivity=sens,
            )
            drifts: list[float] = []
            for corner in eva_corners:
                for ev in corner.metrics:
                    if not math.isnan(ev.measured) and abs(base_val) > 1e-9:
                        drifts.append(abs(ev.measured - base_val) / abs(base_val) * 100.0)
            if drifts:
                eva_max_drift_pct = round(max(drifts), 2)
                if eva_max_drift_pct > 15.0:
                    top_des = sens[0].designator if sens else (tunable_resistors[0] if tunable_resistors else "")
                    risks.append(
                        AuditRisk(
                            risk_id=f"{module.module_id}_EVA",
                            severity="HIGH",
                            code="EVA_EXTREME_DRIFT",
                            module_id=module.module_id,
                            module_name=module.name,
                            title=f"EVA 极限边界漂移超标（节点 {out_net} · {eva_target.name}）",
                            measured_detail=f"PVT/EVA 最坏组合最大漂移 = {eva_max_drift_pct:.1f}%",
                            root_cause=(
                                f"在极限温度与器件容差叠加下，节点 {out_net} 的 {eva_target.name} 偏移达 "
                                f"{eva_max_drift_pct:.1f}%（主导敏感器件：{top_des or '无源阻容器件'}）。"
                            ),
                            affected_designators=[top_des] if top_des else tunable_resistors[:2],
                            affected_nets=[out_net],
                            action_command=_make_action_command(
                                project_path,
                                module,
                                kind="tune",
                                node=out_net,
                                tunables=[top_des] if top_des else tunable_resistors[:2],
                            ),
                        )
                    )
                elif eva_max_drift_pct > 8.0:
                    top_des = sens[0].designator if sens else (tunable_resistors[0] if tunable_resistors else "")
                    risks.append(
                        AuditRisk(
                            risk_id=f"{module.module_id}_EVA",
                            severity="MEDIUM",
                            code="EVA_SENSITIVITY_DRIFT",
                            module_id=module.module_id,
                            module_name=module.name,
                            title=f"EVA 极限边界漂移偏高（节点 {out_net} · {eva_target.name}）",
                            measured_detail=f"PVT/EVA 最坏组合最大漂移 = {eva_max_drift_pct:.1f}%",
                            root_cause="无源器件容差与温度灵敏度叠加漂移超过 8% 裕量，建议提升关键阻容精度或重新匹配参数。",
                            affected_designators=[top_des] if top_des else tunable_resistors[:2],
                            affected_nets=[out_net],
                            action_command=_make_action_command(
                                project_path,
                                module,
                                kind="tune",
                                node=out_net,
                                tunables=[top_des] if top_des else tunable_resistors[:2],
                            ),
                        )
                    )

    # Compact DC voltages to non-internal top-level nodes (skip subcircuit internal nodes containing ':')
    clean_dc = {
        k: round(v, 4)
        for k, v in sorted(op_res.op_voltages.items())
        if ":" not in k and "." not in k and math.isfinite(v)
    }

    svg_str = (
        _render_module_svg_safe(
            sub_sch,
            soa_checks,
            module.name,
            target_nodes=[out_net] if out_net else None,
        )
        if render_svg
        else ""
    )
    status: Literal["PASS", "RISK_FOUND", "SIM_SKIPPED"] = (
        "RISK_FOUND" if any(r.severity in ("CRITICAL", "HIGH", "MEDIUM", "WARN") for r in risks) else "PASS"
    )

    return ModuleAuditResult(
        module=module,
        status=status,
        stimuli_used=stimuli_payload,
        dc_voltages=clean_dc,
        ac_metrics=ac_metrics,
        soa_checks=soa_checks,
        eva_corners=eva_corners,
        eva_max_drift_pct=eva_max_drift_pct,
        risks=risks,
        svg_topology=svg_str,
    )


def _load_project_and_pcb(project_path: Path) -> tuple[SchematicModel, PcbParasiticModel | None, str | None]:
    """Load schematic (.epro2/.eprj3/.esch2) and companion PCB model if present."""
    p = Path(project_path)
    if p.is_file() and p.suffix.lower() in {".epro2", ".epru"}:
        from qingpingdiao.eda.epro2_parser import parse_epro2_project

        sch, pcb_model = parse_epro2_project(p)
        return sch, pcb_model, p.as_posix() if pcb_model is not None else None

    if p.is_file() and p.suffix.lower() == ".esch2":
        sch = parse_esch2_sheet(p)
        return sch, None, None

    sch = parse_eprj3_project(p)
    pcb_path = find_project_pcb(p)
    pcb_model: PcbParasiticModel | None = None
    if pcb_path is not None and pcb_path.is_file():
        try:
            pcb_model = parse_epcb2(pcb_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("伴随 PCB 文件 %s 解析失败，已降级为仅原理图模式: %s", pcb_path, exc)
            pcb_model = None
    return sch, pcb_model, pcb_path.as_posix() if (pcb_path and pcb_model is not None) else None


def render_board_audit_html(report: BoardAuditReport) -> str:
    """Render a sleek, self-contained offline Chinese HTML Full-Board Audit Report."""
    esc = html.escape
    sev_colors = {
        "CRITICAL": ("#dc2626", "#fee2e2"),
        "HIGH": ("#ea580c", "#ffedd5"),
        "MEDIUM": ("#d97706", "#fef3c7"),
        "WARN": ("#ca8a04", "#fef9c3"),
        "INFO": ("#2563eb", "#dbeafe"),
        "PASS": ("#16a34a", "#dcfce7"),
    }
    sev_labels = {
        "CRITICAL": "致命 CRITICAL",
        "HIGH": "高危 HIGH",
        "MEDIUM": "中危 MEDIUM",
        "WARN": "告警 WARN",
        "INFO": "提示 INFO",
        "PASS": "通过 PASS",
    }
    cat_labels = {
        "opamp_stage": "运放放大/滤波级",
        "power_rail": "电源稳压轨",
        "voltage_divider": "分压/采样网络",
        "rc_filter": "RC 滤波/吸收级",
    }
    ac_labels = {
        "cutoff_hz": ("截止频率 fc", "Hz"),
        "peaking_db": ("增益尖峰", "dB"),
    }

    def _badge(sev: str) -> str:
        fg, bg = sev_colors.get(sev, ("#475569", "#f1f5f9"))
        lbl = sev_labels.get(sev, sev)
        return (
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            f'font-size:12px;font-weight:700;white-space:nowrap;color:{fg};background:{bg};">{esc(lbl)}</span>'
        )

    crit_n = report.risk_counts.get("CRITICAL", 0)
    high_n = report.risk_counts.get("HIGH", 0)
    med_n = report.risk_counts.get("MEDIUM", 0) + report.risk_counts.get("WARN", 0)
    sim_ok = sum(1 for m in report.modules if m.status != "SIM_SKIPPED")

    # Risk leaderboard rows
    risk_rows: list[str] = []
    if report.risks:
        for r in report.risks:
            cmd_html = f'<code class="cmd">{esc(r.action_command)}</code>' if r.action_command else "—"
            risk_rows.append(
                f"<tr>"
                f"<td>{_badge(r.severity)}</td>"
                f"<td><strong>{esc(r.title)}</strong><div class='sub'>{esc(r.module_name)} · {esc(r.code)}</div></td>"
                f"<td>{esc(r.measured_detail)}</td>"
                f"<td>{esc(r.root_cause)}</td>"
                f"<td>{cmd_html}</td>"
                f"</tr>"
            )
    else:
        risk_rows.append(
            f"<tr><td>{_badge('PASS')}</td><td colspan='4'>已仿真子模块与整板静态检查均未发现电气风险或 ERC 缺陷。</td></tr>"
        )

    # Module cards
    module_cards: list[str] = []
    for m_res in report.modules:
        mod = m_res.module
        status_badge = _badge("PASS" if m_res.status == "PASS" else ("INFO" if m_res.status == "SIM_SKIPPED" else "HIGH"))
        cat_zh = cat_labels.get(mod.category, mod.category)
        dc_items = "".join(
            f"<li><code>V({esc(k)})</code> = <strong>{v:.4g} V</strong></li>"
            for k, v in list(m_res.dc_voltages.items())[:10]
        )
        ac_items = "".join(
            f"<li>{esc(ac_labels[k][0])} (<code>{esc(k)}</code>) = <strong>{v:.4g} {ac_labels[k][1]}</strong></li>"
            if k in ac_labels
            else f"<li><code>{esc(k)}</code> = <strong>{v:.4g}</strong></li>"
            for k, v in m_res.ac_metrics.items()
        )
        soa_fail = sum(1 for s in m_res.soa_checks if s.status == "FAIL")
        soa_warn = sum(1 for s in m_res.soa_checks if s.status == "WARN")
        eva_str = (
            f"最大漂移 {m_res.eva_max_drift_pct:.2f}%（共 {len(m_res.eva_corners)} 组极限 Corner）"
            if m_res.eva_max_drift_pct is not None
            else "暂无"
        )
        svg_block = (
            f'<div class="svg-box">{m_res.svg_topology}</div>'
            if m_res.svg_topology
            else ""
        )
        skip_block = (
            f'<p class="warn-note">跳过仿真 (SIM_SKIPPED)：{esc(m_res.sim_skip_reason)}</p>'
            if m_res.status == "SIM_SKIPPED"
            else ""
        )
        module_cards.append(
            f"""
            <div class="card">
              <div class="card-head">
                <div>
                  <h3>{esc(mod.name)}</h3>
                  <div class="sub">{esc(mod.module_id)} · {esc(cat_zh)} · {mod.component_count} 个器件 · {mod.net_count} 条网络</div>
                </div>
                <div>{status_badge}</div>
              </div>
              <p>{esc(mod.summary)}</p>
              {skip_block}
              <div class="grid-2">
                <div>
                  <h4>真实 ngspice 直流工作点 (.op)</h4>
                  <ul class="kv">{dc_items or '<li>未记录到直流节点电压</li>'}</ul>
                </div>
                <div>
                  <h4>AC / SOA / EVA 综合校核</h4>
                  <ul class="kv">
                    {ac_items}
                    <li>SOA 降额校核：<strong>{len(m_res.soa_checks)} 项</strong>（不达标={soa_fail}，告警={soa_warn}）</li>
                    <li>EVA 最坏边界漂移：<strong>{esc(eva_str)}</strong></li>
                  </ul>
                </div>
              </div>
              {svg_block}
            </div>
            """
        )

    pcb_kpi = (
        f'<div class="kpi"><div class="kpi-val">{report.pcb_summary.track_count} / {report.pcb_summary.via_count}</div>'
        f'<div class="kpi-lbl">PCB 走线 / 过孔</div></div>'
        if report.pcb_summary
        else ""
    )

    mode_badge = (
        '<span class="mode-ro">只读安全体检（未修改原工程）</span>'
        if report.read_only
        else '<span class="mode-rw">已开启自动修复模式</span>'
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>清平调 · 全板主动体检报告 — {esc(report.project_name)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  h1 {{ margin:0 0 6px 0; font-size:26px; color:#f8fafc; }}
  h2 {{ margin:28px 0 12px 0; font-size:19px; color:#f8fafc; border-left:4px solid var(--accent); padding-left:10px; }}
  h3 {{ margin:0; font-size:16px; color:#f8fafc; }}
  h4 {{ margin:10px 0 6px 0; font-size:13px; letter-spacing:0.03em; color:var(--accent); }}
  .sub {{ font-size:12px; color:var(--muted); }}
  .mode-ro {{ background:#064e3b; color:#6ee7b7; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .mode-rw {{ background:#7c2d12; color:#fdba74; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:14px; margin-bottom:24px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi-val {{ font-size:24px; font-weight:800; color:#f8fafc; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:12px; overflow:hidden; }}
  th, td {{ padding:12px 14px; text-align:left; border-bottom:1px solid var(--border); vertical-align:top; font-size:13px; }}
  th {{ background:#0b1220; color:#cbd5e1; font-size:12px; letter-spacing:0.03em; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; font-size:12px; }}
  code.cmd {{ display:inline-block; word-break:break-all; color:#a7f3d0; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:16px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:8px; }}
  .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:16px; }}
  ul.kv {{ margin:0; padding-left:18px; font-size:13px; }}
  .svg-box {{ margin-top:14px; background:#0b1220; border:1px solid var(--border); border-radius:8px; padding:10px; overflow-x:auto; }}
  .warn-note {{ background:#1e3a8a; color:#bfdbfe; padding:8px 12px; border-radius:8px; font-size:13px; }}
  footer {{ margin-top:32px; padding-top:14px; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>清平调 · 全板主动体检报告</h1>
      <div class="sub">工程名称：<strong>{esc(report.project_name)}</strong> · 工程路径：<code>{esc(report.project_path)}</code></div>
    </div>
    <div>{mode_badge}</div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="kpi-val">{report.total_components}</div><div class="kpi-lbl">器件总数</div></div>
    <div class="kpi"><div class="kpi-val">{report.total_nets}</div><div class="kpi-lbl">电气网络</div></div>
    <div class="kpi"><div class="kpi-val">{len(report.modules)}（{sim_ok} 个仿真成功）</div><div class="kpi-lbl">自动识别功能模块</div></div>
    <div class="kpi"><div class="kpi-val" style="color:#f87171;">{crit_n}</div><div class="kpi-lbl">致命风险 (CRITICAL)</div></div>
    <div class="kpi"><div class="kpi-val" style="color:#fb923c;">{high_n}</div><div class="kpi-lbl">高危风险 (HIGH)</div></div>
    <div class="kpi"><div class="kpi-val" style="color:#facc15;">{med_n}</div><div class="kpi-lbl">中危 / 告警</div></div>
    {pcb_kpi}
  </section>

  <h2>1. 风险排行榜（按严重程度排序）</h2>
  <table>
    <thead>
      <tr>
        <th style="width:120px;">风险等级</th>
        <th style="width:240px;">风险项 / 所属模块</th>
        <th style="width:220px;">实测数据（ngspice）</th>
        <th>根因诊断</th>
        <th style="width:260px;">一键修复命令</th>
      </tr>
    </thead>
    <tbody>
      {''.join(risk_rows)}
    </tbody>
  </table>

  <h2>2. 自动识别的功能子模块（共 {len(report.modules)} 个）</h2>
  {''.join(module_cards) or '<div class="card"><p>当前工程未自动识别出独立的模拟/电源子电路模块。</p></div>'}

  <footer>
    由 清平调 (QingPingDiao) 离线生成 · 100% 真实嘉立创EDA工程解析 + ngspice-47 物理仿真（零预设/模拟结果）。
  </footer>
</div>
</body>
</html>
"""


def audit_board_project(
    project_path: Path,
    *,
    max_modules: int = 6,
    run_eva: bool = True,
    auto_fix: bool = False,
    total_time_budget_s: float | None = 25.0,
    html_out: Path | None = None,
    json_out: Path | None = None,
) -> BoardAuditReport:
    """Run zero-config Full-Board Proactive Audit on an .epro2, .eprj3, or .esch2 project.

    Defaults to strictly read-only (``auto_fix=False``). All electrical findings are backed
    by real schematic parsing and real ``ngspice`` simulations.
    """
    target = Path(project_path)
    schematic, pcb_model, pcb_file_str = _load_project_and_pcb(target)

    pcb_summary: PcbAuditSummary | None = None
    if pcb_model is not None and pcb_file_str is not None:
        pcb_summary = PcbAuditSummary(
            pcb_file=pcb_file_str,
            pcb_name=pcb_model.pcb_name,
            track_count=pcb_model.track_count,
            via_count=pcb_model.via_count,
            net_count=len(pcb_model.nets),
        )

    notes: list[str] = []
    all_risks: list[AuditRisk] = _convert_static_and_topology_risks(schematic, target)
    discovered = discover_functional_modules(schematic, max_modules=max_modules)

    runner = NgspiceRunner()
    module_results: list[ModuleAuditResult] = []
    audit_start = time.monotonic()
    eva_degraded = False
    for idx, mod in enumerate(discovered):
        elapsed = time.monotonic() - audit_start
        remaining = (total_time_budget_s - elapsed) if total_time_budget_s is not None else None
        if remaining is not None and remaining <= 0.5 and idx > 0:
            notes.append(
                f"已达到整板体检总耗时预算（{total_time_budget_s:g}s），提前跳过剩余 "
                f"{len(discovered) - idx} 个低优先级模块以确保响应速度。"
            )
            break
        mod_run_eva = run_eva
        mod_eva_budget = 8.0
        if remaining is not None and mod_run_eva:
            if remaining < 4.0:
                mod_run_eva = False
                if not eva_degraded:
                    notes.append(
                        f"剩余总耗时预算不足（{remaining:.1f}s < 4s），后续模块自动降级跳过 EVA 极值扰动。"
                    )
                    eva_degraded = True
            else:
                mod_eva_budget = min(8.0, max(2.0, remaining * 0.45))

        m_res = _audit_single_module(
            schematic,
            mod,
            target,
            runner,
            run_eva=mod_run_eva,
            render_svg=(idx < 4),
            eva_time_budget_s=mod_eva_budget,
        )
        module_results.append(m_res)
        all_risks.extend(m_res.risks)

    # Sort risks by severity rank then module_id
    all_risks.sort(key=lambda r: (_SEVERITY_RANK.get(r.severity, 99), r.module_id, r.code))

    risk_counts: dict[str, int] = {
        sev: sum(1 for r in all_risks if r.severity == sev)
        for sev in ("CRITICAL", "HIGH", "MEDIUM", "WARN", "INFO", "PASS")
    }

    auto_fix_applied = False
    if auto_fix:
        has_critical = risk_counts.get("CRITICAL", 0) > 0
        if has_critical:
            notes.append(
                "已拒绝自动修复（refused）：检测到致命（CRITICAL）静态 ERC 或 SOA 过载隐患，请先人工核查并排除严重连线/耐压故障。"
            )
        else:
            notes.append(
                "已请求自动修复：请使用报告中生成的 `qpd tune --apply` 命令执行定向 ECO 参数写回。"
            )

    report = BoardAuditReport(
        project_name=schematic.project_name or target.stem,
        project_path=target.as_posix(),
        read_only=not auto_fix_applied,
        auto_fix_applied=auto_fix_applied,
        total_components=len(schematic.components),
        total_nets=len(schematic.nets),
        total_sheets=len(schematic.sheets),
        static_issue_count=len(schematic.issues),
        pcb_summary=pcb_summary,
        modules=module_results,
        risks=all_risks,
        risk_counts=risk_counts,
        notes=notes,
    )

    if html_out is not None:
        html_path = Path(html_out)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_board_audit_html(report), encoding="utf-8")
        report.html_path = html_path.as_posix()

    if json_out is not None:
        json_path = Path(json_out)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        report.json_path = json_path.as_posix()

    return report


__all__ = [
    "AuditRisk",
    "BoardAuditReport",
    "DiscoveredModule",
    "ModuleAuditResult",
    "ModuleCategory",
    "PcbAuditSummary",
    "RiskSeverity",
    "audit_board_project",
    "discover_functional_modules",
    "render_board_audit_html",
]
