"""Unit and live ngspice closed-loop tests for analysis metrics, root cause, and optimizer."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from qingpingdiao.analysis.metrics import (
    evaluate_targets,
    extract_ac_cutoff_hz,
    extract_ac_phase_margin_deg,
    extract_tran_droop_and_overshoot,
    extract_tran_ringing,
    extract_tran_ripple_vpp,
    extract_tran_settling_time,
)
from qingpingdiao.analysis.optimizer import (
    check_soa_derating,
    optimize_parameters,
    snap_standard_value,
)
from qingpingdiao.analysis.root_cause import hunt_worst_corners, rank_sensitivity
from qingpingdiao.analysis.schemas import MetricTarget
from qingpingdiao.eda import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
    parse_eprj3_project,
)
from qingpingdiao.spice import (
    BranchStress,
    NgspiceRunner,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
    resolve_models,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_RC_DEMO_DIR = _REPO_ROOT / "samples" / "rc_filter_demo"


# ---------------------------------------------------------------------------
# Waveform metrics unit tests
# ---------------------------------------------------------------------------


def test_extract_ac_cutoff_hz_first_order_lowpass() -> None:
    fc_true = 1000.0
    freqs = np.logspace(1, 5, 401)
    h = 1.0 / (1.0 + 1j * (freqs / fc_true))
    mag_db = 20.0 * np.log10(np.abs(h))
    phase_deg = np.rad2deg(np.angle(h))

    sim = SimulationResult(
        ok=True,
        sim_type="ac",
        x_name="frequency",
        x_values=freqs.tolist(),
        waveforms={
            "v(vout)_mag_db": mag_db.tolist(),
            "v(vout)_phase_deg": phase_deg.tolist(),
        },
    )
    fc = extract_ac_cutoff_hz(sim, "VOUT")
    assert abs(fc - fc_true) / fc_true < 0.005


def test_extract_ac_phase_margin_deg() -> None:
    # Construct a loop transfer function with 0 dB crossover at f = 10 kHz and phase = -120 deg -> PM = 60 deg
    freqs = np.logspace(2, 6, 401)
    mag_db = -20.0 * np.log10(freqs / 1e4)
    # Phase varies linearly in log-f from -90 deg at 1 kHz to -150 deg at 100 kHz (-120 deg at 10 kHz)
    phase_deg = -120.0 - 30.0 * np.log10(freqs / 1e4)

    sim = SimulationResult(
        ok=True,
        sim_type="ac",
        x_name="frequency",
        x_values=freqs.tolist(),
        waveforms={
            "v(loop)_mag_db": mag_db.tolist(),
            "v(loop)_phase_deg": phase_deg.tolist(),
        },
    )
    pm = extract_ac_phase_margin_deg(sim, "loop")
    assert abs(pm - 60.0) < 0.5


def test_extract_tran_ripple_vpp() -> None:
    t = np.linspace(0.0, 10e-3, 5001)
    # Startup transient decays by ~2ms; steady-state has 50 mVpp ripple around 3.3 V
    v = 3.3 * (1.0 - np.exp(-t / 0.4e-3)) + 0.025 * np.sin(2.0 * math.pi * 5e3 * t)
    sim = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(vout)": v.tolist()},
    )
    ripple = extract_tran_ripple_vpp(sim, "VOUT", settle_ratio=0.5)
    assert abs(ripple - 0.05) < 0.002


def test_extract_tran_droop_and_overshoot() -> None:
    t = np.linspace(0.0, 2e-3, 201)
    v = np.full_like(t, 3.3)
    v[50] = 3.12  # 0.18 V droop
    v[120] = 3.45  # 0.15 V overshoot
    sim = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(vcc)": v.tolist()},
    )
    res = extract_tran_droop_and_overshoot(sim, "vcc", nominal_v=3.3)
    assert math.isclose(res["droop_v"], 0.18, rel_tol=1e-6)
    assert math.isclose(res["overshoot_v"], 0.15, rel_tol=1e-6)
    assert math.isclose(res["droop_pct"], 0.18 / 3.3 * 100.0, rel_tol=1e-6)
    assert math.isclose(res["overshoot_pct"], 0.15 / 3.3 * 100.0, rel_tol=1e-6)


def test_extract_tran_settling_time() -> None:
    tau = 1e-3
    t = np.linspace(0.0, 10e-3, 2001)
    v = 5.0 * (1.0 - np.exp(-t / tau))
    sim = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(vout)": v.tolist()},
    )
    t_settle = extract_tran_settling_time(sim, "VOUT", target_v=5.0, band_pct=2.0)
    expected = tau * math.log(50.0)  # ~3.912 ms
    assert abs(t_settle - expected) < 2e-5


def test_extract_tran_ringing() -> None:
    # Underdamped 2nd-order step response with f_d = 10 kHz, damping ratio zeta = 0.2
    f_d = 10e3
    omega_d = 2.0 * math.pi * f_d
    zeta = 0.2
    sigma = zeta * omega_d / math.sqrt(1.0 - zeta * zeta)
    t = np.linspace(0.0, 2e-3, 4001)
    nominal = 3.3
    v = nominal * (
        1.0
        - np.exp(-sigma * t)
        * (np.cos(omega_d * t) + (sigma / omega_d) * np.sin(omega_d * t))
    )
    sim = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(vout)": v.tolist()},
    )
    ring = extract_tran_ringing(sim, "VOUT", nominal_v=nominal)
    expected_overshoot_pct = 100.0 * math.exp(-math.pi * zeta / math.sqrt(1.0 - zeta * zeta))
    assert abs(ring["peak_overshoot_pct"] - expected_overshoot_pct) < 1.0
    assert abs(ring["ringing_freq_hz"] - f_d) / f_d < 0.05


def test_evaluate_targets_pass_and_fail() -> None:
    freqs = np.logspace(1, 5, 401)
    h = 1.0 / (1.0 + 1j * (freqs / 1000.0))
    sim = SimulationResult(
        ok=True,
        sim_type="ac",
        x_name="frequency",
        x_values=freqs.tolist(),
        waveforms={"v(vout)_mag_db": (20.0 * np.log10(np.abs(h))).tolist()},
    )
    targets = [
        MetricTarget(name="cutoff_hz", node="VOUT", target_value=1000.0, unit="Hz", tolerance_pct=5.0),
        MetricTarget(name="cutoff_hz", node="VOUT", target_value=2000.0, unit="Hz", tolerance_pct=5.0),
    ]
    evals = evaluate_targets(sim, targets)
    assert evals[0].passed is True
    assert evals[1].passed is False
    assert evals[1].error_pct is not None and evals[1].error_pct < -45.0


# ---------------------------------------------------------------------------
# Standard series snapping & SOA derating unit tests
# ---------------------------------------------------------------------------


def test_snap_standard_value_e12_e24_e96() -> None:
    val_24, str_24 = snap_standard_value(1591.5, "R", "E24")
    assert val_24 == pytest.approx(1600.0)
    assert str_24 == "1.6k"

    val_96, str_96 = snap_standard_value(1591.5, "R", "E96")
    assert val_96 == pytest.approx(1580.0)
    assert str_96 == "1.58k"

    val_c, str_c = snap_standard_value(9.85e-8, "C", "E12")
    assert val_c == pytest.approx(1e-7)
    assert str_c == "100nF"

    val_l, str_l = snap_standard_value(4.65e-6, "L", "E24")
    assert val_l == pytest.approx(4.7e-6)
    assert str_l == "4.7uH"

    # Decade boundary wrap: 980 -> 1k in E24
    val_wrap, str_wrap = snap_standard_value(980.0, "R", "E24")
    assert val_wrap == pytest.approx(1000.0)
    assert str_wrap == "1k"

    with pytest.raises(ValueError):
        snap_standard_value(-10.0, "R", "E24")


def test_check_soa_derating_0603_overpower_fail_recommends_1206() -> None:
    schematic = SchematicModel(
        project_name="soa_test",
        components=[
            SchematicComponent(id="r1", designator="R1", value="100", footprint="R0603"),
            SchematicComponent(id="r2", designator="R2", value="1k", footprint="R0603"),
            SchematicComponent(id="r3", designator="R3", value="10k", footprint="R0603"),
        ],
    )
    sim = SimulationResult(
        ok=True,
        sim_type="op",
        branch_stresses=[
            # 0.14 W exceeds 0603 rated 0.10 W -> FAIL; at 0.6 derating needs >= 0.233 W rated -> 1206 (0.25 W)
            BranchStress(designator="R1", peak_voltage_v=3.74, rms_current_a=0.0374, power_w=0.14),
            # 0.08 W is between 0.06 W derated and 0.10 W rated -> WARN
            BranchStress(designator="R2", peak_voltage_v=8.94, rms_current_a=0.00894, power_w=0.08),
            # 0.01 W is well below 0.06 W derated -> PASS
            BranchStress(designator="R3", peak_voltage_v=10.0, rms_current_a=0.001, power_w=0.01),
        ],
    )
    checks = check_soa_derating(schematic, sim, power_derating=0.6, voltage_derating=0.7)
    by_des = {c.designator: c for c in checks}

    assert by_des["R1"].status == "FAIL"
    assert by_des["R1"].rated_power_w == pytest.approx(0.1)
    assert by_des["R1"].derated_power_w == pytest.approx(0.06)
    assert "1206" in by_des["R1"].recommendation

    assert by_des["R2"].status == "WARN"
    assert "0805" in by_des["R2"].recommendation or "1206" in by_des["R2"].recommendation

    assert by_des["R3"].status == "PASS"
    assert by_des["R3"].recommendation == ""


# ---------------------------------------------------------------------------
# Live ngspice closed-loop test on samples/rc_filter_demo
# ---------------------------------------------------------------------------


def test_live_ngspice_rc_filter_sensitivity_corners_and_optimization() -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice executable not available in environment")

    schematic = parse_eprj3_project(_RC_DEMO_DIR)
    # Detune R1 from 1.6k to 10k so initial cutoff is ~159 Hz instead of 1 kHz
    r1 = schematic.get_component("R1")
    assert r1 is not None
    r1.value = "10k"
    r1.numeric_value = 10000.0
    r1.spice_value = "10k"

    resolved = resolve_models(schematic)
    ac_request = SimulationRequest(
        sim_type="ac",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VIN", "VOUT"],
        ac_points_per_dec=50,
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    target = MetricTarget(
        name="cutoff_hz",
        node="VOUT",
        target_value=1000.0,
        unit="Hz",
        tolerance_pct=5.0,
    )

    # 1. Sensitivity ranking
    sens = rank_sensitivity(schematic, resolved, ac_request, target, runner, perturb_pct=5.0)
    assert len(sens) == 2
    by_des = {s.designator: s for s in sens}
    assert "R1" in by_des and "C1" in by_des
    assert by_des["R1"].sensitivity_pct < 0.0
    assert by_des["C1"].sensitivity_pct < 0.0
    assert "VOUT" in by_des["R1"].net_nodes
    assert "VOUT" in by_des["C1"].net_nodes

    # 2. Worst-corner hunting (all corners fail with detuned R1=10k; sorted failing first)
    corners = hunt_worst_corners(schematic, resolved, ac_request, [target], runner)
    assert len(corners) >= 3
    assert corners[0].passed is False

    # 3. Closed-loop optimization of R1 to 1.6k (E24) for 1 kHz cutoff
    opt = optimize_parameters(
        schematic=schematic,
        resolved=resolved,
        request=ac_request,
        targets=[target],
        tunable_designators=["R1"],
        runner=runner,
        series="E24",
    )
    assert opt.ok is True
    assert opt.before_metrics[0].passed is False
    assert opt.after_metrics[0].passed is True
    assert opt.tuned_values["R1"] == "1.6k"
    assert abs(opt.after_metrics[0].measured - 1000.0) < 50.0
    assert opt.iterations > 0


def test_hunt_worst_corners_includes_load_boundary_corners() -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice executable not available in environment")

    schematic = SchematicModel(
        project_name="load_corner_test",
        components=[
            SchematicComponent(
                id="r_ser",
                designator="R1",
                value="100",
                numeric_value=100.0,
                spice_value="100",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="r_load",
                designator="R_LOAD",
                value="100",
                numeric_value=100.0,
                spice_value="100",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(10, -10)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(schematic)
    op_req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 10.0})],
        probe_nodes=["VOUT"],
    )
    target = MetricTarget(name="dc_voltage", node="VOUT", target_value=5.0, unit="V", tolerance_pct=10.0)

    corners = hunt_worst_corners(schematic, resolved, op_req, [target], runner)
    by_name = {c.corner_name: c for c in corners}

    assert "Load_Light" in by_name
    assert "Load_Heavy" in by_name
    # R1=100, R_LOAD=200 -> VOUT = 6.667V; R1=100, R_LOAD=50 -> VOUT = 3.333V
    assert by_name["Load_Light"].metrics[0].measured == pytest.approx(10.0 * 200.0 / 300.0, rel=1e-2)
    assert by_name["Load_Heavy"].metrics[0].measured == pytest.approx(10.0 * 50.0 / 150.0, rel=1e-2)
    assert by_name["Load_Light"].passed is False
    assert by_name["Load_Heavy"].passed is False


def test_evaluate_targets_one_sided_upper_bound_not_penalized_by_tolerance() -> None:
    """One-sided upper-bound metrics (e.g., overshoot_pct <= 50%) must PASS when below max_value
    even if an LLM supplies target_value=50 and tolerance_pct=0."""
    t = np.linspace(0.0, 1e-4, 200)
    # 12 V nominal with ~25% overshoot peak (15 V)
    v_ok = 12.0 + 3.0 * np.exp(-t / 1e-5) * np.sin(2.0 * math.pi * 1e5 * t)
    sim_ok = SimulationResult(
        ok=True,
        sim_type="tran",
        x_label="time",
        x_values=t.tolist(),
        waveforms={"v(vds)": v_ok.tolist()},
    )
    target = MetricTarget(
        name="overshoot_pct",
        node="VDS",
        target_value=50.0,
        unit="%",
        tolerance_pct=0.0,
        max_value=50.0,
    )
    eval_ok = evaluate_targets(sim_ok, [target])[0]
    assert eval_ok.passed is True
    assert eval_ok.measured < 50.0

    # 12 V nominal with ~75% overshoot peak (21 V) -> must FAIL (> 50%)
    v_bad = 12.0 + 9.0 * np.exp(-t / 1e-5) * np.sin(2.0 * math.pi * 1e5 * t)
    sim_bad = SimulationResult(
        ok=True,
        sim_type="tran",
        x_label="time",
        x_values=t.tolist(),
        waveforms={"v(vds)": v_bad.tolist()},
    )
    eval_bad = evaluate_targets(sim_bad, [target])[0]
    assert eval_bad.passed is False
    assert eval_bad.measured > 50.0
