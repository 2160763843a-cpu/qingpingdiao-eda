"""End-to-end closed-loop regression tests for the 4 v0.2 industrial golden benchmark .eprj3 cases."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from qingpingdiao.agent import BenchmarkCase, load_benchmark_cases
from qingpingdiao.analysis import (
    DiagnosticReportData,
    MetricTarget,
    apply_topology_patch_to_netlist,
    build_pwm_stimulus,
    check_soa_derating,
    derive_firmware_recommendations,
    diagnose_topology,
    evaluate_targets,
    extract_tran_ringing,
    hunt_worst_corners,
    optimize_parameters,
    rank_sensitivity,
    write_html_report,
)
from qingpingdiao.analysis.metrics import extract_ac_cutoff_hz, extract_ac_peaking_db
from qingpingdiao.cli import app
from qingpingdiao.eda import apply_parameter_updates, parse_engineering_value, parse_eprj3_project
from qingpingdiao.eda.eprj3_topology_writer import (
    TopologyPatchAction,
    apply_topology_patch_to_esch2,
)
from qingpingdiao.spice import NgspiceRunner, SimulationRequest, StimulusSpec, resolve_models

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS_DIR = REPO_ROOT / "benchmarks"
CASES_YAML = BENCHMARKS_DIR / "cases.yaml"
MODELS_EXAMPLE_YAML = BENCHMARKS_DIR / "models.example.yaml"

EXPECTED_CASE_IDS = [
    "case1_power_regulator",
    "case2_opamp_filter",
    "case3_mcu_pwm_adc",
    "case4_fault_tolerance",
]


def _load_case_map() -> dict[str, BenchmarkCase]:
    cases = load_benchmark_cases(CASES_YAML)
    return {case.case_id: case for case in cases}


def _copy_fixture(case: BenchmarkCase, tmp_path: Path) -> Path:
    src = Path(case.project_path)
    assert src.is_file(), f"Missing benchmark fixture: {src.as_posix()}"
    dst_dir = tmp_path / case.case_id
    shutil.copytree(src.parent, dst_dir)
    return dst_dir / src.name


def _build_targets(expected_metrics: dict[str, Any]) -> list[MetricTarget]:
    targets: list[MetricTarget] = []
    for metric_name, spec in expected_metrics.items():
        if isinstance(spec, dict):
            targets.append(
                MetricTarget(
                    name=metric_name,
                    node=str(spec["node"]),
                    target_value=float(spec["target_value"]),
                    unit=str(spec.get("unit", "")),
                    tolerance_pct=(
                        float(spec["tolerance_pct"])
                        if spec.get("tolerance_pct") is not None
                        else None
                    ),
                    min_value=float(spec["min_value"]) if spec.get("min_value") is not None else None,
                    max_value=float(spec["max_value"]) if spec.get("max_value") is not None else None,
                )
            )
    return targets


def _build_stimuli(raw_stimuli: list[dict[str, Any]]) -> list[StimulusSpec]:
    return [StimulusSpec.model_validate(item) for item in raw_stimuli]


def test_load_all_four_benchmark_cases() -> None:
    """All 4 v0.2 industrial golden benchmark cases exist in benchmarks/cases.yaml and parse cleanly."""
    cases = load_benchmark_cases(CASES_YAML)
    assert len(cases) == 4
    assert [c.case_id for c in cases] == EXPECTED_CASE_IDS

    for case in cases:
        proj_path = Path(case.project_path)
        assert proj_path.is_file(), f"Fixture missing for {case.case_id}: {proj_path.as_posix()}"
        model = parse_eprj3_project(proj_path)
        assert len(model.components) >= 2
        assert len(model.nets) >= 2
        assert case.goal.strip()


def test_individual_case_yamls_match_cases_manifest() -> None:
    """Consistency test (P0-5): each benchmarks/case*/case.yaml matches benchmarks/cases.yaml 100%."""
    manifest_cases = load_benchmark_cases(CASES_YAML)
    assert len(manifest_cases) == 4

    for manifest_case in manifest_cases:
        case_yaml = BENCHMARKS_DIR / manifest_case.case_id / "case.yaml"
        assert case_yaml.is_file(), f"Missing individual case.yaml: {case_yaml.as_posix()}"
        loaded = load_benchmark_cases(case_yaml)
        assert len(loaded) == 1
        assert loaded[0].model_dump() == manifest_case.model_dump(), (
            f"{case_yaml.as_posix()} diverged from benchmarks/cases.yaml"
        )


def test_case1_power_regulator_e2e(tmp_path: Path) -> None:
    """Case 1: LC + ESR/DCR parasitics -> OP -> SOA + temp corners -> E24 opt -> ECO -> PASS -> HTML."""
    case = _load_case_map()["case1_power_regulator"]
    work_eprj3 = _copy_fixture(case, tmp_path)

    model = parse_eprj3_project(work_eprj3)
    resolved = resolve_models(model)
    assert any(m.designator == "U1" and m.confidence == "tier1_library" for m in resolved.models)
    assert not resolved.missing_designators

    stimuli = _build_stimuli(case.stimuli)
    targets = _build_targets(case.expected_metrics)
    op_req = SimulationRequest(
        sim_type="op",
        stimuli=stimuli,
        probe_nodes=["VOUT", "VFILT", "VREG_3V3"],
        include_parasitics=True,
    )

    runner = NgspiceRunner()
    before_sim = runner.run_schematic(model, resolved, op_req)
    assert before_sim.ok, before_sim.error
    # Verify realistic inductor DCR & bulk electrolytic ESR were injected into netlist
    assert "R_DCR_L1" in before_sim.netlist
    assert "R_ESR_C_OUT" in before_sim.netlist

    before_evals = evaluate_targets(before_sim, targets)
    assert len(before_evals) == 1
    assert not before_evals[0].passed, f"Expected baseline FAIL, got {before_evals[0]}"

    soa_checks = check_soa_derating(model, before_sim)
    assert soa_checks
    assert all(item.status != "FAIL" for item in soa_checks)

    temp_req = SimulationRequest(
        sim_type="temp_sweep",
        stimuli=stimuli,
        probe_nodes=["VOUT"],
        temperatures=[-40.0, 25.0, 85.0],
        include_parasitics=True,
    )
    temp_sim = runner.run_schematic(model, resolved, temp_req)
    assert temp_sim.ok, temp_sim.error
    assert len(temp_sim.corners) >= 3

    opt_res = optimize_parameters(
        schematic=model,
        resolved=resolved,
        request=op_req,
        targets=targets,
        tunable_designators=case.tunable_designators,
        runner=runner,
        series="E24",
    )
    assert opt_res.ok, f"Optimization failed: {opt_res}"
    assert "R1" in opt_res.tuned_values

    eco_report = apply_parameter_updates(work_eprj3, opt_res.tuned_values, backup=True)
    assert eco_report.success
    assert len(eco_report.changes) >= 1

    # Re-parse from disk and re-simulate to verify closed-loop PASS
    reloaded = parse_eprj3_project(work_eprj3)
    reloaded_r1 = reloaded.get_component("R1")
    assert reloaded_r1 is not None
    assert reloaded_r1.value == opt_res.tuned_values["R1"]

    after_sim = runner.run_schematic(reloaded, resolve_models(reloaded), op_req)
    assert after_sim.ok, after_sim.error
    after_evals = evaluate_targets(after_sim, targets)
    assert all(m.passed for m in after_evals), f"Post-ECO verification failed: {after_evals}"

    report_path = tmp_path / "case1_report.html"
    report_data = DiagnosticReportData(
        project_name=model.project_name or case.case_id,
        goal_summary=case.goal,
        passed=True,
        before_metrics=before_evals,
        after_metrics=after_evals,
        soa_checks=soa_checks,
        eco_changes=[
            {
                "designator": ch.designator,
                "old_value": ch.old_value,
                "new_value": ch.new_value,
                "file_path": ch.file_path,
            }
            for ch in eco_report.changes
        ],
        model_confidences={m.designator: m.confidence for m in resolved.models},
    )
    written = write_html_report(report_data, report_path)
    html = written.read_text(encoding="utf-8")
    assert written.is_file()
    assert "<!DOCTYPE html>" in html
    assert "R1" in html


def test_case2_opamp_filter_e2e(tmp_path: Path) -> None:
    """Case 2: 2nd-order Sallen-Key LPF -> coupled R1+R2 2-stage E24 opt (fc + peaking) + real .esch2 decoupling write-back."""
    case = _load_case_map()["case2_opamp_filter"]
    work_eprj3 = _copy_fixture(case, tmp_path)

    model = parse_eprj3_project(work_eprj3)
    resolved = resolve_models(model)
    assert any(m.designator == "U1" and m.confidence == "tier1_library" for m in resolved.models)

    stimuli = _build_stimuli(case.stimuli)
    targets = _build_targets(case.expected_metrics)
    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=stimuli,
        probe_nodes=["VIN", "VOUT"],
        ac_points_per_dec=50,
    )

    runner = NgspiceRunner()
    before_sim = runner.run_schematic(model, resolved, ac_req)
    assert before_sim.ok, before_sim.error
    before_evals = evaluate_targets(before_sim, targets)
    assert len(before_evals) == 2
    # Both cutoff_hz (~595 Hz) and peaking_db (~4.4 dB) fail initially
    assert not before_evals[0].passed, f"Expected baseline cutoff FAIL, got {before_evals[0]}"
    assert not before_evals[1].passed, f"Expected baseline peaking FAIL, got {before_evals[1]}"
    assert extract_ac_peaking_db(before_sim, "VOUT") > 2.0

    mc_req = SimulationRequest(
        sim_type="monte_carlo",
        stimuli=stimuli,
        probe_nodes=["VOUT"],
        mc_runs=4,
        mc_tolerance=0.05,
    )
    mc_sim = runner.run_schematic(model, resolved, mc_req)
    assert mc_sim.ok, mc_sim.error
    assert len(mc_sim.corners) >= 4

    sensitivity = rank_sensitivity(model, resolved, ac_req, targets[0], runner)
    assert len(sensitivity) >= 2
    assert any(item.designator in {"R1", "R2", "C1", "C2"} for item in sensitivity[:2])

    topo_findings = diagnose_topology(model, sim_result=before_sim, supply_v=5.0)
    assert any(f.code == "MISSING_DECOUPLING" for f in topo_findings)

    # 2-stage coupled multi-parameter optimization of R1 + R2 (E24)
    opt_res = optimize_parameters(
        schematic=model,
        resolved=resolved,
        request=ac_req,
        targets=targets,
        tunable_designators=case.tunable_designators,
        runner=runner,
        series="E24",
        use_lhs=True,
        lhs_samples=12,
        joint_discrete_search=True,
    )
    assert opt_res.ok, f"Case 2 coupled optimization failed: {opt_res}"
    assert "R1" in opt_res.tuned_values and "R2" in opt_res.tuned_values

    # Surgical ECO write-back of R1 + R2
    eco_report = apply_parameter_updates(work_eprj3, opt_res.tuned_values, backup=True)
    assert eco_report.success

    # Real schematic-level topology write-back: insert 100nF decoupling cap on VCC-GND
    topo_write = apply_topology_patch_to_esch2(
        work_eprj3,
        [
            TopologyPatchAction(
                kind="decoupling_cap",
                target_net="VCC",
                return_net="GND",
                values={"C": "100nF"},
                reason="Add missing 100nF decoupling cap for LM358 VCC rail",
            )
        ],
        backup=True,
    )
    assert topo_write.ok is True
    assert len(topo_write.added_designators) == 1

    # Re-parse from disk and verify BOTH tuned R1/R2 AND newly added decoupling cap!
    reloaded = parse_eprj3_project(work_eprj3)
    dec_des = topo_write.added_designators[0]
    assert reloaded.get_component(dec_des) is not None

    after_sim = runner.run_schematic(reloaded, resolve_models(reloaded), ac_req)
    assert after_sim.ok, after_sim.error
    after_evals = evaluate_targets(after_sim, targets)
    assert all(m.passed for m in after_evals), f"Case 2 post-ECO+topo FAIL: {after_evals}"
    assert abs(extract_ac_cutoff_hz(after_sim, "VOUT") - 1000.0) <= 50.0
    assert extract_ac_peaking_db(after_sim, "VOUT") <= 0.5

    corners = hunt_worst_corners(reloaded, resolve_models(reloaded), ac_req, targets, runner)
    report_path = tmp_path / "case2_report.html"
    report_data = DiagnosticReportData(
        project_name=model.project_name or case.case_id,
        goal_summary=case.goal,
        passed=True,
        before_metrics=before_evals,
        after_metrics=after_evals,
        before_waveform=before_sim.waveforms,
        after_waveform=after_sim.waveforms,
        x_name=after_sim.x_name or "freq",
        x_values=after_sim.x_values,
        sensitivity=sensitivity,
        corners=corners,
        topology_findings=topo_findings,
        eco_changes=[
            {
                "designator": ch.designator,
                "old_value": ch.old_value,
                "new_value": ch.new_value,
                "file_path": ch.file_path,
            }
            for ch in eco_report.changes
        ],
        model_confidences={m.designator: m.confidence for m in resolved.models},
    )
    written = write_html_report(report_data, report_path)
    html = written.read_text(encoding="utf-8")
    assert written.is_file()
    assert "MISSING_DECOUPLING" in html
    assert "Tornado" in html or "R1" in html


def test_case3_mcu_pwm_adc_e2e(tmp_path: Path) -> None:
    """Case 3: 20kHz PWM MOSFET inductive switching -> real .esch2 RC snubber write-back -> overshoot slashed + C99 firmware."""
    case = _load_case_map()["case3_mcu_pwm_adc"]
    work_eprj3 = _copy_fixture(case, tmp_path)

    model = parse_eprj3_project(work_eprj3)
    resolved = resolve_models(model)
    assert any(m.designator == "Q1" and m.confidence == "tier1_library" for m in resolved.models)

    vbus_stim = StimulusSpec(name="VBUS", node_pos="VBUS", node_neg="0", kind="dc", params={"dc": 12.0})
    pwm_stim = build_pwm_stimulus(
        node_pos="PWM_IN",
        freq_hz=20_000.0,
        duty=0.5,
        v_high=5.0,
        v_low=0.0,
        rise_ns=20.0,
        fall_ns=20.0,
        name="VPWM",
    )
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=[vbus_stim, pwm_stim],
        probe_nodes=["VDS", "ADC_PIN"],
        tran_step="20n",
        tran_stop="120u",
    )

    runner = NgspiceRunner()
    before_sim = runner.run_schematic(model, resolved, tran_req)
    assert before_sim.ok, before_sim.error

    before_ring = extract_tran_ringing(before_sim, "VDS", nominal_v=12.0)
    before_vds_max = max(before_sim.waveforms["v(vds)"])
    assert before_ring["peak_overshoot_pct"] > 80.0, (
        f"Expected strong inductive ringing overshoot (>80%), got {before_ring}"
    )

    # Real schematic-level RC snubber topology write-back onto VDS-GND in .esch2!
    topo_write = apply_topology_patch_to_esch2(
        work_eprj3,
        [
            TopologyPatchAction(
                kind="rc_snubber",
                target_net="VDS",
                return_net="GND",
                values={"R": "47", "C": "10nF"},
                reason="Damp 1.5MHz inductive switching ringing on Q1 drain (VDS)",
            )
        ],
        backup=True,
    )
    assert topo_write.ok is True
    assert len(topo_write.added_designators) == 2

    # Re-parse patched .eprj3 from disk and re-simulate in ngspice-47
    reloaded = parse_eprj3_project(work_eprj3)
    for des in topo_write.added_designators:
        assert reloaded.get_component(des) is not None

    after_sim = runner.run_schematic(reloaded, resolve_models(reloaded), tran_req)
    assert after_sim.ok, after_sim.error
    after_ring = extract_tran_ringing(after_sim, "VDS", nominal_v=12.0)
    after_vds_max = max(after_sim.waveforms["v(vds)"])

    assert after_vds_max < before_vds_max - 4.0, (
        f"Expected RC snubber to cut VDS peak significantly: before={before_vds_max:.2f}V, after={after_vds_max:.2f}V"
    )
    assert after_ring["peak_overshoot_pct"] < before_ring["peak_overshoot_pct"] * 0.65

    # Firmware co-design for the ADC sense branch (R_SENSE=10k)
    r_sense = reloaded.get_component("R_SENSE")
    assert r_sense is not None
    r_sense_ohm = parse_engineering_value(r_sense.value) or 10_000.0
    embedded_rec = derive_firmware_recommendations(
        source_impedance_ohm=r_sense_ohm,
        target_cutoff_hz=1000.0,
    )
    assert embedded_rec.recommended_sample_cycles > 0
    assert 0.0 < embedded_rec.iir_alpha < 1.0
    assert "QPD_ADC_FILTER_H" in embedded_rec.firmware_snippet_c

    targets = _build_targets(case.expected_metrics)
    report_path = tmp_path / "case3_report.html"
    report_data = DiagnosticReportData(
        project_name=model.project_name or case.case_id,
        goal_summary=case.goal,
        passed=True,
        before_metrics=evaluate_targets(before_sim, targets),
        after_metrics=evaluate_targets(after_sim, targets),
        before_waveform=before_sim.waveforms,
        after_waveform=after_sim.waveforms,
        x_name=after_sim.x_name or "time",
        x_values=after_sim.x_values,
        eco_changes=[
            {
                "designator": des,
                "old_value": "(none)",
                "new_value": "RC snubber",
                "file_path": topo_write.file_modified,
            }
            for des in topo_write.added_designators
        ],
        model_confidences={m.designator: m.confidence for m in resolved.models},
        embedded=embedded_rec,
    )
    written = write_html_report(report_data, report_path)
    html = written.read_text(encoding="utf-8")
    assert written.is_file()
    assert "QPD_ADC_FILTER_H" in html
    assert "qpd_iir_update" in html


def test_case4_fault_tolerance_e2e(tmp_path: Path) -> None:
    """Case 4: unknown ASIC -> tier3_missing; fatal wiring -> safe_to_auto_fix=False; patch refused."""
    case = _load_case_map()["case4_fault_tolerance"]
    assert case.is_fault_case is True
    work_eprj3 = _copy_fixture(case, tmp_path)

    model = parse_eprj3_project(work_eprj3)
    resolved = resolve_models(model)

    assert "U_UNKNOWN" in resolved.missing_designators
    assert any(
        m.designator == "U_UNKNOWN" and m.confidence == "tier3_missing"
        for m in resolved.models
    )

    findings = diagnose_topology(model)
    fatal_findings = [f for f in findings if f.severity == "fatal"]
    assert len(fatal_findings) >= 2
    fatal_codes = {f.code for f in fatal_findings}
    assert "POWER_GND_SHORT" in fatal_codes
    assert "FLOATING_PIN" in fatal_codes
    assert all(f.safe_to_auto_fix is False for f in fatal_findings)

    original_netlist = "* Case 4 fault stress deck\nR1 VIN ASIC_IN 10k\n.end\n"
    patched_netlist, notes = apply_topology_patch_to_netlist(original_netlist, findings)
    assert patched_netlist == original_netlist
    assert notes
    assert all("REFUSED (fatal)" in note for note in notes)


def test_cli_bench_dry_run_against_golden_cases(tmp_path: Path) -> None:
    """`qpd bench --dry-run` validates all providers against the 4 golden cases and emits SUMMARY.md."""
    out_dir = tmp_path / "bench_out"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "bench",
            "--models",
            str(MODELS_EXAMPLE_YAML),
            "--cases",
            str(CASES_YAML),
            "--out",
            str(out_dir),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    summary_md = out_dir / "SUMMARY.md"
    summary_json = out_dir / "summary.json"
    assert summary_md.is_file()
    assert summary_json.is_file()

    md_text = summary_md.read_text(encoding="utf-8")
    for case_id in EXPECTED_CASE_IDS:
        assert case_id in md_text
    assert "DRY-RUN" in md_text
