"""End-to-end closed-loop regression tests for the 4 golden benchmark .eprj3 cases."""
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
    hunt_worst_corners,
    optimize_parameters,
    rank_sensitivity,
    write_html_report,
)
from qingpingdiao.cli import app
from qingpingdiao.eda import apply_parameter_updates, parse_engineering_value, parse_eprj3_project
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
    """All 4 golden benchmark cases exist in benchmarks/cases.yaml and parse cleanly."""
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


def test_case1_power_regulator_e2e(tmp_path: Path) -> None:
    """Case 1: parse -> resolve -> sim -> SOA + temp corners -> E24 opt -> ECO -> re-sim PASS -> HTML."""
    case = _load_case_map()["case1_power_regulator"]
    work_eprj3 = _copy_fixture(case, tmp_path)

    model = parse_eprj3_project(work_eprj3)
    resolved = resolve_models(model)
    assert any(m.designator == "U1" and m.confidence == "tier1_library" for m in resolved.models)
    assert not resolved.missing_designators

    stimuli = _build_stimuli(case.stimuli)
    targets = _build_targets(case.expected_metrics)
    op_req = SimulationRequest(sim_type="op", stimuli=stimuli, probe_nodes=["VOUT", "VREG_3V3"])

    runner = NgspiceRunner()
    before_sim = runner.run_schematic(model, resolved, op_req)
    assert before_sim.ok, before_sim.error

    before_evals = evaluate_targets(before_sim, targets)
    assert len(before_evals) == 1
    assert not before_evals[0].passed, f"Expected baseline FAIL, got {before_evals[0]}"

    soa_checks = check_soa_derating(model, before_sim)
    assert soa_checks
    assert all(item.status != "fail" for item in soa_checks)

    temp_req = SimulationRequest(
        sim_type="temp_sweep",
        stimuli=stimuli,
        probe_nodes=["VOUT"],
        temperatures=[-40.0, 25.0, 85.0],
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
    """Case 2: parse -> AC + Monte Carlo + Tornado -> topology check -> E24 opt -> ECO -> PASS -> HTML."""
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
    assert len(before_evals) == 1
    assert not before_evals[0].passed, f"Expected baseline cutoff FAIL, got {before_evals[0]}"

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
    top_two = {item.designator for item in sensitivity[:2]}
    assert top_two == {"R1", "C1"}, f"Expected R1/C1 top sensitivity, got {top_two}"

    topo_findings = diagnose_topology(model, sim_result=before_sim, supply_v=5.0)
    assert any(f.code == "MISSING_DECOUPLING" for f in topo_findings)

    opt_res = optimize_parameters(
        schematic=model,
        resolved=resolved,
        request=ac_req,
        targets=targets,
        tunable_designators=case.tunable_designators,
        runner=runner,
        series="E24",
    )
    assert opt_res.ok, f"Case 2 optimization failed: {opt_res}"
    assert "R1" in opt_res.tuned_values

    eco_report = apply_parameter_updates(work_eprj3, opt_res.tuned_values, backup=True)
    assert eco_report.success

    reloaded = parse_eprj3_project(work_eprj3)
    after_sim = runner.run_schematic(reloaded, resolve_models(reloaded), ac_req)
    assert after_sim.ok, after_sim.error
    after_evals = evaluate_targets(after_sim, targets)
    assert all(m.passed for m in after_evals), f"Case 2 post-ECO FAIL: {after_evals}"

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
    """Case 3: parse -> PWM tran sim -> E24 opt -> firmware recs -> ECO -> PASS -> HTML with C snippet."""
    case = _load_case_map()["case3_mcu_pwm_adc"]
    work_eprj3 = _copy_fixture(case, tmp_path)

    model = parse_eprj3_project(work_eprj3)
    resolved = resolve_models(model)

    pwm_stim = build_pwm_stimulus(
        node_pos="PWM_IN",
        freq_hz=20_000.0,
        duty=0.5,
        v_high=3.3,
        v_low=0.0,
        rise_ns=20.0,
        fall_ns=20.0,
        name="VPWM",
    )
    targets = _build_targets(case.expected_metrics)
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=[pwm_stim],
        probe_nodes=["PWM_IN", "ADC_PIN"],
    )

    runner = NgspiceRunner()
    before_sim = runner.run_schematic(model, resolved, tran_req)
    assert before_sim.ok, before_sim.error
    before_evals = evaluate_targets(before_sim, targets)
    assert len(before_evals) == 1
    assert not before_evals[0].passed, f"Expected baseline ripple FAIL, got {before_evals[0]}"

    opt_res = optimize_parameters(
        schematic=model,
        resolved=resolved,
        request=tran_req,
        targets=targets,
        tunable_designators=case.tunable_designators,
        runner=runner,
        series="E24",
    )
    assert opt_res.ok, f"Case 3 optimization failed: {opt_res}"
    assert "R_AA" in opt_res.tuned_values

    r_aa_ohm = parse_engineering_value(opt_res.tuned_values["R_AA"])
    assert r_aa_ohm is not None and r_aa_ohm > 0
    embedded_rec = derive_firmware_recommendations(
        source_impedance_ohm=r_aa_ohm,
        target_cutoff_hz=1000.0,
    )
    assert embedded_rec.recommended_sample_cycles > 0
    assert 0.0 < embedded_rec.iir_alpha < 1.0
    assert "QPD_ADC_FILTER_H" in embedded_rec.firmware_snippet_c

    eco_report = apply_parameter_updates(work_eprj3, opt_res.tuned_values, backup=True)
    assert eco_report.success

    reloaded = parse_eprj3_project(work_eprj3)
    after_sim = runner.run_schematic(reloaded, resolve_models(reloaded), tran_req)
    assert after_sim.ok, after_sim.error
    after_evals = evaluate_targets(after_sim, targets)
    assert all(m.passed for m in after_evals), f"Case 3 post-ECO FAIL: {after_evals}"

    report_path = tmp_path / "case3_report.html"
    report_data = DiagnosticReportData(
        project_name=model.project_name or case.case_id,
        goal_summary=case.goal,
        passed=True,
        before_metrics=before_evals,
        after_metrics=after_evals,
        before_waveform=before_sim.waveforms,
        after_waveform=after_sim.waveforms,
        x_name=after_sim.x_name or "time",
        x_values=after_sim.x_values,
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
