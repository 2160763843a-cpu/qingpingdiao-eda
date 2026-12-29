"""Standard-series value snapping, SOA derating checks, and closed-loop parameter optimization."""
from __future__ import annotations

import itertools
import math
import re
from typing import Literal

import numpy as np
from scipy.optimize import minimize

from qingpingdiao.analysis.metrics import evaluate_targets
from qingpingdiao.analysis.schemas import (
    MetricEvaluation,
    MetricTarget,
    OptimizationResult,
    SoaCheckItem,
    SoaStatus,
)
from qingpingdiao.eda.eprj3_parser import format_spice_value, parse_engineering_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
)

_E12_MANTISSAS: tuple[float, ...] = (
    1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2,
)

_E24_MANTISSAS: tuple[float, ...] = (
    1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
    3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1,
)

_E96_MANTISSAS: tuple[float, ...] = (
    1.00, 1.02, 1.05, 1.07, 1.10, 1.13, 1.15, 1.18,
    1.21, 1.24, 1.27, 1.30, 1.33, 1.37, 1.40, 1.43,
    1.47, 1.50, 1.54, 1.58, 1.62, 1.65, 1.69, 1.74,
    1.78, 1.82, 1.87, 1.91, 1.96, 2.00, 2.05, 2.10,
    2.15, 2.21, 2.26, 2.32, 2.37, 2.43, 2.49, 2.55,
    2.61, 2.67, 2.74, 2.80, 2.87, 2.94, 3.01, 3.09,
    3.16, 3.24, 3.32, 3.40, 3.48, 3.57, 3.65, 3.74,
    3.83, 3.92, 4.02, 4.12, 4.22, 4.32, 4.42, 4.53,
    4.64, 4.75, 4.87, 4.99, 5.11, 5.23, 5.36, 5.49,
    5.62, 5.76, 5.90, 6.04, 6.19, 6.34, 6.49, 6.65,
    6.81, 6.98, 7.15, 7.32, 7.50, 7.68, 7.87, 8.06,
    8.25, 8.45, 8.66, 8.87, 9.09, 9.31, 9.53, 9.76,
)

_SERIES_MAP: dict[str, tuple[float, ...]] = {
    "E12": _E12_MANTISSAS,
    "E24": _E24_MANTISSAS,
    "E96": _E96_MANTISSAS,
}

# Ordered SMD package ratings: (code, rated_power_w, rated_voltage_v)
_SMD_RATINGS: tuple[tuple[str, float, float], ...] = (
    ("0201", 0.05, 25.0),
    ("0402", 0.0625, 50.0),
    ("0603", 0.1, 75.0),
    ("0805", 0.125, 150.0),
    ("1206", 0.25, 200.0),
    ("1210", 0.5, 200.0),
    ("2010", 0.75, 200.0),
    ("2512", 1.0, 200.0),
)

_SMD_CODE_RE = re.compile(r"(0201|0402|0603|0805|1206|1210|2010|2512)")
_UUID_HEX_RE = re.compile(r"^[0-9a-fA-F]{16}$|^[0-9a-fA-F]{32}$")


def _format_standard_value(value: float, kind: Literal["R", "C", "L"]) -> str:
    """Format a snapped standard passive value into a clean engineering string."""
    v = float(f"{value:.4g}")
    if kind == "R":
        if v >= 1e6:
            return f"{v / 1e6:g}M"
        if v >= 1e3:
            return f"{v / 1e3:g}k"
        if v >= 1.0:
            return f"{v:g}"
        return f"{v * 1e3:g}m"

    if kind == "C":
        if v >= 1e-3:
            return f"{v * 1e3:g}mF"
        if v >= 1e-6:
            return f"{v * 1e6:g}uF"
        if v >= 1e-9:
            return f"{v * 1e9:g}nF"
        return f"{v * 1e12:g}pF"

    # kind == "L"
    if v >= 1.0:
        return f"{v:g}H"
    if v >= 1e-3:
        return f"{v * 1e3:g}mH"
    if v >= 1e-6:
        return f"{v * 1e6:g}uH"
    return f"{v * 1e9:g}nH"


