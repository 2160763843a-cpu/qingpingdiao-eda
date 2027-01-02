"""Clean-room tests for SPICE AC unit ambiguity guard, standalone .cir export, CLI `export-cir`, and audit HTML `.cir` cards.

All simulation and CLI tests run against real parsed schematics (.eprj3/.epro2/.esch2)
and real local `ngspice` (zero mock).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.runner import audit_board_project
from qingpingdiao.analysis.audit.schemas import (
    BoardAuditReport,
    DiscoveredModule,
    ModuleAuditResult,
)
from qingpingdiao.cli import app
from qingpingdiao.eda import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.spice.provisioner import find_ngspice
from qingpingdiao.spice.runner import (
    NgspiceRunner,
    export_subcircuit_cir,
    normalize_ac_frequency_token,
    normalize_netlist_ac_units,
)
from qingpingdiao.spice.schemas import SimulationRequest
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RC_DEMO_DIR = PROJECT_ROOT / "samples" / "rc_filter_demo"
RC_DEMO_ESCH2 = RC_DEMO_DIR / "sch" / "Schematic1" / "P1.esch2"
CASE1_EPRJ3 = PROJECT_ROOT / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
CASE2_EPRJ3 = PROJECT_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
CASE5_EPRJ3 = PROJECT_ROOT / "benchmarks" / "case5_power_amp_adc" / "case5_power_amp_adc.eprj3"
SALLEN_KEY_EPRO2 = PROJECT_ROOT / "src" / "qingpingdiao" / "demo_assets" / "sallen_key_demo.epro2"

_WINDOWS_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\")


def _run_standalone_ngspice_batch(
    cir_text: str,
    tmp_path: Path,
    name: str = "standalone.cir",
) -> tuple[subprocess.CompletedProcess[str], Path]:
    info = find_ngspice()
    assert info.ready and info.executable is not None, "Local ngspice binary must be ready"
    cir_file = tmp_path / name
    raw_file = tmp_path / f"{cir_file.stem}.raw"
    cir_file.write_text(cir_text, encoding="utf-8")
    proc = subprocess.run(
        [str(info.executable), "-b", "-r", str(raw_file), str(cir_file)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    return proc, raw_file


def _assert_clean_standalone_cir(cir_text: str) -> None:
    assert cir_text.startswith("* QingPingDiao Standalone Subcircuit Netlist")
    assert "NGspice 仿真" in cir_text
    assert cir_text.rstrip().endswith(".end")
    low = cir_text.lower()
    assert "\n.control" not in low
    assert "\n.endc" not in low
    assert "wrdata" not in low
    assert "qpd_sim_out.txt" not in low
    assert not _WINDOWS_ABS_PATH_RE.search(cir_text)


# ---------------------------------------------------------------------------
# 1. SPICE AC unit-ambiguity guard (`1M` vs `1Meg`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1M", "1Meg"),
        ("10M", "10Meg"),
        ("2.5M", "2.5Meg"),
        ("1MHz", "1Meg"),
        ("10MHz", "10Meg"),
        ("2.4mhz", "2.4Meg"),
        ("100mHz", "100Meg"),
        ("1MegHz", "1Meg"),
        ("1Meg", "1Meg"),
        ("10MEG", "10MEG"),
        ("10k", "10k"),
        ("100", "100"),
        ("1e6", "1e6"),
        ("1G", "1G"),
        ("10m", "10m"),
        ("100m", "100m"),
        ("0.5M", "0.5M"),
    ],
)
def test_normalize_ac_frequency_token_rules(raw: str, expected: str) -> None:
    assert normalize_ac_frequency_token(raw) == expected


def test_normalize_netlist_ac_units_fixes_traps_and_preserves_subhz() -> None:
    raw = (
        "* Test AC unit guard\n"
        "* .ac dec 100 10 1M\n"
        "V1 in 0 DC 0 AC 1\n"
        "R1 in out 1k\n"
        "C1 out 0 100n\n"
        "A1 in out bridge_model\n"
        ".ac dec 100 10 1M\n"
        ".ac dec 50 1 10MHz ; inline comment\n"
        ".ac lin 20 1M 10M\n"
        ".ac dec 50 10 100mHz\n"
        ".ac dec 20 100mHz 100\n"
        ".ac dec 20 10 10m\n"
        ".ac oct 20 10m 100k\n"
        ".control\n"
        "ac dec 20 10 1M\n"
        ".endc\n"
        ".end\n"
    )
    fixed, warnings = normalize_netlist_ac_units(raw)

    # Comment and XSPICE A-device line are untouched
    assert "* .ac dec 100 10 1M\n" in fixed
    assert "A1 in out bridge_model\n" in fixed

    # All traps fixed deterministically
    assert ".ac dec 100 10 1Meg\n" in fixed
    assert ".ac dec 50 1 10Meg ; inline comment\n" in fixed
    assert ".ac lin 20 1Meg 10Meg\n" in fixed
    assert ".ac dec 50 10 100Meg\n" in fixed
    assert ".ac dec 20 100m 100\n" in fixed
    assert ".ac dec 20 10 10Meg\n" in fixed
    assert ".ac oct 20 10m 100k\n" in fixed
    assert "ac dec 20 10 1Meg\n" in fixed
    assert len(warnings) >= 8


def test_normalize_netlist_ac_units_clean_netlist_no_warnings() -> None:
    clean = (
        "* Clean RC AC sweep\n"
        "V1 in 0 DC 0 AC 1\n"
        "R1 in out 1k\n"
        "C1 out 0 100n\n"
        ".ac dec 50 10m 1Meg\n"
        ".end\n"
    )
    fixed, warnings = normalize_netlist_ac_units(clean)
    assert fixed == clean
    assert warnings == []


def test_runner_guards_1m_ac_trap_in_real_ngspice() -> None:
    """A `.control` block with `ac dec 20 10 1M` would fail in raw ngspice (1M=1mHz < 10Hz).
    NgspiceRunner must auto-normalize `1M` -> `1Meg` so real ngspice sweeps 10 Hz .. 1 MHz.
    """
    trapped_netlist = (
        "* RC filter with classic 1M AC stop trap\n"
        "V1 in 0 DC 0 AC 1\n"
        "R1 in out 1k\n"
        "C1 out 0 100n\n"
        ".control\n"
        "set wr_vecnames\n"
        "set wr_singlescale\n"
        "ac dec 20 10 1M\n"
        "wrdata qpd_ac_guard.txt v(out)\n"
        "quit\n"
        ".endc\n"
        ".end\n"
    )
    runner = NgspiceRunner()
    res = runner.run_netlist(trapped_netlist, SimulationRequest(sim_type="ac", probe_nodes=["out"]))
    assert res.ok is True, f"ngspice failed: {res.error}"
    assert "1Meg" in res.netlist
    assert len(res.x_values) > 50
    assert min(res.x_values) <= 10.5
    assert max(res.x_values) >= 9.9e5


# ---------------------------------------------------------------------------
# 2. `export_subcircuit_cir` on real schematics + real standalone `ngspice -b`
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("analysis_type", ["ac", "tran", "op", "dc"])
def test_export_subcircuit_cir_rc_demo_runs_in_real_ngspice(
    analysis_type: str,
    tmp_path: Path,
) -> None:
    sch = parse_eprj3_project(RC_DEMO_DIR)
    cir_text = export_subcircuit_cir(
        sch,
        analysis_type=analysis_type,  # type: ignore[arg-type]
        target_nodes=["VOUT"],
        ac_fstart="10",
        ac_fstop="1M",
    )
    _assert_clean_standalone_cir(cir_text)
    assert ".save v(VOUT)" in cir_text
    if analysis_type == "ac":
        assert ".ac dec 100 10 1Meg" in cir_text
        assert "10 1M\n" not in cir_text
    elif analysis_type == "tran":
        assert ".tran " in cir_text
    elif analysis_type == "op":
        assert "\n.op\n" in cir_text
    elif analysis_type == "dc":
        assert "\n.dc " in cir_text

    # Standalone real ngspice -b -r execution (matches GUI/WASM NGspice plugins using .save)
    proc, raw_file = _run_standalone_ngspice_batch(cir_text, tmp_path, name=f"rc_{analysis_type}.cir")
    assert proc.returncode == 0, f"ngspice -b failed:\n{proc.stdout}\n{proc.stderr}"
    assert raw_file.is_file() and raw_file.stat().st_size > 0

    # Runner execution extracts real physics
    sim = NgspiceRunner().run_netlist(
        cir_text,
        SimulationRequest(sim_type=analysis_type, probe_nodes=["VOUT"]),  # type: ignore[arg-type]
    )
    assert sim.ok is True, f"Runner failed for {analysis_type}: {sim.error}"


def test_export_subcircuit_cir_active_opamp_and_epro2(tmp_path: Path) -> None:
    # Real .eprj3 active Sallen-Key op-amp filter
    sch2 = parse_eprj3_project(CASE2_EPRJ3)
    cir2 = export_subcircuit_cir(sch2, analysis_type="ac", target_nodes=["VOUT"], ac_fstop="10MHz")
    _assert_clean_standalone_cir(cir2)
    assert ".ac dec 100 10 10Meg" in cir2
    assert ".subckt" in cir2.lower()

    proc2, raw2 = _run_standalone_ngspice_batch(cir2, tmp_path, name="case2_opamp.cir")
    assert proc2.returncode == 0, f"ngspice -b failed:\n{proc2.stdout}\n{proc2.stderr}"
    assert raw2.is_file() and raw2.stat().st_size > 0

    # Real .epro2 project
    sch_epro = parse_eprj3_project(SALLEN_KEY_EPRO2)
    cir_epro = export_subcircuit_cir(sch_epro, analysis_type="ac")
    _assert_clean_standalone_cir(cir_epro)
    assert ".ac dec 100 10 1Meg" in cir_epro
    proc_epro, raw_epro = _run_standalone_ngspice_batch(cir_epro, tmp_path, name="sallen_key_epro2.cir")
    assert proc_epro.returncode == 0, f"ngspice -b failed:\n{proc_epro.stdout}\n{proc_epro.stderr}"
    assert raw_epro.is_file() and raw_epro.stat().st_size > 0

    # Isolated subcircuit from multi-stage board (case5)
    sch5 = parse_eprj3_project(CASE5_EPRJ3)
    sub5 = extract_analog_subcircuit(sch5, seed_designators=["U1"], max_hops=2)
    cir5 = export_subcircuit_cir(sub5, analysis_type="op")
    _assert_clean_standalone_cir(cir5)
    proc5, raw5 = _run_standalone_ngspice_batch(cir5, tmp_path, name="case5_u1.cir")
    assert proc5.returncode == 0, f"ngspice -b failed:\n{proc5.stdout}\n{proc5.stderr}"
    assert raw5.is_file() and raw5.stat().st_size > 0


# ---------------------------------------------------------------------------
# 3. CLI `qpd export-cir` end-to-end tests
# ---------------------------------------------------------------------------


def test_cli_export_cir_file_and_default_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli_runner = CliRunner()
    out_file = tmp_path / "case2_custom.cir"

    res = cli_runner.invoke(
        app,
        [
            "export-cir",
            str(CASE2_EPRJ3),
            "--out",
            str(out_file),
            "--analysis",
            "ac",
            "--target",
            "VOUT",
        ],
    )
    assert res.exit_code == 0, res.output
    assert out_file.is_file()
    assert "NGspice 仿真" in res.output
    assert ".ac dec" in res.output

    cir_text = out_file.read_text(encoding="utf-8")
    _assert_clean_standalone_cir(cir_text)
    assert ".save v(VOUT)" in cir_text
    proc, raw_cli2 = _run_standalone_ngspice_batch(cir_text, tmp_path, name="cli_case2.cir")
    assert proc.returncode == 0, proc.stderr
    assert raw_cli2.is_file() and raw_cli2.stat().st_size > 0

    # Default output filename `<project_stem>_subcircuit.cir`
    monkeypatch.chdir(tmp_path)
    res_def = cli_runner.invoke(app, ["export-cir", str(RC_DEMO_ESCH2), "--analysis", "op"])
    assert res_def.exit_code == 0, res_def.output
    default_out = tmp_path / f"{RC_DEMO_ESCH2.stem}_subcircuit.cir"
    assert default_out.is_file()
    _assert_clean_standalone_cir(default_out.read_text(encoding="utf-8"))


def test_cli_export_cir_seed_hops_stdout_and_epro2(tmp_path: Path) -> None:
    cli_runner = CliRunner()

    # --stdout must emit pure valid SPICE text (zero Rich tables or banners)
    res_stdout = cli_runner.invoke(
        app,
        [
            "export-cir",
            str(CASE5_EPRJ3),
            "--seed",
            "U1,R1",
            "--hops",
            "2",
            "--analysis",
            "tran",
            "--stdout",
        ],
    )
    assert res_stdout.exit_code == 0, res_stdout.output
    cir_stdout = res_stdout.stdout
    _assert_clean_standalone_cir(cir_stdout)
    assert ".tran " in cir_stdout
    assert "╭" not in cir_stdout
    assert "│" not in cir_stdout

    proc, raw_stdout = _run_standalone_ngspice_batch(cir_stdout, tmp_path, name="cli_stdout_case5.cir")
    assert proc.returncode == 0, proc.stderr
    assert raw_stdout.is_file() and raw_stdout.stat().st_size > 0

    # .epro2 input + --bom enrichment
    bom_csv = tmp_path / "bom.csv"
    bom_csv.write_text("Designator,Value,LCSC Part\nR1,10k,C25804\n", encoding="utf-8")
    out_epro = tmp_path / "sallen_key.cir"
    res_epro = cli_runner.invoke(
        app,
        [
            "export-cir",
            str(SALLEN_KEY_EPRO2),
            "--out",
            str(out_epro),
            "--bom",
            str(bom_csv),
            "--analysis",
            "ac",
        ],
    )
    assert res_epro.exit_code == 0, res_epro.output
    assert out_epro.is_file()
    _assert_clean_standalone_cir(out_epro.read_text(encoding="utf-8"))


def test_cli_export_cir_error_handling(tmp_path: Path) -> None:
    cli_runner = CliRunner()
    res_missing = cli_runner.invoke(app, ["export-cir", str(tmp_path / "nope.eprj3")])
    assert res_missing.exit_code != 0

    res_bad_type = cli_runner.invoke(
        app,
        ["export-cir", str(RC_DEMO_DIR), "--analysis", "bogus"],
    )
    assert res_bad_type.exit_code != 0


# ---------------------------------------------------------------------------
# 4. `qpd audit` ModuleAuditResult.netlist_cir & HTML export buttons
# ---------------------------------------------------------------------------


def test_audit_board_attaches_clean_cir_and_renders_html_controls(tmp_path: Path) -> None:
    html_case2 = tmp_path / "case2_audit.html"
    report2 = audit_board_project(
        CASE2_EPRJ3,
        max_modules=4,
        run_eva=False,
        html_out=html_case2,
    )
    opamp_mod = next(m for m in report2.modules if m.module.category == "opamp_stage")
    assert opamp_mod.netlist_cir.strip()
    _assert_clean_standalone_cir(opamp_mod.netlist_cir)
    assert ".ac dec " in opamp_mod.netlist_cir
    assert "1Meg" in opamp_mod.netlist_cir

    proc, raw_audit2 = _run_standalone_ngspice_batch(opamp_mod.netlist_cir, tmp_path, name="audit_case2.cir")
    assert proc.returncode == 0, proc.stderr
    assert raw_audit2.is_file() and raw_audit2.stat().st_size > 0

    html_text = html_case2.read_text(encoding="utf-8")
    assert '<details class="cir-box">' in html_text
    assert "复制子电路 .cir" in html_text
    assert "下载 .cir" in html_text
    assert "data-cir-copy=" in html_text
    assert "data-cir-download=" in html_text
    assert "navigator.clipboard" in html_text
    assert "URL.createObjectURL" in html_text
    assert "window.open(" not in html_text
    assert "https://" not in html_text
    assert "http://" not in html_text

    # Also verify OP-only board (power_rail + voltage_divider) attaches clean .op .cir
    html_case1 = tmp_path / "case1_audit.html"
    report1 = audit_board_project(
        CASE1_EPRJ3,
        max_modules=4,
        run_eva=False,
        html_out=html_case1,
    )
    sim_mods = [m for m in report1.modules if m.status != "SIM_SKIPPED"]
    assert sim_mods
    for mod_res in sim_mods:
        assert mod_res.netlist_cir.strip()
        _assert_clean_standalone_cir(mod_res.netlist_cir)
        proc_m, raw_m = _run_standalone_ngspice_batch(
            mod_res.netlist_cir,
            tmp_path,
            name=f"audit_case1_{mod_res.module.module_id}.cir",
        )
        assert proc_m.returncode == 0, proc_m.stderr
        assert raw_m.is_file() and raw_m.stat().st_size > 0


def test_audit_html_omits_cir_details_when_empty() -> None:
    report = BoardAuditReport(
        project_name="empty_cir_check",
        project_path="demo.eprj3",
        modules=[
            ModuleAuditResult(
                module=DiscoveredModule(
                    module_id="M1_rc_filter",
                    name="RC 滤波",
                    category="rc_filter",
                    component_count=2,
                    net_count=3,
                ),
                status="SIM_SKIPPED",
                sim_skip_reason="no stimuli",
                netlist_cir="",
            )
        ],
    )
    html_text = render_board_audit_html(report)
    assert '<details class="cir-box">' not in html_text
    assert "复制子电路 .cir" not in html_text
    assert "下载 .cir" not in html_text


def test_export_subcircuit_cir_esch2_direct(tmp_path: Path) -> None:
    sch = parse_esch2_sheet(RC_DEMO_ESCH2)
    cir = export_subcircuit_cir(sch, analysis_type="ac", target_nodes=["VOUT"])
    _assert_clean_standalone_cir(cir)
    proc, raw_esch2 = _run_standalone_ngspice_batch(cir, tmp_path, name="rc_esch2.cir")
    assert proc.returncode == 0, proc.stderr
    assert raw_esch2.is_file() and raw_esch2.stat().st_size > 0
