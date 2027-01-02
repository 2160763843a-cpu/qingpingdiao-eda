"""Root-cause diagnosis: passive parameter sensitivity ranking and worst-corner hunting."""
from __future__ import annotations

import logging
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np

from qingpingdiao.analysis.metrics import _node_variants, evaluate_targets
from qingpingdiao.analysis.schemas import (
    CornerResult,
    MetricTarget,
    MonteCarloYieldReport,
    SensitivityItem,
)
from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES
from qingpingdiao.eda.eprj3_parser import format_spice_value, parse_engineering_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
)

_PASSIVE_PREFIXES = frozenset({"R", "C", "L"})
_GROUND_NET_NAMES = frozenset({"0", "gnd", "agnd", "dgnd", "pgnd", "vss", "earth"})
_LOAD_DESIGNATOR_EXACT = frozenset({"R_LOAD", "RLOAD", "RL"})
_OUTPUT_NET_PREFIXES = ("vout", "vreg", "vfilt", "v_out", "vload")

logger = logging.getLogger(__name__)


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
    des_up = comp.designator.strip().upper()
    if des_up.startswith(("LED", "USB", "SW", "CONN", "CON", "CN", "TP", "KEY", "BTN")):
        return None
    if des_up in resolved_map:
        prefix = resolved_map[des_up]
        return prefix[0].upper() if (prefix and prefix[0].upper() in _PASSIVE_PREFIXES) else None
    for ch in des_up:
        if ch.isalpha():
            return ch if ch in _PASSIVE_PREFIXES else None
    return None


