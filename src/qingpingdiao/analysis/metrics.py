"""Pure NumPy/SciPy waveform metric extractors and target evaluators."""
from __future__ import annotations

import math
import re

import numpy as np

from qingpingdiao.analysis.schemas import MetricEvaluation, MetricTarget
from qingpingdiao.spice.schemas import SimulationResult

_MINUS_3DB = 10.0 * math.log10(0.5)  # -3.010299956639812 dB


def _normalize_node(node: str) -> str:
    """Normalize a user-provided node name like 'V(VOUT)' or 'VOUT' to 'vout'."""
    cleaned = node.strip().lower()
    if cleaned.startswith("v(") and cleaned.endswith(")"):
        cleaned = cleaned[2:-1].strip()
    return cleaned


def _node_variants(node: str) -> list[str]:
    """Return ordered lookup variants covering raw EasyEDA nets ($1N52160, 5V+) and sanitized SPICE nodes."""
    raw = _normalize_node(node)
    san = raw.replace("+", "_p").replace("-", "_n")
    san = re.sub(r"[^a-z0-9_]", "_", san)
    san_collapsed = re.sub(r"_+", "_", san).strip("_")
    variants: list[str] = []
    for v in (raw, san, san_collapsed, raw.lstrip("$")):
        if v and v not in variants:
            variants.append(v)
    return variants


def _find_waveform(sim: SimulationResult, node: str, suffix: str = "") -> np.ndarray:
    """Look up a waveform vector in ``sim.waveforms`` with flexible naming."""
    low_map = {k.lower(): v for k, v in sim.waveforms.items()}
    candidates: list[str] = []
    for clean in _node_variants(node):
        candidates.append(f"v({clean}){suffix}")
        candidates.append(f"{clean}{suffix}")
    if not suffix:
        candidates.append(node.strip().lower())

    for key in candidates:
        if low_map.get(key):
            return np.asarray(low_map[key], dtype=float)

    available = sorted(sim.waveforms.keys())
    raise KeyError(
        f"Waveform for node '{node}' (suffix='{suffix}') not found. Available: {available}"
    )


def _find_op_voltage(sim: SimulationResult, node: str) -> float | None:
    """Look up a DC operating-point node voltage."""
    low_op = {k.lower(): v for k, v in sim.op_voltages.items()}
    for clean in _node_variants(node):
        for key in (clean, f"v({clean})"):
            if key in low_op:
                return float(low_op[key])
    return None


def _interpolate_crossing_x(
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    target_y: float,
    *,
    log_x: bool = False,
) -> float:
    """Interpolate the x coordinate where y crosses ``target_y``."""
    dy = y1 - y0
    if abs(dy) < 1e-18:
        return float(x0)
    t = (target_y - y0) / dy
    t = max(0.0, min(1.0, t))
    if log_x and x0 > 0.0 and x1 > 0.0:
        lx0 = math.log10(x0)
        lx1 = math.log10(x1)
        return float(10.0 ** (lx0 + t * (lx1 - lx0)))
    return float(x0 + t * (x1 - x0))


def extract_ac_cutoff_hz(sim: SimulationResult, node: str) -> float:
    """Extract the -3.0103 dB cutoff frequency (Hz) from an AC sweep.

    Uses log-frequency interpolation between adjacent frequency points.
    """
    freqs = np.asarray(sim.x_values, dtype=float)
    mag_db = _find_waveform(sim, node, "_mag_db")
    n = min(len(freqs), len(mag_db))
    if n < 2:
        raise ValueError("AC sweep requires at least 2 frequency points.")
    freqs = freqs[:n]
    mag_db = mag_db[:n]

    peak_idx = int(np.argmax(mag_db))
    ref_db = float(mag_db[peak_idx])
    target_db = ref_db + _MINUS_3DB

    # Search forward from peak (low-pass / band-pass upper roll-off)
    for idx in range(peak_idx + 1, n):
        if mag_db[idx] <= target_db and mag_db[idx - 1] >= target_db:
            return _interpolate_crossing_x(
                float(freqs[idx - 1]),
                float(freqs[idx]),
                float(mag_db[idx - 1]),
                float(mag_db[idx]),
                target_db,
                log_x=True,
            )

    # Fallback: search backward from peak (high-pass lower roll-off)
    for idx in range(peak_idx, 0, -1):
        if mag_db[idx - 1] <= target_db and mag_db[idx] >= target_db:
            return _interpolate_crossing_x(
                float(freqs[idx - 1]),
                float(freqs[idx]),
                float(mag_db[idx - 1]),
                float(mag_db[idx]),
                target_db,
                log_x=True,
            )

    raise ValueError(
        f"No -3 dB crossing found for node '{node}' (peak={ref_db:.2f} dB, target={target_db:.2f} dB)."
    )


