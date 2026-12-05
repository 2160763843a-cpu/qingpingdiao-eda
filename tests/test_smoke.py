"""Smoke tests for QingPingDiao package, config, CLI, and MCP tools."""
from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao import __version__
from qingpingdiao.cli import app
from qingpingdiao.config import load_config
from qingpingdiao.mcp_server import (
    check_environment,
    inspect_eprj3,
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