def _component_nominal_value(
    comp: SchematicComponent,
    resolved_model_name: str | None = None,
    *,
    passive_kind: str | None = None,
) -> float | None:
    """Resolve the numeric nominal value of a passive component."""
    if comp.numeric_value is not None and comp.numeric_value > 0:
        return float(comp.numeric_value)
    for raw in (comp.value, resolved_model_name or ""):
        if raw:
            try:
                parsed = parse_engineering_value(raw)
            except ValueError:
                continue
            if parsed is not None and parsed > 0:
                return float(parsed)
    if comp.value and comp.value.strip().upper() in DNP_COMPONENT_VALUES:
        return None
    # Strictly avoid fabricating silent default values (e.g. 10k) for unparsed passives.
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
    *,
    max_params: int | None = None,
    time_budget_s: float | None = None,
    base_sim: SimulationResult | None = None,
    max_workers: int = 1,
) -> list[SensitivityItem]:
    """Perturb passive R/C/L by ±``perturb_pct``% and rank by ``abs(impact_delta)``.

    When ``max_params`` or ``time_budget_s`` is provided, candidates connected directly
    to ``metric_target.node`` are prioritized so large boards stay fast and responsive.
    Pass ``base_sim`` to reuse a precomputed nominal simulation when available.
    """
    t_start = time.monotonic()
    effective_base = base_sim if base_sim is not None else runner.run_schematic(schematic, resolved, base_request)
    base_evals = evaluate_targets(effective_base, [metric_target])
    if not base_evals or math.isnan(base_evals[0].measured):
        return []
    base_val = base_evals[0].measured

    resolved_prefix = {
        m.designator.upper(): m.spice_prefix
        for m in resolved.models
        if m.confidence == "passive_native" and m.part_type in {"resistor", "capacitor", "inductor"}
    }
    resolved_model_names = {
        m.designator.upper(): m.model_name
        for m in resolved.models
        if m.confidence == "passive_native"
    }
    frac = max(1e-4, abs(float(perturb_pct)) / 100.0)
    target_node_low = (metric_target.node or "").strip().lower()

    candidates: list[tuple[int, SchematicComponent, float]] = []
    for comp in schematic.components:
        pkind = _passive_prefix(comp, resolved_prefix)
        if pkind is None:
            continue
        nom = _component_nominal_value(
            comp,
            resolved_model_names.get(comp.designator.upper()),
            passive_kind=pkind,
        )
        if nom is None:
            continue
        comp_nets_low = {n.lower() for n in _component_nets(comp)}
        touches_target = 0 if (target_node_low and target_node_low in comp_nets_low) else 1
        kind_prio = 0 if pkind == "R" else (1 if pkind == "C" else 2)
        candidates.append((touches_target * 10 + kind_prio, comp, nom))

    if max_params is not None and len(candidates) > max_params:
        candidates.sort(key=lambda row: (row[0], row[1].designator))
        candidates = candidates[: max(1, int(max_params))]

    items: list[SensitivityItem] = []

    def _eval_one(comp: SchematicComponent, nom: float) -> SensitivityItem | None:
        if time_budget_s is not None and (time.monotonic() - t_start) >= time_budget_s:
            return None
        plus_val = nom * (1.0 + frac)
        minus_val = max(nom * (1.0 - frac), 1e-18)

        sim_plus = runner.run_schematic(
            schematic,
            resolved,
            base_request,
            param_overrides={comp.designator: format_spice_value(plus_val)},
        )
        if time_budget_s is not None and (time.monotonic() - t_start) >= time_budget_s:
            sim_minus = SimulationResult(ok=False, sim_type=base_request.sim_type)
        else:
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
            impact_delta = (m_plus - m_minus) / 2.0
        elif not math.isnan(m_plus):
            impact_delta = m_plus - base_val
        elif not math.isnan(m_minus):
            impact_delta = base_val - m_minus
        else:
            return None

        denom = (
            abs(base_val)
            if abs(base_val) >= 0.05
            else max(abs(metric_target.target_value), 1.0)
        )
        sensitivity_pct = (impact_delta / denom) * 100.0
        return SensitivityItem(
            designator=comp.designator,
            nominal_value=comp.value or format_spice_value(nom),
            metric_name=metric_target.name,
            sensitivity_pct=round(sensitivity_pct, 4),
            impact_delta=round(impact_delta, 6),
            net_nodes=_component_nets(comp),
        )

    workers = max(1, int(max_workers))
    if workers > 1 and len(candidates) > 1:
        with ThreadPoolExecutor(max_workers=min(workers, len(candidates))) as pool:
            futs = [pool.submit(_eval_one, comp, nom) for _, comp, nom in candidates]
            for fut in as_completed(futs):
                res_item = fut.result()
                if res_item is not None:
                    items.append(res_item)
                if time_budget_s is not None and (time.monotonic() - t_start) >= time_budget_s:
                    for pending in futs:
                        pending.cancel()
                    break
    else:
        for _, comp, nom in candidates:
            if time_budget_s is not None and (time.monotonic() - t_start) >= time_budget_s:
                break
            res_item = _eval_one(comp, nom)
            if res_item is not None:
                items.append(res_item)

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


def _collect_passive_nominals(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    param_overrides: dict[str, str] | None = None,
) -> tuple[list[tuple[str, float]], dict[str, str]]:
    """Collect perturbable passive ``(designator, nominal_value)`` pairs and resolved prefixes."""
    base_ov = {k.upper(): v for k, v in (param_overrides or {}).items()}
    resolved_prefix = {
        m.designator.upper(): m.spice_prefix
        for m in resolved.models
        if m.confidence == "passive_native" and m.part_type in {"resistor", "capacitor", "inductor"}
    }
    resolved_model_names = {
        m.designator.upper(): m.model_name
        for m in resolved.models
        if m.confidence == "passive_native"
    }
    passives: list[tuple[str, float]] = []
    for comp in schematic.components:
        pkind = _passive_prefix(comp, resolved_prefix)
        if pkind is None:
            continue
        ov_raw = base_ov.get(comp.designator.upper())
        nom: float | None = None
        if ov_raw:
            try:
                nom = parse_engineering_value(ov_raw)
            except ValueError:
                nom = None
        if nom is None:
            nom = _component_nominal_value(
                comp,
                resolved_model_names.get(comp.designator.upper()),
                passive_kind=pkind,
            )
        if nom is not None:
            passives.append((comp.designator, nom))
    return passives, resolved_prefix


