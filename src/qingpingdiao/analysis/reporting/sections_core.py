"""Core diagnostic report HTML sections: metrics, sensitivity, corners, SOA, topology, ECO, embedded."""
from __future__ import annotations

from typing import Any

from qingpingdiao.analysis.reporting.primitives import (
    _esc,
    _fmt_num,
    _fmt_pct,
    _severity_pill,
    _soa_pill,
    _status_pill,
)
from qingpingdiao.analysis.schemas import (
    CornerResult,
    EmbeddedRecommendation,
    MetricEvaluation,
    SensitivityItem,
    SoaCheckItem,
    TopologyFinding,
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