def extract_ac_peaking_db(sim: SimulationResult, node: str) -> float:
    """Extract passband peaking (dB) above low-frequency gain: ``max(mag_db) - mag_db[0]``."""
    mag_db = _find_waveform(sim, node, "_mag_db")
    if len(mag_db) < 2:
        raise ValueError("AC sweep requires at least 2 frequency points.")
    peaking = float(np.max(mag_db)) - float(mag_db[0])
    return max(0.0, peaking)


def extract_ac_phase_margin_deg(sim: SimulationResult, node: str) -> float:
    """Extract phase margin (degrees) at the 0 dB gain crossover frequency."""
    freqs = np.asarray(sim.x_values, dtype=float)
    mag_db = _find_waveform(sim, node, "_mag_db")
    phase_deg = _find_waveform(sim, node, "_phase_deg")
    n = min(len(freqs), len(mag_db), len(phase_deg))
    if n < 2:
        raise ValueError("AC sweep requires at least 2 frequency points.")
    mag_db = mag_db[:n]
    phase_unwrapped = np.rad2deg(np.unwrap(np.deg2rad(phase_deg[:n])))

    # Prefer downward 0 dB crossing (gain dropping from >= 0 dB to <= 0 dB)
    for idx in range(1, n):
        m0 = float(mag_db[idx - 1])
        m1 = float(mag_db[idx])
        if m0 >= 0.0 and m1 <= 0.0 and (m0 != m1):
            t = (0.0 - m0) / (m1 - m0)
            phase_at_0db = float(phase_unwrapped[idx - 1] + t * (phase_unwrapped[idx] - phase_unwrapped[idx - 1]))
            return 180.0 + phase_at_0db

    # Fallback: any 0 dB crossing
    for idx in range(1, n):
        m0 = float(mag_db[idx - 1])
        m1 = float(mag_db[idx])
        if (m0 <= 0.0 <= m1) or (m1 <= 0.0 <= m0):
            if m0 == m1:
                phase_at_0db = float(phase_unwrapped[idx])
            else:
                t = (0.0 - m0) / (m1 - m0)
                phase_at_0db = float(
                    phase_unwrapped[idx - 1] + t * (phase_unwrapped[idx] - phase_unwrapped[idx - 1])
                )
            return 180.0 + phase_at_0db

    raise ValueError(f"No 0 dB gain crossover found for node '{node}'.")


def extract_tran_ripple_vpp(
    sim: SimulationResult,
    node: str,
    settle_ratio: float = 0.5,
) -> float:
    """Extract steady-state peak-to-peak ripple voltage (Vpp) from a transient sweep."""
    times = np.asarray(sim.x_values, dtype=float)
    vals = _find_waveform(sim, node)
    n = min(len(times), len(vals))
    if n == 0:
        raise ValueError("Transient waveform is empty.")
    times = times[:n]
    vals = vals[:n]

    ratio = max(0.0, min(0.99, float(settle_ratio)))
    t_start = float(times[0] + ratio * (times[-1] - times[0]))
    tail = vals[times >= t_start]
    if len(tail) == 0:
        tail = vals[-1:]
    return float(np.max(tail) - np.min(tail))


def extract_tran_droop_and_overshoot(
    sim: SimulationResult,
    node: str,
    nominal_v: float,
) -> dict[str, float]:
    """Extract voltage droop and overshoot relative to ``nominal_v``."""
    vals = _find_waveform(sim, node)
    if len(vals) == 0:
        raise ValueError("Transient waveform is empty.")

    v_min = float(np.min(vals))
    v_max = float(np.max(vals))
    droop_v = max(0.0, float(nominal_v) - v_min)
    overshoot_v = max(0.0, v_max - float(nominal_v))
    denom = abs(float(nominal_v))
    droop_pct = (droop_v / denom * 100.0) if denom > 1e-12 else 0.0
    overshoot_pct = (overshoot_v / denom * 100.0) if denom > 1e-12 else 0.0

    return {
        "droop_v": droop_v,
        "overshoot_v": overshoot_v,
        "droop_pct": droop_pct,
        "overshoot_pct": overshoot_pct,
        "min_v": v_min,
        "max_v": v_max,
    }