def _build_eva_corner_overrides(
    passives: list[tuple[str, float]],
    *,
    sensitivity: list[SensitivityItem] | None = None,
    tol: float = 0.05,
    max_top: int = 6,
    fallback_uniform: bool = False,
) -> dict[str, dict[str, str]]:
    """Build ``EVA_Worst_Low`` and ``EVA_Worst_High`` parameter override dicts.

    When non-zero ``sensitivity`` items are provided, opposite-sign sensitivities are pushed
    in opposing directions so resistor ratios (e.g. Rf/Rin) do not cancel out. Resistors use
    ``min(tol, 0.01)`` to reflect realistic 1% precision SMD tolerance.
    """
    eff_tol = tol if tol > 0 else 0.05
    passive_map_up = {des.upper(): (des, nom) for des, nom in passives}
    sens_nonzero = [s for s in (sensitivity or []) if abs(s.impact_delta) > 1e-9]

    eva_corners: dict[str, dict[str, str]] = {}
    if sens_nonzero:
        top_sens = sens_nonzero[: max(1, int(max_top))]
        for label, direction in (("EVA_Worst_Low", -1.0), ("EVA_Worst_High", 1.0)):
            eva_ov: dict[str, str] = {}
            for s in top_sens:
                entry = passive_map_up.get(s.designator.strip().upper())
                if entry is None:
                    continue
                des, nom = entry
                sign = 1.0 if s.impact_delta >= 0 else -1.0
                # Use 1% resistor tolerance for realistic precision SMD EVA
                step = min(eff_tol, 0.01) if des.upper().startswith("R") else eff_tol
                scale = 1.0 + direction * sign * step
                eva_ov[des] = format_spice_value(max(nom * scale, 1e-18))
            if eva_ov:
                eva_corners[label] = eva_ov
        if eva_corners:
            return eva_corners

    if fallback_uniform and passives:
        for label, direction in (("EVA_Worst_Low", -1.0), ("EVA_Worst_High", 1.0)):
            eva_ov = {}
            for des, nom in passives:
                step = min(eff_tol, 0.01) if des.upper().startswith("R") else eff_tol
                scale = 1.0 + direction * step
                eva_ov[des] = format_spice_value(max(nom * scale, 1e-18))
            if eva_ov:
                eva_corners[label] = eva_ov

    return eva_corners


def hunt_worst_corners(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    base_request: SimulationRequest,
    targets: list[MetricTarget],
    runner: NgspiceRunner,
    *,
    param_overrides: dict[str, str] | None = None,
    sensitivity: list[SensitivityItem] | None = None,
) -> list[CornerResult]:
    """Evaluate temperature, tolerance/EVA, and load corners; sort failing corners first."""
    results: list[CornerResult] = []
    passives, resolved_prefix = _collect_passive_nominals(
        schematic,
        resolved,
        param_overrides=param_overrides,
    )

    def _run_corner(
        corner_name: str,
        params: dict[str, str | float],
        *,
        temp_c: float | None = None,
        overrides: dict[str, str] | None = None,
    ) -> CornerResult:
        merged_ov = dict(param_overrides or {})
        if overrides:
            merged_ov.update(overrides)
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
            param_overrides=merged_ov or None,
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
        # Sensitivity-guided Extreme Value Analysis (EVA): oppose +sens and -sens directions
        # so resistor ratios (Rf/Rin) do not artificially cancel out.
        eva_corners = _build_eva_corner_overrides(
            passives,
            sensitivity=sensitivity,
            tol=tol,
            fallback_uniform=False,
        )
        if eva_corners:
            for label, eva_ov in eva_corners.items():
                results.append(_run_corner(label, dict(eva_ov), overrides=eva_ov))
        elif passives:
            for label, scale in (("tol_min", 1.0 - tol), ("tol_max", 1.0 + tol)):
                overrides = {
                    des: format_spice_value(max(nom * scale, 1e-18))
                    for des, nom in passives
                }
                preview = dict(list(overrides.items())[:6])
                if len(overrides) > 6:
                    preview["others"] = f"+{len(overrides) - 6} passives"
                params = {"scale": round(scale, 4), **preview}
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


