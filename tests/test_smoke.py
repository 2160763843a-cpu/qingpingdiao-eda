"""Phase 1 smoke tests for QingPingDiao package, config, CLI, and MCP tool."""
from __future__ import annotations

from typer.testing import CliRunner

from qingpingdiao import __version__
from qingpingdiao.cli import app
from qingpingdiao.config import load_config
from qingpingdiao.mcp_server import check_environment

runner = CliRunner()


def test_version_command() -> None:
    res = runner.invoke(app, ["version"])
    assert res.exit_code == 0
    assert __version__ in res.stdout


def test_doctor_command() -> None:
    res = runner.invoke(app, ["doctor"])
    assert res.exit_code == 0
    assert "JLCEDA Pro CLI" in res.stdout
    assert "ngspice" in res.stdout


def test_config_and_mcp_check_environment() -> None:
    cfg = load_config()
    env = check_environment()
    assert env["version"] == __version__
    assert env["offline_eprj3_ready"] is True
    assert env["ngspice_ready"] == (cfg.ngspice_path is not None)