def extract_tran_settling_time(
    sim: SimulationResult,
    node: str,
    target_v: float,
    band_pct: float = 2.0,
) -> float:
    """Extract settling time (seconds) to stay within ``±band_pct%`` of ``target_v``."""
    times = np.asarray(sim.x_values, dtype=float)
    vals = _find_waveform(sim, node)
    n = min(len(times), len(vals))
    if n < 2:
        raise ValueError("Transient waveform requires at least 2 points.")
    times = times[:n]
    vals = vals[:n]

    band = abs(float(target_v)) * (float(band_pct) / 100.0) if abs(target_v) > 1e-12 else float(band_pct) / 100.0
    outside = np.where(np.abs(vals - float(target_v)) > band)[0]
    if len(outside) == 0:
        return 0.0

    last_out = int(outside[-1])
    if last_out >= n - 1:
        return float(times[-1] - times[0])

    # Interpolate crossing into the settling band between last_out and last_out + 1
    err0 = abs(float(vals[last_out]) - float(target_v))
    err1 = abs(float(vals[last_out + 1]) - float(target_v))
    t_cross = _interpolate_crossing_x(
        float(times[last_out]),
        float(times[last_out + 1]),
        err0,
        err1,
        band,
        log_x=False,
    )
    return max(0.0, t_cross - float(times[0]))


def extract_tran_ringing(
    sim: SimulationResult,
    node: str,
    nominal_v: float,
) -> dict[str, float]:
    """Extract peak overshoot (%) and estimated ringing frequency (Hz) via FFT/zero-crossings."""
    times = np.asarray(sim.x_values, dtype=float)
    vals = _find_waveform(sim, node)
    n = min(len(times), len(vals))
    if n < 4:
        raise ValueError("Transient waveform requires at least 4 points for ringing analysis.")
    times = times[:n]
    vals = vals[:n]

    overshoot_v = max(0.0, float(np.max(vals)) - float(nominal_v))
    denom = abs(float(nominal_v))
    peak_overshoot_pct = (overshoot_v / denom * 100.0) if denom > 1e-12 else 0.0

    centered = vals - float(nominal_v)

    # Start oscillation analysis at the first positive overshoot peak (not t=0 step start)
    peak_idx = int(np.argmax(vals))
    if peak_idx >= n - 2:
        peak_idx = int(np.argmax(np.abs(centered)))
    osc_t = times[peak_idx:]
    osc_y = centered[peak_idx:]

    zc_freq_hz = 0.0
    if len(osc_y) >= 4:
        sign_changes: list[float] = []
        for i in range(1, len(osc_y)):
            y0 = float(osc_y[i - 1])
            y1 = float(osc_y[i])
            if (y0 > 0.0 and y1 <= 0.0) or (y0 < 0.0 and y1 >= 0.0):
                t_zc = _interpolate_crossing_x(
                    float(osc_t[i - 1]),
                    float(osc_t[i]),
                    y0,
                    y1,
                    0.0,
                    log_x=False,
                )
                sign_changes.append(t_zc)
        if len(sign_changes) >= 2:
            half_periods = np.diff(sign_changes)
            valid_hp = half_periods[half_periods > 0]
            if len(valid_hp) > 0:
                zc_freq_hz = float(1.0 / (2.0 * np.median(valid_hp)))

    # Uniformly resample the active ringing segment for FFT cross-check/fallback
    fft_freq_hz = 0.0
    osc_duration = float(osc_t[-1] - osc_t[0]) if len(osc_t) >= 4 else 0.0
    if osc_duration > 0.0 and len(osc_t) >= 4:
        n_grid = max(256, min(4096, 1 << (len(osc_t) - 1).bit_length()))
        t_grid = np.linspace(float(osc_t[0]), float(osc_t[-1]), n_grid)
        y_grid = np.interp(t_grid, osc_t, osc_y)
        y_grid = y_grid - float(np.mean(y_grid))
        # Use a right-tapered cosine window so the initial ringing cycles at osc_t[0] are preserved
        taper = np.cos(0.5 * math.pi * np.linspace(0.0, 1.0, n_grid))
        spectrum = np.abs(np.fft.rfft(y_grid * taper))
        freqs = np.fft.rfftfreq(n_grid, d=osc_duration / (n_grid - 1))
        if len(spectrum) > 2:
            spectrum[0] = 0.0  # exclude DC
            peak_bin = int(np.argmax(spectrum))
            peak_mag = float(spectrum[peak_bin])
            med_mag = float(np.median(spectrum[1:]))
            if peak_bin > 0 and peak_mag > 2.0 * max(med_mag, 1e-15):
                if 1 <= peak_bin < len(spectrum) - 1:
                    alpha = float(spectrum[peak_bin - 1])
                    beta = float(spectrum[peak_bin])
                    gamma = float(spectrum[peak_bin + 1])
                    denom_p = alpha - 2.0 * beta + gamma
                    delta = 0.5 * (alpha - gamma) / denom_p if abs(denom_p) > 1e-18 else 0.0
                    df = float(freqs[1] - freqs[0])
                    fft_freq_hz = max(0.0, float(freqs[peak_bin] + delta * df))
                else:
                    fft_freq_hz = float(freqs[peak_bin])

    # Zero-crossing half-period is exact for damped sinusoids; fall back to FFT when unavailable
    ringing_freq_hz = zc_freq_hz if zc_freq_hz > 0.0 else fft_freq_hz
    return {
        "peak_overshoot_pct": peak_overshoot_pct,
        "ringing_freq_hz": ringing_freq_hz,
    }


