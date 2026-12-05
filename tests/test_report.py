"""Tests for the single-file offline interactive HTML diagnostic report generator."""
from __future__ import annotations

import json
import re
from pathlib import Path

from qingpingdiao.analysis.report import (
    generate_html_report,
    render_html_report,
    write_html_report,
)
from qingpingdiao.analysis.schemas import (
    CornerResult,
    DiagnosticReportData,
    EmbeddedRecommendation,
    MetricEvaluation,
    SensitivityItem,
    SoaCheckItem,
    TopologyFinding,
)


def _build_rich_report_data(project_name: str = "RC_LPF_1kHz_Demo") -> DiagnosticReportData:
    return DiagnosticReportData(
        project_name=project_name,
        goal_summary="将低通滤波器 -3dB 截止频率校准至 1.0 kHz (±5%)，并满足 SOA 降额要求",
        passed=True,
        before_metrics=[
            MetricEvaluation(
                name="cutoff_hz",
                measured=1591.5,
                unit="Hz",
                passed=False,
                error_pct=59.15,
                detail="Target 1000 Hz ±5%",
            ),
            MetricEvaluation(
                name="passband_gain_db",
                measured=-0.05,
                unit="dB",
                passed=True,
                error_pct=-0.5,
                detail="Target 0 dB ±0.5 dB",
            ),
        ],
        after_metrics=[
            MetricEvaluation(
                name="cutoff_hz",
                measured=994.7,
                unit="Hz",
                passed=True,
                error_pct=-0.53,
                detail="Target 1000 Hz ±5%",
            ),
            MetricEvaluation(
                name="passband_gain_db",
                measured=-0.04,
                unit="dB",
                passed=True,
                error_pct=-0.4,
                detail="Target 0 dB ±0.5 dB",
            ),
        ],
        before_waveform={
            "V(OUT)": [0.0, -0.4, -3.0, -14.2, -32.1],
        },
        after_waveform={
            "V(OUT)": [0.0, -0.9, -6.1, -20.0, -39.5],
        },
        x_name="freq",
        x_values=[10.0, 100.0, 1000.0, 10000.0, 100000.0],
        sensitivity=[
            SensitivityItem(
                designator="C1",
                nominal_value="10nF",
                metric_name="cutoff_hz",
                sensitivity_pct=-48.2,
                impact_delta=-480.0,
                net_nodes=["OUT", "GND"],
            ),
            SensitivityItem(
                designator="R1",
                nominal_value="10k",
                metric_name="cutoff_hz",
                sensitivity_pct=-95.4,
                impact_delta=-950.0,
                net_nodes=["IN", "OUT"],
            ),
            SensitivityItem(
                designator="R2",
                nominal_value="100k",
                metric_name="cutoff_hz",
                sensitivity_pct=12.1,
                impact_delta=120.0,
                net_nodes=["OUT", "GND"],
            ),
        ],
        corners=[
            CornerResult(
                corner_name="Nominal_25C",
                params={"temp_c": 25.0, "R1": "16k", "C1": "10nF"},
                metrics=[
                    MetricEvaluation(
                        name="cutoff_hz",
                        measured=994.7,
                        unit="Hz",
                        passed=True,
                        error_pct=-0.53,
                    )
                ],
                passed=True,
            ),
            CornerResult(
                corner_name="WC_HighTemp_85C",
                params={"temp_c": 85.0, "R1": "16.16k", "C1": "10.5nF"},
                metrics=[
                    MetricEvaluation(
                        name="cutoff_hz",
                        measured=938.2,
                        unit="Hz",
                        passed=False,
                        error_pct=-6.18,
                    )
                ],
                passed=False,
            ),
        ],
        soa_checks=[
            SoaCheckItem(
                designator="R1",
                footprint="0603",
                category="Resistor",
                measured_power_w=0.012,
                rated_power_w=0.1,
                derated_power_w=0.05,
                measured_voltage_v=3.3,
                derated_voltage_v=37.5,
                status="PASS",
                recommendation="满足 50% 功耗降额",
            ),
            SoaCheckItem(
                designator="R_LOAD",
                footprint="0603",
                category="Resistor",
                measured_power_w=0.062,
                rated_power_w=0.1,
                derated_power_w=0.05,
                measured_voltage_v=5.0,
                derated_voltage_v=37.5,
                status="WARN",
                recommendation="建议升级至 0805 (0.125W) 封装",
            ),
            SoaCheckItem(
                designator="R_SHUNT",
                footprint="0402",
                category="Resistor",
                measured_power_w=0.095,
                rated_power_w=0.0625,
                derated_power_w=0.03125,
                measured_voltage_v=12.0,
                derated_voltage_v=25.0,
                status="FAIL",
                recommendation="严重过载！必须升级至 1206 (0.25W) 封装",
            ),
        ],
        topology_findings=[
            TopologyFinding(
                code="POWER_GND_SHORT",
                severity="fatal",
                title="电源轨与地短路风险",
                affected_designators=["U1"],
                affected_nets=["VCC", "GND"],
                root_cause="原理图静态检查发现 VCC 与 GND 直接短接",
                safe_to_auto_fix=False,
                proposed_patch="请人工检查电源网络标号后重新运行仿真",
            ),
            TopologyFinding(
                code="MISSING_DECOUPLING",
                severity="warning",
                title="电源轨缺少去耦电容",
                affected_designators=["U1"],
                affected_nets=["VCC"],
                root_cause="VCC 供电轨未检测到 100nF 旁路电容",
                safe_to_auto_fix=True,
                proposed_patch="在 VCC 与 GND 之间并联 100nF 去耦电容",
                patch_spice_lines=["C_DECOUP_VCC VCC 0 100n"],
            ),
        ],
        eco_changes=[
            {
                "designator": "R1",
                "field": "Value",
                "before": "10k",
                "after": "16k",
                "reason": "E96 标称吸附校准截止频率至 1kHz",
            }
        ],
        model_confidences={
            "R1": "passive_native",
            "C1": "passive_native",
            "U1": "tier2_behavioral_macro",
        },
        convergence_summary="Stage 2 (GMIN stepping + Source stepping) 自愈收敛成功",
        embedded=EmbeddedRecommendation(
            adc_bits=12,
            adc_clock_mhz=14.0,
            source_impedance_ohm=16000.0,
            settling_time_us=1.15,
            recommended_sample_cycles=28,
            iir_alpha=0.3859,
            moving_avg_window=4,
            firmware_snippet_c=(
                "#define ADC_SAMPLE_CYCLES 28\n"
                "static inline float iir_step(float prev, float x) {\n"
                "    return prev + 0.3859f * (x - prev);\n"
                "}\n"
            ),
            notes=["STM32 ADC 建议启用硬件过采样或 28.5 cycles 采样窗口"],
        ),
    )


