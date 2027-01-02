"""SVG charts, waveform/DC-OP container, topology SVG section, and heading numbering."""
from __future__ import annotations

import math
import re
from typing import Any

from qingpingdiao.analysis.reporting.primitives import _esc, _fmt_num
from qingpingdiao.analysis.schemas import DiagnosticReportData, MetricEvaluation
from qingpingdiao.analysis.topology_svg import render_subcircuit_topology_svg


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
    has_eva_waveform = any(
        isinstance(curves, dict) and any(bool(vals) for vals in curves.values())
        for curves in (data.eva_waveforms or {}).values()
    )
    has_waveform = bool(
        data.x_values and (data.before_waveform or data.after_waveform or has_eva_waveform)
    )
    if has_waveform:
        return (
            '<section class="card" id="section-waveforms">'
            '<div class="section-head">'
            "<h2>交互式波形叠加对比 (Before vs After Waveform Overlay)</h2>"
            '<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;">'
            '<button type="button" class="btn btn-sm" id="x-scale-linear">Linear X</button>'
            '<button type="button" class="btn btn-sm" id="x-scale-log">Log X</button>'
            '<button type="button" class="btn btn-sm" id="wf-reset-zoom" title="重置 X 轴缩放视野">重置视图</button>'
            '<button type="button" class="btn btn-sm" id="wf-cursor-toggle" title="固定双游标 A / B 测量 ΔX 与 ΔY">游标 A/B</button>'
            '<button type="button" class="btn btn-sm" id="wf-cursor-clear" title="清除已固定的游标 A / B">清除游标</button>'
            '<button type="button" class="btn btn-sm" id="wf-export-csv" title="导出当前可见波形曲线为 UTF-8 CSV">导出 CSV</button>'
            "</div></div>"
            '<p class="section-desc">虚线为优化前 / EVA 极值包络波形，实线为优化后 / Nominal 波形；支持滚轮缩放、左键拖拽平移、点击固定 A/B 双游标测差值及 CSV 导出。</p>'
            '<div class="chart-controls">'
            '<div class="series-toggles" id="series-toggles"></div>'
            '<span class="muted">滚轮缩放 · 拖拽平移 · 点击固定游标 A/B · 点击图例隐藏/显示曲线</span>'
            "</div>"
            '<div id="waveform-cursor-bar" class="mono" style="display:none;margin-bottom:10px;padding:8px 12px;border-radius:10px;background:var(--bg-soft);border:1px solid var(--border);font-size:12px;line-height:1.6;"></div>'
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


def _number_section_headings(html_text: str) -> str:
    """Sequentially number every rendered <h2> section heading (1, 2, 3...) without gaps."""
    counter = 0

    def _repl(match: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        title = re.sub(r"^\d+\.\s*", "", match.group(1))
        return f"<h2>{counter}. {title}</h2>"

    return re.sub(r"<h2>(.*?)</h2>", _repl, html_text)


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
        old_v = str(
            ch.get("old_value") or ch.get("before") or ch.get("old") or ch.get("from") or ""
        ).strip()
        new_v = str(
            ch.get("new_value") or ch.get("after") or ch.get("new") or ch.get("to") or ""
        ).strip()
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
