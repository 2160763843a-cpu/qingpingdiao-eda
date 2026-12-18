"""零 CDN、纯离线深色工程主题中文多物理场（热 / 多轨 PDN / EMI）HTML 报告渲染。"""
from __future__ import annotations

import html

from qingpingdiao.analysis.audit.html_report import _format_snapshot_display

from .common import _MULTIRAIL_PALETTE, _format_cap_zh, _format_freq_zh, _format_ohm_zh
from .schemas import (
    DomainStatus,
    EmiSpectrumResult,
    MultiRailPdnResult,
    PdnImpedanceResult,
    ThermalAuditResult,
    ThermalComponentResult,
)

_THERMAL_COLLAPSE_THRESHOLD = 25
_THERMAL_PRIMARY_TOP_N = 20


def _status_badge_html(status: DomainStatus) -> str:
    styles: dict[DomainStatus, tuple[str, str, str]] = {
        "FAIL": ("#7f1d1d", "#fecaca", "不达标 (FAIL)"),
        "WARN": ("#78350f", "#fde68a", "告警 (WARN)"),
        "PASS": ("#064e3b", "#6ee7b7", "通过 (PASS)"),
        "N/A": ("#334155", "#cbd5e1", "未收敛 / 无数据 (N/A)"),
    }
    bg, fg, label = styles[status]
    return (
        f'<span style="background:{bg};color:{fg};padding:3px 9px;border-radius:6px;'
        f'font-size:12px;font-weight:700;display:inline-block;">{label}</span>'
    )


