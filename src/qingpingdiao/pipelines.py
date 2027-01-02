"""Shared high-level analysis pipeline helpers used by CLI, MCP server, and .eext bridge."""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from qingpingdiao.eda.epcb2_parser import PcbParasiticModel, find_project_pcb, parse_epcb2
from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

if TYPE_CHECKING:
    from qingpingdiao.analysis.schemas import SensitivityItem
    from qingpingdiao.spice.runner import NgspiceRunner
    from qingpingdiao.spice.schemas import ModelResolutionReport, SimulationResult

logger = logging.getLogger(__name__)

_NEG_RAIL_SIGN_RE = re.compile(
    r"(?:^|(?<![A-Z0-9]))-\s*\d|"
    r"(?:\d+(?:\.\d+)?V\d*|V)-(?:$|[_\s])|"
    r"(?:^|[_\-\+\s])(?:VEE|AVEE|DVEE|VNEG|NEG|MINUS)(?:$|[_\-\+\s\d])|"
    r"(?:^|[_\s])N(?:\d+(?:\.\d+)?V|\dV\d)(?:$|[_\s])",
    re.IGNORECASE,
)

_RAIL_XVY_RE = re.compile(r"(?<![0-9])(\d{1,2})V(\d)(?![0-9])")
_RAIL_NUM_V_RE = re.compile(r"(?<![0-9.])(\d{1,2}(?:\.\d+)?)V(?:[AD])?(?=$|[_\-\+\s])")
_RAIL_PREFIX_V_RE = re.compile(
    r"(?:^|[_\-\+\s])(?:VEE|AVEE|V|N)(\d{1,2}(?:\.\d+)?)(?=$|[_\-\+\s])"
)
_RAIL_SIGNED_NUM_RE = re.compile(r"(?<![0-9.])[+-](\d{1,2}(?:\.\d+)?)(?=$|[_\s])")
_KNOWN_PREFIX_VOLTAGES = frozenset(
    {1.0, 1.2, 1.5, 1.8, 2.5, 3.3, 4.0, 5.0, 8.0, 9.0, 12.0, 15.0, 18.0, 24.0, 36.0, 48.0}
)


def infer_rail_voltage(net_name: str) -> float:
    """Infer a realistic nominal DC supply voltage (V) from a power net name.

    Supports standard positive rails (1.2V, 1.8V, 2.5V, 3.3V, 4V, 5V, 8V, 9V,
    12V, 15V, 24V, 48V, etc.) and negative rails (``5V-``, ``-5V``, ``-12V``,
    ``VEE_15V``, ``AVEE``, ``N12V``, etc.).
    """
    upper = net_name.strip().upper()
    if not upper:
        return 5.0

    is_negative = bool(_NEG_RAIL_SIGN_RE.search(upper))
    magnitude: float | None = None

    m_xvy = _RAIL_XVY_RE.search(upper)
    if m_xvy:
        val = float(f"{m_xvy.group(1)}.{m_xvy.group(2)}")
        if 0.5 <= val <= 60.0:
            magnitude = val

    if magnitude is None:
        m_v = _RAIL_NUM_V_RE.search(upper)
        if m_v:
            val = float(m_v.group(1))
            if 0.5 <= val <= 60.0:
                magnitude = val

    if magnitude is None:
        m_pref = _RAIL_PREFIX_V_RE.search(upper)
        if m_pref:
            val = float(m_pref.group(1))
            if val in _KNOWN_PREFIX_VOLTAGES:
                magnitude = val

    if magnitude is None:
        m_signed = _RAIL_SIGNED_NUM_RE.search(upper)
        if m_signed:
            val = float(m_signed.group(1))
            if 0.5 <= val <= 60.0:
                magnitude = val

    if magnitude is None:
        magnitude = 5.0

    return -magnitude if is_negative else magnitude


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


