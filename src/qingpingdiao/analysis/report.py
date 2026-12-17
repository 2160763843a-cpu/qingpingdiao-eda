"""Single-file offline interactive HTML diagnostic report generator."""
from __future__ import annotations

import html
import json
import math
from pathlib import Path
from typing import Any

from qingpingdiao.analysis.schemas import (
    CornerResult,
    DiagnosticReportData,
    EmbeddedRecommendation,
    MetricEvaluation,
    SensitivityItem,
    SoaCheckItem,
    TopologyFinding,
)
from qingpingdiao.analysis.topology_svg import render_subcircuit_topology_svg


def _esc(value: Any) -> str:
    """HTML-escape any value safely for text and attribute contexts."""
    return html.escape(str(value), quote=True)


def _safe_json_for_script(payload: Any) -> str:
    """Serialize JSON safely for embedding inside a <script type='application/json'> tag."""
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    return (
        raw.replace("</", r"<\/")
        .replace("<!--", r"<\!--")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
    )


def _fmt_num(value: float | None, digits: int = 4) -> str:
    """Format a floating-point number concisely for engineering tables."""
    if value is None:
        return "—"
    abs_v = abs(value)
    if abs_v == 0:
        return "0"
    if abs_v >= 1e5 or abs_v < 1e-3:
        return f"{value:.3e}"
    return f"{value:.{digits}g}"


def _fmt_pct(value: float | None) -> str:
    """Format a percentage value with sign."""
    if value is None:
        return "—"
    return f"{value:+.2f}%"


def _status_pill(passed: bool, pass_text: str = "PASS", fail_text: str = "FAIL") -> str:
    cls = "pill-pass" if passed else "pill-fail"
    label = pass_text if passed else fail_text
    return f'<span class="pill {cls}">{_esc(label)}</span>'


def _soa_pill(status: str) -> str:
    mapping = {
        "PASS": "pill-pass",
        "WARN": "pill-warn",
        "FAIL": "pill-fail",
    }
    cls = mapping.get(status.upper(), "pill-info")
    return f'<span class="pill {cls}">{_esc(status.upper())}</span>'


def _severity_pill(severity: str) -> str:
    mapping = {
        "fatal": ("pill-fatal", "FATAL"),
        "error": ("pill-fail", "ERROR"),
        "warning": ("pill-warn", "WARNING"),
        "info": ("pill-info", "INFO"),
    }
    cls, label = mapping.get(severity.lower(), ("pill-info", severity.upper()))
    return f'<span class="pill {cls}">{_esc(label)}</span>'


def _confidence_badge(designator: str, confidence: str) -> str:
    tier_map = {
        "passive_native": ("pill-pass", "Native"),
        "tier1_library": ("pill-pass", "Tier-1 Lib"),
        "tier2_behavioral_macro": ("pill-warn", "Tier-2 Macro"),
        "tier3_missing": ("pill-fail", "Tier-3 Missing"),
    }
    cls, label = tier_map.get(confidence, ("pill-info", confidence))
    return (
        f'<span class="conf-chip">'
        f'<strong>{_esc(designator)}</strong>'
        f'<span class="pill {cls}">{_esc(label)}</span>'
        f"</span>"
    )