def snap_standard_value(
    value: float,
    kind: Literal["R", "C", "L"],
    series: Literal["E12", "E24", "E96"] = "E24",
) -> tuple[float, str]:
    """Snap a positive component value to the nearest IEC 60063 E12/E24/E96 value.

    Returns ``(snapped_float, formatted_engineering_string)``.
    """
    if value <= 0 or math.isnan(value) or math.isinf(value):
        raise ValueError(f"Component value must be positive and finite, got {value!r}")

    mantissas = _SERIES_MAP.get(series)
    if mantissas is None:
        raise ValueError(f"Unsupported standard series: {series!r}. Expected E12, E24, or E96.")

    decade = math.floor(math.log10(value))
    best_val = value
    best_dist = float("inf")
    log_target = math.log10(value)

    for exp in (decade - 1, decade, decade + 1):
        scale = 10.0 ** exp
        for m in mantissas:
            cand = m * scale
            dist = abs(math.log10(cand) - log_target)
            if dist < best_dist:
                best_dist = dist
                best_val = cand

    snapped = float(f"{best_val:.4g}")
    return snapped, _format_standard_value(snapped, kind)


def _e_series_neighbors(
    value: float,
    kind: Literal["R", "C", "L"],
    series: Literal["E12", "E24", "E96"] = "E24",
) -> list[tuple[float, str]]:
    """Return ``[prev, nearest, next]`` standard E-series values around ``value``."""
    if value <= 0 or math.isnan(value) or math.isinf(value):
        raise ValueError(f"Component value must be positive and finite, got {value!r}")

    mantissas = _SERIES_MAP.get(series)
    if mantissas is None:
        raise ValueError(f"Unsupported standard series: {series!r}. Expected E12, E24, or E96.")

    decade = math.floor(math.log10(value))
    grid: list[float] = []
    for exp in (decade - 1, decade, decade + 1):
        scale = 10.0 ** exp
        for m in mantissas:
            grid.append(float(f"{m * scale:.4g}"))

    grid = sorted(set(grid))
    log_target = math.log10(value)
    nearest_idx = min(range(len(grid)), key=lambda i: abs(math.log10(grid[i]) - log_target))

    indices: list[int] = []
    for idx in (nearest_idx - 1, nearest_idx, nearest_idx + 1):
        if 0 <= idx < len(grid) and idx not in indices:
            indices.append(idx)

    return [(grid[i], _format_standard_value(grid[i], kind)) for i in indices]


def _infer_physical_bounds(
    designator: str,
    kind: Literal["R", "C", "L"],
    init_val: float,
    explicit_bounds: dict[str, tuple[float, float]] | None = None,
) -> tuple[float, float]:
    """Return physical (min_val, max_val) bounds for a tunable passive component.

    Respects caller-provided ``explicit_bounds`` first, then applies domain-aware
    physical guardrails for snubber/damping/series-gate passives so optimization
    cannot degenerate a snubber resistor into an open circuit (>1k ohm).
    """
    des_u = designator.strip().upper()
    if explicit_bounds:
        for k, (lo, hi) in explicit_bounds.items():
            if k.strip().upper() == des_u and lo > 0 and hi >= lo:
                return float(lo), float(hi)

    if kind == "R" and any(tok in des_u for tok in ("SNUB", "DAMP", "GATE")):
        return 4.7, 1000.0
    if kind == "C" and "SNUB" in des_u:
        return 100e-12, 1e-6
    if kind == "R" and not any(tok in des_u for tok in ("SHUNT", "LOAD")):
        lo = max(100.0, init_val / 1000.0)
        hi = max(lo * 10.0, init_val * 1000.0)
        return lo, hi

    return init_val / 1000.0, init_val * 1000.0


