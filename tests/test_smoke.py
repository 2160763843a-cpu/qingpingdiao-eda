"""Smoke tests for QingPingDiao package, config, CLI, and MCP tools."""
from __future__ import annotations

import shutil
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao import __version__
from qingpingdiao.cli import app
from qingpingdiao.config import load_config
from qingpingdiao.eda import apply_parameter_updates
from qingpingdiao.mcp_server import (
    apply_eco_and_verify,
    check_environment,
    diagnose_root_cause,
    generate_diagnostic_report,
    inspect_eprj3,
    optimize_circuit,
    resolve_spice_models,
    run_circuit_simulation,
)

runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PROJECT = REPO_ROOT / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"


def test_version_command() -> None:
    res = runner.invoke(app, ["version"])
    assert res.exit_code == 0
    assert __version__ in res.stdout


def test_doctor_command() -> None:
    res = runner.invoke(app, ["doctor"])
    assert res.exit_code == 0
    assert "JLCEDA Pro CLI" in res.stdout
    assert "ngspice" in res.stdout


def test_inspect_command() -> None:
    res = runner.invoke(app, ["inspect", str(SAMPLE_PROJECT)])
    assert res.exit_code == 0
    assert "R1" in res.stdout
    assert "C1" in res.stdout
    assert "VIN" in res.stdout
    assert "VOUT" in res.stdout


def test_config_and_mcp_tools() -> None:
    cfg = load_config()
    env = check_environment()
    assert env["version"] == __version__
    assert env["offline_eprj3_ready"] is True
    assert env["ngspice_ready"] == (cfg.ngspice_path is not None)

    inspected = inspect_eprj3(str(SAMPLE_PROJECT))
    designators = {c["designator"] for c in inspected["components"]}
    assert {"R1", "C1"}.issubset(designators)
    assert "VIN" in inspected["nets"]
    assert "VOUT" in inspected["nets"]


def test_spice_mcp_tools_and_sim_cli() -> None:
    resolved = resolve_spice_models(str(SAMPLE_PROJECT))
    resolved_des = {m["designator"] for m in resolved["models"]}
    assert {"R1", "C1"}.issubset(resolved_des)
    assert resolved["missing_designators"] == []

    sim_res = run_circuit_simulation(str(SAMPLE_PROJECT), sim_type="ac", probe_nodes=["VIN", "VOUT"])
    assert sim_res["ok"] is True
    assert sim_res["x_name"] == "frequency"
    assert "v(vout)_mag_db" in sim_res["waveforms"]
    assert len(sim_res["convergence_attempts"]) >= 1

    cli_res = runner.invoke(app, ["sim", str(SAMPLE_PROJECT), "--type", "ac"])
    assert cli_res.exit_code == 0, cli_res.stdout
    assert "R1" in cli_res.stdout
    assert "v(vout)_mag_db" in cli_res.stdout

    setup_res = runner.invoke(app, ["setup-ngspice"])
    assert setup_res.exit_code == 0, setup_res.stdout
    assert "ngspice" in setup_res.stdout


def test_phase4_mcp_tools_and_tune_cli(tmp_path: Path) -> None:
    proj_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(REPO_ROOT / "samples" / "rc_filter_demo", proj_copy)
    eprj_path = proj_copy / "rc_filter_demo.eprj3"

    # Detune R1 to 10k on the temp copy so closed-loop diagnosis -> optimize -> ECO verify is exercised
    eco_detune = apply_parameter_updates(eprj_path, {"R1": "10k"}, backup=False)
    assert eco_detune.success is True

    targets = [
        {
            "name": "cutoff_hz",
            "node": "VOUT",
            "target_value": 1000.0,
            "unit": "Hz",
            "tolerance_pct": 5.0,
        }
    ]

    # 1. diagnose_root_cause
    diag = diagnose_root_cause(str(eprj_path), targets=targets, sim_type="ac")
    assert diag["ok"] is True
    assert diag["metrics"][0]["passed"] is False
    assert len(diag["sensitivity"]) == 2
    assert {s["designator"] for s in diag["sensitivity"]} == {"R1", "C1"}

    # 2. optimize_circuit (with embedded recommendation)
    opt = optimize_circuit(
        str(eprj_path),
        targets=targets,
        tunable_designators=["R1"],
        sim_type="ac",
        series="E24",
        include_embedded=True,
    )
    assert opt["ok"] is True
    assert opt["tuned_values"]["R1"] == "1.6k"
    assert "embedded" in opt
    assert opt["embedded"]["adc_bits"] == 12

    # 3. apply_eco_and_verify
    verified = apply_eco_and_verify(
        str(eprj_path),
        updates=opt["tuned_values"],
        targets=targets,
        sim_type="ac",
        backup=True,
    )
    assert verified["verified"] is True
    assert verified["simulation_ok"] is True
    assert verified["metrics"][0]["passed"] is True

    # 4. generate_diagnostic_report
    report_path = tmp_path / "report.html"
    rep = generate_diagnostic_report(
        report_data={
            "project_name": "rc_filter_demo",
            "goal_summary": "Tune R1 for 1kHz cutoff",
            "passed": True,
            "before_metrics": opt["before_metrics"],
            "after_metrics": opt["after_metrics"],
            "sensitivity": diag["sensitivity"],
            "soa_checks": opt["soa_checks"],
            "topology_findings": diag["topology_findings"],
            "embedded": opt["embedded"],
        },
        output_path=str(report_path),
    )
    assert rep["ok"] is True
    assert rep["bytes"] > 1000
    assert report_path.is_file()

    # 5. qpd tune CLI with --apply and --report
    cli_report = tmp_path / "cli_report.html"
    cli_res = runner.invoke(
        app,
        [
            "tune",
            str(eprj_path),
            "--target-fc",
            "1000",
            "--tunable",
            "R1",
            "--series",
            "E24",
            "--apply",
            "--report",
            str(cli_report),
        ],
    )
    assert cli_res.exit_code == 0, cli_res.stdout
    assert "1.6k" in cli_res.stdout
    assert cli_report.is_file()


def test_phase5_bench_dry_run_cli(tmp_path: Path) -> None:
    cases_yaml = tmp_path / "cases.yaml"
    cases_yaml.write_text(
        f"cases:\n"
        f"  - case_id: rc_filter_demo\n"
        f"    name: RC Filter Demo\n"
        f"    project_path: {(REPO_ROOT / 'samples' / 'rc_filter_demo').as_posix()}\n"
        f"    goal: Tune cutoff frequency to 1kHz\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "bench_results"
    res = runner.invoke(
        app,
        [
            "bench",
            "--models",
            str(REPO_ROOT / "benchmarks" / "models.example.yaml"),
            "--cases",
            str(cases_yaml),
            "--out",
            str(out_dir),
            "--dry-run",
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert "12/12" in res.stdout
    assert (out_dir / "SUMMARY.md").is_file()
    assert (out_dir / "summary.json").is_file()
