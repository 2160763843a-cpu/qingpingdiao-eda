"""Root-cause diagnosis: passive parameter sensitivity ranking and worst-corner hunting."""
from __future__ import annotations

import math
import random

from qingpingdiao.analysis.metrics import evaluate_targets
from qingpingdiao.analysis.schemas import (
    CornerResult,
    MetricTarget,
    SensitivityItem,
)
from qingpingdiao.eda.eprj3_parser import format_spice_value, parse_engineering_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
)

_PASSIVE_PREFIXES = frozenset({"R", "C", "L"})
_GROUND_NET_NAMES = frozenset({"0", "gnd", "agnd", "dgnd", "pgnd", "vss", "earth"})
_LOAD_DESIGNATOR_EXACT = frozenset({"R_LOAD", "RLOAD", "RL"})
_OUTPUT_NET_PREFIXES = ("vout", "vreg", "vfilt", "v_out", "vload")


def _detect_load_resistors(
    schematic: SchematicModel,
    resolved_prefix: dict[str, str],
) -> list[tuple[str, float]]:
    """Detect load resistor(s) for Load_Light / Load_Heavy boundary corner sweeps.

    Prefers explicit load designators (``R_LOAD``, ``RL``, ``RLOAD``); if none exist,
    falls back to resistors connected directly between an output/regulator rail
    (``VOUT``/``VREG``/``VFILT``) and ``GND``.
    """
    explicit: list[tuple[str, float]] = []
    rail_to_gnd: list[tuple[str, float]] = []

    for comp in schematic.components:
        if _passive_prefix(comp, resolved_prefix) != "R":
            continue
        nom = _component_nominal_value(comp)
        if nom is None:
            continue
        des_up = comp.designator.strip().upper()
        if des_up in _LOAD_DESIGNATOR_EXACT or des_up.startswith(("R_LOAD", "RLOAD")):
            explicit.append((comp.designator, nom))
            continue

        nets_low = [n.lower() for n in _component_nets(comp)]
        if len(nets_low) == 2:
            has_gnd = any(n in _GROUND_NET_NAMES for n in nets_low)
            has_out = any(
                n == "out" or n.startswith(_OUTPUT_NET_PREFIXES) for n in nets_low
            )
            if has_gnd and has_out:
                rail_to_gnd.append((comp.designator, nom))

    return explicit if explicit else rail_to_gnd


def _passive_prefix(comp: SchematicComponent, resolved_map: dict[str, str]) -> str | None:
    """Return 'R', 'C', or 'L' if ``comp`` is a perturbable passive component, else None."""
    prefix = resolved_map.get(comp.designator.upper(), "")
    if prefix and prefix[0].upper() in _PASSIVE_PREFIXES:
        return prefix[0].upper()
    for ch in comp.designator.strip():
        if ch.isalpha():
            up = ch.upper()
            return up if up in _PASSIVE_PREFIXES else None
    return None


def _component_nominal_value(comp: SchematicComponent) -> float | None:
    """Resolve the numeric nominal value of a passive component."""
    if comp.numeric_value is not None and comp.numeric_value > 0:
        return float(comp.numeric_value)
    if comp.value:
        parsed = parse_engineering_value(comp.value)
        if parsed is not None and parsed > 0:
            return float(parsed)
    return None


def _component_nets(comp: SchematicComponent) -> list[str]:
    """Return unique connected net names for a component in pin order."""
    seen: set[str] = set()
    nets: list[str] = []
    for pin in comp.pins:
        name = (pin.net_name or pin.spice_node).strip()
        if name and name not in seen:
            seen.add(name)
            nets.append(name)
    return nets


def rank_sensitivity(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    base_request: SimulationRequest,
    metric_target: MetricTarget,
    runner: NgspiceRunner,
    perturb_pct: float = 5.0,
) -> list[SensitivityItem]:
    """Perturb each passive R/C/L by ±``perturb_pct``% and rank by ``abs(impact_delta)``."""
    base_sim = runner.run_schematic(schematic, resolved, base_request)
    base_evals = evaluate_targets(base_sim, [metric_target])
    if not base_evals or math.isnan(base_evals[0].measured):
        return []
    base_val = base_evals[0].measured

    resolved_prefix = {
        m.designator.upper(): m.spice_prefix
        for m in resolved.models
        if m.confidence == "passive_native"
    }
    frac = max(1e-4, abs(float(perturb_pct)) / 100.0)
    items: list[SensitivityItem] = []

    for comp in schematic.components:
        if _passive_prefix(comp, resolved_prefix) is None:
            continue
        nom = _component_nominal_value(comp)
        if nom is None:
            continue

        plus_val = nom * (1.0 + frac)
        minus_val = max(nom * (1.0 - frac), 1e-18)

        sim_plus = runner.run_schematic(
            schematic,
            resolved,
            base_request,
            param_overrides={comp.designator: format_spice_value(plus_val)},
        )
        sim_minus = runner.run_schematic(
            schematic,
            resolved,
            base_request,
            param_overrides={comp.designator: format_spice_value(minus_val)},
        )

        eval_plus = evaluate_targets(sim_plus, [metric_target])
        eval_minus = evaluate_targets(sim_minus, [metric_target])
        m_plus = eval_plus[0].measured if eval_plus else float("nan")
        m_minus = eval_minus[0].measured if eval_minus else float("nan")

        if not math.isnan(m_plus) and not math.isnan(m_minus):
            # Central-difference metric change for a +perturb_pct% shift
            impact_delta = (m_plus - m_minus) / 2.0
        elif not math.isnan(m_plus):
            impact_delta = m_plus - base_val
        elif not math.isnan(m_minus):
            impact_delta = base_val - m_minus
        else:
            continue

        sensitivity_pct = (
            (impact_delta / abs(base_val)) * 100.0 if abs(base_val) > 1e-12 else 0.0
        )

        items.append(
            SensitivityItem(
                designator=comp.designator,
                nominal_value=comp.value or format_spice_value(nom),
                metric_name=metric_target.name,
                sensitivity_pct=round(sensitivity_pct, 4),
                impact_delta=round(impact_delta, 6),
                net_nodes=_component_nets(comp),
            )
        )

    items.sort(key=lambda item: abs(item.impact_delta), reverse=True)
    return items