def _snap_within_bounds(
    value: float,
    kind: Literal["R", "C", "L"],
    series: Literal["E12", "E24", "E96"],
    phys_bounds: tuple[float, float],
) -> tuple[float, str]:
    """Snap ``value`` to the nearest E-series value inside ``phys_bounds``."""
    raw_lo, raw_hi = phys_bounds
    lo = max(float(raw_lo), 1e-15)
    hi = max(float(raw_hi), lo * 1.0001)
    clamped = max(lo, min(hi, float(value)))
    mantissas = _SERIES_MAP[series]
    min_exp = math.floor(math.log10(lo)) - 1
    max_exp = math.floor(math.log10(hi)) + 1
    cands: list[float] = []
    for exp in range(min_exp, max_exp + 1):
        scale = 10.0 ** exp
        for m in mantissas:
            c = float(f"{m * scale:.4g}")
            if lo * (1.0 - 1e-9) <= c <= hi * (1.0 + 1e-9):
                cands.append(c)
    if not cands:
        v = float(f"{clamped:.4g}")
        return v, _format_standard_value(v, kind)
    log_target = math.log10(clamped)
    best = min(cands, key=lambda c: abs(math.log10(c) - log_target))
    return best, _format_standard_value(best, kind)


def _bounded_e_series_neighbors(
    value: float,
    kind: Literal["R", "C", "L"],
    series: Literal["E12", "E24", "E96"],
    phys_bounds: tuple[float, float],
) -> list[tuple[float, str]]:
    """Return E-series neighbors of ``value`` filtered to ``phys_bounds``."""
    lo, hi = phys_bounds
    clamped = max(lo, min(hi, float(value)))
    raw = _e_series_neighbors(clamped, kind, series=series)
    filtered = [(v, fmt) for v, fmt in raw if lo * (1.0 - 1e-9) <= v <= hi * (1.0 + 1e-9)]
    if filtered:
        return filtered
    return [_snap_within_bounds(clamped, kind, series, phys_bounds)]


def _generate_lhs_log_samples(
    u0: np.ndarray,
    n_samples: int,
    half_width_decades: float = 1.5,
    seed: int = 42,
    bounds: list[tuple[float, float]] | None = None,
) -> list[np.ndarray]:
    """Generate deterministic Latin Hypercube samples in log10 space around ``u0``."""
    n_dim = len(u0)
    if n_samples <= 0 or n_dim == 0:
        return []

    rng = np.random.default_rng(seed)
    strata = np.zeros((n_samples, n_dim), dtype=float)
    for d in range(n_dim):
        perm = rng.permutation(n_samples)
        u_rand = rng.uniform(0.0, 1.0, size=n_samples)
        unit_pts = (perm + u_rand) / float(n_samples)
        lo_d = float(u0[d]) - half_width_decades
        hi_d = float(u0[d]) + half_width_decades
        if bounds is not None:
            b_lo, b_hi = bounds[d]
            lo_d = max(lo_d, b_lo)
            hi_d = min(hi_d, b_hi)
            if lo_d > hi_d:
                lo_d, hi_d = b_lo, b_hi
        strata[:, d] = lo_d + unit_pts * (hi_d - lo_d)

    return [strata[i].copy() for i in range(n_samples)]