def _select_eva_waveform_keys(
    nominal_sim: SimulationResult,
    base_request: SimulationRequest,
    *,
    target_nodes: list[str] | None = None,
    include_phase: bool = False,
) -> list[str]:
    """Select canonical waveform keys from ``nominal_sim`` matching ``DiagnosticReportData`` format."""
    if not nominal_sim.waveforms:
        return []

    low_to_orig = {k.lower(): k for k in nominal_sim.waveforms}
    is_ac = base_request.sim_type == "ac"

    def _match_node(node: str) -> list[str]:
        matched: list[str] = []
        variants = _node_variants(node)
        if is_ac:
            for v in variants:
                for cand in (f"v({v})_mag_db", f"{v}_mag_db"):
                    if cand in low_to_orig:
                        matched.append(low_to_orig[cand])
                        break
                if matched:
                    break
            if include_phase:
                for v in variants:
                    for cand in (f"v({v})_phase_deg", f"{v}_phase_deg"):
                        if cand in low_to_orig:
                            matched.append(low_to_orig[cand])
                            break
                    if len(matched) >= 2:
                        break
            if matched:
                return matched
        for v in variants:
            for cand in (f"v({v})", v):
                if cand in low_to_orig:
                    matched.append(low_to_orig[cand])
                    return matched
        raw_low = node.strip().lower()
        if raw_low in low_to_orig:
            matched.append(low_to_orig[raw_low])
        return matched

    selected: list[str] = []
    seen: set[str] = set()

    def _add(keys: list[str]) -> None:
        for k in keys:
            if k not in seen:
                seen.add(k)
                selected.append(k)

    if target_nodes:
        for node in target_nodes:
            if node and node.strip():
                _add(_match_node(node))
        return selected

    stim_variants = {
        v
        for stim in base_request.stimuli
        for v in _node_variants(stim.node_pos)
    }

    if base_request.probe_nodes:
        non_stim = [
            n for n in base_request.probe_nodes
            if not (set(_node_variants(n)) & stim_variants)
        ]
        probe_candidates = non_stim if non_stim else list(base_request.probe_nodes)
        for node in probe_candidates:
            _add(_match_node(node))
        if selected:
            return selected

    def _is_stim_key(key_low: str) -> bool:
        for v in stim_variants:
            if key_low in (f"v({v})", v, f"v({v})_mag_db", f"{v}_mag_db", f"v({v})_phase_deg", f"{v}_phase_deg"):
                return True
        return False

    if is_ac:
        mag_keys = [k for k in nominal_sim.waveforms if k.lower().endswith("_mag_db")]
        non_stim_mag = [k for k in mag_keys if not _is_stim_key(k.lower())]
        chosen_mag = non_stim_mag if non_stim_mag else mag_keys
        for mk in chosen_mag:
            _add([mk])
            if include_phase:
                pk = low_to_orig.get(mk.lower()[: -len("_mag_db")] + "_phase_deg")
                if pk:
                    _add([pk])
        if selected:
            return selected

    v_keys = [k for k in nominal_sim.waveforms if k.lower().startswith("v(")]
    non_stim_v = [k for k in v_keys if not _is_stim_key(k.lower())]
    fallback = non_stim_v or v_keys or list(nominal_sim.waveforms.keys())
    _add(fallback)
    return selected