def _infer_nominal_voltage(sim: SimulationResult, node: str) -> float:
    """Infer steady-state nominal voltage from OP or the final 15% of a transient trace."""
    op_v = _find_op_voltage(sim, node)
    if op_v is not None:
        return op_v
    vals = _find_waveform(sim, node)
    if len(vals) == 0:
        return 0.0
    tail_start = max(0, int(len(vals) * 0.85))
    return float(np.median(vals[tail_start:]))


def _measure_single_target(sim: SimulationResult, target: MetricTarget) -> float:
    """Dispatch a ``MetricTarget`` to the appropriate metric extractor."""
    key = target.name.strip().lower()

    if key in {"cutoff_hz", "ac_cutoff_hz", "fc", "f3db", "bandwidth_hz"}:
        return extract_ac_cutoff_hz(sim, target.node)

    if key in {"peaking_db", "ac_peaking_db", "passband_peaking_db", "peaking"}:
        return extract_ac_peaking_db(sim, target.node)

    if key in {"phase_margin_deg", "ac_phase_margin_deg", "phase_margin", "pm"}:
        return extract_ac_phase_margin_deg(sim, target.node)

    if key in {"ripple_vpp", "tran_ripple_vpp", "ripple"}:
        return extract_tran_ripple_vpp(sim, target.node)

    if key in {"droop_v", "tran_droop_v", "droop"}:
        nom = _infer_nominal_voltage(sim, target.node)
        return extract_tran_droop_and_overshoot(sim, target.node, nom)["droop_v"]

    if key in {"droop_pct", "tran_droop_pct"}:
        nom = _infer_nominal_voltage(sim, target.node)
        return extract_tran_droop_and_overshoot(sim, target.node, nom)["droop_pct"]

    if key in {"overshoot_v", "tran_overshoot_v"}:
        nom = _infer_nominal_voltage(sim, target.node)
        return extract_tran_droop_and_overshoot(sim, target.node, nom)["overshoot_v"]

    if key in {"overshoot_pct", "peak_overshoot_pct", "tran_overshoot_pct"}:
        nom = _infer_nominal_voltage(sim, target.node)
        return extract_tran_ringing(sim, target.node, nom)["peak_overshoot_pct"]

    if key in {"ringing_freq_hz", "tran_ringing_freq_hz"}:
        nom = _infer_nominal_voltage(sim, target.node)
        return extract_tran_ringing(sim, target.node, nom)["ringing_freq_hz"]

    if key in {"settling_time", "settling_time_s", "tran_settling_time"}:
        nom = _infer_nominal_voltage(sim, target.node)
        return extract_tran_settling_time(sim, target.node, nom)

    if key in {"gain_db", "dc_gain_db", "passband_gain_db"}:
        mag_db = _find_waveform(sim, target.node, "_mag_db")
        return float(mag_db[0])

    if key in {"dc_voltage", "op_voltage", "v_dc", "v_out", "voltage"}:
        return _infer_nominal_voltage(sim, target.node)

    raise ValueError(f"Unsupported metric target name: '{target.name}'")