def _compute_multi_target_loss(
    targets: list[MetricTarget],
    evals: list[MetricEvaluation],
) -> float:
    """Compute weighted multi-objective loss including min/max/tolerance penalties."""
    loss = 0.0
    for target, ev in zip(targets, evals):
        if math.isnan(ev.measured):
            loss += 1e4
            continue

        if target.min_value is not None and ev.measured < target.min_value:
            scale = max(abs(target.min_value), abs(target.target_value), 1.0 if target.min_value == 0 else 1e-12)
            loss += 20.0 * ((target.min_value - ev.measured) / scale) ** 2

        if target.max_value is not None and ev.measured > target.max_value:
            scale = max(abs(target.max_value), abs(target.target_value), 1.0 if target.max_value == 0 else 1e-12)
            loss += 20.0 * ((ev.measured - target.max_value) / scale) ** 2

        if target.tolerance_pct is not None:
            tol_frac = max(target.tolerance_pct / 100.0, 1e-6)
            if abs(target.target_value) > 1e-12:
                rel_err = abs(ev.measured - target.target_value) / abs(target.target_value)
                loss += (rel_err / tol_frac) ** 2
                if rel_err > tol_frac:
                    loss += 10.0 * ((rel_err - tol_frac) / tol_frac) ** 2
            else:
                abs_err = abs(ev.measured - target.target_value)
                loss += (abs_err / tol_frac) ** 2
                if abs_err > tol_frac:
                    loss += 10.0 * ((abs_err - tol_frac) / tol_frac) ** 2
        elif target.min_value is None and target.max_value is None:
            if abs(target.target_value) > 1e-12:
                loss += ((ev.measured - target.target_value) / abs(target.target_value)) ** 2
            else:
                loss += (ev.measured - target.target_value) ** 2

    return loss


def _compute_min_margin(
    targets: list[MetricTarget],
    evals: list[MetricEvaluation],
) -> float:
    """Compute normalized worst-case safety margin across all targets (higher is better)."""
    margins: list[float] = []
    for target, ev in zip(targets, evals):
        if math.isnan(ev.measured):
            return -1e6

        target_margins: list[float] = []
        if target.tolerance_pct is not None:
            tol_frac = max(target.tolerance_pct / 100.0, 1e-6)
            if abs(target.target_value) > 1e-12:
                rel_err = abs(ev.measured - target.target_value) / abs(target.target_value)
                target_margins.append((tol_frac - rel_err) / tol_frac)
            else:
                abs_err = abs(ev.measured - target.target_value)
                target_margins.append((tol_frac - abs_err) / tol_frac)

        if target.min_value is not None:
            scale = max(abs(target.min_value), abs(target.target_value), 1.0)
            target_margins.append((ev.measured - target.min_value) / scale)

        if target.max_value is not None:
            scale = max(abs(target.max_value), abs(target.target_value), 1.0)
            target_margins.append((target.max_value - ev.measured) / scale)

        if not target_margins:
            if abs(target.target_value) > 1e-12:
                rel_err = abs(ev.measured - target.target_value) / abs(target.target_value)
                target_margins.append((0.05 - rel_err) / 0.05)
            else:
                target_margins.append(-abs(ev.measured - target.target_value))

        margins.append(min(target_margins))

    return min(margins) if margins else 0.0


def _infer_category(designator: str) -> str:
    """Infer component category from its reference designator."""
    for ch in designator.strip():
        if ch.isalpha():
            prefix = ch.upper()
            return {
                "R": "resistor",
                "C": "capacitor",
                "L": "inductor",
                "D": "diode",
                "Q": "transistor",
                "M": "mosfet",
                "U": "ic",
                "V": "source",
                "I": "source",
            }.get(prefix, "component")
    return "component"


def _infer_kind(designator: str) -> Literal["R", "C", "L"]:
    """Infer passive kind ('R', 'C', or 'L') from a component designator."""
    for ch in designator.strip():
        if ch.isalpha():
            up = ch.upper()
            if up in ("R", "C", "L"):
                return up  # type: ignore[return-value]
            break
    return "R"


def _lookup_smd_rating(footprint: str) -> tuple[str | None, float | None, float | None]:
    """Extract (package_code, rated_power_w, rated_voltage_v) from a footprint or MPN string."""
    text = (footprint or "").strip()
    if not text or _UUID_HEX_RE.fullmatch(text):
        return None, None, None
    match = _SMD_CODE_RE.search(text)
    if not match:
        return None, None, None
    code = match.group(1)
    for smd_code, p_w, v_v in _SMD_RATINGS:
        if smd_code == code:
            return smd_code, p_w, v_v
    return None, None, None


