"""v0.2 tests for realistic passive parasitics, AC peaking metric, and two-stage coupled optimizer."""
from __future__ import annotations

import numpy as np
import pytest

from qingpingdiao.analysis.metrics import (
    evaluate_targets,
    extract_ac_cutoff_hz,
    extract_ac_peaking_db,
    extract_tran_ripple_vpp,
)
from qingpingdiao.analysis.optimizer import optimize_parameters
from qingpingdiao.analysis.schemas import MetricTarget
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.parasitics import (
    ParasiticConfig,
    emit_passive_with_parasitics,
    estimate_cap_esr,
    estimate_ind_dcr,
)
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    ResolvedModel,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)


def _make_buck_lc_schematic() -> SchematicModel:
    """Build a 10uH / 100uF Buck LC output stage driven at SW -> VOUT into 5 ohm load."""
    return SchematicModel(
        project_name="buck_lc_parasitics_test",
        components=[
            SchematicComponent(
                id="l1",
                designator="L1",
                value="10uH",
                numeric_value=10e-6,
                spice_value="10u",
                footprint="L_Power_7x7",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="SW", spice_node="SW", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100uF",
                numeric_value=100e-6,
                spice_value="100u",
                footprint="CP_Radial_D8.0mm",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(10, -10)),
                ],
            ),
            SchematicComponent(
                id="r1",
                designator="R1",
                value="2",
                numeric_value=2.0,
                spice_value="2",
                footprint="R2512",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(10, -10)),
                ],
            ),
        ],
        nets={
            "SW": SchematicNet(name="SW", spice_node="SW"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )


def _make_sallen_key_schematic(
    r1_val: str = "5k",
    r1_num: float = 5000.0,
    r2_val: str = "5k",
    r2_num: float = 5000.0,
) -> tuple[SchematicModel, ModelResolutionReport]:
    """Build a 2nd-order unity-gain Sallen-Key low-pass filter (C1=100nF, C2=10nF).

    Topology:
      VIN --[R1]--> VMID --[R2]--> VINP --[C2]--> GND
                      |              |
                    [C1]          U1(+ )
                      |              |---> VOUT (tied to U1(-))
                      +--------------+
    For R1=R2=5k, C1=100nF, C2=10nF: fc ~ 1007 Hz, Q ~ 1.58 (underdamped, ~4.5 dB peaking).
    For R1=20k, R2=1.2k (ratio ~16:1): fc ~ 1027 Hz, Q ~ 0.73 (peaking < 0.1 dB).
    """
    schematic = SchematicModel(
        project_name="sallen_key_lpf",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value=r1_val,
                numeric_value=r1_num,
                spice_value=r1_val,
                footprint="R0603",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="VMID", spice_node="VMID", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value=r2_val,
                numeric_value=r2_num,
                spice_value=r2_val,
                footprint="R0603",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VMID", spice_node="VMID", position=(10, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="VINP", spice_node="VINP", position=(20, 0)),
                ],
            ),
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100nF",
                numeric_value=100e-9,
                spice_value="100n",
                footprint="C0603",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VMID", spice_node="VMID", position=(10, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="VOUT", spice_node="VOUT", position=(30, 0)),
                ],
            ),
            SchematicComponent(
                id="c2",
                designator="C2",
                value="10nF",
                numeric_value=10e-9,
                spice_value="10n",
                footprint="C0603",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VINP", spice_node="VINP", position=(20, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(20, -10)),
                ],
            ),
            SchematicComponent(
                id="u1",
                designator="U1",
                value="OPAMP_BUF",
                footprint="SOT-23-5",
                pins=[
                    PinConnection(pin_number="1", pin_name="inp", net_name="VINP", spice_node="VINP", position=(20, 0)),
                    PinConnection(pin_number="2", pin_name="inn", net_name="VOUT", spice_node="VOUT", position=(20, -5)),
                    PinConnection(pin_number="3", pin_name="out", net_name="VOUT", spice_node="VOUT", position=(30, 0)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VMID": SchematicNet(name="VMID", spice_node="VMID"),
            "VINP": SchematicNet(name="VINP", spice_node="VINP"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    opamp_subckt = (
        ".subckt OPAMP_BUF inp inn out\n"
        "Rin inp inn 1e12\n"
        "E1 mid 0 inp inn 1e5\n"
        "Rout mid out 10\n"
        ".ends OPAMP_BUF"
    )
    resolved = ModelResolutionReport(
        models=[
            ResolvedModel(
                designator="R1",
                raw_value=r1_val,
                spice_prefix="R",
                confidence="passive_native",
            ),
            ResolvedModel(
                designator="R2",
                raw_value=r2_val,
                spice_prefix="R",
                confidence="passive_native",
            ),
            ResolvedModel(
                designator="C1",
                raw_value="100nF",
                spice_prefix="C",
                confidence="passive_native",
            ),
            ResolvedModel(
                designator="C2",
                raw_value="10nF",
                spice_prefix="C",
                confidence="passive_native",
            ),
            ResolvedModel(
                designator="U1",
                raw_value="OPAMP_BUF",
                spice_prefix="X",
                model_name="OPAMP_BUF",
                subckt_or_model_card=opamp_subckt,
                confidence="tier2_behavioral_macro",
                pin_order=["inp", "inn", "out"],
            ),
        ]
    )
    return schematic, resolved


# ---------------------------------------------------------------------------
# Unit tests: parasitics.py
# ---------------------------------------------------------------------------


def test_estimate_cap_esr_and_ind_dcr_ranges() -> None:
    # Small MLCC (<= 100nF): ~0.015 - 0.05 ohm
    esr_100n = estimate_cap_esr(100e-9, "C0603")
    esr_100p = estimate_cap_esr(100e-12, "C0402")
    assert 0.01 <= esr_100n <= 0.05
    assert 0.01 <= esr_100p <= 0.05

    # Bulk electrolytic (>= 47uF): ~0.12 - 0.20 ohm
    esr_100u = estimate_cap_esr(100e-6, "CP_Radial_D8")
    esr_470u = estimate_cap_esr(470e-6, "Electrolytic_10mm")
    assert 0.12 <= esr_100u <= 0.20
    assert 0.10 <= esr_470u <= 0.20
    assert esr_100u > esr_100n * 4.0

    # Power inductor (10uH): ~0.05 ohm
    dcr_10u = estimate_ind_dcr(10e-6, "L_Power_7x7")
    assert dcr_10u == pytest.approx(0.05, rel=0.2)

    # Small SMD inductor has higher DCR than power inductor
    dcr_small_smd = estimate_ind_dcr(10e-6, "L0603")
    assert dcr_small_smd > dcr_10u


def test_emit_passive_with_parasitics_split_and_toggle() -> None:
    cfg_on = ParasiticConfig(enabled=True, mlcc_esr_ohm=0.02, bulk_esr_ohm=0.15, ind_dcr_ohm=0.05)
    cfg_off = ParasiticConfig(enabled=False)

    cap_lines = emit_passive_with_parasitics("C1", "VOUT", "0", "100u", "CP_Radial", cfg_on)
    assert len(cap_lines) == 2
    assert cap_lines[0] == "C1 VOUT C1_esr 100u"
    assert cap_lines[1].startswith("R_ESR_C1 C1_esr 0 ")

    ind_lines = emit_passive_with_parasitics("L1", "SW", "VOUT", "10u", "L_Power", cfg_on)
    assert len(ind_lines) == 2
    assert ind_lines[0] == "L1 SW L1_dcr 10u"
    assert ind_lines[1].startswith("R_DCR_L1 L1_dcr VOUT ")

    res_lines = emit_passive_with_parasitics("R1", "VIN", "VOUT", "1.6k", "R0603", cfg_on)
    assert res_lines == ["R1 VIN VOUT 1.6k"]

    # Disabled toggle emits ideal single-line cards
    assert emit_passive_with_parasitics("C1", "VOUT", "0", "100u", "CP_Radial", cfg_off) == [
        "C1 VOUT 0 100u"
    ]
    assert emit_passive_with_parasitics("L1", "SW", "VOUT", "10u", "L_Power", cfg_off) == [
        "L1 SW VOUT 10u"
    ]


# ---------------------------------------------------------------------------
# Live ngspice-47 test: bulk cap ESR increases Buck output ripple vs ideal
# ---------------------------------------------------------------------------


def test_live_ngspice_buck_bulk_cap_esr_increases_ripple() -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice executable not available in environment")

    schematic = _make_buck_lc_schematic()
    resolved = ModelResolutionReport()
    base_stim = [
        StimulusSpec(
            name="VSW",
            node_pos="SW",
            node_neg="0",
            kind="pulse",
            params={"v1": 0.0, "v2": 10.0, "freq": "100k", "duty": 0.5, "tr": "20n", "tf": "20n"},
        )
    ]

    req_ideal = SimulationRequest(
        sim_type="tran",
        stimuli=base_stim,
        probe_nodes=["VOUT"],
        tran_step="500n",
        tran_stop="4m",
        include_parasitics=False,
    )
    req_real = SimulationRequest(
        sim_type="tran",
        stimuli=base_stim,
        probe_nodes=["VOUT"],
        tran_step="500n",
        tran_stop="4m",
        include_parasitics=True,
    )

    sim_ideal = runner.run_schematic(schematic, resolved, req_ideal)
    sim_real = runner.run_schematic(schematic, resolved, req_real)

    assert sim_ideal.ok is True, sim_ideal.error
    assert sim_real.ok is True, sim_real.error
    assert "R_ESR_C1" not in sim_ideal.netlist
    assert "R_ESR_C1" in sim_real.netlist
    assert "R_DCR_L1" in sim_real.netlist

    ripple_ideal = extract_tran_ripple_vpp(sim_ideal, "VOUT", settle_ratio=0.85)
    ripple_real = extract_tran_ripple_vpp(sim_real, "VOUT", settle_ratio=0.85)

    # With 10uH inductor at 100kHz, delta_I_L ~ 2.5A; 0.15 ohm ESR adds ~375 mVpp ripple
    assert ripple_real > ripple_ideal * 3.0, (
        f"Expected parasitic Buck ripple ({ripple_real:.4f}V) >> ideal ({ripple_ideal:.4f}V)"
    )


# ---------------------------------------------------------------------------
# Metrics tests: extract_ac_peaking_db & evaluate_targets dispatch
# ---------------------------------------------------------------------------


def test_extract_ac_peaking_db_on_underdamped_sallen_key() -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice executable not available in environment")

    schematic, resolved = _make_sallen_key_schematic(r1_val="5k", r1_num=5000.0, r2_val="5k", r2_num=5000.0)
    req = SimulationRequest(
        sim_type="ac",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VOUT"],
        ac_points_per_dec=80,
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    sim = runner.run_schematic(schematic, resolved, req)
    assert sim.ok is True, sim.error

    peaking = extract_ac_peaking_db(sim, "VOUT")
    # Q ~ 1.58 -> theoretical peaking ~ 4.4 dB
    assert peaking > 3.0, f"Expected significant peaking (>3 dB) for Q~1.58, got {peaking:.2f} dB"

    evals = evaluate_targets(
        sim,
        [MetricTarget(name="peaking_db", node="VOUT", target_value=0.0, max_value=0.5, unit="dB")],
    )
    assert len(evals) == 1
    assert evals[0].passed is False
    assert evals[0].measured == pytest.approx(peaking, rel=1e-6)


def test_evaluate_targets_dispatches_all_v02_metrics() -> None:
    freqs = np.logspace(1, 5, 201)
    # 2nd-order resonant transfer function with Q=2 -> peaking > 6 dB
    s = 1j * freqs / 1000.0
    h = 1.0 / (s * s + s / 2.0 + 1.0)
    ac_sim = SimulationResult(
        ok=True,
        sim_type="ac",
        x_name="frequency",
        x_values=freqs.tolist(),
        waveforms={
            "v(vout)_mag_db": (20.0 * np.log10(np.abs(h))).tolist(),
            "v(vout)_phase_deg": np.rad2deg(np.angle(h)).tolist(),
        },
    )
    ac_evals = evaluate_targets(
        ac_sim,
        [
            MetricTarget(name="cutoff_hz", node="VOUT", target_value=1400.0, unit="Hz", tolerance_pct=20.0),
            MetricTarget(name="peaking_db", node="VOUT", target_value=0.0, max_value=10.0, unit="dB"),
            MetricTarget(name="phase_margin_deg", node="VOUT", target_value=45.0, min_value=10.0, unit="deg"),
        ],
    )
    assert all(not np.isnan(e.measured) for e in ac_evals)
    assert ac_evals[1].measured > 5.0

    t = np.linspace(0.0, 4e-3, 1001)
    v = 3.3 * (1.0 - np.exp(-t / 0.3e-3) * np.cos(2.0 * np.pi * 2000.0 * t))
    tran_sim = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(vout)": v.tolist()},
        op_voltages={"vout": 3.3},
    )
    tran_evals = evaluate_targets(
        tran_sim,
        [
            MetricTarget(name="ripple_vpp", node="VOUT", target_value=0.0, max_value=1.0, unit="V"),
            MetricTarget(name="droop_v", node="VOUT", target_value=0.0, max_value=4.0, unit="V"),
            MetricTarget(name="overshoot_pct", node="VOUT", target_value=0.0, max_value=100.0, unit="%"),
            MetricTarget(name="settling_time_s", node="VOUT", target_value=0.0, max_value=5e-3, unit="s"),
            MetricTarget(name="dc_voltage", node="VOUT", target_value=3.3, unit="V", tolerance_pct=5.0),
        ],
    )
    assert all(not np.isnan(e.measured) for e in tran_evals)
    assert all(e.passed for e in tran_evals)


# ---------------------------------------------------------------------------
# Live ngspice-47 test: 2-stage coupled multi-parameter optimization
# ---------------------------------------------------------------------------


def test_live_ngspice_two_stage_coupled_sallen_key_optimization() -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice executable not available in environment")

    # Start severely detuned (R1=10k, R2=10k -> fc~503 Hz FAIL, peaking~4.5 dB FAIL)
    schematic, resolved = _make_sallen_key_schematic(
        r1_val="10k",
        r1_num=10000.0,
        r2_val="10k",
        r2_num=10000.0,
    )
    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VOUT"],
        ac_points_per_dec=50,
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    targets = [
        MetricTarget(
            name="cutoff_hz",
            node="VOUT",
            target_value=1000.0,
            unit="Hz",
            tolerance_pct=5.0,
        ),
        MetricTarget(
            name="peaking_db",
            node="VOUT",
            target_value=0.0,
            max_value=0.5,
            unit="dB",
        ),
    ]

    opt = optimize_parameters(
        schematic=schematic,
        resolved=resolved,
        request=ac_req,
        targets=targets,
        tunable_designators=["R1", "R2"],
        runner=runner,
        series="E24",
        use_lhs=True,
        lhs_samples=12,
        joint_discrete_search=True,
    )

    assert opt.ok is True, f"Optimization failed: after_metrics={opt.after_metrics}, notes={opt.notes}"
    # Both targets failed before optimization
    assert opt.before_metrics[0].passed is False
    assert opt.before_metrics[1].passed is False
    # Both targets pass after 2-stage coupled optimization with E24 parts
    assert opt.after_metrics[0].passed is True
    assert opt.after_metrics[1].passed is True
    assert abs(opt.after_metrics[0].measured - 1000.0) <= 50.0
    assert opt.after_metrics[1].measured <= 0.5
    assert "R1" in opt.tuned_values and "R2" in opt.tuned_values
    assert opt.iterations > 12

    # Independent re-verification of chosen E24 values in ngspice
    verify_sim = runner.run_schematic(schematic, resolved, ac_req, param_overrides=opt.tuned_values)
    assert verify_sim.ok is True
    assert abs(extract_ac_cutoff_hz(verify_sim, "VOUT") - 1000.0) <= 50.0
    assert extract_ac_peaking_db(verify_sim, "VOUT") <= 0.5