def _align_eva_corner_waveforms(
    corner_sims: dict[str, SimulationResult],
    selected_keys: list[str],
) -> tuple[list[float], dict[str, dict[str, list[float]]]]:
    """Align x-axis and curve lengths across converged EVA corners without distorting AC grids."""
    if not corner_sims or not selected_keys or "Nominal" not in corner_sims:
        return [], {}

    raw_vecs: dict[str, dict[str, list[float]]] = {}
    for label, sim in corner_sims.items():
        low_map = {k.lower(): v for k, v in sim.waveforms.items()}
        corner_map: dict[str, list[float]] = {}
        for canon_key in selected_keys:
            vals = low_map.get(canon_key.lower())
            if vals:
                corner_map[canon_key] = vals
        if not corner_map:
            return [], {}
        raw_vecs[label] = corner_map

    common_keys = [
        k for k in selected_keys
        if all(k in raw_vecs[label] for label in corner_sims)
    ]
    if not common_keys:
        return [], {}

    x_arrays: dict[str, list[float]] = {}
    y_arrays: dict[str, dict[str, list[float]]] = {}
    for label, sim in corner_sims.items():
        n_eff = min(len(sim.x_values), *(len(raw_vecs[label][k]) for k in common_keys))
        if n_eff < 2:
            return [], {}
        x_arrays[label] = [float(x) for x in sim.x_values[:n_eff]]
        y_arrays[label] = {
            k: [float(v) for v in raw_vecs[label][k][:n_eff]]
            for k in common_keys
        }

    nom_x = x_arrays["Nominal"]
    min_len = min(len(xs) for xs in x_arrays.values())

    def _same_grid(xa: list[float], xb: list[float], length: int) -> bool:
        for i in range(length):
            a = xa[i]
            b = xb[i]
            if abs(a - b) > 1e-6 * max(1.0, abs(a), abs(b)):
                return False
        return True

    grids_match = all(
        _same_grid(nom_x, xs, min_len)
        for label, xs in x_arrays.items()
        if label != "Nominal"
    )
    if grids_match:
        aligned_x = nom_x[:min_len]
        aligned_waves = {
            label: {k: y_arrays[label][k][:min_len] for k in common_keys}
            for label in corner_sims
        }
        return aligned_x, aligned_waves

    # Variable-timestep transient runs: resample onto overlapping Nominal timestamps when monotonic.
    all_monotonic = all(
        all(xs[i] <= xs[i + 1] for i in range(len(xs) - 1))
        for xs in x_arrays.values()
    )
    if all_monotonic:
        x_lo = max(xs[0] for xs in x_arrays.values())
        x_hi = min(xs[-1] for xs in x_arrays.values())
        ref_x = [x for x in nom_x if (x_lo - 1e-15) <= x <= (x_hi + 1e-15)]
        if len(ref_x) >= 2:
            ref_arr = np.asarray(ref_x, dtype=float)
            aligned_waves = {}
            for label in corner_sims:
                if label == "Nominal" and len(ref_x) == len(nom_x):
                    aligned_waves[label] = {k: list(y_arrays[label][k]) for k in common_keys}
                else:
                    cx = np.asarray(x_arrays[label], dtype=float)
                    aligned_waves[label] = {
                        k: [float(v) for v in np.interp(ref_arr, cx, np.asarray(y_arrays[label][k], dtype=float))]
                        for k in common_keys
                    }
            return ref_x, aligned_waves

    aligned_x = nom_x[:min_len]
    aligned_waves = {
        label: {k: y_arrays[label][k][:min_len] for k in common_keys}
        for label in corner_sims
    }
    return aligned_x, aligned_waves