_UPPER_BOUND_METRICS = frozenset({
    "overshoot_pct",
    "peak_overshoot_pct",
    "tran_overshoot_pct",
    "overshoot_v",
    "tran_overshoot_v",
    "peaking_db",
    "ac_peaking_db",
    "passband_peaking_db",
    "peaking",
    "ripple_vpp",
    "tran_ripple_vpp",
    "ripple",
    "droop_v",
    "tran_droop_v",
    "droop",
    "droop_pct",
    "tran_droop_pct",
    "settling_time",
    "settling_time_s",
    "tran_settling_time",
})


def evaluate_targets(
    sim: SimulationResult,
    targets: list[MetricTarget],
) -> list[MetricEvaluation]:
    """Evaluate a list of ``MetricTarget`` specifications against a ``SimulationResult``."""
    results: list[MetricEvaluation] = []

    for target in targets:
        if not sim.ok:
            results.append(
                MetricEvaluation(
                    name=target.name,
                    measured=float("nan"),
                    unit=target.unit,
                    passed=False,
                    error_pct=None,
                    detail=f"Simulation failed: {sim.error or 'unknown error'}",
                )
            )
            continue

        try:
            measured = _measure_single_target(sim, target)
        except (KeyError, ValueError) as exc:
            results.append(
                MetricEvaluation(
                    name=target.name,
                    measured=float("nan"),
                    unit=target.unit,
                    passed=False,
                    error_pct=None,
                    detail=str(exc),
                )
            )
            continue

        if abs(target.target_value) > 1e-12:
            error_pct: float | None = (
                (measured - target.target_value) / abs(target.target_value) * 100.0
            )
        else:
            error_pct = None

        failures: list[str] = []
        if target.min_value is not None and measured < target.min_value:
            failures.append(f"below min {target.min_value:g}{target.unit}")
        if target.max_value is not None and measured > target.max_value:
            failures.append(f"above max {target.max_value:g}{target.unit}")

        # For one-sided upper-bound metrics (e.g., overshoot_pct <= 50%, peaking_db <= 0.5 dB),
        # lower is strictly better: do not penalize values below max_value via ±tolerance_pct.
        is_one_sided_upper = (
            target.max_value is not None
            and target.min_value is None
            and target.name.strip().lower() in _UPPER_BOUND_METRICS
        )
        if target.tolerance_pct is not None and not is_one_sided_upper:
            if error_pct is not None:
                if abs(error_pct) > target.tolerance_pct:
                    failures.append(
                        f"|error| {abs(error_pct):.2f}% > ±{target.tolerance_pct:g}%"
                    )
            else:
                abs_tol = target.tolerance_pct / 100.0
                if abs(measured - target.target_value) > abs_tol:
                    failures.append(
                        f"|delta| {abs(measured - target.target_value):.4g} > {abs_tol:.4g}"
                    )

        # If no explicit bounds/tolerance were specified, default to ±5% around target_value
        if (
            target.min_value is None
            and target.max_value is None
            and target.tolerance_pct is None
        ):
            if error_pct is not None:
                if abs(error_pct) > 5.0:
                    failures.append(f"|error| {abs(error_pct):.2f}% > ±5%")
            elif abs(measured - target.target_value) > 1e-6:
                failures.append(f"measured {measured:g} != target {target.target_value:g}")

        passed = len(failures) == 0
        if is_one_sided_upper:
            # For upper-bound metrics (e.g., overshoot_pct <= 50%), percentage error relative
            # to the ceiling is misleading (0.1% vs 50% would look like "-99.8% error").
            error_pct = None
        if passed:
            if is_one_sided_upper and target.max_value is not None:
                margin = float(target.max_value) - measured
                detail = (
                    f"PASS: measured {measured:.4g}{target.unit} <= "
                    f"{target.max_value:g}{target.unit} (margin +{margin:.4g}{target.unit})"
                )
            else:
                err_str = f" ({error_pct:+.2f}%)" if error_pct is not None else ""
                detail = (
                    f"PASS: measured {measured:.4g}{target.unit} vs "
                    f"target {target.target_value:.4g}{target.unit}{err_str}"
                )
        else:
            detail = (
                f"FAIL: measured {measured:.4g}{target.unit} "
                f"({'; '.join(failures)})"
            )

        results.append(
            MetricEvaluation(
                name=target.name,
                measured=measured,
                unit=target.unit,
                passed=passed,
                error_pct=round(error_pct, 4) if error_pct is not None else None,
                detail=detail,
            )
        )

    return results