def build_report_netlist_cir(
    schematic: SchematicModel,
    request: SimulationRequest,
    *,
    resolved: ModelResolutionReport | None = None,
    module_name: str | None = None,
    param_overrides: dict[str, str] | None = None,
    runner: NgspiceRunner | None = None,
) -> str:
    """Build a clean standalone SPICE ``.cir`` string for diagnostic reports without raising."""
    from qingpingdiao.spice.runner import export_subcircuit_cir

    try:
        return export_subcircuit_cir(
            schematic,
            analysis_type=request.sim_type,
            resolved=resolved,
            stimuli=list(request.stimuli) if request.stimuli else None,
            target_nodes=list(request.probe_nodes) if request.probe_nodes else None,
            module_name=module_name or schematic.project_name or None,
            param_overrides=param_overrides or None,
            include_parasitics=request.include_parasitics,
            ac_points_per_dec=request.ac_points_per_dec,
            ac_fstart=request.ac_fstart,
            ac_fstop=request.ac_fstop,
            tran_step=request.tran_step,
            tran_stop=request.tran_stop,
            runner=runner,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Standalone .cir export skipped for report: %s", exc)
        return ""


def _grids_close(xa: Sequence[float], xb: Sequence[float]) -> bool:
    if len(xa) != len(xb):
        return False
    return all(
        abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))
        for a, b in zip(xa, xb, strict=True)
    )


def _is_monotonic_non_decreasing(xs: Sequence[float]) -> bool:
    return all(xs[i] <= xs[i + 1] for i in range(len(xs) - 1))


def align_eva_waveforms_to_x(
    eva_x: Sequence[float],
    eva_waveforms: dict[str, dict[str, list[float]]],
    reference_x: Sequence[float] | None,
) -> tuple[list[float], dict[str, dict[str, list[float]]]]:
    """Align captured EVA waveforms onto ``reference_x`` so Canvas2D x-axis stays consistent."""
    ref_list = [float(x) for x in (reference_x or ())]
    eva_x_list = [float(x) for x in eva_x]
    if not eva_x_list or not eva_waveforms:
        return ref_list, {}
    if not ref_list:
        return eva_x_list, eva_waveforms
    if _grids_close(eva_x_list, ref_list):
        return ref_list, eva_waveforms
    if (
        len(eva_x_list) >= 2
        and len(ref_list) >= 2
        and _is_monotonic_non_decreasing(eva_x_list)
        and _is_monotonic_non_decreasing(ref_list)
    ):
        src_x = np.asarray(eva_x_list, dtype=float)
        dst_x = np.asarray(ref_list, dtype=float)
        resampled: dict[str, dict[str, list[float]]] = {}
        for corner, curves in eva_waveforms.items():
            aligned_curves: dict[str, list[float]] = {}
            for key, vals in curves.items():
                n = min(len(eva_x_list), len(vals))
                if n < 2:
                    continue
                interp_vals = np.interp(dst_x, src_x[:n], np.asarray(vals[:n], dtype=float))
                aligned_curves[key] = [float(v) for v in interp_vals]
            if aligned_curves:
                resampled[corner] = aligned_curves
        if len(resampled) >= 2:
            return ref_list, resampled
    if len(eva_x_list) == len(ref_list):
        return ref_list, eva_waveforms
    return ref_list, {}


def capture_report_eva_waveforms(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    request: SimulationRequest,
    runner: NgspiceRunner,
    *,
    sensitivity: Sequence[SensitivityItem] | None,
    target_nodes: list[str] | None = None,
    param_overrides: dict[str, str] | None = None,
    base_sim: SimulationResult | None = None,
    reference_x: Sequence[float] | None = None,
) -> tuple[list[float], dict[str, dict[str, list[float]]]]:
    """Capture aligned EVA envelope waveforms for AC/TRAN reports with safe fallback."""
    ref_list = [float(x) for x in (reference_x or ())]
    if not sensitivity or request.sim_type not in ("ac", "tran"):
        return ref_list, {}

    from qingpingdiao.analysis.root_cause import capture_eva_waveforms

    try:
        eva_x, eva_waves = capture_eva_waveforms(
            schematic,
            resolved,
            request,
            runner,
            sensitivity=list(sensitivity),
            target_nodes=target_nodes,
            param_overrides=param_overrides or None,
            base_sim=base_sim,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("EVA waveform capture skipped for report: %s", exc)
        return ref_list, {}

    return align_eva_waveforms_to_x(eva_x, eva_waves, ref_list)
