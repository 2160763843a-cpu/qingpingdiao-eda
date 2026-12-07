"""Tests for QingPingDiao v0.3: .epcb2 Post-Layout, Monte Carlo Yield/Cpk, ADC/C99 co-sim, Case 5 & LCSC BOM."""
from __future__ import annotations

import math
from pathlib import Path
from unittest.mock import MagicMock, patch

from qingpingdiao import mcp_server
from qingpingdiao.analysis.embedded import simulate_adc_firmware_cosim
from qingpingdiao.analysis.post_layout import run_post_layout_comparison
from qingpingdiao.analysis.report import write_html_report
from qingpingdiao.analysis.root_cause import run_monte_carlo_yield
from qingpingdiao.analysis.schemas import DiagnosticReportData, MetricTarget
from qingpingdiao.eda.cli_client import EdaCliError
from qingpingdiao.eda.detector import EdaInstallation
from qingpingdiao.eda.epcb2_parser import find_project_pcb, parse_epcb2
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.lcsc_catalog import build_bom_eco_items, match_lcsc_part
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

CASE5_EPRJ3 = Path("benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3")


def test_case5_schema_and_epcb2_parser() -> None:
    sch = parse_eprj3_project(CASE5_EPRJ3)
    assert len(sch.components) == 20
    assert {"V12_IN", "V3V3", "VFILT", "ADC_PIN", "GND"}.issubset(set(sch.nets.keys()))

    pcb_file = find_project_pcb(CASE5_EPRJ3)
    assert pcb_file is not None and pcb_file.is_file()
    pcb = parse_epcb2(pcb_file)
    assert pcb.track_count >= 9
    assert pcb.via_count >= 10
    v3v3 = pcb.get_net("V3V3")
    assert v3v3 is not None
    assert v3v3.total_length_mm > 35.0
    assert v3v3.r_trace_ohm > 0.05
    assert v3v3.total_l_nh > 30.0
    assert v3v3.via_count == 4


def test_post_layout_and_monte_carlo_yield_live_ngspice() -> None:
    sch = parse_eprj3_project(CASE5_EPRJ3)
    pcb = parse_epcb2(find_project_pcb(CASE5_EPRJ3))  # type: ignore[arg-type]
    resolved = resolve_models(sch)
    req = SimulationRequest(
        sim_type="ac",
        stimuli=[
            StimulusSpec(name="V12", node_pos="V12_IN", node_neg="0", kind="dc", params={"dc": 12.0}),
            StimulusSpec(name="VSIG", node_pos="VSIG_IN", node_neg="0", kind="ac", params={"dc": 1.2, "mag": 1.0}),
        ],
        probe_nodes=["VFILT", "ADC_PIN"],
    )
    targets = [
        MetricTarget(name="cutoff_hz", node="VFILT", target_value=1000.0, unit="Hz", tolerance_pct=5.0),
        MetricTarget(name="peaking_db", node="VFILT", target_value=0.0, unit="dB", max_value=0.5),
    ]
    runner = NgspiceRunner()
    pl = run_post_layout_comparison(
        sch, resolved, req, targets, pcb, runner, param_overrides={"R1": "20k", "R2": "510"}
    )
    assert len(pl.injected_nets) >= 3
    assert len(pl.pre_metrics) == 2 and all(m.passed for m in pl.pre_metrics)
    assert len(pl.post_metrics) == 2 and all(m.passed for m in pl.post_metrics)
    assert len(pl.layout_recommendations) >= 2

    mc = run_monte_carlo_yield(
        sch, resolved, req, targets, runner, n_runs=10, param_overrides={"R1": "20k", "R2": "510"}
    )
    assert len(mc) == 2
    fc_mc = next(r for r in mc if r.metric_name == "cutoff_hz")
    assert fc_mc.total_runs == 10
    assert 0.0 <= fc_mc.yield_pct <= 100.0
    assert fc_mc.cpk is not None


def test_adc_12bit_c99_cosim_reduces_ripple() -> None:
    # 1.2V DC + 200mVpp high-frequency ripple sampled at 200 points
    t_s = [i * 25e-6 for i in range(200)]
    analog = [1.2 + 0.1 * math.sin(2.0 * math.pi * 2000.0 * t) for t in t_s]
    cosim = simulate_adc_firmware_cosim(t_s, analog, node_name="ADC_PIN", adc_bits=12, vref_v=3.3, iir_alpha=0.12)
    assert len(cosim.adc_quantized_v) == 200
    assert len(cosim.firmware_filtered_v) == 200
    assert cosim.raw_ripple_vpp > 0.15
    assert cosim.filtered_ripple_vpp < cosim.raw_ripple_vpp * 0.5
    assert cosim.ripple_reduction_pct > 50.0


