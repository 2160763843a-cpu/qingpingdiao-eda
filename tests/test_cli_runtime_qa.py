"""Regression tests for runtime CLI & MCP QA fixes."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao import __version__
from qingpingdiao.cli import app
from qingpingdiao.cli.common import _infer_ac_dc_bias
from qingpingdiao.eda import parse_eprj3_project
from qingpingdiao.spice import resolve_models

ROOT = Path(__file__).resolve().parent.parent
CASE2 = ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
CASE1 = ROOT / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"


def test_infer_ac_dc_bias_single_supply_vs_passive() -> None:
    model_opamp = parse_eprj3_project(CASE2)
    resolved_opamp = resolve_models(model_opamp)
    assert _infer_ac_dc_bias(model_opamp, resolved_opamp, "VIN") == 1.5
    assert _infer_ac_dc_bias(model_opamp, resolved_opamp, "VIN", explicit_dc_bias=0.0) == 0.0
    assert _infer_ac_dc_bias(model_opamp, resolved_opamp, "VCC") == 0.0

    model_pwr = parse_eprj3_project(CASE1)
    resolved_pwr = resolve_models(model_pwr)
    assert _infer_ac_dc_bias(model_pwr, resolved_pwr, "VIN") == 0.0


def test_cli_sim_case2_ac_not_rail_clamped() -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["sim", str(CASE2), "--type", "ac"])
    assert res.exit_code == 0, res.output
    # With proper 1.5V single-supply DC bias, LM358 Sallen-Key passband gain is near 0 dB
    # (peaking ~+4.4 dB), NOT rail-clamped at -46 dB.
    assert "v(vout)_mag_db" in res.output
    assert "max=-46" not in res.output


def test_cli_tune_case2_baseline_cutoff_around_595hz() -> None:
    runner = CliRunner()
    res = runner.invoke(
        app,
        ["tune", str(CASE2), "--target-fc", "1000", "--tunable", "R1", "--series", "E24"],
    )
    assert res.exit_code == 0, res.output
    # Baseline Sallen-Key cutoff should be ~595 Hz (not 178.5 Hz rail-clamped).
    assert "595" in res.output or "594." in res.output
    assert "PASS" in res.output


def test_cli_audit_prints_copyable_action_commands() -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["audit", str(CASE2)])
    assert res.exit_code == 0, res.output
    assert "可直接复制的建议修复命令" in res.output
    assert "qpd tune" in res.output


def test_mcp_server_initialize_reports_package_version() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "qingpingdiao.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        }
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        resp = json.loads(line)
        server_info = resp["result"]["serverInfo"]
        assert server_info["name"] == "qingpingdiao"
        assert server_info["version"] == __version__
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_audit_action_command_single_quotes_dollar_net_names() -> None:
    from qingpingdiao.analysis.audit.checks import _make_action_command
    from qingpingdiao.analysis.audit.schemas import DiscoveredModule

    mod = DiscoveredModule(
        module_id="M1",
        name="运放采样级",
        category="opamp_stage",
        seed_designators=["R5", "C19"],
    )
    proj = Path("D:/EDA agent/runs/foc.epro2")

    tune_cmd = _make_action_command(proj, mod, kind="tune", node="$1N11589", tunables=["R3", "R4"])
    assert "--node '$1N11589'" in tune_cmd
    assert '--node "$1N11589"' not in tune_cmd

    sim_cmd = _make_action_command(proj, mod, kind="sim", node="$1N11589", sim_type="ac")
    assert "--probe '$1N11589'" in sim_cmd

    clean_cmd = _make_action_command(proj, mod, kind="tune", node="VOUT", tunables=["R1"])
    assert "--node VOUT" in clean_cmd
