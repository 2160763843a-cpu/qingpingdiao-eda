"""Tests for bundled `qpd demo` zero-clone workflow and `.epro2` Topology Guidance Cards."""
from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao.analysis.audit.checks import build_epro2_topology_guidance
from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.schemas import AuditRisk
from qingpingdiao.analysis.board_audit import audit_board_project
from qingpingdiao.cli import app
from qingpingdiao.demo_assets import get_demo_epro2_bytes, materialize_demo_epro2
from qingpingdiao.eda.epro2_parser import parse_epro2_project


def test_bundled_demo_epro2_materializes_and_emits_topology_guidance(tmp_path: Path) -> None:
    raw = get_demo_epro2_bytes()
    assert len(raw) > 500

    epro2_path = materialize_demo_epro2(tmp_path)
    assert epro2_path.is_file()

    model, _ = parse_epro2_project(epro2_path)
    assert len(model.components) == 6
    assert "VCC" in model.nets and "VOUT" in model.nets

    html_out = tmp_path / "audit.html"
    report = audit_board_project(epro2_path, max_modules=4, run_eva=False, html_out=html_out)
    assert len(report.topology_guidance) >= 1
    first = report.topology_guidance[0]
    assert first.code == "MISSING_DECOUPLING"
    assert first.action_kind == "add_decoupling_cap"
    assert first.recommended_designator == "C_DEC1"
    assert "C1525" in first.lcsc_basic_part
    assert "VCC" in first.target_nets

    rendered = html_out.read_text(encoding="utf-8")
    assert "拓扑整改指引卡" in rendered
    assert "C_DEC1" in rendered
    assert "C1525" in rendered


def test_epro2_topology_guidance_handles_ringing_and_fatal_and_skips_eprj3(tmp_path: Path) -> None:
    epro2_path = materialize_demo_epro2(tmp_path)
    model, _ = parse_epro2_project(epro2_path)

    synthetic_risks = [
        AuditRisk(
            risk_id="R1",
            severity="HIGH",
            code="SWITCH_RINGING",
            module_id="M1",
            module_name="SW",
            title="开关振铃",
            measured_detail="26V",
            root_cause="感性反冲",
            affected_designators=["Q1"],
            affected_nets=["SW_A"],
        ),
        AuditRisk(
            risk_id="R2",
            severity="CRITICAL",
            code="POWER_GND_SHORT",
            module_id="BOARD_ERC",
            module_name="ERC",
            title="电源地短路",
            measured_detail="short",
            root_cause="VCC 与 GND 短接",
            affected_designators=["U1"],
            affected_nets=["VCC", "GND"],
        ),
    ]

    # Non-.epro2/.epru files return empty list (handled by direct .esch2 topology writer)
    assert build_epro2_topology_guidance(model, tmp_path / "proj.eprj3", synthetic_risks) == []

    items = build_epro2_topology_guidance(model, epro2_path, synthetic_risks)
    assert len(items) == 2
    assert {item.action_kind for item in items} == {"add_rc_snubber", "manual_fix_fatal"}
    snub = next(item for item in items if item.action_kind == "add_rc_snubber")
    assert "R_SNUB1" in snub.recommended_designator
    assert "C17713" in snub.lcsc_basic_part

    # HTML renderer gracefully includes guidance section
    report = audit_board_project(epro2_path, max_modules=1, run_eva=False)
    report.topology_guidance = items
    html_str = render_board_audit_html(report)
    assert "R_SNUB1" in html_str
    assert "安全拒改机制" in html_str


def test_qpd_demo_cli_end_to_end_closed_loop(tmp_path: Path) -> None:
    cli_runner = CliRunner()
    out_dir = tmp_path / "demo_out"
    res = cli_runner.invoke(
        app,
        ["demo", "--out-dir", str(out_dir), "--no-open", "--no-auto-setup-ngspice"],
        env={"NO_COLOR": "1", "COLUMNS": "160", "TERM": "dumb"},
    )
    assert res.exit_code == 0, res.output
    assert "594.97 Hz (FAIL)" in res.output
    assert "1004.75 Hz (PASS)" in res.output
    assert (out_dir / "sallen_key_before.epro2").is_file()
    assert (out_dir / "sallen_key_after.epro2").is_file()
    assert (out_dir / "01_audit_report.html").is_file()
    assert (out_dir / "02_eco_diff_report.html").is_file()
