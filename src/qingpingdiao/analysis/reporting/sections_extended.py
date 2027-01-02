"""Extended diagnostic report sections: plain summary, post-layout, Monte Carlo, ADC cosim, BOM ECO."""
from __future__ import annotations

import re
from typing import Any

from qingpingdiao.analysis.reporting.charts import _render_mc_histogram_svg
from qingpingdiao.analysis.reporting.primitives import _esc, _fmt_num
from qingpingdiao.analysis.reporting.sections_core import _render_metrics_table
from qingpingdiao.analysis.schemas import DiagnosticReportData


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


def _render_netlist_cir_section(data: DiagnosticReportData) -> str:
    """Render a collapsible SPICE .cir subcircuit export card with one-click copy & download."""
    netlist_text = data.netlist_cir or ""
    if not netlist_text.strip():
        return ""
    safe_proj = re.sub(
        r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", (data.project_name or "").strip()
    ).strip("_") or "project"
    download_filename = f"{safe_proj}_subcircuit.cir"
    line_count = len(netlist_text.strip().splitlines())
    return (
        '<section class="card" id="section-netlist-cir">'
        '<div class="section-head" style="margin-bottom:10px;">'
        "<h2>子电路 SPICE 网表导出（可直接导入嘉立创官方 NGspice 仿真）</h2>"
        '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">'
        f'<span class="pill pill-info mono">SPICE .CIR · {line_count} LINES</span>'
        '<button type="button" class="btn btn-sm" id="copy-cir-btn">复制网表 / Copy .cir</button>'
        f'<button type="button" class="btn btn-sm" id="download-cir-btn" data-filename="{_esc(download_filename)}">下载 .cir</button>'
        "</div>"
        "</div>"
        "<details>"
        f'<summary style="cursor:pointer;font-size:13px;color:var(--accent);font-weight:600;padding:4px 0;user-select:none;">展开 / 折叠完整 SPICE 网表源码（{_esc(download_filename)}）</summary>'
        '<div class="code-box" style="margin-top:10px;">'
        '<div class="code-toolbar">'
        f'<span class="mono">{_esc(download_filename)}</span>'
        '<span class="muted">自包含子电路网表 · 可直接导入嘉立创官方 NGspice 仿真</span>'
        "</div>"
        f'<pre id="subcircuit-cir-code" style="max-height:420px;overflow:auto;"><code>{_esc(netlist_text)}</code></pre>'
        "</div>"
        "</details>"
        "</section>"
    )
