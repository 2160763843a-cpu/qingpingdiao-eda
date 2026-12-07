"""Unit and live ngspice-47 integration tests for provisioner, convergence, and runner."""
from __future__ import annotations

import math
from pathlib import Path
from unittest.mock import patch

import pytest

from qingpingdiao.eda import parse_eprj3_project
from qingpingdiao.spice.convergence import (
    CONVERGENCE_STRATEGIES,
    detect_convergence_failure,
    inject_convergence_options,
)
from qingpingdiao.spice.provisioner import (
    NgspiceInfo,
    find_ltspice,
    find_ngspice,
    provision_ngspice,
)
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    StimulusSpec,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RC_DEMO_DIR = PROJECT_ROOT / "samples" / "rc_filter_demo"


# ---------------------------------------------------------------------------
# Unit tests: provisioner.py
# ---------------------------------------------------------------------------


def test_find_ngspice_local_installation() -> None:
    info = find_ngspice()
    assert isinstance(info, NgspiceInfo)
    assert info.backend == "ngspice"
    assert info.ready is True
    assert info.executable is not None and info.executable.is_file()
    assert "ngspice" in info.version.lower()


def test_find_ngspice_missing_explicit_path(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist_ngspice.exe"
    info = find_ngspice(explicit_path=missing)
    assert info.ready is False
    assert info.executable is None


def test_find_ltspice_returns_schema() -> None:
    info = find_ltspice()
    assert isinstance(info, NgspiceInfo)
    assert info.backend == "ltspice"


def test_provision_ngspice_reuses_existing_local_install() -> None:
    local_dir = PROJECT_ROOT / ".tools" / "ngspice"
    info = provision_ngspice(target_dir=local_dir, force=False)
    assert info.ready is True
    assert info.executable is not None and info.executable.is_file()


def test_provision_ngspice_missing_curl_raises(tmp_path: Path) -> None:
    with (
        patch("qingpingdiao.spice.provisioner.sys.platform", "win32"),
        patch("qingpingdiao.spice.provisioner.find_ngspice", return_value=NgspiceInfo(ready=False)),
        patch("qingpingdiao.spice.provisioner.shutil.which", return_value=None),
        pytest.raises(RuntimeError, match="curl"),
    ):
        provision_ngspice(target_dir=tmp_path / "fresh_ngspice")


# ---------------------------------------------------------------------------
# Unit tests: convergence.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stdout,stderr,rc",
    [
        ("doAnalyses: TRAN:  Timestep too small; time = 1e-6", "", 0),
        ("", "Warning: singular matrix:  check node vmid", 0),
        ("Error: no convergence in DC analysis", "", 1),
        ("", "Warning: Gmin stepping failed", 0),
        ("DC operating point failed", "", 1),
        ("", "tran simulation(s) aborted", 1),
    ],
)
def test_detect_convergence_failure_matches(stdout: str, stderr: str, rc: int) -> None:
    reason = detect_convergence_failure(stdout, stderr, rc)
    assert reason is not None and len(reason) > 0


def test_detect_convergence_failure_clean_run() -> None:
    stdout = "Circuit: * rc\nNo. of Data Rows : 100\nngspice-47 done\n"
    assert detect_convergence_failure(stdout, "", 0) is None


def test_inject_convergence_options_all_stages() -> None:
    base_netlist = (
        "* Test\n"
        "V1 in 0 PULSE(0 5 0 1n 1n 1m 2m)\n"
        "R1 in out 1k\n"
        "C1 out 0 100n\n"
        ".control\n"
        "tran 1u 5m\n"
        "quit\n"
        ".endc\n"
        ".end\n"
    )

    assert inject_convergence_options(base_netlist, 0) == base_netlist

    s1 = inject_convergence_options(base_netlist, 1)
    assert ".options gmin=1e-11 gminsteps=50 srcsteps=50 itl1=300 itl4=100" in s1
    assert s1.index(".options") < s1.index(".control")
    assert "uic" not in s1

    s2 = inject_convergence_options(base_netlist, 2)
    assert "method=gear" in s2
    assert "reltol=3e-3" in s2
    assert "uic" not in s2

    s3 = inject_convergence_options(base_netlist, 3)
    assert "rshunt=1e12" in s3
    assert "tran 1u 5m uic" in s3
    # Should not duplicate uic if already present
    s3_again = inject_convergence_options(s3, 3)
    assert "uic uic" not in s3_again

    with pytest.raises(ValueError):
        inject_convergence_options(base_netlist, len(CONVERGENCE_STRATEGIES))