def capture_eva_waveforms(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    base_request: SimulationRequest,
    runner: NgspiceRunner,
    *,
    sensitivity: list[SensitivityItem] | None = None,
    target_nodes: list[str] | None = None,
    param_overrides: dict[str, str] | None = None,
    base_sim: SimulationResult | None = None,
    tol: float | None = None,
    include_phase: bool = False,
) -> tuple[list[float], dict[str, dict[str, list[float]]]]:
    """Capture aligned real-ngspice ``Nominal``, ``EVA_Worst_Low``, and ``EVA_Worst_High`` waveforms.

    Reuses ``_build_eva_corner_overrides`` (the exact tolerance construction used by
    :func:`hunt_worst_corners`) and optionally reuses a precomputed ``base_sim`` for ``Nominal``.
    Only AC and TRAN analyses produce waveform envelopes; ``.op`` or unconverged runs degrade
    gracefully to ``([], {})`` without raising.
    """
    if base_request.sim_type not in ("ac", "tran"):
        return [], {}

    passives, _ = _collect_passive_nominals(
        schematic,
        resolved,
        param_overrides=param_overrides,
    )
    eff_tol = (
        float(tol)
        if (tol is not None and tol > 0)
        else (base_request.mc_tolerance if base_request.mc_tolerance > 0 else 0.05)
    )
    eva_overrides = _build_eva_corner_overrides(
        passives,
        sensitivity=sensitivity,
        tol=eff_tol,
        fallback_uniform=True,
    )
    if not eva_overrides:
        return [], {}

    base_ov = dict(param_overrides or {})

    if base_sim is not None:
        nominal_sim = base_sim
    else:
        if not runner.ready:
            return [], {}
        try:
            nominal_sim = runner.run_schematic(
                schematic,
                resolved,
                base_request,
                param_overrides=base_ov or None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("EVA nominal simulation failed cleanly: %s", exc)
            return [], {}

    if not nominal_sim.ok or not nominal_sim.x_values or not nominal_sim.waveforms:
        return [], {}

    selected_keys = _select_eva_waveform_keys(
        nominal_sim,
        base_request,
        target_nodes=target_nodes,
        include_phase=include_phase,
    )
    if not selected_keys:
        return [], {}

    corner_sims: dict[str, SimulationResult] = {"Nominal": nominal_sim}
    if not runner.ready:
        return [], {}

    for label in ("EVA_Worst_Low", "EVA_Worst_High"):
        eva_ov = eva_overrides.get(label)
        if not eva_ov:
            continue
        merged_ov = {**base_ov, **eva_ov}
        try:
            sim_res = runner.run_schematic(
                schematic,
                resolved,
                base_request,
                param_overrides=merged_ov,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("EVA corner %s simulation failed cleanly: %s", label, exc)
            continue
        if sim_res.ok and sim_res.x_values and sim_res.waveforms:
            corner_sims[label] = sim_res

    if len(corner_sims) < 2:
        return [], {}

    return _align_eva_corner_waveforms(corner_sims, selected_keys)


def _target_spec_limits(target: MetricTarget) -> tuple[float | None, float | None]:
    """Compute (LSL, USL) specification bounds for Cpk from a MetricTarget."""
    lsl = target.min_value
    usl = target.max_value
    if target.tolerance_pct is not None and target.tolerance_pct > 0:
        band = abs(target.target_value) * (target.tolerance_pct / 100.0)
        if lsl is None:
            lsl = target.target_value - band
        if usl is None:
            usl = target.target_value + band
    return lsl, usl


def run_monte_carlo_yield(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    request: SimulationRequest,
    targets: list[MetricTarget],
    runner: NgspiceRunner,
    *,
    n_runs: int = 50,
    seed: int = 42,
    resistor_tol_pct: float = 1.0,
    capacitor_tol_pct: float = 10.0,
    inductor_tol_pct: float = 10.0,
    param_overrides: dict[str, str] | None = None,
) -> list[MonteCarloYieldReport]:
    """Run Gaussian Monte Carlo tolerance trials and compute mass-production Yield % and Cpk.

    Each passive component is perturbed independently with 3-sigma = tolerance_pct
    (default: R ±1% 0603, C ±10% X7R/X5R, L ±10%).
    """
    if not targets or n_runs <= 0:
        return []

    base_overrides = {k.upper(): v for k, v in (param_overrides or {}).items()}
    resolved_prefix = {m.designator.upper(): m.spice_prefix.upper() for m in resolved.models}

    passives: list[tuple[str, str, float]] = []
    for comp in schematic.components:
        des = comp.designator
        des_up = des.strip().upper()
        if des_up in resolved_prefix:
            prefix = resolved_prefix[des_up]
        elif des_up.startswith(("LED", "USB", "SW", "CONN", "CON")):
            continue
        else:
            prefix = des_up[0] if des_up else ""
        if prefix not in _PASSIVE_PREFIXES:
            continue
        raw_val = base_overrides.get(des_up) or comp.spice_value or comp.value
        try:
            val = parse_engineering_value(raw_val)
        except ValueError:
            continue
        if val is None or val <= 0:
            continue
        passives.append((des, prefix, val))

    rng = random.Random(seed)
    samples_by_metric: dict[str, list[float]] = {t.name: [] for t in targets}
    pass_by_metric: dict[str, int] = {t.name: 0 for t in targets}
    valid_runs = 0

    for _ in range(n_runs):
        trial_overrides: dict[str, str] = dict(base_overrides)
        for des, prefix, nominal in passives:
            tol_pct = (
                resistor_tol_pct
                if prefix == "R"
                else (capacitor_tol_pct if prefix == "C" else inductor_tol_pct)
            )
            # 3-sigma = tol_pct, clamped to +-1.5 * tol_pct to avoid unphysical negative values
            sigma = (tol_pct / 100.0) / 3.0
            delta = max(-0.45, min(0.45, rng.gauss(0.0, sigma)))
            trial_overrides[des] = format_spice_value(nominal * (1.0 + delta))

        sim_res = runner.run_schematic(schematic, resolved, request, param_overrides=trial_overrides)
        if not sim_res.ok:
            continue
        valid_runs += 1
        evals = evaluate_targets(sim_res, targets)
        for ev in evals:
            if not math.isnan(ev.measured) and not math.isinf(ev.measured):
                samples_by_metric[ev.name].append(ev.measured)
                if ev.passed:
                    pass_by_metric[ev.name] += 1

    reports: list[MonteCarloYieldReport] = []
    for t in targets:
        vals = samples_by_metric.get(t.name, [])
        if not vals:
            continue
        sorted_vals = sorted(vals)
        n = len(sorted_vals)
        mean_v = sum(sorted_vals) / n
        var_v = sum((x - mean_v) ** 2 for x in sorted_vals) / max(n - 1, 1)
        std_v = math.sqrt(var_v)
        p5 = sorted_vals[max(0, int(0.05 * (n - 1)))]
        p95 = sorted_vals[min(n - 1, int(0.95 * (n - 1)))]
        passed = pass_by_metric.get(t.name, 0)
        yield_pct = round(100.0 * passed / n, 2)

        lsl, usl = _target_spec_limits(t)
        cpk: float | None = None
        if std_v > 1e-12:
            candidates: list[float] = []
            if usl is not None:
                candidates.append((usl - mean_v) / (3.0 * std_v))
            if lsl is not None:
                candidates.append((mean_v - lsl) / (3.0 * std_v))
            if candidates:
                cpk = round(min(candidates), 3)
        elif passed == n:
            cpk = 9.99

        reports.append(
            MonteCarloYieldReport(
                metric_name=t.name,
                node=t.node,
                unit=t.unit,
                total_runs=n,
                pass_count=passed,
                yield_pct=yield_pct,
                mean=round(mean_v, 6),
                std=round(std_v, 6),
                min_val=round(sorted_vals[0], 6),
                max_val=round(sorted_vals[-1], 6),
                p5=round(p5, 6),
                p95=round(p95, 6),
                lsl=round(lsl, 6) if lsl is not None else None,
                usl=round(usl, 6) if usl is not None else None,
                cpk=cpk,
                samples=[round(x, 6) for x in vals],
            )
        )
    return reports