def _corner_sort_key(corner: CornerResult) -> tuple[int, float]:
    """Sort failing corners first, then by largest worst-case relative error."""
    worst_err = 0.0
    for m in corner.metrics:
        if math.isnan(m.measured):
            worst_err = max(worst_err, 1e9)
        elif m.error_pct is not None:
            worst_err = max(worst_err, abs(m.error_pct))
    return (0 if not corner.passed else 1, -worst_err)


def hunt_worst_corners(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    base_request: SimulationRequest,
    targets: list[MetricTarget],
    runner: NgspiceRunner,
) -> list[CornerResult]:
    """Evaluate temperature and/or Monte Carlo corners and sort failing corners first."""
    results: list[CornerResult] = []
    resolved_prefix = {
        m.designator.upper(): m.spice_prefix
        for m in resolved.models
        if m.confidence == "passive_native"
    }
    passives: list[tuple[str, float]] = []
    for comp in schematic.components:
        if _passive_prefix(comp, resolved_prefix) is not None:
            nom = _component_nominal_value(comp)
            if nom is not None:
                passives.append((comp.designator, nom))

    def _run_corner(
        corner_name: str,
        params: dict[str, str | float],
        *,
        temp_c: float | None = None,
        overrides: dict[str, str] | None = None,
    ) -> CornerResult:
        sub_req = base_request.model_copy(
            update={
                "sim_type": (
                    base_request.sim_type
                    if base_request.sim_type not in ("temp_sweep", "monte_carlo")
                    else (
                        "ac"
                        if any(s.kind == "ac" for s in base_request.stimuli)
                        else (
                            "tran"
                            if any(
                                s.kind in {"pulse", "pwl", "sine", "load_step"}
                                for s in base_request.stimuli
                            )
                            else "op"
                        )
                    )
                ),
                "temperatures": [temp_c] if temp_c is not None else base_request.temperatures,
            }
        )
        netlist = runner.build_netlist(
            schematic,
            resolved,
            sub_req,
            param_overrides=overrides,
            temperature_c=temp_c,
        )
        sim_res = runner.run_netlist(netlist, sub_req)
        evals = evaluate_targets(sim_res, targets)
        passed = sim_res.ok and all(e.passed for e in evals)
        return CornerResult(
            corner_name=corner_name,
            params=params,
            metrics=evals,
            passed=passed,
        )

    if base_request.sim_type == "monte_carlo":
        rng = random.Random(base_request.mc_seed)
        sigma = base_request.mc_tolerance / 3.0 if base_request.mc_tolerance > 0 else 0.0
        for run_idx in range(base_request.mc_runs):
            overrides: dict[str, str] = {}
            params: dict[str, str | float] = {}
            for des, nom in passives:
                factor = max(0.01, 1.0 + rng.gauss(0.0, sigma))
                val_str = format_spice_value(nom * factor)
                overrides[des] = val_str
                params[des] = val_str
            results.append(_run_corner(f"mc_{run_idx:03d}", params, overrides=overrides))
    elif base_request.sim_type == "temp_sweep":
        temps = (
            list(base_request.temperatures)
            if len(base_request.temperatures) > 1
            else [-40.0, 25.0, 85.0]
        )
        for temp in temps:
            results.append(
                _run_corner(f"T={temp:g}C", {"temp_c": temp}, temp_c=temp)
            )
    else:
        # Evaluate temperature corners plus passive tolerance extremes
        temps = (
            list(base_request.temperatures)
            if len(base_request.temperatures) > 1
            else [-40.0, 25.0, 85.0]
        )
        for temp in temps:
            results.append(
                _run_corner(f"T={temp:g}C", {"temp_c": temp}, temp_c=temp)
            )

        tol = base_request.mc_tolerance if base_request.mc_tolerance > 0 else 0.05
        if passives:
            for label, scale in (("tol_min", 1.0 - tol), ("tol_max", 1.0 + tol)):
                overrides = {
                    des: format_spice_value(max(nom * scale, 1e-18))
                    for des, nom in passives
                }
                params: dict[str, str | float] = {"scale": round(scale, 4), **overrides}
                results.append(_run_corner(label, params, overrides=overrides))

        load_resistors = _detect_load_resistors(schematic, resolved_prefix)
        if load_resistors:
            for label, scale in (("Load_Light", 2.0), ("Load_Heavy", 0.5)):
                overrides = {
                    des: format_spice_value(max(nom * scale, 1e-18))
                    for des, nom in load_resistors
                }
                params = {"load_scale": scale, **overrides}
                results.append(_run_corner(label, params, overrides=overrides))

    results.sort(key=_corner_sort_key)
    return results
