"""End-to-end verification tests for v0.4 Pro flagship benchmarks (Case 6 ~ Case 9) and Tier-1 model expansion."""
from __future__ import annotations

import shutil
from pathlib import Path

from qingpingdiao.analysis.embedded import simulate_adc_firmware_cosim
from qingpingdiao.analysis.metrics import evaluate_targets
from qingpingdiao.analysis.optimizer import optimize_parameters
from qingpingdiao.analysis.post_layout import run_post_layout_comparison
from qingpingdiao.analysis.report import generate_html_report
from qingpingdiao.analysis.root_cause import run_monte_carlo_yield
from qingpingdiao.analysis.schemas import DiagnosticReportData, MetricTarget
from qingpingdiao.eda.epcb2_parser import find_project_pcb, parse_epcb2
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.eprj3_topology_writer import (
    TopologyPatchAction,
    apply_topology_patch_to_esch2,
)
from qingpingdiao.eda.eprj3_writer import apply_parameter_updates
from qingpingdiao.eda.lcsc_catalog import build_bom_eco_items
from qingpingdiao.spice.builtin_models import lookup_builtin_model
from qingpingdiao.spice.models import decode_lcsc_passive_value, resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

BENCH_DIR = Path(__file__).resolve().parents[1] / "benchmarks"


def test_v04_tier1_industrial_models_registered() -> None:
    """Verify newly added Tier-1 industrial SPICE models are indexed."""
    for part in ("SS34", "SMBJ5.0A", "OP07", "NE555P", "TP4056", "MMBT3904"):
        entry = lookup_builtin_model(part)
        assert entry is not None, f"Missing Tier-1 model for {part}"
        assert entry.card.strip()


def test_lcsc_eia_passive_decoder() -> None:
    """Verify LCSC/EIA passive manufacturer part number decoding."""
    assert decode_lcsc_passive_value("CC0603KRX7R9BB104", "C") == "100n"
    assert decode_lcsc_passive_value("0603B103K500NT", "C") == "10n"
    assert decode_lcsc_passive_value("0603WAF1002T5E", "R") == "10k"


def test_case6_buck_pdn_4layer_closed_loop(tmp_path: Path) -> None:
    """Case 6: 38-component 24V->5V Buck + 4-layer PDN PCB -> E24 tune R_FB1 -> ECO -> Post-Layout -> HTML."""
    work = tmp_path / "case6_buck_pdn_4layer"
    shutil.copytree(BENCH_DIR / "case6_buck_pdn_4layer", work)
    proj = work / "case6_buck_pdn_4layer.eprj3"

    sch = parse_eprj3_project(proj)
    assert len(sch.components) == 38
    res = resolve_models(sch)
    assert res.missing_designators == []

    pcb_path = find_project_pcb(proj)
    assert pcb_path is not None
    pcb = parse_epcb2(pcb_path)
    assert pcb.track_count >= 20
    assert pcb.via_count >= 12

    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="V24", node_pos="V24_IN", node_neg="0", kind="dc", params={"dc": 24.0})],
        probe_nodes=["VOUT_5V", "VFB", "V_EMI"],
    )
    targets = [MetricTarget(name="dc_voltage", node="VOUT_5V", target_value=5.0, unit="V", tolerance_pct=3.0)]

    runner = NgspiceRunner()
    before_sim = runner.run_netlist(runner.build_netlist(sch, res, req), req)
    assert before_sim.ok
    before_m = evaluate_targets(before_sim, targets)
    assert not before_m[0].passed
    assert before_m[0].measured < 3.5

    opt = optimize_parameters(sch, res, req, targets, ["R_FB1"], runner, series="E24")
    assert opt.ok and all(m.passed for m in opt.after_metrics)
    assert "R_FB1" in opt.tuned_values

    eco = apply_parameter_updates(proj, opt.tuned_values, backup=True)
    assert eco.success
    assert eco.backup_paths

    sch_after = parse_eprj3_project(proj)
    after_sim = runner.run_netlist(runner.build_netlist(sch_after, resolve_models(sch_after), req), req)
    assert after_sim.ok
    after_m = evaluate_targets(after_sim, targets)
    assert after_m[0].passed
    assert 4.85 <= after_m[0].measured <= 5.15

    post = run_post_layout_comparison(sch_after, resolve_models(sch_after), req, targets, pcb, runner)
    assert len(post.injected_nets) >= 3

    bom = build_bom_eco_items(eco.changes)
    out_html = tmp_path / "case6_report.html"
    generate_html_report(
        DiagnosticReportData(
            project_name="case6_buck_pdn_4layer",
            goal_summary="Tune 24V->5V Buck R_FB1 to 5.0V (±3%) with 4-layer PDN Post-Layout",
            passed=True,
            before_metrics=before_m,
            after_metrics=after_m,
            post_layout=post,
            bom_eco=bom,
            netlist=after_sim.netlist,
        ),
        out_html,
    )
    assert out_html.is_file() and out_html.stat().st_size > 3000