def _render_metrics_table(
    before_metrics: list[MetricEvaluation],
    after_metrics: list[MetricEvaluation],
) -> str:
    if not before_metrics and not after_metrics:
        return '<div class="empty-state">暂无指标对比数据 (No metric evaluations recorded).</div>'

    before_map = {m.name: m for m in before_metrics}
    after_map = {m.name: m for m in after_metrics}
    ordered_names: list[str] = []
    for m in before_metrics:
        if m.name not in ordered_names:
            ordered_names.append(m.name)
    for m in after_metrics:
        if m.name not in ordered_names:
            ordered_names.append(m.name)

    rows: list[str] = []
    for name in ordered_names:
        bm = before_map.get(name)
        am = after_map.get(name)
        unit = (am.unit if am and am.unit else (bm.unit if bm else "")) or ""
        unit_suffix = f" {_esc(unit)}" if unit else ""

        before_val = f"{_fmt_num(bm.measured)}{unit_suffix}" if bm is not None else "—"
        after_val = f"{_fmt_num(am.measured)}{unit_suffix}" if am is not None else "—"

        target_detail = (am.detail if am and am.detail else (bm.detail if bm else "")) or "—"
        before_err = _fmt_pct(bm.error_pct) if bm is not None else "—"
        after_err = _fmt_pct(am.error_pct) if am is not None else "—"

        active = am if am is not None else bm
        status_html = _status_pill(active.passed) if active is not None else "—"
        before_pill = _status_pill(bm.passed) if bm is not None else ""
        if bm is not None and am is not None:
            status_cell = f"{before_pill} <span class='arrow'>&rarr;</span> {status_html}"
        else:
            status_cell = status_html

        rows.append(
            "<tr>"
            f"<td class='mono strong'>{_esc(name)}</td>"
            f"<td class='mono'>{before_val}</td>"
            f"<td class='mono strong'>{after_val}</td>"
            f"<td>{_esc(target_detail)}</td>"
            f"<td class='mono'>{before_err} / {after_err}</td>"
            f"<td>{status_cell}</td>"
            "</tr>"
        )

    return (
        '<div class="table-wrap">'
        "<table>"
        "<thead><tr>"
        "<th>指标 (Metric)</th>"
        "<th>优化前 (Before)</th>"
        "<th>优化后 (After)</th>"
        "<th>目标 / 说明 (Target)</th>"
        "<th>误差 (Before / After Err)</th>"
        "<th>状态 (Status)</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_sensitivity_section(sensitivity: list[SensitivityItem]) -> str:
    if not sensitivity:
        return '<div class="empty-state">暂无参数灵敏度分析数据 (No sensitivity items).</div>'

    sorted_items = sorted(
        sensitivity,
        key=lambda s: (abs(s.sensitivity_pct), abs(s.impact_delta)),
        reverse=True,
    )
    max_abs = max((abs(s.sensitivity_pct) for s in sorted_items), default=1.0) or 1.0
    top = sorted_items[0]
    top_nets = ", ".join(top.net_nodes) if top.net_nodes else "—"

    callout = (
        '<div class="culprit-banner">'
        '<span class="pill pill-warn">TOP CULPRIT · 关键根因</span>'
        f'<span><strong>{_esc(top.designator)}</strong> '
        f'(标称 <code>{_esc(top.nominal_value)}</code>, '
        f'网络 <code>{_esc(top_nets)}</code>) 对 '
        f'<code>{_esc(top.metric_name)}</code> 灵敏度最高：'
        f'<strong>{_fmt_pct(top.sensitivity_pct)}</strong> '
        f'(Δ={_fmt_num(top.impact_delta)})</span>'
        "</div>"
    )

    bars: list[str] = []
    for idx, item in enumerate(sorted_items):
        width_pct = min(100.0, max(4.0, (abs(item.sensitivity_pct) / max_abs) * 100.0))
        bar_cls = "tornado-pos" if item.sensitivity_pct >= 0 else "tornado-neg"
        row_cls = "tornado-row tornado-top" if idx == 0 else "tornado-row"
        nets_str = ", ".join(item.net_nodes) if item.net_nodes else "—"
        bars.append(
            f'<div class="{row_cls}">'
            '<div class="tornado-label">'
            f'<span class="mono strong">{_esc(item.designator)}</span>'
            f'<span class="muted">({_esc(item.nominal_value)} · {_esc(nets_str)})</span>'
            "</div>"
            '<div class="tornado-track">'
            f'<div class="tornado-bar {bar_cls}" style="width:{width_pct:.1f}%"></div>'
            "</div>"
            '<div class="tornado-val mono">'
            f"{_fmt_pct(item.sensitivity_pct)} "
            f'<span class="muted">(Δ{_fmt_num(item.impact_delta)})</span>'
            "</div>"
            "</div>"
        )

    return callout + f'<div class="tornado-chart">{"".join(bars)}</div>'


def _render_corners_table(corners: list[CornerResult]) -> str:
    if not corners:
        return '<div class="empty-state">暂无最坏情况 Corner 验证数据 (No corner runs).</div>'

    rows: list[str] = []
    for c in corners:
        params_str = (
            ", ".join(f"{k}={v}" for k, v in c.params.items()) if c.params else "Nominal"
        )
        metrics_html_parts: list[str] = []
        for m in c.metrics:
            tag = "ok" if m.passed else "bad"
            unit = f" {m.unit}" if m.unit else ""
            metrics_html_parts.append(
                f'<span class="metric-chip {tag}">'
                f"{_esc(m.name)}: {_fmt_num(m.measured)}{_esc(unit)}"
                "</span>"
            )
        metrics_cell = " ".join(metrics_html_parts) if metrics_html_parts else "—"
        rows.append(
            "<tr>"
            f"<td class='mono strong'>{_esc(c.corner_name)}</td>"
            f"<td class='mono'>{_esc(params_str)}</td>"
            f"<td>{metrics_cell}</td>"
            f"<td>{_status_pill(c.passed)}</td>"
            "</tr>"
        )

    return (
        '<div class="table-wrap">'
        "<table>"
        "<thead><tr>"
        "<th>Corner 名称</th>"
        "<th>参数扰动 / 温度</th>"
        "<th>实测指标</th>"
        "<th>状态</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_soa_table(soa_checks: list[SoaCheckItem]) -> str:
    if not soa_checks:
        return '<div class="empty-state">暂无 SOA 降额校核数据 (No SOA checks).</div>'

    rows: list[str] = []
    for item in soa_checks:
        pwr = (
            f"{_fmt_num(item.measured_power_w)} W / "
            f"{_fmt_num(item.derated_power_w)} W "
            f"(额定 {_fmt_num(item.rated_power_w)} W)"
            if item.measured_power_w is not None or item.rated_power_w is not None
            else "—"
        )
        volt = (
            f"{_fmt_num(item.measured_voltage_v)} V / {_fmt_num(item.derated_voltage_v)} V"
            if item.measured_voltage_v is not None or item.derated_voltage_v is not None
            else "—"
        )
        rec = item.recommendation or "满足降额规范"
        rows.append(
            "<tr>"
            f"<td class='mono strong'>{_esc(item.designator)}</td>"
            f"<td class='mono'>{_esc(item.footprint)}</td>"
            f"<td>{_esc(item.category)}</td>"
            f"<td class='mono'>{_esc(pwr)}</td>"
            f"<td class='mono'>{_esc(volt)}</td>"
            f"<td>{_soa_pill(item.status)}</td>"
            f"<td>{_esc(rec)}</td>"
            "</tr>"
        )

    return (
        '<div class="table-wrap">'
        "<table>"
        "<thead><tr>"
        "<th>位号</th>"
        "<th>封装</th>"
        "<th>类别</th>"
        "<th>功耗 (实测 / 降额上限)</th>"
        "<th>耐压 (实测 / 降额上限)</th>"
        "<th>SOA 状态</th>"
        "<th>升级建议 (Recommendation)</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_topology_findings(findings: list[TopologyFinding]) -> str:
    if not findings:
        return '<div class="empty-state">未发现拓扑结构缺陷 (No topology defects detected).</div>'

    cards: list[str] = []
    for f in findings:
        if f.safe_to_auto_fix:
            fix_badge = '<span class="pill pill-pass">SAFE AUTO-FIX · 可自动修复</span>'
        else:
            fix_badge = '<span class="pill pill-fatal">SAFE REFUSAL · 安全拒绝人工复核</span>'

        designators = ", ".join(f.affected_designators) if f.affected_designators else "—"
        nets = ", ".join(f.affected_nets) if f.affected_nets else "—"
        patch_block = ""
        if f.proposed_patch or f.patch_spice_lines:
            spice_lines = "\n".join(f.patch_spice_lines)
            spice_pre = (
                f'<pre class="code-mini">{_esc(spice_lines)}</pre>' if spice_lines else ""
            )
            patch_block = (
                '<div class="finding-patch">'
                f"<strong>建议补丁 (Proposed Patch):</strong> {_esc(f.proposed_patch)}"
                f"{spice_pre}"
                "</div>"
            )

        cards.append(
            f'<div class="finding-card severity-{_esc(f.severity.lower())}">'
            '<div class="finding-header">'
            f'<div class="finding-title">'
            f"{_severity_pill(f.severity)}"
            f'<span class="mono strong">{_esc(f.code)}</span>'
            f"<span>{_esc(f.title)}</span>"
            "</div>"
            f"<div>{fix_badge}</div>"
            "</div>"
            '<div class="finding-meta">'
            f"<span><strong>涉及元件:</strong> <code>{_esc(designators)}</code></span>"
            f"<span><strong>涉及网络:</strong> <code>{_esc(nets)}</code></span>"
            "</div>"
            f'<p class="finding-cause"><strong>根因分析:</strong> {_esc(f.root_cause)}</p>'
            f"{patch_block}"
            "</div>"
        )

    return f'<div class="findings-list">{"".join(cards)}</div>'


def _render_eco_table(eco_changes: list[dict[str, Any]]) -> str:
    if not eco_changes:
        return '<div class="empty-state">暂无 ECO 参数变更记录 (No ECO changes).</div>'

    rows: list[str] = []
    for ch in eco_changes:
        designator = str(ch.get("designator") or ch.get("component") or ch.get("ref") or "—")
        param = str(ch.get("field") or ch.get("param") or ch.get("property") or "Value")
        before = str(ch.get("old_value") or ch.get("before") or ch.get("old") or ch.get("from") or "—")
        after = str(ch.get("new_value") or ch.get("after") or ch.get("new") or ch.get("to") or "—")
        reason = str(ch.get("reason") or ch.get("note") or ch.get("detail") or "E24/E96 标准件自动调优")
        rows.append(
            "<tr>"
            f"<td class='mono strong'>{_esc(designator)}</td>"
            f"<td class='mono'>{_esc(param)}</td>"
            f"<td class='mono diff-old'>{_esc(before)}</td>"
            f"<td class='mono diff-new'>{_esc(after)}</td>"
            f"<td>{_esc(reason)}</td>"
            "</tr>"
        )

    return (
        '<div class="table-wrap">'
        "<table>"
        "<thead><tr>"
        "<th>位号 (Designator)</th>"
        "<th>属性 (Field)</th>"
        "<th>变更前 (Before)</th>"
        "<th>变更后 (After)</th>"
        "<th>变更原因 (Reason)</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_embedded_section(embedded: EmbeddedRecommendation | None) -> str:
    if embedded is None:
        return ""

    notes_html = ""
    if embedded.notes:
        items = "".join(f"<li>{_esc(n)}</li>" for n in embedded.notes)
        notes_html = f'<ul class="emb-notes">{items}</ul>'

    return (
        '<section class="card" id="section-embedded">'
        '<div class="section-head">'
        "<h2>嵌入式软硬件协同建议 (Embedded Firmware Co-Design)</h2>"
        '<span class="pill pill-info">MCU / ADC FRONT-END</span>'
        "</div>"
        '<div class="kpi-grid kpi-compact">'
        f'<div class="kpi-card"><div class="kpi-label">ADC 分辨率 / 时钟</div>'
        f'<div class="kpi-value mono">{embedded.adc_bits}-bit @ '
        f"{_fmt_num(embedded.adc_clock_mhz)} MHz</div></div>"
        f'<div class="kpi-card"><div class="kpi-label">前端源阻抗 (R_src)</div>'
        f'<div class="kpi-value mono">{_fmt_num(embedded.source_impedance_ohm)} Ω</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">0.5 LSB 建立时间</div>'
        f'<div class="kpi-value mono">{_fmt_num(embedded.settling_time_us)} µs</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">推荐 ADC 采样周期</div>'
        f'<div class="kpi-value mono accent">{embedded.recommended_sample_cycles} Cycles</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">一阶数字 IIR α</div>'
        f'<div class="kpi-value mono">{embedded.iir_alpha:.4f}</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">滑动平均窗口</div>'
        f'<div class="kpi-value mono">{embedded.moving_avg_window} pts</div></div>'
        "</div>"
        f"{notes_html}"
        '<div class="code-box">'
        '<div class="code-toolbar">'
        '<span class="mono">firmware_adc_filter.h / C99</span>'
        '<button type="button" class="btn btn-sm" id="copy-c-btn">复制代码 / Copy C</button>'
        "</div>"
        f'<pre id="embedded-c-code"><code>{_esc(embedded.firmware_snippet_c)}</code></pre>'
        "</div>"
        "</section>"
    )


_CSS = """
:root, [data-theme="dark"] {
  --bg: #0b1020;
  --bg-elev: #121a2f;
  --bg-soft: #18233d;
  --border: #263455;
  --text: #e6edf7;
  --muted: #93a4c3;
  --accent: #38bdf8;
  --accent-2: #818cf8;
  --pass: #22c55e;
  --pass-bg: rgba(34, 197, 94, 0.14);
  --warn: #f59e0b;
  --warn-bg: rgba(245, 158, 11, 0.16);
  --fail: #ef4444;
  --fail-bg: rgba(239, 68, 68, 0.16);
  --fatal: #dc2626;
  --fatal-bg: rgba(220, 38, 38, 0.24);
  --info: #38bdf8;
  --info-bg: rgba(56, 189, 248, 0.15);
  --code-bg: #080c18;
  --shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
}
[data-theme="light"] {
  --bg: #f4f7fb;
  --bg-elev: #ffffff;
  --bg-soft: #eef2f8;
  --border: #d5dfec;
  --text: #0f172a;
  --muted: #52627a;
  --accent: #0284c7;
  --accent-2: #4f46e5;
  --pass: #15803d;
  --pass-bg: rgba(21, 128, 61, 0.12);
  --warn: #b45309;
  --warn-bg: rgba(180, 83, 9, 0.13);
  --fail: #b91c1c;
  --fail-bg: rgba(185, 28, 28, 0.12);
  --fatal: #991b1b;
  --fatal-bg: rgba(153, 27, 27, 0.18);
  --info: #0369a1;
  --info-bg: rgba(3, 105, 161, 0.12);
  --code-bg: #f1f5f9;
  --shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Microsoft YaHei", Roboto, Helvetica, Arial, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.55;
}
.mono, code, pre {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas,
    "Liberation Mono", "Courier New", monospace;
}
.container {
  max-width: 1280px;
  margin: 0 auto;
  padding: 24px 20px 56px;
}
.hero {
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 24px 28px;
  box-shadow: var(--shadow);
  margin-bottom: 20px;
}
.hero-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}
.brand-kicker {
  font-size: 12px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--accent);
  font-weight: 700;
}
h1 {
  margin: 4px 0 6px;
  font-size: 24px;
  line-height: 1.25;
}
h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
}
.goal-text {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 14px;
}
.plain-summary {
  margin-top: 16px;
  padding: 14px 16px;
  border-radius: 12px;
  background: var(--bg-soft);
  border-left: 4px solid var(--accent);
  font-size: 14px;
  line-height: 1.7;
}
.plain-summary-title {
  font-weight: 700;
  margin-bottom: 4px;
  color: var(--accent);
}
.section-desc {
  margin: -6px 0 14px;
  color: var(--muted);
  font-size: 13px;
}
.hero-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.btn {
  background: var(--bg-soft);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 12px;
  font-size: 13px;
  cursor: pointer;
  font-weight: 600;
  transition: border-color 0.15s, background 0.15s;
}
.btn:hover { border-color: var(--accent); }
.btn.active {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
}
.btn-sm { padding: 4px 10px; font-size: 12px; }
.pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.03em;
  white-space: nowrap;
}
.pill-lg { padding: 6px 14px; font-size: 13px; }
.pill-pass { color: var(--pass); background: var(--pass-bg); border: 1px solid var(--pass); }
.pill-warn { color: var(--warn); background: var(--warn-bg); border: 1px solid var(--warn); }
.pill-fail { color: var(--fail); background: var(--fail-bg); border: 1px solid var(--fail); }
.pill-fatal { color: var(--fatal); background: var(--fatal-bg); border: 1px solid var(--fatal); }
.pill-info { color: var(--info); background: var(--info-bg); border: 1px solid var(--info); }
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin-top: 18px;
}
.kpi-compact { margin-top: 0; margin-bottom: 14px; }
.kpi-card {
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 13px 15px;
}
.kpi-label { font-size: 12px; color: var(--muted); }
.kpi-value { font-size: 18px; font-weight: 700; margin-top: 4px; }
.kpi-sub { font-size: 12px; color: var(--muted); margin-top: 3px; }
.accent { color: var(--accent); }
.meta-strip {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 13px;
}
.conf-list { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.conf-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 3px 8px 3px 10px;
  font-size: 12px;
}
.card {
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 20px 24px;
  margin-bottom: 18px;
  box-shadow: var(--shadow);
}
.section-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}
.subhead {
  margin: 18px 0 10px;
  font-size: 14px;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td {
  text-align: left;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
th {
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
  background: var(--bg-soft);
}
tr:last-child td { border-bottom: none; }
.strong { font-weight: 700; }
.muted { color: var(--muted); font-size: 12px; }
.arrow { color: var(--muted); margin: 0 4px; }
.empty-state {
  padding: 20px;
  text-align: center;
  color: var(--muted);
  background: var(--bg-soft);
  border-radius: 10px;
  border: 1px dashed var(--border);
  font-size: 13px;
}
.chart-controls {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.series-toggles { display: flex; flex-wrap: wrap; gap: 8px; }
.series-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-soft);
  font-size: 12px;
  cursor: pointer;
  user-select: none;
}
.series-chip.off { opacity: 0.45; }
.swatch { width: 14px; height: 3px; border-radius: 2px; display: inline-block; }
.swatch.dashed {
  background: repeating-linear-gradient(
    90deg, currentColor 0, currentColor 4px, transparent 4px, transparent 7px
  );
}
.chart-stage {
  position: relative;
  width: 100%;
  height: 360px;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
}
#waveform-canvas { width: 100%; height: 100%; display: block; cursor: crosshair; }
.chart-tooltip {
  position: absolute;
  pointer-events: none;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px 11px;
  font-size: 12px;
  box-shadow: var(--shadow);
  min-width: 170px;
  display: none;
  z-index: 5;
}
.culprit-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  background: var(--warn-bg);
  border: 1px solid var(--warn);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
  font-size: 13px;
}
.tornado-chart { display: flex; flex-direction: column; gap: 9px; }
.tornado-row {
  display: grid;
  grid-template-columns: minmax(170px, 240px) 1fr minmax(120px, 160px);
  align-items: center;
  gap: 12px;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--bg-soft);
}
.tornado-top { border: 1px solid var(--warn); }
.tornado-label { display: flex; flex-direction: column; gap: 2px; font-size: 13px; }
.tornado-track {
  height: 14px;
  background: var(--code-bg);
  border-radius: 999px;
  overflow: hidden;
  border: 1px solid var(--border);
}
.tornado-bar { height: 100%; border-radius: 999px; }
.tornado-pos { background: linear-gradient(90deg, #38bdf8, #818cf8); }
.tornado-neg { background: linear-gradient(90deg, #f59e0b, #ef4444); }
.tornado-val { text-align: right; font-size: 12px; }
.metric-chip {
  display: inline-block;
  margin: 2px 4px 2px 0;
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 12px;
  font-family: ui-monospace, Consolas, monospace;
}
.metric-chip.ok { background: var(--pass-bg); color: var(--pass); }
.metric-chip.bad { background: var(--fail-bg); color: var(--fail); }
.findings-list { display: flex; flex-direction: column; gap: 12px; }
.finding-card {
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-left: 4px solid var(--info);
  border-radius: 10px;
  padding: 14px 16px;
}
.finding-card.severity-fatal { border-left-color: var(--fatal); }
.finding-card.severity-error { border-left-color: var(--fail); }
.finding-card.severity-warning { border-left-color: var(--warn); }
.finding-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.finding-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 14px; }
.finding-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--muted);
}
.finding-cause { margin: 8px 0 0; font-size: 13px; }
.finding-patch {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
  font-size: 13px;
}
.code-mini {
  margin: 8px 0 0;
  padding: 10px 12px;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 12px;
  overflow-x: auto;
}
.diff-old { color: var(--fail); text-decoration: line-through; }
.diff-new { color: var(--pass); font-weight: 700; }
.emb-notes { margin: 0 0 14px; padding-left: 20px; font-size: 13px; color: var(--muted); }
.code-box {
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
}
.code-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 14px;
  background: var(--bg-soft);
  border-bottom: 1px solid var(--border);
  font-size: 12px;
}
.code-box pre {
  margin: 0;
  padding: 14px 16px;
  overflow-x: auto;
  font-size: 12.5px;
  line-height: 1.5;
}
.footer {
  text-align: center;
  color: var(--muted);
  font-size: 12px;
  margin-top: 28px;
}
@media (max-width: 720px) {
  .tornado-row { grid-template-columns: 1fr; gap: 6px; }
  .tornado-val { text-align: left; }
}
"""


_JS = r"""
(function () {
  "use strict";

  const root = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      const next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
      root.setAttribute("data-theme", next);
      themeBtn.textContent = next === "light" ? "🌙 暗色主题" : "☀️ 亮色主题";
      drawWaveform();
    });
  }

  const copyBtn = document.getElementById("copy-c-btn");
  const codeEl = document.getElementById("embedded-c-code");
  if (copyBtn && codeEl) {
    copyBtn.addEventListener("click", function () {
      const txt = codeEl.textContent || "";
      const done = function () {
        const orig = copyBtn.textContent;
        copyBtn.textContent = "已复制 / Copied ✓";
        setTimeout(function () { copyBtn.textContent = orig; }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(done, fallbackCopy);
      } else {
        fallbackCopy();
      }
      function fallbackCopy() {
        const ta = document.createElement("textarea");
        ta.value = txt;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); done(); } catch (e) {}
        document.body.removeChild(ta);
      }
    });
  }

  const dataNode = document.getElementById("qpd-report-data");
  if (!dataNode) return;
  let reportData = {};
  try {
    reportData = JSON.parse(dataNode.textContent || "{}");
  } catch (err) {
    return;
  }

  const canvas = document.getElementById("waveform-canvas");
  const tooltip = document.getElementById("waveform-tooltip");
  const togglesEl = document.getElementById("series-toggles");
  const btnLin = document.getElementById("x-scale-linear");
  const btnLog = document.getElementById("x-scale-log");
  if (!canvas || !tooltip) return;

  const xValues = Array.isArray(reportData.x_values) ? reportData.x_values : [];
  const xName = String(reportData.x_name || "x");
  const palette = ["#38bdf8", "#22c55e", "#f59e0b", "#c084fc", "#fb7185", "#2dd4bf"];

  const seriesList = [];
  const beforeWf = reportData.before_waveform || {};
  const afterWf = reportData.after_waveform || {};
  let colorIdx = 0;
  Object.keys(beforeWf).forEach(function (k) {
    seriesList.push({
      id: "before:" + k,
      label: "Before · " + k,
      values: beforeWf[k] || [],
      color: palette[colorIdx % palette.length],
      dashed: true,
      visible: true
    });
    colorIdx++;
  });
  colorIdx = 0;
  Object.keys(afterWf).forEach(function (k) {
    seriesList.push({
      id: "after:" + k,
      label: "After · " + k,
      values: afterWf[k] || [],
      color: palette[colorIdx % palette.length],
      dashed: false,
      visible: true
    });
    colorIdx++;
  });

  const canLogX = xValues.length > 1 && xValues.every(function (v) { return v > 0; });
  let useLogX = canLogX && /freq|hz/i.test(xName);
  let hoverIdx = -1;

  function syncScaleButtons() {
    if (btnLin) btnLin.classList.toggle("active", !useLogX);
    if (btnLog) {
      btnLog.classList.toggle("active", useLogX);
      btnLog.disabled = !canLogX;
      btnLog.title = canLogX ? "对数 X 轴" : "存在 <=0 的采样点，无法使用对数坐标";
    }
  }
  if (btnLin) btnLin.addEventListener("click", function () { useLogX = false; syncScaleButtons(); drawWaveform(); });
  if (btnLog) btnLog.addEventListener("click", function () { if (canLogX) { useLogX = true; syncScaleButtons(); drawWaveform(); } });
  syncScaleButtons();

  if (togglesEl) {
    seriesList.forEach(function (s) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "series-chip";
      const sw = document.createElement("span");
      sw.className = "swatch" + (s.dashed ? " dashed" : "");
      sw.style.backgroundColor = s.dashed ? "transparent" : s.color;
      sw.style.color = s.color;
      const lbl = document.createElement("span");
      lbl.textContent = s.label;
      chip.appendChild(sw);
      chip.appendChild(lbl);
      chip.addEventListener("click", function () {
        s.visible = !s.visible;
        chip.classList.toggle("off", !s.visible);
        drawWaveform();
      });
      togglesEl.appendChild(chip);
    });
  }

  function fmtEng(v, axisName) {
    if (!isFinite(v)) return "NaN";
    const av = Math.abs(v);
    if (/freq|hz/i.test(axisName || "")) {
      if (av >= 1e6) return (v / 1e6).toPrecision(4) + " MHz";
      if (av >= 1e3) return (v / 1e3).toPrecision(4) + " kHz";
      return v.toPrecision(4) + " Hz";
    }
    if (/time|sec|^t$/i.test(axisName || "")) {
      if (av < 1e-6) return (v * 1e9).toPrecision(4) + " ns";
      if (av < 1e-3) return (v * 1e6).toPrecision(4) + " µs";
      if (av < 1) return (v * 1e3).toPrecision(4) + " ms";
      return v.toPrecision(4) + " s";
    }
    if (av === 0) return "0";
    if (av >= 1e4 || av < 1e-3) return v.toExponential(3);
    return Number(v.toPrecision(5)).toString();
  }

  function getBounds() {
    const pad = { l: 64, r: 22, t: 20, b: 40 };
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(300, rect.width);
    const h = Math.max(220, rect.height);
    return { pad: pad, w: w, h: h, pw: w - pad.l - pad.r, ph: h - pad.t - pad.b };
  }

  let lastPlotState = null;

  function drawWaveform() {
    const b = getBounds();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(b.w * dpr);
    canvas.height = Math.round(b.h * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const styles = getComputedStyle(root);
    const gridColor = styles.getPropertyValue("--border").trim() || "#263455";
    const textColor = styles.getPropertyValue("--muted").trim() || "#93a4c3";
    const fgColor = styles.getPropertyValue("--text").trim() || "#e6edf7";

    ctx.clearRect(0, 0, b.w, b.h);

    const activeSeries = seriesList.filter(function (s) { return s.visible && s.values.length > 0; });
    if (xValues.length < 2 || activeSeries.length === 0) {
      ctx.fillStyle = textColor;
      ctx.font = "13px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("暂无可绘制的波形曲线 (No waveform series visible)", b.w / 2, b.h / 2);
      lastPlotState = null;
      return;
    }

    const tx = function (x) { return useLogX ? Math.log10(x) : x; };
    const xT = xValues.map(tx);
    const xMin = Math.min.apply(null, xT);
    const xMax = Math.max.apply(null, xT);
    const xSpan = (xMax - xMin) || 1;

    let yMin = Infinity;
    let yMax = -Infinity;
    activeSeries.forEach(function (s) {
      const n = Math.min(xValues.length, s.values.length);
      for (let i = 0; i < n; i++) {
        const y = s.values[i];
        if (isFinite(y)) {
          if (y < yMin) yMin = y;
          if (y > yMax) yMax = y;
        }
      }
    });
    if (!isFinite(yMin) || !isFinite(yMax)) return;
    if (yMax === yMin) { yMin -= 1; yMax += 1; }
    const yMargin = (yMax - yMin) * 0.08;
    yMin -= yMargin;
    yMax += yMargin;
    const ySpan = yMax - yMin;

    const mapX = function (v) { return b.pad.l + ((tx(v) - xMin) / xSpan) * b.pw; };
    const mapY = function (v) { return b.pad.t + (1 - (v - yMin) / ySpan) * b.ph; };
    lastPlotState = { b: b, xT: xT, xMin: xMin, xSpan: xSpan, mapX: mapX, mapY: mapY, activeSeries: activeSeries };

    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.font = "11px ui-monospace, Consolas, monospace";
    ctx.fillStyle = textColor;

    const yTicks = 5;
    for (let i = 0; i <= yTicks; i++) {
      const frac = i / yTicks;
      const yVal = yMax - frac * ySpan;
      const py = b.pad.t + frac * b.ph;
      ctx.beginPath();
      ctx.moveTo(b.pad.l, py);
      ctx.lineTo(b.pad.l + b.pw, py);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(fmtEng(yVal, ""), b.pad.l - 8, py);
    }

    const xTicks = 5;
    for (let i = 0; i <= xTicks; i++) {
      const frac = i / xTicks;
      const rawT = xMin + frac * xSpan;
      const xVal = useLogX ? Math.pow(10, rawT) : rawT;
      const px = b.pad.l + frac * b.pw;
      ctx.beginPath();
      ctx.moveTo(px, b.pad.t);
      ctx.lineTo(px, b.pad.t + b.ph);
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText(fmtEng(xVal, xName), px, b.pad.t + b.ph + 8);
    }

    ctx.fillStyle = fgColor;
    ctx.textAlign = "right";
    ctx.textBaseline = "bottom";
    ctx.fillText(xName + (useLogX ? " (log)" : " (lin)"), b.pad.l + b.pw, b.h - 4);

    activeSeries.forEach(function (s) {
      const n = Math.min(xValues.length, s.values.length);
      ctx.save();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.dashed ? 1.8 : 2.4;
      if (s.dashed) ctx.setLineDash([6, 4]);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < n; i++) {
        const y = s.values[i];
        if (!isFinite(y)) { started = false; continue; }
        const px = mapX(xValues[i]);
        const py = mapY(y);
        if (!started) { ctx.moveTo(px, py); started = true; }
        else { ctx.lineTo(px, py); }
      }
      ctx.stroke();
      ctx.restore();
    });

    if (hoverIdx >= 0 && hoverIdx < xValues.length) {
      const hx = mapX(xValues[hoverIdx]);
      ctx.save();
      ctx.strokeStyle = fgColor;
      ctx.globalAlpha = 0.55;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(hx, b.pad.t);
      ctx.lineTo(hx, b.pad.t + b.ph);
      ctx.stroke();
      ctx.restore();

      activeSeries.forEach(function (s) {
        if (hoverIdx < s.values.length && isFinite(s.values[hoverIdx])) {
          const hy = mapY(s.values[hoverIdx]);
          ctx.fillStyle = s.color;
          ctx.beginPath();
          ctx.arc(hx, hy, 4, 0, Math.PI * 2);
          ctx.fill();
        }
      });
    }
  }

  canvas.addEventListener("mousemove", function (ev) {
    if (!lastPlotState) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const b = lastPlotState.b;
    if (mx < b.pad.l || mx > b.pad.l + b.pw || my < b.pad.t || my > b.pad.t + b.ph) {
      hoverIdx = -1;
      tooltip.style.display = "none";
      drawWaveform();
      return;
    }
    const targetT = lastPlotState.xMin + ((mx - b.pad.l) / b.pw) * lastPlotState.xSpan;
    let best = 0;
    let bestDist = Infinity;
    for (let i = 0; i < lastPlotState.xT.length; i++) {
      const d = Math.abs(lastPlotState.xT[i] - targetT);
      if (d < bestDist) { bestDist = d; best = i; }
    }
    hoverIdx = best;
    drawWaveform();

    tooltip.textContent = "";
    const head = document.createElement("div");
    head.className = "mono strong";
    head.style.marginBottom = "4px";
    head.textContent = xName + " = " + fmtEng(xValues[best], xName);
    tooltip.appendChild(head);

    lastPlotState.activeSeries.forEach(function (s) {
      if (best >= s.values.length) return;
      const row = document.createElement("div");
      row.style.display = "flex";
      row.style.justifyContent = "space-between";
      row.style.gap = "12px";
      const k = document.createElement("span");
      k.style.color = s.color;
      k.textContent = s.label;
      const v = document.createElement("span");
      v.className = "mono";
      v.textContent = fmtEng(s.values[best], "");
      row.appendChild(k);
      row.appendChild(v);
      tooltip.appendChild(row);
    });

    tooltip.style.display = "block";
    const txPos = mx + 14 + tooltip.offsetWidth > b.w ? mx - tooltip.offsetWidth - 14 : mx + 14;
    const tyPos = Math.max(8, Math.min(b.h - tooltip.offsetHeight - 8, my - 12));
    tooltip.style.left = txPos + "px";
    tooltip.style.top = tyPos + "px";
  });

  canvas.addEventListener("mouseleave", function () {
    hoverIdx = -1;
    tooltip.style.display = "none";
    drawWaveform();
  });

  window.addEventListener("resize", drawWaveform);
  drawWaveform();
})();
"""


def _render_plain_summary(data: DiagnosticReportData) -> str:
    """Build a plain-Chinese executive takeaway box so any reader grasps the result in 10 seconds."""
    bullets: list[str] = []
    if data.eco_changes:
        parts = []
        for ch in data.eco_changes:
            des = ch.get("designator") or ch.get("component") or "器件"
            old_v = ch.get("old_value") or ch.get("before") or ch.get("old") or "?"
            new_v = ch.get("new_value") or ch.get("after") or ch.get("new") or "?"
            parts.append(f"将 {des} 从 {old_v} 调整为 {new_v}")
        bullets.append("参数修改：" + "；".join(parts) + "。")

    if data.before_metrics and data.after_metrics:
        b0 = data.before_metrics[0]
        a0 = data.after_metrics[0]
        status_zh = "已达标" if a0.passed else "仍未达标"
        bullets.append(
            f"核心指标变化：{a0.name} 从 {_fmt_num(b0.measured)} {b0.unit} 优化至 "
            f"{_fmt_num(a0.measured)} {a0.unit}（{status_zh}）。"
        )
    elif data.after_metrics:
        a0 = data.after_metrics[0]
        bullets.append(f"实测核心指标：{a0.name} = {_fmt_num(a0.measured)} {a0.unit}。")

    if data.topology_findings:
        fatal_cnt = sum(1 for f in data.topology_findings if not f.safe_to_auto_fix)
        if fatal_cnt:
            bullets.append(f"安全告警：检测到 {fatal_cnt} 项致命连线缺陷，已触发安全拒改，请人工检查原理图。")
        else:
            titles = "、".join(f.title for f in data.topology_findings[:2])
            bullets.append(f"拓扑建议：发现 {len(data.topology_findings)} 项可优化提醒（{titles}）。")
    else:
        bullets.append("拓扑与安全：未发现结构缺陷或致命连线错误。")

    items_html = "".join(f"<div>• {_esc(b)}</div>" for b in bullets)
    return (
        '<div class="plain-summary">'
        '<div class="plain-summary-title">一分钟看懂本次结论</div>'
        f"{items_html}"
        "</div>"
    )


def _render_post_layout_section(pl: Any) -> str:
    """Render Post-Layout PCB parasitic extraction & Pre- vs Post-Layout comparison card."""
    if pl is None:
        return ""
    net_rows = []
    for n in (pl.extracted_nets or [])[:12]:
        is_inj = n.get("net_name") in (pl.injected_nets or [])
        badge = '<span class="pill pill-pass">已反标</span>' if is_inj else '<span class="pill">未注入</span>'
        net_rows.append(
            "<tr>"
            f'<td class="mono">{_esc(n.get("net_name", ""))}</td>'
            f'<td class="mono">{n.get("total_length_mm", 0):.2f} mm</td>'
            f'<td class="mono">{n.get("min_width_mil", 0):.1f} mil</td>'
            f'<td class="mono">{n.get("via_count", 0)}</td>'
            f'<td class="mono">{n.get("r_trace_ohm", 0)*1e3:.1f} mΩ</td>'
            f'<td class="mono">{n.get("total_l_nh", 0):.1f} nH</td>'
            f'<td class="mono">{n.get("c_trace_pf", 0):.2f} pF</td>'
            f"<td>{badge}</td>"
            "</tr>"
        )
    net_table = (
        '<div class="table-wrap"><table><thead><tr>'
        "<th>网络 (Net)</th><th>总走线长</th><th>最小线宽</th><th>过孔数</th>"
        "<th>铜阻 R</th><th>总电感 L</th><th>寄生电容 C</th><th>后仿真状态</th>"
        f"</tr></thead><tbody>{''.join(net_rows)}</tbody></table></div>"
        if net_rows
        else '<div class="empty-state">未在 .epcb2 中提取到有效铜皮走线。</div>'
    )
    metrics_table = _render_metrics_table(pl.pre_metrics, pl.post_metrics)
    rec_items = "".join(f"<li>{_esc(r)}</li>" for r in (pl.layout_recommendations or []))
    recs_html = (
        f'<ul style="margin:8px 0 0 18px;line-height:1.7;">{rec_items}</ul>'
        if rec_items
        else ""
    )
    return (
        '<section class="card" id="section-post-layout">'
        '<div class="section-head"><h2>PCB 走线寄生提取与 Post-Layout 后仿真对比</h2>'
        f'<span class="pill pill-info mono">{_esc(pl.stackup_summary or "1oz Cu / FR4")}</span></div>'
        '<p class="section-desc">直接解析嘉立创 .epcb2 铜皮走线（LINE）、过孔（VIA）与层叠物理参数（LAYER_PHYS），反标注入 ngspice 对比 Pre-Layout 与 Post-Layout 指标。</p>'
        f'<h3 class="subhead">提取的 PCB 网络 RLC 寄生参数（{_esc(pl.pcb_name or pl.pcb_file)}）</h3>'
        f"{net_table}"
        '<h3 class="subhead">Pre-Layout (Before) vs Post-Layout (After) 指标对比</h3>'
        f"{metrics_table}"
        '<h3 class="subhead">PCB Layout 改版建议</h3>'
        f"{recs_html}"
        "</section>"
    )


def _render_mc_histogram_svg(rep: Any) -> str:
    """Render a crisp zero-CDN inline SVG histogram for a MonteCarloYieldReport."""
    samples = [float(x) for x in (rep.samples or []) if not math.isnan(float(x))]
    if len(samples) < 2:
        return '<div class="empty-state">样本不足，无法绘制分布直方图。</div>'
    lo = min(samples)
    hi = max(samples)
    if rep.lsl is not None:
        lo = min(lo, float(rep.lsl))
    if rep.usl is not None:
        hi = max(hi, float(rep.usl))
    span = max(hi - lo, 1e-9)
    pad = span * 0.08
    x_min, x_max = lo - pad, hi + pad
    bins = min(14, max(6, int(math.sqrt(len(samples)) * 2)))
    counts = [0] * bins
    for s in samples:
        idx = int((s - x_min) / (x_max - x_min) * bins)
        idx = max(0, min(bins - 1, idx))
        counts[idx] += 1
    max_c = max(counts) or 1
    w, h = 560, 150
    pl, pr, pt, pb = 38, 16, 16, 26
    pw, ph = w - pl - pr, h - pt - pb
    bw = pw / bins

    def sx(val: float) -> float:
        return pl + (val - x_min) / (x_max - x_min) * pw

    bars = []
    for i, c in enumerate(counts):
        bh = (c / max_c) * ph
        bx = pl + i * bw + 1
        by = pt + ph - bh
        mid_val = x_min + (i + 0.5) * (x_max - x_min) / bins
        in_spec = True
        if rep.lsl is not None and mid_val < rep.lsl:
            in_spec = False
        if rep.usl is not None and mid_val > rep.usl:
            in_spec = False
        fill = "#22c55e" if in_spec else "#ef4444"
        bars.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{max(bw-2,2):.1f}" height="{bh:.1f}" '
            f'fill="{fill}" opacity="0.82" rx="2"/>'
        )

    spec_lines = []
    for label, bound in (("LSL", rep.lsl), ("USL", rep.usl)):
        if bound is not None:
            lx = sx(float(bound))
            spec_lines.append(
                f'<line x1="{lx:.1f}" y1="{pt}" x2="{lx:.1f}" y2="{pt+ph}" '
                'stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="4,3"/>'
                f'<text x="{lx+3:.1f}" y="{pt+11}" fill="#f59e0b" font-size="10">{label} {_fmt_num(bound)}</text>'
            )

    return (
        f'<svg viewBox="0 0 {w} {h}" style="width:100%;max-width:640px;height:auto;display:block;margin:8px 0;">'
        f'<line x1="{pl}" y1="{pt+ph}" x2="{w-pr}" y2="{pt+ph}" stroke="#64748b" stroke-width="1"/>'
        + "".join(bars)
        + "".join(spec_lines)
        + f'<text x="{pl}" y="{h-6}" fill="#94a3b8" font-size="10">{_fmt_num(x_min)}</text>'
        + f'<text x="{w-pr-42}" y="{h-6}" fill="#94a3b8" font-size="10">{_fmt_num(x_max)}</text>'
        + "</svg>"
    )


def _render_monte_carlo_section(mc_before: list[Any], mc_after: list[Any]) -> str:
    """Render mass-production Monte Carlo Yield % & Cpk histogram card."""
    items = mc_after or mc_before
    if not items:
        return ""
    blocks = []
    before_map = {r.metric_name: r for r in (mc_before or [])}
    for rep in items:
        y_cls = "pill-pass" if rep.yield_pct >= 95.0 else ("pill-warn" if rep.yield_pct >= 70.0 else "pill-fail")
        cpk_txt = f"{rep.cpk:.2f}" if rep.cpk is not None else "—"
        b_rep = before_map.get(rep.metric_name)
        delta_txt = (
            f"（优化前良率 {b_rep.yield_pct:.1f}% → 优化后 {rep.yield_pct:.1f}%）"
            if (b_rep is not None and mc_after)
            else ""
        )
        blocks.append(
            '<div style="border:1px solid var(--border);border-radius:10px;padding:12px;margin-bottom:12px;">'
            '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">'
            f'<div><strong class="mono">{_esc(rep.metric_name)}</strong> '
            f'<span class="muted">({_esc(rep.node)}, N={rep.total_runs} 次容差抽样)</span> '
            f'<span class="muted">{_esc(delta_txt)}</span></div>'
            f'<div><span class="pill {y_cls} mono">良率 Yield: {rep.yield_pct:.1f}% ({rep.pass_count}/{rep.total_runs})</span> '
            f'<span class="pill pill-info mono">Cpk: {cpk_txt}</span> '
            f'<span class="pill mono">μ={_fmt_num(rep.mean)} ± σ={_fmt_num(rep.std)} {_esc(rep.unit)}</span></div>'
            "</div>"
            f"{_render_mc_histogram_svg(rep)}"
            "</div>"
        )
    return (
        '<section class="card" id="section-monte-carlo">'
        '<div class="section-head"><h2>蒙特卡洛量产良率与 Cpk 分布 (Monte Carlo Mass-Production Yield)</h2></div>'
        '<p class="section-desc">按贴片电阻 ±1%、MLCC 电容 ±10%、电感 ±10% 进行独立高斯容差抽样仿真，评估批量生产良率（绿色柱为合格，红色柱为超差，橙色虚线为规格上下限 LSL/USL）。</p>'
        + "".join(blocks)
        + "</section>"
    )


def _render_adc_cosim_section(cosim: Any) -> str:
    """Render 3-curve Analog vs 12-bit ADC Quantized vs C99 IIR Filtered co-simulation SVG card."""
    if cosim is None or not cosim.time_s or not cosim.analog_v:
        return ""
    n = min(len(cosim.time_s), len(cosim.analog_v), len(cosim.adc_quantized_v), len(cosim.firmware_filtered_v))
    if n < 2:
        return ""
    t_vals = cosim.time_s[:n]
    all_y = cosim.analog_v[:n] + cosim.adc_quantized_v[:n] + cosim.firmware_filtered_v[:n]
    x_min, x_max = min(t_vals), max(t_vals)
    y_min, y_max = min(all_y), max(all_y)
    if x_max <= x_min:
        x_max = x_min + 1e-6
    if y_max <= y_min:
        y_min -= 0.1
        y_max += 0.1
    ypad = (y_max - y_min) * 0.1
    y_min -= ypad
    y_max += ypad

    w, h = 760, 210
    pl, pr, pt, pb = 50, 18, 16, 26
    pw, ph = w - pl - pr, h - pt - pb

    def poly_pts(ys: list[float]) -> str:
        pts = []
        for x, y in zip(t_vals, ys):
            px = pl + (x - x_min) / (x_max - x_min) * pw
            py = pt + ph - (y - y_min) / (y_max - y_min) * ph
            pts.append(f"{px:.1f},{py:.1f}")
        return " ".join(pts)

    svg = (
        f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;display:block;background:var(--bg);border-radius:8px;border:1px solid var(--border);">'
        f'<polyline fill="none" stroke="#38bdf8" stroke-width="1.6" stroke-dasharray="4,3" points="{poly_pts(cosim.analog_v[:n])}"/>'
        f'<polyline fill="none" stroke="#f59e0b" stroke-width="1.4" opacity="0.85" points="{poly_pts(cosim.adc_quantized_v[:n])}"/>'
        f'<polyline fill="none" stroke="#22c55e" stroke-width="2.4" points="{poly_pts(cosim.firmware_filtered_v[:n])}"/>'
        f'<text x="6" y="{pt+10}" fill="#94a3b8" font-size="10">{y_max:.3f}V</text>'
        f'<text x="6" y="{pt+ph}" fill="#94a3b8" font-size="10">{y_min:.3f}V</text>'
        f'<text x="{pl}" y="{h-6}" fill="#94a3b8" font-size="10">{x_min*1e3:.2f} ms</text>'
        f'<text x="{w-pr-55}" y="{h-6}" fill="#94a3b8" font-size="10">{x_max*1e3:.2f} ms</text>'
        "</svg>"
    )
    return (
        '<section class="card" id="section-adc-cosim">'
        '<div class="section-head"><h2>嵌入式 12-bit ADC 量化与 C99 IIR 滤波联合仿真 (HW-FW Co-Simulation)</h2>'
        f'<span class="pill pill-pass mono">纹波抑制 {cosim.ripple_reduction_pct:.1f}%</span></div>'
        '<p class="section-desc">将 ngspice 真实模拟瞬态波形送入 12-bit SAR ADC 量化器与生成的 <code>qpd_iir_update()</code> C99 固件滤波器同屏验证。</p>'
        '<div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px;font-size:12px;">'
        '<span class="mono" style="color:#38bdf8;">--- 模拟输入 (ngspice)</span>'
        f'<span class="mono" style="color:#f59e0b;">— {cosim.adc_bits}-bit ADC 量化 (1 LSB={cosim.effective_lsb_mv:.3f} mV)</span>'
        f'<span class="mono" style="color:#22c55e;">— C99 IIR 滤波输出 (α={cosim.iir_alpha:.4f})</span>'
        f'<span class="muted mono">Vpp: {cosim.raw_ripple_vpp*1e3:.2f} mV → {cosim.filtered_ripple_vpp*1e3:.2f} mV</span>'
        "</div>"
        f"{svg}"
        "</section>"
    )


def _render_bom_eco_section(bom_items: list[Any]) -> str:
    """Render LCSC SMT Basic-Library BOM ECO diff card."""
    if not bom_items:
        return ""
    rows = []
    for item in bom_items:
        if item.basic_library:
            basic_badge = '<span class="pill pill-pass">立创基础库 (免换料费)</span>'
        elif item.lcsc_part in {"UNLISTED", "MANUAL_SELECT"}:
            basic_badge = '<span class="pill pill-warn">待查 (离线库未收录)</span>'
        else:
            basic_badge = '<span class="pill pill-warn">扩展库</span>'
        price_txt = f"¥{item.unit_price_cny:.4f}" if item.unit_price_cny is not None else "—"
        part_txt = "待查" if item.lcsc_part in {"UNLISTED", "MANUAL_SELECT"} else item.lcsc_part
        rows.append(
            "<tr>"
            f'<td class="mono">{_esc(item.designator)}</td>'
            f'<td class="mono">{_esc(item.old_value or "—")} → <strong>{_esc(item.new_value)}</strong></td>'
            f'<td class="mono">{_esc(item.footprint)}</td>'
            f'<td class="mono">{_esc(part_txt)}</td>'
            f'<td class="mono">{_esc(item.mpn)}</td>'
            f"<td>{basic_badge}</td>"
            f'<td class="mono">{_esc(item.rating)}</td>'
            f'<td class="mono">{price_txt}</td>'
            "</tr>"
        )
    return (
        '<section class="card" id="section-bom-eco">'
        '<div class="section-head"><h2>立创商城基础库选型与 BOM 改版清单 (LCSC Basic-Library BOM ECO)</h2></div>'
        '<p class="section-desc">结合参数寻优与 SOA 降额结果，匹配内置立创商城 SMT 基础库精选 C 编号（未收录阻值诚实标注“待查”），辅助嘉立创 SMT 下单。</p>'
        '<div class="table-wrap"><table><thead><tr>'
        "<th>位号</th><th>参数变更</th><th>封装</th><th>立创 C 编号</th>"
        "<th>型号 (MPN)</th><th>库类型</th><th>耐压/功率规格</th><th>参考单价</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        "</section>"
    )


def _render_op_bar_chart_svg(
    before_metrics: list[MetricEvaluation],
    after_metrics: list[MetricEvaluation],
) -> str:
    """Render a crisp Before-vs-After SVG bar chart for DC operating point (.op) reports."""
    pairs: list[tuple[str, float | None, float | None, str, bool]] = []
    after_map = {m.name: m for m in after_metrics}
    seen: set[str] = set()
    for b in before_metrics:
        a = after_map.get(b.name)
        b_val = None if math.isnan(b.measured) else float(b.measured)
        a_val = None if (a is None or math.isnan(a.measured)) else float(a.measured)
        passed = a.passed if a is not None else b.passed
        pairs.append((b.name, b_val, a_val, b.unit, passed))
        seen.add(b.name)
    for a in after_metrics:
        if a.name not in seen:
            a_val = None if math.isnan(a.measured) else float(a.measured)
            pairs.append((a.name, None, a_val, a.unit, a.passed))

    valid_vals = [v for _, b, a, _, _ in pairs for v in (b, a) if v is not None]
    if not valid_vals:
        return ""

    max_v = max(abs(v) for v in valid_vals) or 1.0
    max_v *= 1.18
    row_h = 64
    w = 720
    h = 34 + len(pairs) * row_h + 18
    pl, pr = 150, 90
    pw = w - pl - pr

    parts = [
        f'<svg viewBox="0 0 {w} {h}" style="width:100%;max-width:760px;height:auto;display:block;background:var(--bg);border-radius:10px;border:1px solid var(--border);padding:4px;">',
        '<text x="16" y="20" fill="#94a3b8" font-size="11">■ 虚线/蓝色：优化前 (Before)　　■ 绿色：优化后 (After)</text>',
    ]
    for idx, (name, b_val, a_val, unit, passed) in enumerate(pairs):
        y0 = 34 + idx * row_h
        parts.append(
            f'<text x="16" y="{y0 + 28}" fill="#e2e8f0" font-size="12" font-weight="600">{_esc(name)}</text>'
        )
        if b_val is not None:
            bw = max(4.0, abs(b_val) / max_v * pw)
            parts.append(
                f'<rect x="{pl}" y="{y0 + 6}" width="{bw:.1f}" height="18" rx="4" fill="#38bdf8" opacity="0.78"/>'
                f'<text x="{pl + bw + 8:.1f}" y="{y0 + 19}" fill="#94a3b8" font-size="11">{_fmt_num(b_val)} {_esc(unit)} (Before)</text>'
            )
        if a_val is not None:
            aw = max(4.0, abs(a_val) / max_v * pw)
            fill = "#22c55e" if passed else "#ef4444"
            parts.append(
                f'<rect x="{pl}" y="{y0 + 30}" width="{aw:.1f}" height="18" rx="4" fill="{fill}" opacity="0.92"/>'
                f'<text x="{pl + aw + 8:.1f}" y="{y0 + 43}" fill="#e2e8f0" font-size="11" font-weight="600">{_fmt_num(a_val)} {_esc(unit)} (After)</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


def _render_waveform_or_op_section(data: DiagnosticReportData) -> str:
    """Render interactive AC/TRAN waveform overlay, or a DC OP bar chart when no curve exists."""
    has_waveform = bool(data.x_values and (data.before_waveform or data.after_waveform))
    if has_waveform:
        return (
            '<section class="card" id="section-waveforms">'
            '<div class="section-head">'
            "<h2>交互式波形叠加对比 (Before vs After Waveform Overlay)</h2>"
            "<div>"
            '<button type="button" class="btn btn-sm" id="x-scale-linear">Linear X</button>'
            '<button type="button" class="btn btn-sm" id="x-scale-log">Log X</button>'
            "</div></div>"
            '<p class="section-desc">虚线为优化前波形，实线为优化后波形；鼠标移入画布可读取任意频率/时刻的精确数值。</p>'
            '<div class="chart-controls">'
            '<div class="series-toggles" id="series-toggles"></div>'
            '<span class="muted">悬停查看精确坐标 · 点击图例隐藏/显示曲线</span>'
            "</div>"
            '<div class="chart-stage">'
            '<canvas id="waveform-canvas"></canvas>'
            '<div class="chart-tooltip" id="waveform-tooltip"></div>'
            "</div>"
            "</section>"
        )
    op_svg = _render_op_bar_chart_svg(data.before_metrics, data.after_metrics)
    if not op_svg:
        return ""
    return (
        '<section class="card" id="section-waveforms">'
        '<div class="section-head">'
        "<h2>直流工作点前后对比图 (DC Operating Point Comparison)</h2>"
        '<span class="pill pill-info mono">.OP DC ANALYSIS</span>'
        "</div>"
        '<p class="section-desc">本次为直流工作点（.op）仿真，以下柱状图直观展示关键直流指标在优化前后的变化幅度。</p>'
        f"{op_svg}"
        "</section>"
    )


def _number_section_headings(html: str) -> str:
    """Sequentially number every rendered <h2> section heading (1, 2, 3...) without gaps."""
    import re

    counter = 0

    def _repl(match: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        title = re.sub(r"^\d+\.\s*", "", match.group(1))
        return f"<h2>{counter}. {title}</h2>"

    return re.sub(r"<h2>(.*?)</h2>", _repl, html)


def _render_topology_svg_section(
    data: DiagnosticReportData,
    schematic: Any,
    target_nodes: list[str] | None = None,
) -> str:
    """Render the interactive SVG Root-Cause Topology Map section when a schematic is available."""
    if schematic is None:
        return ""

    eco_updates: dict[str, str] = {}
    for ch in data.eco_changes:
        des = str(ch.get("designator") or ch.get("component") or ch.get("ref") or "").strip()
        if not des:
            continue
        old_v = str(ch.get("old_value") or ch.get("before") or ch.get("old") or ch.get("from") or "").strip()
        new_v = str(ch.get("new_value") or ch.get("after") or ch.get("new") or ch.get("to") or "").strip()
        if old_v and new_v:
            eco_updates[des] = f"{old_v} → {new_v}"
        elif new_v:
            eco_updates[des] = new_v

    effective_targets: list[str] = list(target_nodes or [])
    for finding in data.topology_findings:
        for net_name in finding.affected_nets:
            if net_name and net_name not in effective_targets:
                effective_targets.append(net_name)

    svg_block = render_subcircuit_topology_svg(
        schematic,
        root_cause=data.sensitivity,
        eco_updates=eco_updates or None,
        soa_items=data.soa_checks,
        target_nodes=effective_targets or None,
    )
    return (
        '<section class="card" id="section-topology-map">'
        '<div class="section-head">'
        "<h2>根因高亮子电路拓扑图 (Root-Cause Topology Map)</h2>"
        '<span class="pill pill-info">INTERACTIVE SVG · ZERO CDN</span>'
        "</div>"
        '<p class="section-desc">基于真实解析的原理图连接关系与仿真诊断结果自动布局：红框为关键根因器件，橙色为目标/违规网络，绿色标注 ECO 改参前后阻容值，点击网络标签可高亮关联连线。</p>'
        f"{svg_block}"
        "</section>"
    )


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

    effective_netlist = netlist_text if netlist_text is not None else getattr(data, "netlist", None)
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