def _recommend_footprint_upgrade(
    current_fp: str,
    measured_power_w: float | None,
    measured_voltage_v: float | None,
    power_derating: float,
    voltage_derating: float,
) -> str:
    """Suggest the smallest SMD package that satisfies both derated power and voltage."""
    for smd_code, p_w, v_v in _SMD_RATINGS:
        p_ok = measured_power_w is None or measured_power_w <= p_w * power_derating
        v_ok = measured_voltage_v is None or measured_voltage_v <= v_v * voltage_derating
        if p_ok and v_ok:
            return (
                f"Upgrade footprint from {current_fp or 'unknown'} to {smd_code} "
                f"(rated {p_w:g}W / {v_v:g}V, derated {p_w * power_derating:.3g}W / "
                f"{v_v * voltage_derating:.3g}V)."
            )
    return (
        f"Power/voltage exceeds 2512 SMD rating (1.0W / 200V) for {current_fp or 'unknown'}; "
        "use a high-power package or split dissipation across parallel resistors."
    )


def check_soa_derating(
    schematic: SchematicModel,
    sim_result: SimulationResult,
    power_derating: float = 0.6,
    voltage_derating: float = 0.7,
) -> list[SoaCheckItem]:
    """Check Safe Operating Area (SOA) power & voltage derating across stressed components."""
    comp_map: dict[str, SchematicComponent] = {
        c.designator.upper(): c for c in schematic.components
    }
    items: list[SoaCheckItem] = []

    for stress in sim_result.branch_stresses:
        comp = comp_map.get(stress.designator.upper())
        if comp is None:
            continue

        category = _infer_category(comp.designator)
        fp = (comp.footprint or comp.attributes.get("Footprint", "")).strip()
        smd_code, rated_p, rated_v = _lookup_smd_rating(fp)
        if smd_code is None:
            for mpn_cand in (
                comp.manufacturer_part,
                comp.attributes.get("Manufacturer Part", ""),
                comp.attributes.get("MPN", ""),
            ):
                if mpn_cand:
                    smd_code, rated_p, rated_v = _lookup_smd_rating(mpn_cand)
                    if smd_code is not None:
                        break

        display_fp = (
            smd_code
            if (smd_code is not None and (not fp or _UUID_HEX_RE.fullmatch(fp)))
            else (fp or "unknown")
        )

        derated_p = round(rated_p * power_derating, 6) if rated_p is not None else None
        derated_v = round(rated_v * voltage_derating, 6) if rated_v is not None else None

        status: SoaStatus = "PASS"
        reasons: list[str] = []

        if rated_p is None and rated_v is None:
            status = "WARN"
            recommendation = (
                f"未知封装 ({display_fp})，无法校核 SOA；"
                "请在原理图中指定标准 SMD 封装（如 0402/0603/0805/1206）或人工核对功率/耐压裕量。"
            )
        else:
            if stress.power_w is not None and rated_p is not None and derated_p is not None:
                if stress.power_w > rated_p:
                    status = "FAIL"
                    reasons.append(
                        f"power {stress.power_w:.4g}W exceeds rated {rated_p:g}W"
                    )
                elif stress.power_w > derated_p:
                    status = "WARN"
                    reasons.append(
                        f"power {stress.power_w:.4g}W exceeds {int(power_derating * 100)}% derated limit {derated_p:.4g}W"
                    )

            if stress.peak_voltage_v is not None and rated_v is not None and derated_v is not None:
                if stress.peak_voltage_v > rated_v:
                    status = "FAIL"
                    reasons.append(
                        f"voltage {stress.peak_voltage_v:.4g}V exceeds rated {rated_v:g}V"
                    )
                elif stress.peak_voltage_v > derated_v:
                    if status != "FAIL":
                        status = "WARN"
                    reasons.append(
                        f"voltage {stress.peak_voltage_v:.4g}V exceeds {int(voltage_derating * 100)}% derated limit {derated_v:.4g}V"
                    )

            recommendation = ""
            if status in ("WARN", "FAIL"):
                upgrade = _recommend_footprint_upgrade(
                    display_fp,
                    stress.power_w,
                    stress.peak_voltage_v,
                    power_derating,
                    voltage_derating,
                )
                recommendation = f"{'; '.join(reasons)}. {upgrade}"

        items.append(
            SoaCheckItem(
                designator=comp.designator,
                footprint=display_fp,
                category=category,
                measured_power_w=stress.power_w,
                rated_power_w=rated_p,
                derated_power_w=derated_p,
                measured_voltage_v=stress.peak_voltage_v,
                derated_voltage_v=derated_v,
                status=status,
                recommendation=recommendation,
            )
        )

    return items


