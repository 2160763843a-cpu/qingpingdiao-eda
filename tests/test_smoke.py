"""Smoke tests for QingPingDiao package, config, CLI, and MCP tools."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao import __version__
from qingpingdiao.cli import app
from qingpingdiao.config import load_config
from qingpingdiao.eda import apply_parameter_updates, parse_eprj3_project
from qingpingdiao.mcp_server import (
    _SESSION_CACHE,
    apply_eco_and_verify,
    apply_topology_patch_and_verify,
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
    assert __version__ == "1.2.10"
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


def test_mcp_apply_topology_patch_and_verify_safe_and_fatal_refusal(tmp_path: Path) -> None:
    # 1. Safe decoupling cap write-back on a tmp_path copy of rc_filter_demo
    proj_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(REPO_ROOT / "samples" / "rc_filter_demo", proj_copy)
    eprj_path = proj_copy / "rc_filter_demo.eprj3"

    _SESSION_CACHE.clear()
    res = apply_topology_patch_and_verify(
        str(eprj_path),
        actions=[
            {
                "kind": "decoupling_cap",
                "target_net": "VOUT",
                "return_net": "GND",
                "values": {"C": "10nF"},
                "reason": "Add high-frequency shunt cap on VOUT",
            }
        ],
        sim_type="ac",
        backup=True,
    )
    assert res["ok"] is True
    assert res["refused"] is False
    assert res["verified"] is True
    assert res["simulation_ok"] is True
    assert res["topology_write_result"]["added_designators"] == ["C_DEC1"]
    assert "after_waveform" in _SESSION_CACHE
    assert any(c["designator"] == "C_DEC1" for c in _SESSION_CACHE.get("eco_changes", []))

    reloaded = parse_eprj3_project(eprj_path)
    c_dec = reloaded.get_component("C_DEC1")
    assert c_dec is not None
    assert {p.net_name for p in c_dec.pins} == {"VOUT", "GND"}

    # 2. Fatal topology defect (POWER_GND_SHORT) MUST be refused without modifying disk
    def _rec(head: dict, body: dict | None = None) -> str:
        hs = json.dumps(head, separators=(",", ":"))
        if body is None:
            return f"{hs}|||"
        return f"{hs}||{json.dumps(body, separators=(',', ':'))}|"

    short_esch2 = tmp_path / "power_short.esch2"
    short_esch2.write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_pwr"}),
                _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": "PWR", "docType": 18}),
                _rec({"type": "PIN", "ticket": 2, "id": "p1"}, {"x": 0, "y": 0, "rotation": 0}),
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
                _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": "P1"}),
                _rec({"type": "COMPONENT", "ticket": 2, "id": "c_vcc"}, {"x": 100, "y": 100, "rotation": 0}),
                _rec({"type": "ATTR", "ticket": 3, "id": "a1"}, {"parentId": "c_vcc", "key": "Symbol", "value": "sym_pwr"}),
                _rec({"type": "ATTR", "ticket": 4, "id": "a2"}, {"parentId": "c_vcc", "key": "Global Net Name", "value": "3V3"}),
                _rec({"type": "COMPONENT", "ticket": 5, "id": "c_gnd"}, {"x": 200, "y": 100, "rotation": 0}),
                _rec({"type": "ATTR", "ticket": 6, "id": "a3"}, {"parentId": "c_gnd", "key": "Symbol", "value": "sym_pwr"}),
                _rec({"type": "ATTR", "ticket": 7, "id": "a4"}, {"parentId": "c_gnd", "key": "Global Net Name", "value": "GND"}),
                _rec({"type": "WIRE", "ticket": 8, "id": "w1"}, {"zIndex": 1}),
                _rec({"type": "LINE", "ticket": 9, "id": "l1"}, {"startX": 100, "startY": 100, "endX": 200, "endY": 100, "lineGroup": "w1"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    original_bytes = short_esch2.read_bytes()

    refused = apply_topology_patch_and_verify(
        str(short_esch2),
        actions=[{"kind": "decoupling_cap", "target_net": "3V3", "return_net": "GND"}],
    )
    assert refused["ok"] is False
    assert refused["refused"] is True
    assert refused["verified"] is False
    assert any(f["code"] == "POWER_GND_SHORT" for f in refused["fatal_findings"])
    # Disk must remain untouched on fatal refusal
    assert short_esch2.read_bytes() == original_bytes
