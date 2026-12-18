"""Tests for v0.6.0 Zero-Config Full-Board Proactive Audit (real ngspice, CLI, MCP, read-only)."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao.agent.tool_registry import TOOL_DISPATCH, execute_tool
from qingpingdiao.analysis.board_audit import (
    audit_board_project,
    discover_functional_modules,
    render_board_audit_html,
)
from qingpingdiao.cli import app
from qingpingdiao.eda import parse_eprj3_project
from qingpingdiao.mcp_server import audit_board

CASE1_EPRJ3 = Path("benchmarks/case1_power_regulator/case1_power_regulator.eprj3")
CASE2_EPRJ3 = Path("benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3")
CASE4_EPRJ3 = Path("benchmarks/case4_fault_tolerance/case4_fault_tolerance.eprj3")
CASE5_EPRJ3 = Path("benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3")


def _hash_tree(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            hashes[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def test_discover_functional_modules_on_real_boards() -> None:
    """Discover op-amp, power rail, voltage divider, and RC filter stages from real .eprj3 graphs."""
    sch1 = parse_eprj3_project(CASE1_EPRJ3)
    mods1 = discover_functional_modules(sch1, max_modules=6)
    cats1 = {m.category for m in mods1}
    assert "power_rail" in cats1
    assert "voltage_divider" in cats1

    sch2 = parse_eprj3_project(CASE2_EPRJ3)
    mods2 = discover_functional_modules(sch2, max_modules=6)
    assert any(m.category == "opamp_stage" and "U1" in m.seed_designators for m in mods2)

    sch5 = parse_eprj3_project(CASE5_EPRJ3)
    mods5 = discover_functional_modules(sch5, max_modules=6)
    cats5 = {m.category for m in mods5}
    assert "opamp_stage" in cats5
    assert "power_rail" in cats5
    assert "rc_filter" in cats5

    # Respects max_modules cap
    capped = discover_functional_modules(sch5, max_modules=2)
    assert len(capped) == 2


def test_audit_board_real_ngspice_opamp_filter_with_eva(tmp_path: Path) -> None:
    """Run real ngspice DC+AC+EVA audit on case2_opamp_filter and verify real measurements."""
    html_file = tmp_path / "case2_audit.html"
    json_file = tmp_path / "case2_audit.json"

    report = audit_board_project(
        CASE2_EPRJ3,
        max_modules=4,
        run_eva=True,
        html_out=html_file,
        json_out=json_file,
    )

    assert report.read_only is True
    assert report.auto_fix_applied is False
    assert report.total_components == 6
    assert len(report.modules) >= 1

    opamp_mod = next(m for m in report.modules if m.module.category == "opamp_stage")
    assert opamp_mod.status != "SIM_SKIPPED"
    assert "cutoff_hz" in opamp_mod.ac_metrics
    assert 300.0 < opamp_mod.ac_metrics["cutoff_hz"] < 1500.0
    assert "peaking_db" in opamp_mod.ac_metrics
    assert opamp_mod.ac_metrics["peaking_db"] > 3.0
    assert opamp_mod.eva_max_drift_pct is not None
    assert len(opamp_mod.eva_corners) >= 3

    peaking_risks = [r for r in report.risks if r.code == "AC_PEAKING_INSTABILITY"]
    assert len(peaking_risks) == 1
    assert peaking_risks[0].severity == "HIGH"
    assert "qpd tune" in peaking_risks[0].action_command

    assert html_file.is_file()
    html_text = html_file.read_text(encoding="utf-8")
    assert "清平调 · 全板主动体检报告" in html_text
    assert "AC_PEAKING_INSTABILITY" in html_text
    assert "只读安全体检" in html_text
    assert "<svg" in html_text

    assert json_file.is_file()
    parsed_json = json.loads(json_file.read_text(encoding="utf-8"))
    assert parsed_json["project_name"] == report.project_name
    assert len(parsed_json["modules"]) == len(report.modules)


def test_audit_board_multi_module_and_pcb_summary(tmp_path: Path) -> None:
    """Multi-module board with companion .epcb2 parses PCB stats and simulates multiple sub-blocks."""
    html_file = tmp_path / "case5_audit.html"
    report = audit_board_project(
        CASE5_EPRJ3,
        max_modules=4,
        run_eva=False,
        html_out=html_file,
    )

    assert report.total_components == 20
    assert report.pcb_summary is not None
    assert report.pcb_summary.track_count > 0
    assert len(report.modules) >= 3
    sim_ok = [m for m in report.modules if m.status != "SIM_SKIPPED"]
    assert len(sim_ok) >= 3
    assert html_file.is_file()
    assert "PCB 走线 / 过孔" in html_file.read_text(encoding="utf-8")


def test_audit_board_fatal_erc_and_readonly_safety(tmp_path: Path) -> None:
    """Case 4 fatal ERC hazards are ranked CRITICAL, and read-only audit never mutates project files."""
    case_copy = tmp_path / "case4_copy"
    shutil.copytree(CASE4_EPRJ3.parent, case_copy)
    before_hashes = _hash_tree(case_copy)

    report_ro = audit_board_project(case_copy / CASE4_EPRJ3.name, run_eva=False)
    after_hashes_ro = _hash_tree(case_copy)
    assert before_hashes == after_hashes_ro
    assert report_ro.read_only is True
    assert report_ro.risk_counts.get("CRITICAL", 0) >= 2
    codes = {r.code for r in report_ro.risks if r.severity == "CRITICAL"}
    assert "POWER_GND_SHORT" in codes
    assert "FLOATING_PIN" in codes

    # Even with auto_fix=True, CRITICAL hazards must refuse mutation
    report_af = audit_board_project(case_copy / CASE4_EPRJ3.name, run_eva=False, auto_fix=True)
    after_hashes_af = _hash_tree(case_copy)
    assert before_hashes == after_hashes_af
    assert report_af.auto_fix_applied is False
    assert any("refused" in note.lower() for note in report_af.notes)


def test_audit_board_honest_sim_skipped_when_ngspice_missing(monkeypatch) -> None:
    """When ngspice is unavailable, modules are honestly marked SIM_SKIPPED with zero fake metrics."""
    from qingpingdiao.spice.runner import NgspiceRunner

    monkeypatch.setattr(NgspiceRunner, "ready", property(lambda _self: False))
    report = audit_board_project(CASE2_EPRJ3, max_modules=2, run_eva=False)

    assert len(report.modules) >= 1
    for m in report.modules:
        assert m.status == "SIM_SKIPPED"
        assert m.dc_voltages == {}
        assert m.ac_metrics == {}
        assert "ngspice" in m.sim_skip_reason.lower()
    assert any(r.code == "SIM_SKIPPED" for r in report.risks)
    html_out = render_board_audit_html(report)
    assert "SIM_SKIPPED" in html_out


def test_cli_qpd_audit_command(tmp_path: Path) -> None:
    """CLI `qpd audit` runs end-to-end and writes HTML & JSON reports."""
    runner = CliRunner()
    html_path = tmp_path / "cli_audit.html"
    json_path = tmp_path / "cli_audit.json"

    res = runner.invoke(
        app,
        [
            "audit",
            str(CASE1_EPRJ3),
            "--max-modules",
            "3",
            "--no-eva",
            "--html",
            str(html_path),
            "--json",
            str(json_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert html_path.is_file()
    assert json_path.is_file()
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["read_only"] is True
    assert len(data["modules"]) >= 1


def test_mcp_and_tool_registry_audit_board(tmp_path: Path) -> None:
    """MCP `audit_board` and agent tool_registry `audit_board` execute real audit cleanly."""
    assert "audit_board" in TOOL_DISPATCH

    mcp_res = audit_board(
        path=str(CASE2_EPRJ3),
        max_modules=2,
        run_eva=False,
        html_out=str(tmp_path / "mcp_audit.html"),
    )
    assert mcp_res["ok"] is True
    assert mcp_res["read_only"] is True
    assert len(mcp_res["modules"]) >= 1
    assert (tmp_path / "mcp_audit.html").is_file()

    raw, compact_json = execute_tool(
        "audit_board",
        {"path": str(CASE2_EPRJ3), "max_modules": 2, "run_eva": False},
    )
    assert raw["ok"] is True
    parsed = json.loads(compact_json)
    assert parsed["ok"] is True
    assert "risks" in parsed


def test_audit_degradation_notes_on_pcb_and_svg_fallback(
    monkeypatch, tmp_path: Path
) -> None:
    """PCB parse failure and topology SVG render failure surface Chinese degradation notes in HTML."""
    from qingpingdiao.analysis.audit import runner as audit_runner

    def _boom_pcb(_path: Path) -> None:
        raise RuntimeError("corrupt epcb2 header")

    def _boom_svg(*_args, **_kwargs) -> str:
        raise ValueError("svg canvas overflow")

    monkeypatch.setattr(audit_runner, "parse_epcb2", _boom_pcb)
    monkeypatch.setattr(audit_runner, "render_subcircuit_topology_svg", _boom_svg)

    html_file = tmp_path / "degraded_audit.html"
    report = audit_board_project(
        CASE5_EPRJ3,
        max_modules=2,
        run_eva=False,
        html_out=html_file,
    )

    assert report.pcb_summary is None
    assert len(report.degradation_notes) >= 2
    assert any("伴随 PCB" in note and "corrupt epcb2 header" in note for note in report.degradation_notes)
    assert any("拓扑 SVG 渲染失败" in note and "svg canvas overflow" in note for note in report.degradation_notes)
    # Deduplicated
    assert len(report.degradation_notes) == len(set(report.degradation_notes))

    html_text = html_file.read_text(encoding="utf-8")
    assert "分析降级说明" in html_text
    assert "corrupt epcb2 header" in html_text
    assert "svg canvas overflow" in html_text