def optimize_parameters(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    request: SimulationRequest,
    targets: list[MetricTarget],
    tunable_designators: list[str],
    runner: NgspiceRunner,
    series: Literal["E12", "E24", "E96"] = "E24",
    use_lhs: bool = True,
    lhs_samples: int = 12,
    joint_discrete_search: bool = True,
    param_bounds: dict[str, tuple[float, float]] | None = None,
) -> OptimizationResult:
    """Two-stage hybrid multi-parameter coupled optimizer in log-space with discrete E-series verification.

    Stage 1: Deterministic Latin Hypercube multi-start in log10-space + Powell multi-objective refinement.
    Stage 2: Joint E12/E24/E96 discrete neighborhood verification picking the highest-margin SOA-passing combo.
    """
    before_sim = runner.run_schematic(schematic, resolved, request)
    before_metrics = evaluate_targets(before_sim, targets)

    valid_designators: list[str] = []
    init_vals: list[float] = []
    kinds: list[Literal["R", "C", "L"]] = []
    notes: list[str] = []

    resolved_model_names = {
        m.designator.upper(): m.model_name
        for m in resolved.models
        if m.confidence == "passive_native"
    }

    for des in tunable_designators:
        comp = schematic.get_component(des)
        if comp is None:
            notes.append(f"Skipped unknown designator '{des}'.")
            continue
        kind = _infer_kind(comp.designator)
        nom = comp.numeric_value
        if nom is None:
            for raw in (comp.value, resolved_model_names.get(comp.designator.upper(), "")):
                if raw:
                    try:
                        parsed = parse_engineering_value(raw)
                    except ValueError:
                        continue
                    if parsed is not None and parsed > 0:
                        nom = parsed
                        break
        if nom is None and comp.value:
            from qingpingdiao.spice.models import decode_lcsc_passive_value

            dec = decode_lcsc_passive_value(comp.value, kind)
            if dec:
                try:
                    nom = parse_engineering_value(dec)
                except ValueError:
                    nom = None
        if nom is None and kind in {"R", "C", "L"}:
            # Match runner.py default fallback for unlabelled footprints like 'Res_0603'
            nom = 10000.0 if kind == "R" else (1e-7 if kind == "C" else 1e-5)
        if nom is None or nom <= 0:
            notes.append(f"Skipped '{des}': non-positive or unparseable nominal value.")
            continue
        valid_designators.append(comp.designator)
        init_vals.append(float(nom))
        kinds.append(kind)

    if not valid_designators or not targets:
        soa_checks = check_soa_derating(schematic, before_sim) if before_sim.ok else []
        return OptimizationResult(
            ok=before_sim.ok and all(m.passed for m in before_metrics),
            before_metrics=before_metrics,
            after_metrics=before_metrics,
            tuned_values={},
            ideal_values={},
            standard_series=series,
            soa_checks=soa_checks,
            iterations=0,
            notes=notes or ["No tunable designators or metric targets provided."],
        )

    phys_bounds = [
        _infer_physical_bounds(des, kind, val, param_bounds)
        for des, kind, val in zip(valid_designators, kinds, init_vals)
    ]
    bounds = [(math.log10(lo), math.log10(hi)) for lo, hi in phys_bounds]
    u0_raw = np.log10(np.asarray(init_vals, dtype=float))
    u0 = np.asarray(
        [max(b_lo, min(b_hi, float(u))) for u, (b_lo, b_hi) in zip(u0_raw, bounds)],
        dtype=float,
    )
    eval_count = 0
    best_loss = float("inf")
    best_u = u0.copy()
    best_vals = [float(10.0 ** float(u)) for u in u0]

    def _spread_penalty(u_vec: list[float] | np.ndarray) -> float:
        if len(valid_designators) < 2:
            return 0.0
        pen = 2e-3 * float(np.mean((np.asarray(u_vec, dtype=float) - u0) ** 2))
        for k_type in ("R", "C", "L"):
            same_u = [float(u) for u, k in zip(u_vec, kinds) if k == k_type]
            if len(same_u) >= 2:
                spread = max(same_u) - min(same_u)
                if spread > 0.9:
                    pen += 4.0 * (spread - 0.9) ** 2
        return pen

    def _objective(u_vec: np.ndarray) -> float:
        nonlocal eval_count, best_loss, best_u, best_vals
        eval_count += 1
        clamped_u = np.asarray(
            [max(b_lo, min(b_hi, float(u))) for u, (b_lo, b_hi) in zip(u_vec, bounds)],
            dtype=float,
        )
        cand_vals = [float(10.0 ** float(u)) for u in clamped_u]
        overrides = {
            des: format_spice_value(val)
            for des, val in zip(valid_designators, cand_vals)
        }
        sim = runner.run_schematic(schematic, resolved, request, param_overrides=overrides)
        if not sim.ok:
            return 1e6

        evals = evaluate_targets(sim, targets)
        # Gentle log-space regularization breaks flat-plateau degeneracy (e.g. R_F1*R_F2=const
        # in Sallen-Key filters) so the optimizer prefers balanced, near-nominal values over
        # extreme component ratios while remaining negligible compared to spec violations.
        loss = _compute_multi_target_loss(targets, evals) + _spread_penalty(clamped_u)
        if loss < best_loss:
            best_loss = loss
            best_u = clamped_u.copy()
            best_vals = cand_vals
        return loss

    # Stage 1: Deterministic LHS multi-start in log10-space + Powell local refinement
    _objective(u0)
    if use_lhs and lhs_samples > 0:
        lhs_pts = _generate_lhs_log_samples(
            u0, n_samples=lhs_samples, half_width_decades=1.5, seed=42, bounds=bounds
        )
        for pt in lhs_pts:
            _objective(pt)
        notes.append(
            f"Stage 1 LHS evaluated {len(lhs_pts)} log-space candidates (best initial loss={best_loss:.4g})."
        )

    maxfev = 60 if len(valid_designators) == 1 else min(150, 50 * len(valid_designators))
    minimize(
        _objective,
        best_u,
        method="Powell",
        bounds=bounds,
        options={"xtol": 1e-3, "ftol": 1e-6, "maxfev": maxfev},
    )

    ideal_values: dict[str, float] = {
        des: float(f"{ideal_v:.6g}") for des, ideal_v in zip(valid_designators, best_vals)
    }

    # Stage 2: Discrete E-series joint neighborhood verification
    discrete_cache: dict[
        tuple[str, ...],
        tuple[SimulationResult, list[MetricEvaluation], list[SoaCheckItem], tuple[int, int, int, float, float]],
    ] = {}

    def _eval_discrete_combo(
        combo: tuple[tuple[float, str], ...],
    ) -> tuple[SimulationResult, list[MetricEvaluation], list[SoaCheckItem], tuple[int, int, int, float, float]]:
        nonlocal eval_count
        key = tuple(fmt for _, fmt in combo)
        if key in discrete_cache:
            return discrete_cache[key]

        eval_count += 1
        overrides = {des: fmt for des, (_, fmt) in zip(valid_designators, combo)}
        sim = runner.run_schematic(schematic, resolved, request, param_overrides=overrides)
        evals = evaluate_targets(sim, targets)
        soa = check_soa_derating(schematic, sim) if sim.ok else []
        loss = (
            _compute_multi_target_loss(targets, evals)
            + _spread_penalty([math.log10(v) for v, _ in combo])
            if sim.ok
            else 1e6
        )
        all_passed = sim.ok and all(m.passed for m in evals)
        soa_ok = sim.ok and all(s.status != "FAIL" for s in soa)
        soa_clean = sim.ok and all(s.status == "PASS" for s in soa)
        min_margin = _compute_min_margin(targets, evals) if sim.ok else -1e6
        rank = (
            int(all_passed and soa_ok),
            int(soa_clean),
            int(all_passed),
            min_margin,
            -loss,
        )
        entry = (sim, evals, soa, rank)
        discrete_cache[key] = entry
        return entry

    if not joint_discrete_search:
        best_combo = tuple(
            _snap_within_bounds(ideal_v, kind, series, pb)
            for ideal_v, kind, pb in zip(best_vals, kinds, phys_bounds)
        )
        after_sim, after_metrics, soa_checks, _ = _eval_discrete_combo(best_combo)
    else:
        neighbors_per_param = [
            _bounded_e_series_neighbors(ideal_v, kind, series, pb)
            for ideal_v, kind, pb in zip(best_vals, kinds, phys_bounds)
        ]

        if len(valid_designators) <= 3:
            combos = list(itertools.product(*neighbors_per_param))
            best_combo = combos[0]
            after_sim, after_metrics, soa_checks, best_rank = _eval_discrete_combo(best_combo)
            for combo in combos[1:]:
                sim, evals, soa, rank = _eval_discrete_combo(combo)
                if rank > best_rank:
                    best_combo = combo
                    after_sim, after_metrics, soa_checks, best_rank = sim, evals, soa, rank
            notes.append(
                f"Stage 2 discrete grid verified {len(combos)} {series} combinations."
            )
        else:
            # Greedy coordinate discrete refinement around nearest E-series point for >=4 params
            current = [
                _snap_within_bounds(ideal_v, kind, series, pb)
                for ideal_v, kind, pb in zip(best_vals, kinds, phys_bounds)
            ]
            best_combo = tuple(current)
            after_sim, after_metrics, soa_checks, best_rank = _eval_discrete_combo(best_combo)
            for _ in range(2):
                improved = False
                for idx in range(len(valid_designators)):
                    for cand in neighbors_per_param[idx]:
                        trial = list(best_combo)
                        trial[idx] = cand
                        trial_tuple = tuple(trial)
                        sim, evals, soa, rank = _eval_discrete_combo(trial_tuple)
                        if rank > best_rank:
                            best_combo = trial_tuple
                            after_sim, after_metrics, soa_checks, best_rank = sim, evals, soa, rank
                            improved = True
                if not improved:
                    break
            notes.append(
                f"Stage 2 greedy coordinate refinement verified {len(discrete_cache)} {series} combinations."
            )

    tuned_values: dict[str, str] = {}
    for des, ideal_v, (snapped_v, formatted) in zip(valid_designators, best_vals, best_combo):
        tuned_values[des] = formatted
        notes.append(
            f"{des}: ideal={ideal_v:.4g} -> {series} selected={formatted} ({snapped_v:.4g})"
        )

    if any(s.status == "FAIL" for s in soa_checks):
        notes.append("SOA derating FAIL detected; review footprint upgrade recommendations.")

    ok = (
        after_sim.ok
        and all(m.passed for m in after_metrics)
        and all(s.status != "FAIL" for s in soa_checks)
    )

    return OptimizationResult(
        ok=ok,
        before_metrics=before_metrics,
        after_metrics=after_metrics,
        tuned_values=tuned_values,
        ideal_values=ideal_values,
        standard_series=series,
        soa_checks=soa_checks,
        iterations=eval_count,
        notes=notes,
    )