def render_multidomain_html(
    project_name: str,
    *,
    thermal: ThermalAuditResult | None = None,
    pdn: PdnImpedanceResult | None = None,
    multi_pdn: MultiRailPdnResult | None = None,
    emi: EmiSpectrumResult | None = None,
    skipped_unparsed: list[str] | None = None,
    project_path: str | None = None,
) -> str:
    """生成零 CDN、纯离线、深色工程主题的中文多物理场（热/多轨 PDN/EMI）分析报告 HTML。"""
    esc = html.escape
    is_snap, display_name, friendly_source = _format_snapshot_display(project_name, project_path)
    if is_snap:
        if project_path and display_name != "嘉立创EDA当前打开工程":
            project_meta_html = (
                f"工程名称：<strong>{esc(display_name)}</strong> · "
                f"工程来源：{esc(friendly_source)}"
            )
        else:
            project_meta_html = f"工程来源：<strong>{esc(friendly_source)}</strong>"
    elif project_path:
        project_meta_html = (
            f"工程名称：<strong>{esc(project_name)}</strong> · "
            f"工程路径：<code>{esc(project_path)}</code>"
        )
    else:
        project_meta_html = f"工程名称：<strong>{esc(project_name)}</strong>"

    cat_zh = {
        "ldo": "线性稳压器 (LDO)",
        "mosfet": "功率 MOSFET",
        "diode": "二极管",
        "resistor": "功率电阻",
    }

    # --- KPI cards ---
    kpis: list[str] = []
    if thermal is not None:
        tj_color = (
            "#f87171"
            if thermal.status == "FAIL"
            else ("#facc15" if thermal.status == "WARN" else ("#94a3b8" if thermal.status == "N/A" else "#34d399"))
        )
        tj_text = f"{thermal.max_junction_temp_c:.1f} °C" if thermal.max_junction_temp_c is not None else "—"
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{tj_color};">{tj_text}</div>'
            f'<div class="kpi-lbl">最高估算结温 Tj（环温 {thermal.ambient_temp_c:g}°C）</div></div>'
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val">{thermal.total_power_w:.3f} W</div>'
            f'<div class="kpi-lbl">发热器件总功耗（共 {len(thermal.components)} 颗）</div></div>'
        )
    if multi_pdn is not None:
        mp_color = "#f87171" if multi_pdn.status == "FAIL" else ("#facc15" if multi_pdn.status == "WARN" else "#34d399")
        worst_lbl = (
            f"{esc(multi_pdn.worst_rail)} @ {esc(_format_freq_zh(multi_pdn.worst_f_peak_hz))}"
            if multi_pdn.worst_rail
            else "未检测到电源轨"
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{mp_color};">{esc(_format_ohm_zh(multi_pdn.worst_z_peak_ohm))}</div>'
            f'<div class="kpi-lbl">多轨 PDN 最坏峰值阻抗（{worst_lbl}）</div></div>'
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val">{len(multi_pdn.results)} 条电源轨</div>'
            f'<div class="kpi-lbl">不达标 {multi_pdn.fail_count} / 告警 {multi_pdn.warn_count} / 通过 {multi_pdn.pass_count}</div></div>'
        )
    elif pdn is not None:
        pdn_color = "#f87171" if pdn.status == "FAIL" else ("#facc15" if pdn.status == "WARN" else "#34d399")
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{pdn_color};">{esc(_format_ohm_zh(pdn.z_peak_ohm))}</div>'
            f'<div class="kpi-lbl">PDN 峰值阻抗（{esc(pdn.rail_net)} @ {esc(_format_freq_zh(pdn.f_peak_hz))}）</div></div>'
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val">{pdn.cap_count} 颗 / {pdn.total_capacitance_uf:g} uF</div>'
            f'<div class="kpi-lbl">有效去耦电容数量与总容值</div></div>'
        )
    if emi is not None:
        emi_color = "#f87171" if emi.status == "FAIL" else ("#facc15" if emi.status == "WARN" else "#34d399")
        emi_val = (
            f"{emi.worst_hf_dbuv:.1f} dBμV"
            if emi.worst_hf_dbuv is not None
            else "无高频振铃"
        )
        kpis.append(
            f'<div class="kpi"><div class="kpi-val" style="color:{emi_color};">{esc(emi_val)}</div>'
            f'<div class="kpi-lbl">EMI 高频振铃峰值（节点 {esc(emi.node_name)}）</div></div>'
        )

    # --- Section 1: Thermal ---
    thermal_section = ""
    if thermal is not None:
        def _render_thermal_row(item: ThermalComponentResult) -> str:
            return (
                f"<tr>"
                f"<td><code>{esc(item.designator)}</code></td>"
                f"<td>{esc(cat_zh.get(item.category, item.category))}<div class='sub'>{esc(item.part_name)}</div></td>"
                f"<td>{esc(item.package)}<div class='sub'>RθJA = {item.r_theta_ja_c_per_w:g} °C/W</div></td>"
                f"<td>ΔV = {item.voltage_drop_v:.3f} V<br/>I = {item.current_a * 1e3:.1f} mA<br/><strong>Pd = {item.power_w:.4f} W</strong></td>"
                f"<td><strong>{item.junction_temp_c:.1f} °C</strong><div class='sub'>距 125°C 裕量 {item.margin_to_125c:+.1f} °C</div></td>"
                f"<td>{_status_badge_html(item.status)}</td>"
                f"<td>{esc(item.recommendation)}</td>"
                f"</tr>"
            )

        thermal_thead = """            <thead>
              <tr>
                <th>位号</th>
                <th>器件类型 / 型号</th>
                <th>封装与热阻</th>
                <th>实测压降 / 电流 / 功耗</th>
                <th>估算结温 Tj</th>
                <th>判定</th>
                <th>工程优化建议</th>
              </tr>
            </thead>"""

        primary_items: list[ThermalComponentResult]
        tail_items: list[ThermalComponentResult]
        if len(thermal.components) <= _THERMAL_COLLAPSE_THRESHOLD:
            primary_items = list(thermal.components)
            tail_items = []
        else:
            top_hot_indices = set(
                sorted(
                    range(len(thermal.components)),
                    key=lambda idx: (-thermal.components[idx].junction_temp_c, idx),
                )[:_THERMAL_PRIMARY_TOP_N]
            )
            primary_items = []
            tail_items = []
            for idx, item in enumerate(thermal.components):
                if item.status != "PASS" or idx in top_hot_indices:
                    primary_items.append(item)
                else:
                    tail_items.append(item)

        t_body = (
            "".join(_render_thermal_row(item) for item in primary_items)
            or '<tr><td colspan="7" class="sub">当前仿真未检测到具备有效功耗数据的发热器件。</td></tr>'
        )
        thermal_tail_html = ""
        if tail_items:
            max_tail_tj = max(item.junction_temp_c for item in tail_items)
            tail_body = "".join(_render_thermal_row(item) for item in tail_items)
            thermal_tail_html = f"""
          <details class="thermal-more">
            <summary>展开其余 {len(tail_items)} 颗低功耗 PASS 器件明细（最高结温 {max_tail_tj:.1f} °C）</summary>
            <table>
{thermal_thead}
              <tbody>{tail_body}</tbody>
            </table>
          </details>"""

        degradation_banner_html = ""
        if thermal.degradation_notes:
            deg_items = "".join(f"<li>{esc(n)}</li>" for n in thermal.degradation_notes)
            degradation_banner_html = (
                '<div style="background:#451a03;border:1px solid #d97706;color:#fde68a;'
                'border-radius:8px;padding:10px 14px;margin:10px 0 12px 0;font-size:12px;">'
                "<strong>⚠ 分区降级与收敛提示：</strong>"
                f'<ul style="margin:6px 0 0 0;padding-left:18px;">{deg_items}</ul>'
                "</div>"
            )

        partition_table_html = ""
        if thermal.partitioned or thermal.partitions:
            p_rows: list[str] = []
            conv_cnt = sum(1 for p in thermal.partitions if p.converged)
            for part in thermal.partitions:
                if part.converged and part.degraded_passive_only:
                    p_badge = (
                        '<span style="background:#78350f;color:#fde68a;padding:3px 8px;'
                        'border-radius:6px;font-size:11px;font-weight:700;display:inline-block;">'
                        "降级收敛（无源/线性）</span>"
                    )
                elif part.converged:
                    p_badge = (
                        '<span style="background:#064e3b;color:#6ee7b7;padding:3px 8px;'
                        'border-radius:6px;font-size:11px;font-weight:700;display:inline-block;">'
                        "已收敛</span>"
                    )
                else:
                    p_badge = (
                        '<span style="background:#334155;color:#cbd5e1;padding:3px 8px;'
                        'border-radius:6px;font-size:11px;font-weight:700;display:inline-block;">'
                        "未收敛</span>"
                    )
                p_rows.append(
                    f"<tr>"
                    f"<td><code>{esc(part.rail_name)}</code></td>"
                    f"<td>{part.excitation_v:+g} V</td>"
                    f"<td>{part.component_count} 颗</td>"
                    f"<td>{part.evaluated_components} 颗</td>"
                    f"<td>{p_badge}</td>"
                    f"<td>{esc(part.note)}</td>"
                    f"</tr>"
                )
            p_body = "".join(p_rows) or '<tr><td colspan="6" class="sub">无电源域分区记录。</td></tr>'
            partition_table_html = f"""
          <h4>电源域分区热收敛明细（共 {len(thermal.partitions)} 个电源域，收敛 {conv_cnt} 个）</h4>
          <table>
            <thead>
              <tr>
                <th>电源域</th>
                <th>激励电压</th>
                <th>子电路器件数</th>
                <th>已评估发热器件</th>
                <th>收敛状态</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>{p_body}</tbody>
          </table>
            """

        thermal_section = f"""
        <h2>1. 热-电结温审计（Tj = Ta + Pd × RθJA）</h2>
        <div class="card">
          <div class="card-head">
            <div><strong>评估结论：</strong>{esc(thermal.summary)}</div>
            <div>{_status_badge_html(thermal.status)}</div>
          </div>
          {degradation_banner_html}
          {partition_table_html}
          <table>
{thermal_thead}
            <tbody>{t_body}</tbody>
          </table>{thermal_tail_html}
        </div>
        """

    # --- Section 2: PDN (Multi-Rail or Single-Rail) ---
    pdn_section = ""
    if multi_pdn is not None:
        mr_rows: list[str] = []
        for idx, r in enumerate(multi_pdn.results):
            swatch = _MULTIRAIL_PALETTE[idx % len(_MULTIRAIL_PALETTE)]
            pcb_str = (
                f"R={r.pcb_r_ohm:.3f} Ω / L={r.pcb_l_nh:.2f} nH"
                if (r.pcb_r_ohm > 0 or r.pcb_l_nh > 0)
                else "无 PCB 寄生"
            )
            anti_str = "是" if r.has_anti_resonance else "否"
            mr_rows.append(
                f"<tr>"
                f"<td><span style='display:inline-block;width:10px;height:10px;border-radius:50%;background:{swatch};margin-right:6px;'></span>"
                f"<code>{esc(r.rail_net)}</code></td>"
                f"<td>{r.cap_count} 颗 / {r.total_capacitance_uf:g} uF</td>"
                f"<td>{esc(pcb_str)}</td>"
                f"<td>{esc(_format_ohm_zh(r.z_min_ohm))} <div class='sub'>@ {esc(_format_freq_zh(r.f_min_hz))}</div></td>"
                f"<td><strong>{esc(_format_ohm_zh(r.z_peak_ohm))}</strong> <div class='sub'>@ {esc(_format_freq_zh(r.f_peak_hz))}</div></td>"
                f"<td>{anti_str}</td>"
                f"<td>{_status_badge_html(r.status)}</td>"
                f"</tr>"
            )
        mr_body = "".join(mr_rows) or '<tr><td colspan="7" class="sub">未扫描到有效电源轨。</td></tr>'
        mp_recs = "".join(f"<li>{esc(rec)}</li>" for rec in multi_pdn.recommendations)
        pdn_section = f"""
        <h2>2. 多轨 PDN 电源分配网络阻抗分析（共 {len(multi_pdn.results)} 条电源轨）</h2>
        <div class="card">
          <div class="card-head">
            <div>
              <strong>评估结论：</strong>{esc(multi_pdn.summary)}
              <div class="sub">目标阻抗限值：<strong>{esc(_format_ohm_zh(multi_pdn.target_z_ohm))}</strong> · 按峰值阻抗降序排列</div>
            </div>
            <div>{_status_badge_html(multi_pdn.status)}</div>
          </div>
          <div class="svg-box">{multi_pdn.svg_overlay_chart}</div>
          <h4>多电源轨 PDN 阻抗对比表</h4>
          <table>
            <thead>
              <tr>
                <th>电源轨</th>
                <th>去耦电容数 / 总容值</th>
                <th>PCB 寄生 (R / L)</th>
                <th>最低阻抗 Zmin</th>
                <th>峰值阻抗 Zpeak</th>
                <th>反谐振峰</th>
                <th>判定</th>
              </tr>
            </thead>
            <tbody>{mr_body}</tbody>
          </table>
          <h4>多轨 PDN 优化建议</h4>
          <ul class="kv">{mp_recs}</ul>
        </div>
        """
    elif pdn is not None:
        c_rows: list[str] = []
        for cap in pdn.capacitors:
            c_rows.append(
                f"<tr>"
                f"<td><code>{esc(cap.designator)}</code></td>"
                f"<td>{esc(cap.value_str)} ({esc(_format_cap_zh(cap.capacitance_f))})</td>"
                f"<td>{esc(cap.package)}</td>"
                f"<td>{cap.esr_ohm * 1e3:.1f} mΩ</td>"
                f"<td>{cap.esl_nh:.2f} nH</td>"
                f"<td>{esc(_format_freq_zh(cap.srf_hz))}</td>"
                f"</tr>"
            )
        c_body = "".join(c_rows) or '<tr><td colspan="6" class="sub">该电源轨未检测到对地去耦电容。</td></tr>'
        pdn_recs = "".join(f"<li>{esc(r)}</li>" for r in pdn.recommendations)
        pcb_meta = (
            f"PCB 走线寄生参数：R = <strong>{pdn.pcb_r_ohm:.4f} Ω</strong>，"
            f"L = <strong>{pdn.pcb_l_nh:.2f} nH</strong>，C = <strong>{pdn.pcb_c_pf:.2f} pF</strong>"
            if (pdn.pcb_r_ohm > 0 or pdn.pcb_l_nh > 0)
            else "未关联 PCB 走线寄生参数（仅基于原理图去耦网络与 VRM 模型计算）"
        )
        pdn_section = f"""
        <h2>2. PDN 电源分配网络阻抗分析 — {esc(pdn.rail_net)}</h2>
        <div class="card">
          <div class="card-head">
            <div>
              <strong>评估结论：</strong>{esc(pdn.summary)}
              <div class="sub">{pcb_meta}</div>
            </div>
            <div>{_status_badge_html(pdn.status)}</div>
          </div>
          <div class="svg-box">{pdn.svg_chart}</div>
          <h4>去耦电容清单（共 {pdn.cap_count} 颗，总容值 {pdn.total_capacitance_uf:g} uF）</h4>
          <table>
            <thead>
              <tr>
                <th>位号</th>
                <th>标称容值</th>
                <th>封装</th>
                <th>等效串联电阻 (ESR)</th>
                <th>等效串联电感 (ESL)</th>
                <th>自谐振频率 (SRF)</th>
              </tr>
            </thead>
            <tbody>{c_body}</tbody>
          </table>
          <h4>PDN 优化建议</h4>
          <ul class="kv">{pdn_recs}</ul>
        </div>
        """

    # --- Section 3: EMI ---
    emi_section = ""
    if emi is not None:
        emi_rows: list[str] = []
        for pk in emi.peaks:
            pk_badge = _status_badge_html("FAIL" if pk.is_hf_ringing and pk.amplitude_dbuv >= 86.0 else ("WARN" if pk.is_hf_ringing else "PASS"))
            emi_rows.append(
                f"<tr>"
                f"<td>{esc(_format_freq_zh(pk.frequency_hz))}</td>"
                f"<td><strong>{pk.amplitude_dbuv:.2f} dBμV</strong></td>"
                f"<td>{pk.amplitude_v * 1e3:.3f} mV</td>"
                f"<td>{esc(pk.classification)}</td>"
                f"<td>{pk_badge}</td>"
                f"</tr>"
            )
        p_body = "".join(emi_rows) or '<tr><td colspan="5" class="sub">未检测到显著交流频谱峰值。</td></tr>'
        emi_recs = "".join(f"<li>{esc(r)}</li>" for r in emi.recommendations)
        emi_section = f"""
        <h2>3. 开关节点 EMI FFT 频谱分析 — {esc(emi.node_name)}</h2>
        <div class="card">
          <div class="card-head">
            <div><strong>评估结论：</strong>{esc(emi.summary)}</div>
            <div>{_status_badge_html(emi.status)}</div>
          </div>
          <div class="svg-box">{emi.svg_chart}</div>
          <h4>主要谐波与高频振铃峰值</h4>
          <table>
            <thead>
              <tr>
                <th>频率</th>
                <th>幅值 (dBμV)</th>
                <th>等效峰值电压</th>
                <th>频谱分类</th>
                <th>风险标识</th>
              </tr>
            </thead>
            <tbody>{p_body}</tbody>
          </table>
          <h4>RC 吸收电路 (Snubber) 与 EMI 抑制建议</h4>
          <ul class="kv">{emi_recs}</ul>
        </div>
        """

    all_skipped: list[str] = []
    for skipped_ref in [*(skipped_unparsed or []), *(thermal.skipped_unparsed if thermal else [])]:
        if skipped_ref and skipped_ref not in all_skipped:
            all_skipped.append(skipped_ref)
    skipped_banner = ""
    if all_skipped:
        preview = ", ".join(esc(x) for x in all_skipped[:12])
        more = f" 等共 {len(all_skipped)} 颗" if len(all_skipped) > 12 else f"（共 {len(all_skipped)} 颗）"
        skipped_banner = (
            '<div style="background:#451a03;border:1px solid #d97706;color:#fde68a;'
            'border-radius:10px;padding:12px 16px;margin-bottom:20px;font-size:13px;">'
            f"<strong>⚠ 零猜值提醒：</strong>以下无源阻容感器件因无法解码数值已被严格跳过、"
            f"未参与本次仿真（绝不以 10k/100n/10u 静默兜底）：<code>{preview}</code>{more}</div>"
        )

    empty_notice = (
        '<div class="card"><p>未传入任何热-电、PDN 或 EMI 分析结果。</p></div>'
        if not (thermal or pdn or multi_pdn or emi)
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>清平调 · 多物理场联合分析报告（热 / PDN / EMI）— {esc(display_name)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  h1 {{ margin:0 0 6px 0; font-size:26px; color:#f8fafc; }}
  h2 {{ margin:28px 0 12px 0; font-size:19px; color:#f8fafc; border-left:4px solid var(--accent); padding-left:10px; }}
  h4 {{ margin:14px 0 8px 0; font-size:13px; letter-spacing:0.03em; color:var(--accent); }}
  .sub {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .badge-offline {{ background:#064e3b; color:#6ee7b7; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; margin-bottom:24px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi-val {{ font-size:22px; font-weight:800; color:#f8fafc; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:18px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:12px; }}
  table {{ width:100%; border-collapse:collapse; background:#0f172a; border:1px solid var(--border); border-radius:10px; overflow:hidden; margin-top:10px; }}
  th, td {{ padding:10px 12px; text-align:left; border-bottom:1px solid var(--border); vertical-align:top; font-size:13px; }}
  th {{ background:#0b1220; color:#cbd5e1; font-size:12px; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; font-size:12px; }}
  ul.kv {{ margin:6px 0 0 0; padding-left:18px; font-size:13px; }}
  .svg-box {{ margin:12px 0; background:#0b1220; border:1px solid var(--border); border-radius:8px; padding:10px; overflow-x:auto; }}
  details.thermal-more {{ margin-top:12px; border:1px solid var(--border); border-radius:10px; background:#0b1220; padding:10px 14px; }}
  details.thermal-more > summary {{ cursor:pointer; font-size:13px; font-weight:600; color:var(--accent); list-style:none; display:flex; align-items:center; gap:8px; user-select:none; }}
  details.thermal-more > summary::-webkit-details-marker {{ display:none; }}
  details.thermal-more > summary::before {{ content:"▸"; display:inline-block; transition:transform 0.15s ease; color:var(--accent); }}
  details.thermal-more[open] > summary::before {{ transform:rotate(90deg); }}
  details.thermal-more[open] > summary {{ margin-bottom:8px; }}
  details.thermal-more > summary:hover {{ color:#7dd3fc; }}
  footer {{ margin-top:32px; padding-top:14px; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>清平调 · 多物理场联合分析报告</h1>
      <div class="sub">{project_meta_html} · 覆盖维度：热-电结温 (Tj) / PDN 电源阻抗 Z(f) / 开关节点 EMI FFT</div>
    </div>
    <div><span class="badge-offline">100% 离线物理仿真与频域计算（零 CDN）</span></div>
  </header>

  <section class="kpis">
    {''.join(kpis)}
  </section>

  {skipped_banner}
  {thermal_section}
  {pdn_section}
  {emi_section}
  {empty_notice}

  <footer>
    由 清平调 (QingPingDiao) 离线生成 · 全部热阻、PDN 阻抗与 EMI FFT 结果均由真实电路拓扑与仿真数据计算。
  </footer>
</div>
</body>
</html>
"""
