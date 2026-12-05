"""Smoke tests for QingPingDiao package, config, CLI, and MCP tools."""
from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao import __version__
from qingpingdiao.cli import app
from qingpingdiao.config import load_config
from qingpingdiao.mcp_server import check_environment, inspect_eprj3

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