def test_inject_convergence_options_without_control_block() -> None:
    netlist = "* Simple\nV1 a 0 5\nR1 a 0 1k\n.tran 1u 1m\n.end\n"
    s3 = inject_convergence_options(netlist, 3)
    assert s3.index(".options rshunt=1e12") < s3.index(".end")
    assert ".tran 1u 1m uic" in s3


# ---------------------------------------------------------------------------
# Live ngspice-47 integration tests on samples/rc_filter_demo
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def rc_schematic():
    return parse_eprj3_project(RC_DEMO_DIR)


@pytest.fixture(scope="module")
def runner() -> NgspiceRunner:
    r = NgspiceRunner()
    assert r.ready, "Local ngspice-47 binary is required for integration tests"
    return r


def test_rc_filter_op_and_voltage_divider_stress(runner: NgspiceRunner) -> None:
    divider_netlist = (
        "* DC divider stress test\n"
        "V1 vin 0 DC 10\n"
        "R1 vin vmid 1k\n"
        "R2 vmid 0 1k\n"
        ".end\n"
    )
    req = SimulationRequest(sim_type="op")
    res = runner.run_netlist(divider_netlist, req)

    assert res.ok is True, res.error
    assert abs(res.op_voltages["vin"] - 10.0) < 1e-6
    assert abs(res.op_voltages["vmid"] - 5.0) < 1e-6

    r1_stress = next((s for s in res.branch_stresses if s.designator.upper() == "R1"), None)
    assert r1_stress is not None
    assert r1_stress.peak_voltage_v == pytest.approx(5.0, abs=1e-4)
    assert r1_stress.rms_current_a == pytest.approx(0.005, abs=1e-6)
    assert r1_stress.power_w == pytest.approx(0.025, abs=1e-5)

    v1_stress = next((s for s in res.branch_stresses if s.designator.upper() == "V1"), None)
    assert v1_stress is not None
    assert v1_stress.rms_current_a == pytest.approx(0.005, abs=1e-6)
    assert v1_stress.power_w == pytest.approx(0.05, abs=1e-5)