def test_render_html_report_rich_and_offline() -> None:
    data = _build_rich_report_data()
    html_out = render_html_report(data)

    # 100% offline: zero external http/https <script src=...> or <link href=...> CDN tags
    assert not re.search(
        r"<(?:script|link)\b[^>]+(?:src|href)\s*=\s*['\"]https?://",
        html_out,
        re.IGNORECASE,
    )
    assert "<!DOCTYPE html>" in html_out
    assert "清平调 · QingPingDiao 电路仿真诊断报告" in html_out
    assert "theme-toggle" in html_out

    # Executive summary, convergence & model confidences
    assert "OVERALL PASS" in html_out
    assert "Stage 2 (GMIN stepping + Source stepping)" in html_out
    assert "Tier-2 Macro" in html_out

    # Metrics before/after
    assert "cutoff_hz" in html_out
    assert "1592" in html_out or "1591.5" in html_out
    assert "994.7" in html_out

    # Tornado sensitivity sorted: R1 (-95.4%) must appear before C1 (-48.2%) and R2 (+12.1%)
    assert "TOP CULPRIT" in html_out
    r1_pos = html_out.find("-95.40%")
    c1_pos = html_out.find("-48.20%")
    r2_pos = html_out.find("+12.10%")
    assert 0 < r1_pos < c1_pos < r2_pos

    # Corners & SOA PASS/WARN/FAIL
    assert "WC_HighTemp_85C" in html_out
    assert "R_LOAD" in html_out
    assert "R_SHUNT" in html_out
    assert "pill-pass" in html_out
    assert "pill-warn" in html_out
    assert "pill-fail" in html_out
    assert "1206 (0.25W)" in html_out

    # Topology findings & safe refusal + ECO diff
    assert "POWER_GND_SHORT" in html_out
    assert "SAFE REFUSAL" in html_out
    assert "SAFE AUTO-FIX" in html_out
    assert "C_DECOUP_VCC VCC 0 100n" in html_out
    assert "E96 标称吸附校准截止频率至 1kHz" in html_out

    # Embedded firmware card & copyable C snippet
    assert "section-embedded" in html_out
    assert "28 Cycles" in html_out
    assert "0.3859" in html_out
    assert "#define ADC_SAMPLE_CYCLES 28" in html_out
    assert "copy-c-btn" in html_out

    # Embedded JSON data script tag is valid JSON
    m = re.search(
        r'<script id="qpd-report-data" type="application/json">(.*?)</script>',
        html_out,
        re.DOTALL,
    )
    assert m is not None
    payload = json.loads(m.group(1))
    assert payload["project_name"] == "RC_LPF_1kHz_Demo"
    assert payload["x_name"] == "freq"
    assert len(payload["x_values"]) == 5


