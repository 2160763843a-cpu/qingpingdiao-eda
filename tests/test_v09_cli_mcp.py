"""End-to-end tests for Phase D (v0.9.0) CLI commands (`qpd diff`, `qpd serve-ext`) and 17-tool MCP server."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao.agent.tool_registry import execute_tool
from qingpingdiao.cli import app
from qingpingdiao.eda import apply_parameter_updates
from qingpingdiao.mcp_server import diff_projects_tool

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE2_DIR = REPO_ROOT / "benchmarks" / "case2_opamp_filter"

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HELP_ENV = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "160"}

runner = CliRunner()


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _prepare_case2_before_after(tmp_path: Path) -> tuple[Path, Path]:
    """Copy `case2_opamp_filter` into before/after dirs and apply real ECO R1=20k, R2=1.5k."""
    before_dir = tmp_path / "case2_before"
    after_dir = tmp_path / "case2_after"
    shutil.copytree(CASE2_DIR, before_dir)
    shutil.copytree(CASE2_DIR, after_dir)

    before_eprj = before_dir / "case2_opamp_filter.eprj3"
    after_eprj = after_dir / "case2_opamp_filter.eprj3"
    eco_res = apply_parameter_updates(after_eprj, {"R1": "20k", "R2": "1.5k"}, backup=False)
    assert eco_res.success is True
    assert len(eco_res.changes) >= 2
    return before_eprj, after_eprj


def test_cli_diff_end_to_end_real_sim(tmp_path: Path) -> None:
    """`qpd diff` runs real before/after parsing + ngspice regression and writes Chinese HTML & JSON."""
    before_eprj, after_eprj = _prepare_case2_before_after(tmp_path)
    html_out = tmp_path / "case2_diff.html"
    json_out = tmp_path / "case2_diff.json"

    res = runner.invoke(
        app,
        [
            "diff",
            str(before_eprj),
            str(after_eprj),
            "--html",
            str(html_out),
            "--json",
            str(json_out),
        ],
        env=_HELP_ENV,
    )
    assert res.exit_code == 0, res.output
    clean_out = _strip_ansi(res.output)
    assert "工程改版全维度对比总览" in clean_out
    assert "R1" in clean_out
    assert "R2" in clean_out

    assert html_out.is_file()
    html_text = html_out.read_text(encoding="utf-8")
    assert 'lang="zh-CN"' in html_text
    assert "<svg" in html_text
    assert "R1" in html_text

    assert json_out.is_file()
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    modified_des = {item["designator"] for item in payload["modified_components"]}
    assert {"R1", "R2"}.issubset(modified_des)
    assert payload["sim_enabled"] is True
    assert len(payload["sim_deltas"]) >= 1
    assert payload["html_path"] == html_out.as_posix()


def test_cli_diff_no_sim_mode(tmp_path: Path) -> None:
    """`qpd diff --no-sim` performs fast structural diff without invoking ngspice."""
    before_eprj, after_eprj = _prepare_case2_before_after(tmp_path)
    json_out = tmp_path / "case2_diff_nosim.json"

    res = runner.invoke(
        app,
        [
            "diff",
            str(before_eprj),
            str(after_eprj),
            "--no-sim",
            "--json",
            str(json_out),
        ],
        env=_HELP_ENV,
    )
    assert res.exit_code == 0, res.output
    clean_out = _strip_ansi(res.output)
    assert "已跳过" in clean_out
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["sim_enabled"] is False
    assert len(payload["modified_components"]) >= 2


def test_cli_serve_ext_and_diff_help() -> None:
    """`qpd serve-ext --help` and `qpd diff --help` expose all expected flags cleanly under NO_COLOR=1."""
    serve_res = runner.invoke(app, ["serve-ext", "--help"], env=_HELP_ENV)
    assert serve_res.exit_code == 0, serve_res.output
    serve_help = _strip_ansi(serve_res.output)
    assert "--host" in serve_help
    assert "--port" in serve_help
    assert "--report-dir" in serve_help
    assert "49630" in serve_help

    diff_res = runner.invoke(app, ["diff", "--help"], env=_HELP_ENV)
    assert diff_res.exit_code == 0, diff_res.output
    diff_help = _strip_ansi(diff_res.output)
    assert "--no-sim" in diff_help
    assert "--html" in diff_help
    assert "--json" in diff_help


def test_mcp_diff_projects_tool_direct_and_registry(tmp_path: Path) -> None:
    """MCP Tool #17 `diff_projects_tool` works directly and through `execute_tool` within context budget."""
    before_eprj, after_eprj = _prepare_case2_before_after(tmp_path)
    html_out = tmp_path / "mcp_diff.html"
    json_out = tmp_path / "mcp_diff.json"

    direct = diff_projects_tool(
        before_path=str(before_eprj),
        after_path=str(after_eprj),
        run_sim=True,
        html_out=str(html_out),
        json_out=str(json_out),
    )
    assert direct["ok"] is True
    assert direct["sim_enabled"] is True
    modified_des = {item["designator"] for item in direct["modified_components"]}
    assert {"R1", "R2"}.issubset(modified_des)
    assert len(direct["sim_deltas"]) >= 1
    assert html_out.is_file()
    assert "<svg" in html_out.read_text(encoding="utf-8")
    assert json_out.is_file()

    raw, compact_json = execute_tool(
        "diff_projects_tool",
        {
            "before_path": str(before_eprj),
            "after_path": str(after_eprj),
            "run_sim": False,
        },
        max_chars=6000,
    )
    assert raw["ok"] is True
    assert len(compact_json) <= 6000
    parsed = json.loads(compact_json)
    assert parsed["ok"] is True
    assert len(parsed["modified_components"]) >= 2