def test_rc_filter_ac_sweep_cutoff_matches_formula(rc_schematic, runner: NgspiceRunner) -> None:
    req = SimulationRequest(
        sim_type="ac",
        stimuli=[StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VIN", "VOUT"],
        ac_points_per_dec=100,
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    res = runner.run_schematic(rc_schematic, ModelResolutionReport(), req)

    assert res.ok is True, res.error
    assert res.x_name == "frequency"
    assert len(res.x_values) > 200
    assert "v(vout)_mag_db" in res.waveforms
    assert "v(vout)_phase_deg" in res.waveforms

    # Theoretical fc = 1 / (2 * pi * 1600 * 100e-9) = 994.718 Hz
    fc_expected = 1.0 / (2.0 * math.pi * 1600.0 * 100e-9)
    mags = res.waveforms["v(vout)_mag_db"]
    phases = res.waveforms["v(vout)_phase_deg"]

    # Find point closest to -3.0103 dB
    idx_3db = min(range(len(mags)), key=lambda i: abs(mags[i] - (-3.0103)))
    fc_measured = res.x_values[idx_3db]
    phase_at_fc = phases[idx_3db]

    rel_err = abs(fc_measured - fc_expected) / fc_expected
    assert rel_err < 0.02, f"Expected fc~{fc_expected:.1f} Hz, got {fc_measured:.1f} Hz"
    assert abs(phase_at_fc - (-45.0)) < 2.0, f"Expected phase~-45 deg, got {phase_at_fc:.2f} deg"
    assert len(res.convergence_attempts) == 1
    assert res.convergence_attempts[0].succeeded is True


def test_rc_filter_tran_step_response_and_stress(rc_schematic, runner: NgspiceRunner) -> None:
    req = SimulationRequest(
        sim_type="tran",
        stimuli=[
            StimulusSpec(
                name="V1",
                node_pos="VIN",
                node_neg="0",
                kind="pulse",
                params={"v1": 0, "v2": 5.0, "td": 0, "tr": "1n", "tf": "1n", "pw": "5m", "per": "10m"},
            )
        ],
        probe_nodes=["VIN", "VOUT"],
        tran_step="2u",
        tran_stop="2m",
    )
    res = runner.run_schematic(rc_schematic, ModelResolutionReport(), req)

    assert res.ok is True, res.error
    assert res.x_name == "time"
    vout = res.waveforms["v(vout)"]
    assert len(vout) > 100

    # At t = tau = R * C = 160 us, Vout should be ~ 5 * (1 - 1/e) = 3.1606 V
    tau = 1600.0 * 100e-9
    idx_tau = min(range(len(res.x_values)), key=lambda i: abs(res.x_values[i] - tau))
    expected_v_tau = 5.0 * (1.0 - math.exp(-1.0))
    assert abs(vout[idx_tau] - expected_v_tau) < 0.15

    # Steady-state near t = 2 ms (> 12*tau) should be ~ 5.0 V
    assert abs(vout[-1] - 5.0) < 0.05

    # Verify BranchStress computed for R1
    r1_stress = next((s for s in res.branch_stresses if s.designator.upper() == "R1"), None)
    assert r1_stress is not None
    assert r1_stress.peak_voltage_v is not None and r1_stress.peak_voltage_v > 4.5
    assert r1_stress.rms_current_a is not None and r1_stress.rms_current_a > 0.0
    assert r1_stress.power_w is not None and r1_stress.power_w > 0.0


def test_rc_filter_temp_sweep(rc_schematic, runner: NgspiceRunner) -> None:
    req = SimulationRequest(
        sim_type="temp_sweep",
        stimuli=[StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VOUT"],
        ac_points_per_dec=20,
        ac_fstart=100.0,
        ac_fstop=10000.0,
        temperatures=[-40.0, 25.0, 85.0],
    )
    res = runner.run_schematic(rc_schematic, ModelResolutionReport(), req)

    assert res.ok is True, res.error
    assert res.sim_type == "temp_sweep"
    assert set(res.corners.keys()) == {"T=-40C", "T=25C", "T=85C"}
    for corner_waves in res.corners.values():
        assert "v(vout)_mag_db" in corner_waves
        assert len(corner_waves["v(vout)_mag_db"]) == len(res.x_values)


def test_rc_filter_monte_carlo_reproducible(rc_schematic, runner: NgspiceRunner) -> None:
    req = SimulationRequest(
        sim_type="monte_carlo",
        stimuli=[StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VOUT"],
        ac_points_per_dec=20,
        ac_fstart=100.0,
        ac_fstop=10000.0,
        mc_runs=5,
        mc_tolerance=0.10,
        mc_seed=12345,
    )
    res1 = runner.run_schematic(rc_schematic, ModelResolutionReport(), req)
    res2 = runner.run_schematic(rc_schematic, ModelResolutionReport(), req)

    assert res1.ok is True, res1.error
    assert res2.ok is True, res2.error
    assert len(res1.corners) == 5
    assert res1.corners == res2.corners

    # Verify perturbed runs actually differ from each other near cutoff
    mid_idx = len(res1.x_values) // 2
    mid_vals = [w["v(vout)_mag_db"][mid_idx] for w in res1.corners.values()]
    assert len({round(v, 6) for v in mid_vals}) > 1


def test_rc_filter_pwm_pulse_stimulus(rc_schematic, runner: NgspiceRunner) -> None:
    # 10 kHz, 50% duty, 0..3.3V PWM filtered by ~1 kHz RC filter -> DC average ~1.65 V
    req = SimulationRequest(
        sim_type="tran",
        stimuli=[
            StimulusSpec(
                name="VPWM",
                node_pos="VIN",
                node_neg="0",
                kind="pulse",
                params={"v1": 0, "v2": 3.3, "freq": "10k", "duty": 0.5, "tr": "10n", "tf": "10n"},
            )
        ],
        probe_nodes=["VIN", "VOUT"],
        tran_step="2u",
        tran_stop="3m",
    )
    res = runner.run_schematic(rc_schematic, ModelResolutionReport(), req)

    assert res.ok is True, res.error
    vout = res.waveforms["v(vout)"]
    # Average over final 1 ms (settled PWM ripple)
    tail = [v for t, v in zip(res.x_values, vout) if t >= 2e-3]
    assert len(tail) > 50
    avg_vout = sum(tail) / len(tail)
    assert abs(avg_vout - 1.65) < 0.15, f"Expected PWM average ~1.65 V, got {avg_vout:.3f} V"


def test_convergence_self_healing_floating_node(runner: NgspiceRunner) -> None:
    # Deliberate floating mid-node between two series capacitors with no DC path to ground.
    # Stages 0..2 hit singular matrix / gmin stepping failure; Stage 3 (rshunt=1e12 + uic) heals it!
    floating_netlist = (
        "* Floating capacitor divider (no DC path on vmid)\n"
        "V1 vin 0 PULSE(0 5 0 1u 1u 1m 2m)\n"
        "C1 vin vmid 100n\n"
        "C2 vmid 0 100n\n"
        ".control\n"
        "set wr_vecnames\n"
        "set wr_singlescale\n"
        "tran 10u 2m\n"
        "wrdata float_out.txt v(vin) v(vmid)\n"
        "quit\n"
        ".endc\n"
        ".end\n"
    )
    req = SimulationRequest(sim_type="tran", probe_nodes=["vin", "vmid"])
    res = runner.run_netlist(floating_netlist, req)

    assert res.ok is True, res.error
    assert len(res.convergence_attempts) > 1
    assert res.convergence_attempts[0].succeeded is False
    assert res.convergence_attempts[-1].succeeded is True
    assert res.convergence_attempts[-1].stage == 3
    assert "rshunt=1e12" in res.netlist
    assert "uic" in res.netlist
    assert "v(vmid)" in res.waveforms
    # Capacitive divider 100n / 100n divides 5V pulse to ~2.5V
    assert max(res.waveforms["v(vmid)"]) > 2.0


def test_dc_sweep_explicit_and_auto_fallback(runner: NgspiceRunner) -> None:
    divider_netlist = (
        "* DC sweep divider\n"
        "V1 vin 0 DC 10\n"
        "R1 vin vmid 1k\n"
        "R2 vmid 0 1k\n"
        ".end\n"
    )
    # 1. Auto-sweep fallback on V1 (0 -> 10V in 20 steps -> 21 points)
    req_auto = SimulationRequest(sim_type="dc", probe_nodes=["vin", "vmid"])
    res_auto = runner.run_netlist(divider_netlist, req_auto)
    assert res_auto.ok is True, res_auto.error
    assert "dc V1 0 10 0.5" in res_auto.netlist
    assert len(res_auto.x_values) == 21
    assert "v(vmid)" in res_auto.waveforms
    assert res_auto.waveforms["v(vmid)"][0] == pytest.approx(0.0, abs=1e-4)
    assert res_auto.waveforms["v(vmid)"][-1] == pytest.approx(5.0, abs=1e-4)

    # 2. Explicit dc_start/dc_stop/dc_step via StimulusSpec params
    req_explicit = SimulationRequest(
        sim_type="dc",
        stimuli=[
            StimulusSpec(
                name="V1",
                node_pos="vin",
                node_neg="0",
                kind="dc",
                params={"dc": 10.0, "dc_start": 2.0, "dc_stop": 6.0, "dc_step": 1.0},
            )
        ],
        probe_nodes=["vmid"],
    )
    res_exp = runner.run_netlist(divider_netlist, req_explicit)
    assert res_exp.ok is True, res_exp.error
    assert "dc V1 2 6 1" in res_exp.netlist
    assert len(res_exp.x_values) == 5
    assert res_exp.waveforms["v(vmid)"][0] == pytest.approx(1.0, abs=1e-4)
    assert res_exp.waveforms["v(vmid)"][-1] == pytest.approx(3.0, abs=1e-4)
