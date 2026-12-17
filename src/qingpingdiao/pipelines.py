"""Shared high-level analysis pipeline helpers used by CLI, MCP server, and .eext bridge."""
from __future__ import annotations

from pathlib import Path

from qingpingdiao.eda.epcb2_parser import PcbParasiticModel, find_project_pcb, parse_epcb2
from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec


def infer_rail_voltage(net_name: str) -> float:
    """Infer a realistic nominal DC supply voltage (V) from a power net name."""
    upper = net_name.strip().upper()
    if any(tok in upper for tok in ("24V", "V24", "+24")):
        return 24.0
    if any(tok in upper for tok in ("12V", "V12", "+12")):
        return 12.0
    if any(tok in upper for tok in ("9V", "V9", "+9")):
        return 9.0
    if any(tok in upper for tok in ("3V3", "3.3V", "+3.3", "VDD_3V3", "V3V3")):
        return 3.3
    if any(tok in upper for tok in ("1V8", "1.8V", "+1.8")):
        return 1.8
    return 5.0


def load_optional_pcb(target_path: Path) -> PcbParasiticModel | None:
    """Load companion PCB parasitic model for ``.epro2`` / ``.eprj3`` if available."""
    try:
        if target_path.is_file() and target_path.suffix.lower() in {".epro2", ".epru"}:
            return parse_epcb2(target_path)
        pcb_file = find_project_pcb(target_path)
        if pcb_file is not None and pcb_file.is_file():
            return parse_epcb2(pcb_file)
    except (OSError, ValueError):
        return None
    return None


def pick_primary_pdn_rail(model: SchematicModel) -> str:
    """Auto-select the primary power rail for PDN impedance analysis."""
    gnd_nets = {name for name, net in model.nets.items() if net.is_ground or net.spice_node == "0"}
    cap_counts: dict[str, int] = {}
    for comp in model.components:
        des = comp.designator.strip().upper()
        if not des.startswith("C") or des.startswith(("CN", "CON", "CONN")):
            continue
        pin_nets = [p.net_name for p in comp.pins if p.connected and p.net_name]
        if not any(n in gnd_nets for n in pin_nets):
            continue
        for n in pin_nets:
            if n not in gnd_nets:
                cap_counts[n] = cap_counts.get(n, 0) + 1

    def _rail_priority(net_name: str) -> tuple[int, int, int, str]:
        net_obj = model.nets.get(net_name)
        is_pwr = 1 if (net_obj and net_obj.is_power) else 0
        upper = net_name.upper()
        preferred = (
            1
            if any(tok in upper for tok in ("3V3", "VDD", "VCC", "5V", "VBUS", "12V", "24V", "VOUT"))
            else 0
        )
        return (cap_counts.get(net_name, 0), is_pwr, preferred, net_name)

    non_gnd = [
        name for name, net in model.nets.items() if not net.is_ground and net.spice_node != "0"
    ]
    if not non_gnd:
        return "VCC"
    non_gnd.sort(key=_rail_priority, reverse=True)
    return non_gnd[0]


def build_multidomain_op_request(model: SchematicModel) -> SimulationRequest:
    """Build a DC ``.op`` simulation request with realistic primary supply excitation."""
    supply_candidates: list[tuple[int, str, str]] = []
    for net_name, net_obj in model.nets.items():
        if net_obj.is_ground or net_obj.spice_node == "0":
            continue
        upper = net_name.upper()
        if upper in ("VBUS", "V12_IN", "VIN_12V", "VIN", "12V", "24V", "+12V", "+24V"):
            supply_candidates.append((3, net_name, net_obj.spice_node))
        elif net_obj.is_power or upper in (
            "VCC",
            "VDD",
            "5V",
            "+5V",
            "VCC_5V",
            "3V3",
            "+3V3",
            "VDD_3V3",
        ):
            supply_candidates.append((2, net_name, net_obj.spice_node))

    if supply_candidates:
        supply_candidates.sort(key=lambda item: (-item[0], item[1]))
        _, rail_name, spice_node = supply_candidates[0]
        dc_v = infer_rail_voltage(rail_name)
        return SimulationRequest(
            sim_type="op",
            stimuli=[
                StimulusSpec(
                    name="VSUP_MD",
                    node_pos=spice_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": dc_v},
                )
            ],
            probe_nodes=[],
        )

    for net_obj in model.nets.values():
        if not net_obj.is_ground and net_obj.spice_node != "0":
            return SimulationRequest(
                sim_type="op",
                stimuli=[
                    StimulusSpec(
                        name="V1",
                        node_pos=net_obj.spice_node,
                        node_neg="0",
                        kind="dc",
                        params={"dc": 3.3},
                    )
                ],
                probe_nodes=[],
            )
    return SimulationRequest(sim_type="op", stimuli=[], probe_nodes=[])