def test_case7_bridge_ina_adc_closed_loop(tmp_path: Path) -> None:
    """Case 7: 35-component Wheatstone Bridge + 3x OP07 INA + Sallen-Key LPF + MC Yield + ADC/C99."""
    work = tmp_path / "case7_bridge_ina_adc"
    shutil.copytree(BENCH_DIR / "case7_bridge_ina_adc", work)
    proj = work / "case7_bridge_ina_adc.eprj3"

    sch = parse_eprj3_project(proj)
    assert len(sch.components) == 35
    res = resolve_models(sch)
    assert res.missing_designators == []

    req = SimulationRequest(
        sim_type="ac",
        stimuli=[
            StimulusSpec(name="V5", node_pos="V5_IN", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VSIG", node_pos="VSIG_IN", node_neg="0", kind="ac", params={"dc": 1.65, "mag": 1.0}),
        ],
        probe_nodes=["VFILT", "V_INA_OUT", "ADC_PIN"],
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    targets = [
        MetricTarget(name="cutoff_hz", node="VFILT", target_value=500.0, unit="Hz", tolerance_pct=5.0),
        MetricTarget(name="peaking_db", node="VFILT", target_value=0.0, unit="dB", max_value=0.5),
    ]

    runner = NgspiceRunner()
    before_sim = runner.run_netlist(runner.build_netlist(sch, res, req), req)
    assert before_sim.ok
    before_m = evaluate_targets(before_sim, targets)
    assert not all(m.passed for m in before_m)

    opt = optimize_parameters(sch, res, req, targets, ["R_F1", "R_F2"], runner, series="E24")
    assert opt.ok and all(m.passed for m in opt.after_metrics)

    def _parse_ohms(raw: str) -> float:
        s = raw.strip().lower().replace("ohm", "").replace("ω", "")
        mult = 1.0
        if s.endswith("meg"):
            mult, s = 1e6, s[:-3]
        elif s.endswith("k"):
            mult, s = 1e3, s[:-1]
        elif s.endswith("m"):
            mult, s = 1e-3, s[:-1]
        return float(s) * mult

    rf1_ohms = _parse_ohms(opt.tuned_values["R_F1"])
    rf2_ohms = _parse_ohms(opt.tuned_values["R_F2"])
    assert rf1_ohms >= 100.0 and rf2_ohms >= 100.0, f"Unrealistic resistor values: {opt.tuned_values}"
    assert max(rf1_ohms, rf2_ohms) / min(rf1_ohms, rf2_ohms) <= 20.0, f"Extreme R_F1/R_F2 ratio: {opt.tuned_values}"

    eco = apply_parameter_updates(proj, opt.tuned_values, backup=True)
    assert eco.success

    sch_after = parse_eprj3_project(proj)
    res_after = resolve_models(sch_after)
    after_sim = runner.run_netlist(runner.build_netlist(sch_after, res_after, req), req)
    after_m = evaluate_targets(after_sim, targets)
    assert all(m.passed for m in after_m)

    mc_reports = run_monte_carlo_yield(sch_after, res_after, req, targets, runner, n_runs=15, seed=42)
    assert len(mc_reports) >= 1
    assert mc_reports[0].total_runs == 15
    assert 0.0 <= mc_reports[0].yield_pct <= 100.0

    # Real ngspice .tran simulation with sinusoidal input + high-frequency ripple -> 12-bit SAR ADC + C99 IIR co-sim
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=[
            StimulusSpec(name="V5", node_pos="V5_IN", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(
                name="VSIG",
                node_pos="VSIG_IN",
                node_neg="0",
                kind="sine",
                params={"vo": 1.65, "va": 0.25, "freq": 1200.0},
            ),
        ],
        probe_nodes=["VFILT", "ADC_PIN"],
        tran_step="50u",
        tran_stop="10m",
    )
    tran_sim = runner.run_netlist(runner.build_netlist(sch_after, res_after, tran_req), tran_req)
    assert tran_sim.ok
    assert len(tran_sim.x_values) >= 50
    adc_key = next(k for k in tran_sim.waveforms if "adc_pin" in k.lower())
    cosim = simulate_adc_firmware_cosim(
        tran_sim.x_values,
        tran_sim.waveforms[adc_key],
        vref_v=3.3,
        adc_bits=12,
        iir_alpha=0.25,
    )
    assert cosim.ripple_reduction_pct > 25.0


def test_case8_hbridge_motor_drv_snubber_closed_loop(tmp_path: Path) -> None:
    """Case 8: 40-component MOSFET H-Bridge inductive switching -> RC snubber writeback -> overshoot drop."""
    work = tmp_path / "case8_hbridge_motor_drv"
    shutil.copytree(BENCH_DIR / "case8_hbridge_motor_drv", work)
    proj = work / "case8_hbridge_motor_drv.eprj3"

    sch = parse_eprj3_project(proj)
    assert len(sch.components) == 40
    comp_by_des = {c.designator: c for c in sch.components}
    assert comp_by_des["Q1"].value == "IRLZ44N"
    assert comp_by_des["Q4"].value == "AO3401"
    res = resolve_models(sch)
    assert res.missing_designators == []

    req = SimulationRequest(
        sim_type="tran",
        stimuli=[
            StimulusSpec(name="VMOT", node_pos="VMOT", node_neg="0", kind="dc", params={"dc": 12.0}),
            StimulusSpec(name="V5L", node_pos="V5_LOGIC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(
                name="VPWM",
                node_pos="PWM_A",
                node_neg="0",
                kind="pulse",
                params={"v1": 0.0, "v2": 5.0, "td": "2u", "tr": "20n", "tf": "20n", "pw": "25u", "per": "50u"},
            ),
        ],
        probe_nodes=["SW_A", "SW_B", "ISNS_OUT"],
        tran_step="50n",
        tran_stop="100u",
    )
    targets = [MetricTarget(name="overshoot_pct", node="SW_A", target_value=12.0, unit="%", max_value=50.0)]

    runner = NgspiceRunner()
    before_sim = runner.run_netlist(runner.build_netlist(sch, res, req), req)
    assert before_sim.ok
    swb_key = next(k for k in before_sim.waveforms if "sw_b" in k.lower())
    assert sum(before_sim.waveforms[swb_key]) / len(before_sim.waveforms[swb_key]) > 11.0
    before_m = evaluate_targets(before_sim, targets)
    assert not before_m[0].passed
    assert before_m[0].measured > 80.0

    # Write RC snubber directly into .esch2 and verify clean B3 naming + overshoot suppression
    patch_res = apply_topology_patch_to_esch2(
        proj,
        actions=[
            TopologyPatchAction(
                kind="rc_snubber",
                target_net="SW_A",
                return_net="GND",
                values={"R": "47", "C": "10n"},
                designator_prefix="R_SNUB1",
            )
        ],
        backup=True,
    )
    assert patch_res.ok
    assert patch_res.added_designators == ["R_SNUB1", "C_SNUB1"]
    assert patch_res.backup_path

    sch_after = parse_eprj3_project(proj)
    assert len(sch_after.components) == 42
    after_sim = runner.run_netlist(runner.build_netlist(sch_after, resolve_models(sch_after), req), req)
    assert after_sim.ok
    after_m = evaluate_targets(after_sim, targets)
    assert after_m[0].passed
    assert after_m[0].measured < 50.0


def test_case9_breath555_real_board_closed_loop(tmp_path: Path) -> None:
    """Case 9: Real 28-component JLCEDA Pro BREATH-555 board + 194-track PCB1.epcb2 -> E24 tune R4 -> ECO."""
    work = tmp_path / "case9_breath555_real_board"
    shutil.copytree(BENCH_DIR / "case9_breath555_real_board", work)
    proj = work / "BREATH-555.eprj3"

    sch = parse_eprj3_project(proj)
    assert len(sch.components) == 28
    res = resolve_models(sch)
    assert res.missing_designators == []

    pcb_path = find_project_pcb(proj)
    assert pcb_path is not None
    pcb = parse_epcb2(pcb_path)
    assert pcb.track_count >= 150

    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="VUSB", node_pos="VBUS", node_neg="0", kind="dc", params={"dc": 5.0})],
        probe_nodes=["VBAT", "VCC_SW", "CHG_LED_A", "CHRG_N"],
    )
    targets = [MetricTarget(name="dc_voltage", node="CHG_LED_A", target_value=2.30, unit="V", tolerance_pct=5.0)]

    runner = NgspiceRunner()
    before_sim = runner.run_netlist(runner.build_netlist(sch, res, req), req)
    assert before_sim.ok
    before_m = evaluate_targets(before_sim, targets)
    assert not before_m[0].passed
    assert before_m[0].measured > 4.0  # R4=15 ohm over-current defect

    opt = optimize_parameters(sch, res, req, targets, ["R4"], runner, series="E24")
    assert opt.ok and all(m.passed for m in opt.after_metrics)
    assert opt.tuned_values["R4"] in ("300", "330", "360")

    eco = apply_parameter_updates(proj, opt.tuned_values, backup=True)
    assert eco.success
    assert eco.backup_paths

    sch_after = parse_eprj3_project(proj)
    after_sim = runner.run_netlist(runner.build_netlist(sch_after, resolve_models(sch_after), req), req)
    assert after_sim.ok
    after_m = evaluate_targets(after_sim, targets)
    assert after_m[0].passed
    assert 2.18 <= after_m[0].measured <= 2.42

    # Verify NE555 transient simulation converges cleanly on the real BREATH-555 board
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=[StimulusSpec(name="VUSB", node_pos="VBUS", node_neg="0", kind="dc", params={"dc": 5.0})],
        probe_nodes=["VBAT", "VCC_SW", "CHG_LED_A", "OUT_555", "CAP_NODE"],
        tran_step="100u",
        tran_stop="10m",
    )
    tran_sim = runner.run_netlist(runner.build_netlist(sch_after, resolve_models(sch_after), tran_req), tran_req)
    assert tran_sim.ok
    assert len(tran_sim.x_values) >= 20
    wf_keys_lower = {k.lower() for k in tran_sim.waveforms}
    assert "v(out_555)" in wf_keys_lower and "v(cap_node)" in wf_keys_lower
