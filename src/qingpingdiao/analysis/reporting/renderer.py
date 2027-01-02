"""Top-level HTML diagnostic report assembly and file writer."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from qingpingdiao.analysis.reporting.charts import (
    _number_section_headings,
    _render_topology_svg_section,
    _render_waveform_or_op_section,
)
from qingpingdiao.analysis.reporting.primitives import (
    _CSS,
    _confidence_badge,
    _esc,
    _safe_json_for_script,
)
from qingpingdiao.analysis.reporting.scripts import _JS
from qingpingdiao.analysis.reporting.sections_core import (
    _render_corners_table,
    _render_eco_table,
    _render_embedded_section,
    _render_metrics_table,
    _render_sensitivity_section,
    _render_soa_table,
    _render_topology_findings,
)
from qingpingdiao.analysis.reporting.sections_extended import (
    _render_adc_cosim_section,
    _render_bom_eco_section,
    _render_monte_carlo_section,
    _render_netlist_cir_section,
    _render_plain_summary,
    _render_post_layout_section,
)
from qingpingdiao.analysis.schemas import DiagnosticReportData


def render_html_report(
    data: DiagnosticReportData,
    *,
    cir_filename: str | None = None,
    schematic: Any = None,
    target_nodes: list[str] | None = None,
) -> str:
    """Render a 100% self-contained single-file offline interactive HTML diagnostic report."""
    effective_schematic = schematic if schematic is not None else getattr(data, "schematic", None)
    active_metrics = data.after_metrics if data.after_metrics else data.before_metrics
    passed_metrics = sum(1 for m in active_metrics if m.passed)
    total_metrics = len(active_metrics)

    passed_corners = sum(1 for c in data.corners if c.passed)
    total_corners = len(data.corners)

    soa_fail = sum(1 for s in data.soa_checks if s.status == "FAIL")
    soa_warn = sum(1 for s in data.soa_checks if s.status == "WARN")
    soa_summary = (
        f"{soa_fail} FAIL / {soa_warn} WARN"
        if (soa_fail or soa_warn)
        else (f"{len(data.soa_checks)} PASS" if data.soa_checks else "—")
    )

    fatal_topo = sum(1 for f in data.topology_findings if not f.safe_to_auto_fix)
    convergence_text = data.convergence_summary.strip() or "一次收敛成功 (Default NGSPICE options)"

    conf_badges = "".join(
        _confidence_badge(des, conf) for des, conf in data.model_confidences.items()
    )
    conf_section = (
        f'<div class="conf-list"><span class="muted">模型置信度 (Model Confidence):</span>'
        f"{conf_badges}</div>"
        if conf_badges
        else ""
    )
    cir_section = (
        '<div><span class="muted">可复现 SPICE 网表 (Reproducible Netlist):</span> '
        f'<span class="pill pill-info mono">{_esc(cir_filename)}</span></div>'
        if cir_filename
        else ""
    )

    embedded_payload = {
        "project_name": data.project_name,
        "x_name": data.x_name,
        "x_values": data.x_values,
        "before_waveform": data.before_waveform,
        "after_waveform": data.after_waveform,
        "eva_waveforms": data.eva_waveforms,
    }
    safe_json = _safe_json_for_script(embedded_payload)

    overall_badge = (
        '<span class="pill pill-lg pill-pass">OVERALL PASS · 指标达标</span>'
        if data.passed
        else '<span class="pill pill-lg pill-fail">OVERALL FAIL · 存在未达标项</span>'
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>清平调 · QingPingDiao 电路仿真诊断报告 — {_esc(data.project_name)}</title>
<style>{_CSS}</style>
</head>
<body>
  <div class="container">
    {(
        '<div style="background:#451a03;border:1px solid #d97706;color:#fde68a;'
        'border-radius:10px;padding:12px 16px;margin-bottom:18px;font-size:13px;">'
        '<strong>⚠ 零猜值提醒：</strong>以下无源阻容感器件因无法解码数值已被严格跳过、未参与仿真：'
        f'<code>{_esc(", ".join(data.skipped_unparsed[:12]))}</code>'
        f'（共 {len(data.skipped_unparsed)} 颗）</div>'
    ) if data.skipped_unparsed else ''}
  <header class="hero">
    <div class="hero-top">
      <div>
        <div class="brand-kicker">清平调 · QingPingDiao 电路仿真诊断报告</div>
        <h1>{_esc(data.project_name)}</h1>
        <p class="goal-text">{_esc(data.goal_summary)}</p>
      </div>
      <div class="hero-actions">
        {overall_badge}
        <button type="button" class="btn" id="theme-toggle">☀️ 亮色主题</button>
      </div>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">指标达标率 (Metrics)</div>
        <div class="kpi-value mono">{passed_metrics} / {total_metrics}</div>
        <div class="kpi-sub">Before vs After 评估</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">最坏情况 Corner</div>
        <div class="kpi-value mono">{passed_corners} / {total_corners}</div>
        <div class="kpi-sub">PVT / 蒙特卡洛覆盖</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">SOA 安全降额</div>
        <div class="kpi-value mono">{_esc(soa_summary)}</div>
        <div class="kpi-sub">共校核 {len(data.soa_checks)} 个器件</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">拓扑缺陷 / 安全拒绝</div>
        <div class="kpi-value mono">{len(data.topology_findings)} 项 ({fatal_topo} 拒绝)</div>
        <div class="kpi-sub">ECO 变更 {len(data.eco_changes)} 项</div>
      </div>
    </div>

    <div class="meta-strip">
      <div>
        <span class="muted">收敛自愈状态 (Convergence Self-Healing):</span>
        <span class="mono">{_esc(convergence_text)}</span>
      </div>
      {cir_section}
      {conf_section}
    </div>
    {_render_plain_summary(data)}
  </header>

  <section class="card" id="section-metrics">
    <div class="section-head">
      <h2>优化前后指标对比 (Before vs After Metrics)</h2>
    </div>
    <p class="section-desc">对比改参前（Before）与改参后（After）的仿真目标实测值与误差，直观确认是否达标。</p>
    {_render_metrics_table(data.before_metrics, data.after_metrics)}
  </section>

  {_render_waveform_or_op_section(data)}

  {_render_topology_svg_section(data, effective_schematic, target_nodes=target_nodes)}

  <section class="card" id="section-sensitivity">
    <div class="section-head">
      <h2>参数灵敏度龙卷风图 (Parameter Sensitivity Tornado)</h2>
    </div>
    <p class="section-desc">逐个微调无源器件 ±5% 计算其对目标指标的影响幅度；条形越长，说明该器件越是决定指标的关键根因。</p>
    {_render_sensitivity_section(data.sensitivity)}
  </section>

  <section class="card" id="section-corners-soa">
    <div class="section-head">
      <h2>最坏情况 Corner 与 SOA 降额校核 (Worst-Case Corners &amp; SOA Derating)</h2>
    </div>
    <p class="section-desc">检验电路在极限高低温/容差下的稳定性，并校核每个贴片器件的实际功耗与耐压是否在安全降额范围内。</p>
    <h3 class="subhead">Worst-Case Corners</h3>
    {_render_corners_table(data.corners)}
    <h3 class="subhead">SOA Power &amp; Voltage Derating</h3>
    {_render_soa_table(data.soa_checks)}
  </section>

  <section class="card" id="section-topology-eco">
    <div class="section-head">
      <h2>拓扑诊断与 ECO 变更清单 (Topology Diagnosis &amp; ECO Diff)</h2>
    </div>
    <p class="section-desc">列出原理图结构缺陷建议（致命错误会安全拒绝修改）以及已写回 .eprj3 工程的具体器件变更记录。</p>
    <h3 class="subhead">Topology Findings</h3>
    {_render_topology_findings(data.topology_findings)}
    <h3 class="subhead">ECO Parameter Change Diff</h3>
    {_render_eco_table(data.eco_changes)}
  </section>

  {_render_embedded_section(data.embedded)}
  {_render_post_layout_section(data.post_layout)}
  {_render_monte_carlo_section(data.monte_carlo_before, data.monte_carlo_after)}
  {_render_adc_cosim_section(data.adc_cosim)}
  {_render_bom_eco_section(data.bom_eco)}
  {_render_netlist_cir_section(data)}

  <footer class="footer">
    Generated offline by 清平调 (QingPingDiao) · 100% Self-Contained Single-File HTML Report
  </footer>
</div>

<script id="qpd-report-data" type="application/json">{safe_json}</script>
<script>{_JS}</script>
</body>
</html>
"""
    return _number_section_headings(html_doc)


def write_html_report(
    data: DiagnosticReportData,
    output_path: Path,
    netlist_text: str | None = None,
    *,
    schematic: Any = None,
    target_nodes: list[str] | None = None,
) -> Path:
    """Render and write the offline HTML diagnostic report to ``output_path`` as UTF-8.

    When ``netlist_text`` (or ``data.netlist`` if present) is non-empty, also writes
    a reproducible ``<output_path.stem>.cir`` SPICE netlist alongside the HTML file
    and embeds a reference badge in the report header.
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    effective_netlist = (
        netlist_text
        if netlist_text is not None
        else (data.netlist_cir if data.netlist_cir.strip() else getattr(data, "netlist", None))
    )
    cir_filename: str | None = None
    if isinstance(effective_netlist, str) and effective_netlist.strip():
        cir_path = path.with_suffix(".cir")
        cir_path.write_text(effective_netlist, encoding="utf-8")
        cir_filename = cir_path.name

    path.write_text(
        render_html_report(
            data,
            cir_filename=cir_filename,
            schematic=schematic,
            target_nodes=target_nodes,
        ),
        encoding="utf-8",
    )
    return path


generate_html_report = write_html_report