def test_render_html_report_escapes_xss_payloads() -> None:
    xss = "<script>alert(1)</script>"
    data = _build_rich_report_data(project_name=xss)
    html_out = render_html_report(data)

    # Raw unescaped XSS payload must NEVER appear anywhere in the HTML
    assert xss not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out

    # Inside embedded JSON, </script> must be escaped as <\/script> so script tag doesn't close
    m = re.search(
        r'<script id="qpd-report-data" type="application/json">(.*?)</script>',
        html_out,
        re.DOTALL,
    )
    assert m is not None
    assert "</script>" not in m.group(1)
    parsed = json.loads(m.group(1))
    assert parsed["project_name"] == xss


def test_render_html_report_minimal_without_embedded() -> None:
    data = DiagnosticReportData(
        project_name="Empty_Board",
        goal_summary="Minimal smoke test",
        passed=False,
    )
    html_out = render_html_report(data)
    assert "OVERALL FAIL" in html_out
    assert "section-embedded" not in html_out
    assert "Empty_Board" in html_out


def test_write_html_report_writes_utf8_file(tmp_path: Path) -> None:
    data = _build_rich_report_data()
    out_file = tmp_path / "reports" / "diag_report.html"
    returned = write_html_report(data, out_file)

    assert returned == out_file
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")
    assert "清平调 · QingPingDiao 电路仿真诊断报告" in content
    assert "RC_LPF_1kHz_Demo" in content
    assert not out_file.with_suffix(".cir").exists()


def test_write_html_report_exports_reproducible_cir_netlist(tmp_path: Path) -> None:
    data = _build_rich_report_data()
    out_file = tmp_path / "reports" / "case1_diag.html"
    sample_netlist = "* Reproducible test deck\nV1 vin 0 DC 5\nR1 vin vout 1k\n.end\n"

    returned = generate_html_report(data, out_file, netlist_text=sample_netlist)

    assert returned == out_file
    cir_file = out_file.with_suffix(".cir")
    assert cir_file.is_file()
    assert cir_file.read_text(encoding="utf-8") == sample_netlist

    html_content = out_file.read_text(encoding="utf-8")
    assert "case1_diag.cir" in html_content
    assert "Reproducible Netlist" in html_content