def test_lcsc_basic_library_matching_and_html_cards(tmp_path: Path) -> None:
    r1 = match_lcsc_part("R1", "20k", old_value="10k", footprint="R0603")
    r2 = match_lcsc_part("R2", "510", old_value="10k", footprint="R0603")
    c3 = match_lcsc_part("C3", "100nF", footprint="C0603")
    assert r1.lcsc_part == "C4184" and r1.basic_library is True
    assert r2.lcsc_part == "C23191" and r2.basic_library is True
    assert c3.lcsc_part == "C14663" and c3.basic_library is True

    bom = build_bom_eco_items([
        {"designator": "R1", "old_value": "10k", "new_value": "20k", "footprint": "R0603"},
        {"designator": "R2", "old_value": "10k", "new_value": "510", "footprint": "R0603"},
    ])
    assert len(bom) == 2

    t_s = [i * 25e-6 for i in range(80)]
    analog = [1.2 + 0.1 * math.sin(2.0 * math.pi * 2000.0 * t) for t in t_s]
    cosim = simulate_adc_firmware_cosim(t_s, analog, iir_alpha=0.15)

    out_html = tmp_path / "v03_cards.html"
    rep = DiagnosticReportData(
        project_name="case5_power_amp_adc",
        goal_summary="v0.3 full cards test",
        passed=True,
        adc_cosim=cosim,
        bom_eco=bom,
    )
    write_html_report(rep, out_html, netlist_text="* test netlist\n.end\n")
    html = out_html.read_text(encoding="utf-8")
    assert "section-adc-cosim" in html
    assert "section-bom-eco" in html
    assert "C4184" in html and "C23191" in html
    assert out_html.with_suffix(".cir").is_file()


def test_mcp_tool10_analyze_post_layout_and_yield_caches_for_report(tmp_path: Path) -> None:
    res = mcp_server.analyze_post_layout_and_yield(
        path=str(CASE5_EPRJ3),
        targets=[
            {"name": "cutoff_hz", "node": "VFILT", "target_value": 1000.0, "unit": "Hz", "tolerance_pct": 5.0},
            {"name": "peaking_db", "node": "VFILT", "target_value": 0.0, "unit": "dB", "max_value": 0.5},
        ],
        sim_type="ac",
        stimuli=[
            {"name": "V12", "node_pos": "V12_IN", "node_neg": "0", "kind": "dc", "params": {"dc": 12.0}},
            {"name": "VSIG", "node_pos": "VSIG_IN", "node_neg": "0", "kind": "ac", "params": {"dc": 1.2, "mag": 1.0}},
        ],
        mc_runs=6,
        param_overrides={"R1": "20k", "R2": "510"},
    )
    assert res["ok"] is True
    assert res["post_layout"] is not None
    assert len(res["monte_carlo"]) == 2

    out_html = tmp_path / "case5_mcp.html"
    rep_res = mcp_server.generate_diagnostic_report(
        {"project_name": "case5_power_amp_adc", "goal_summary": "MCP Tool 10 test", "passed": True},
        str(out_html),
        project_path=str(CASE5_EPRJ3),
    )
    assert rep_res["ok"] is True
    html = out_html.read_text(encoding="utf-8")
    assert "section-post-layout" in html
    assert "section-monte-carlo" in html


def test_lcsc_match_prefer_online_graceful_fallback(tmp_path: Path) -> None:
    """prefer_online=True must handle EdaInstallation, CLI errors, and None without AttributeError."""
    fake_install = EdaInstallation(
        executable=tmp_path / "lceda-pro",
        edition="JLCEDA Pro",
        version="4.1.126",
        source_api_supported=True,
        wait_barriers_supported=True,
    )

    mock_client_ok = MagicMock()
    mock_client_ok.doctor.return_value = {"connected": True}
    with (
        patch("qingpingdiao.eda.detector.detect_eda_cli", return_value=fake_install),
        patch("qingpingdiao.eda.cli_client.EdaCliClient", return_value=mock_client_ok),
    ):
        item_ok = match_lcsc_part("R1", "20k", old_value="10k", footprint="R0603", prefer_online=True)
    assert item_ok.lcsc_part == "C4184"
    assert item_ok.basic_library is True
    assert item_ok.source == "offline_catalog"
    mock_client_ok.doctor.assert_called_once()

    mock_client_err = MagicMock()
    mock_client_err.doctor.side_effect = EdaCliError("BRIDGE_OFFLINE", "Bridge not running")
    with (
        patch("qingpingdiao.eda.detector.detect_eda_cli", return_value=fake_install),
        patch("qingpingdiao.eda.cli_client.EdaCliClient", return_value=mock_client_err),
    ):
        item_err = match_lcsc_part("R2", "1.5k", footprint="R0603", prefer_online=True)
    assert item_err.lcsc_part == "C22843"
    assert item_err.basic_library is True
    assert item_err.source == "offline_catalog"

    with patch("qingpingdiao.eda.detector.detect_eda_cli", return_value=None):
        items_none = build_bom_eco_items(
            [{"designator": "C3", "old_value": "10nF", "new_value": "100nF", "footprint": "C0603"}],
            prefer_online=True,
        )
    assert len(items_none) == 1
    assert items_none[0].lcsc_part == "C14663"
    assert items_none[0].source == "offline_catalog"
