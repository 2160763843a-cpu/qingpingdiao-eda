"""Self-contained offline Chinese HTML renderer for Full-Board Proactive Audit reports."""
from __future__ import annotations

import html
import re

from qingpingdiao.analysis.audit.schemas import BoardAuditReport

_SNAPSHOT_DIR_RE = re.compile(r"(?:^|[/\\])_snapshots[/\\]", re.IGNORECASE)
_SNAPSHOT_ROLE_SUFFIX_RE = re.compile(r"[_-](before|after)$", re.IGNORECASE)
_SNAPSHOT_TS_SUFFIX_RE = re.compile(
    r"(?:[_-]20\d{2}[-_]?\d{2}[-_]?\d{2}(?:[_T-]\d{2}[-:]?\d{2}[-:]?\d{2})?|[_-]\d{10,13})$",
    re.IGNORECASE,
)
_SNAPSHOT_QUOTED_PATH_RE = re.compile(
    r"""(["'])((?:[^"']*[/\\])?_snapshots[/\\][^"']+)\1""",
    re.IGNORECASE,
)
_SNAPSHOT_UNQUOTED_PATH_RE = re.compile(
    r"""(?<!\S)((?:[^\s"']*[/\\])?_snapshots[/\\][^\s"']+)""",
    re.IGNORECASE,
)
_GENERIC_SNAPSHOT_STEMS = frozenset({"", "current_project", "snapshot", "project"})


def _is_snapshot_path(value: str | None) -> bool:
    """Return True if ``value`` references an internal ``_snapshots/`` cache path."""
    return bool(value and _SNAPSHOT_DIR_RE.search(value))


def _strip_snapshot_stem_noise(stem: str) -> tuple[str, str | None]:
    """Strip trailing timestamp and ``_before``/``_after`` suffixes from a snapshot stem."""
    cleaned = stem.strip()
    role: str | None = None
    while True:
        prev = cleaned
        m_role = _SNAPSHOT_ROLE_SUFFIX_RE.search(cleaned)
        if m_role:
            if role is None:
                role = m_role.group(1).lower()
            cleaned = cleaned[: m_role.start()]
        m_ts = _SNAPSHOT_TS_SUFFIX_RE.search(cleaned)
        if m_ts:
            cleaned = cleaned[: m_ts.start()]
        cleaned = cleaned.rstrip("_- ")
        if cleaned == prev:
            break
    if cleaned.lower() in _GENERIC_SNAPSHOT_STEMS:
        cleaned = ""
    return cleaned, role


def _parse_snapshot_path(path_str: str) -> tuple[str, str, str, str | None]:
    """Parse a ``_snapshots/`` path into ``(clean_stem, raw_stem, suffix, role)``."""
    filename = re.split(r"[/\\]", path_str.strip())[-1]
    if "." in filename and not filename.startswith("."):
        cand_stem, cand_ext = filename.rsplit(".", 1)
        if cand_ext.isalnum() and 1 <= len(cand_ext) <= 8:
            raw_stem, suffix = cand_stem, f".{cand_ext}"
        else:
            raw_stem, suffix = filename, ""
    else:
        raw_stem, suffix = filename, ""
    clean_stem, role = _strip_snapshot_stem_noise(raw_stem)
    return clean_stem, raw_stem, suffix, role


def _format_snapshot_display(
    project_name: str,
    project_path: str | None = None,
    *,
    diff_slot: str | None = None,
) -> tuple[bool, str, str]:
    """Return ``(is_snapshot, clean_title_name, friendly_label)`` for HTML presentation."""
    snap_source: str | None = None
    if _is_snapshot_path(project_path):
        snap_source = project_path
    elif _is_snapshot_path(project_name):
        snap_source = project_name

    if snap_source is None:
        return False, project_name, project_path or ""

    clean_stem, raw_stem, _suffix, parsed_role = _parse_snapshot_path(snap_source)

    raw_name = (project_name or "").strip()
    if (
        not raw_name
        or _is_snapshot_path(raw_name)
        or raw_name.lower() == raw_stem.lower()
        or raw_name.lower() in _GENERIC_SNAPSHOT_STEMS
    ):
        display_name = clean_stem
    else:
        stripped_name, _ = _strip_snapshot_stem_noise(raw_name)
        display_name = stripped_name or raw_name

    effective_role = diff_slot or parsed_role
    if diff_slot is not None:
        prefix = "改参前快照" if effective_role == "before" else "改参后快照"
        label_target = display_name or "当前打开工程"
        return True, (display_name or label_target), f"{prefix}（{label_target}）"

    if display_name:
        return True, display_name, f"嘉立创EDA当前打开工程（实时快照：{display_name}）"
    return True, "嘉立创EDA当前打开工程", "嘉立创EDA当前打开工程（实时快照）"


def _friendly_snapshot_cli_arg(path_str: str) -> str:
    """Convert an internal ``_snapshots/`` path into a clean CLI filename placeholder."""
    clean_stem, _raw_stem, suffix, _role = _parse_snapshot_path(path_str)
    ext = suffix or ".epro2"
    if clean_stem:
        return f"{clean_stem}{ext}"
    return f"<当前工程{ext}>"


def _sanitize_snapshot_command(text: str) -> str:
    """Replace internal ``_snapshots/`` paths inside CLI commands with clean filenames."""
    if not text or not _is_snapshot_path(text):
        return text

    def _repl_quoted(m: re.Match[str]) -> str:
        quote, path_val = m.group(1), m.group(2)
        return f"{quote}{_friendly_snapshot_cli_arg(path_val)}{quote}"

    def _repl_unquoted(m: re.Match[str]) -> str:
        return _friendly_snapshot_cli_arg(m.group(1))

    result = _SNAPSHOT_QUOTED_PATH_RE.sub(_repl_quoted, text)
    return _SNAPSHOT_UNQUOTED_PATH_RE.sub(_repl_unquoted, result)


def render_board_audit_html(report: BoardAuditReport) -> str:
    """Render a sleek, self-contained offline Chinese HTML Full-Board Audit Report."""
    esc = html.escape
    sev_colors = {
        "CRITICAL": ("#dc2626", "#fee2e2"),
        "HIGH": ("#ea580c", "#ffedd5"),
        "MEDIUM": ("#d97706", "#fef3c7"),
        "WARN": ("#ca8a04", "#fef9c3"),
        "INFO": ("#2563eb", "#dbeafe"),
        "PASS": ("#16a34a", "#dcfce7"),
    }
    sev_labels = {
        "CRITICAL": "致命 CRITICAL",
        "HIGH": "高危 HIGH",
        "MEDIUM": "中危 MEDIUM",
        "WARN": "告警 WARN",
        "INFO": "提示 INFO",
        "PASS": "通过 PASS",
    }
    cat_labels = {
        "opamp_stage": "运放放大/滤波级",
        "power_rail": "电源稳压轨",
        "voltage_divider": "分压/采样网络",
        "rc_filter": "RC 滤波/吸收级",
    }
    ac_labels = {
        "cutoff_hz": ("截止频率 fc", "Hz"),
        "peaking_db": ("增益尖峰", "dB"),
    }

    def _badge(sev: str) -> str:
        fg, bg = sev_colors.get(sev, ("#475569", "#f1f5f9"))
        lbl = sev_labels.get(sev, sev)
        return (
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            f'font-size:12px;font-weight:700;white-space:nowrap;color:{fg};background:{bg};">{esc(lbl)}</span>'
        )

    crit_n = report.risk_counts.get("CRITICAL", 0)
    high_n = report.risk_counts.get("HIGH", 0)
    med_n = report.risk_counts.get("MEDIUM", 0) + report.risk_counts.get("WARN", 0)
    sim_ok = sum(1 for m in report.modules if m.status != "SIM_SKIPPED")

    # Risk leaderboard rows
    risk_rows: list[str] = []
    if report.risks:
        for r in report.risks:
            display_cmd = _sanitize_snapshot_command(r.action_command)
            cmd_html = f'<code class="cmd">{esc(display_cmd)}</code>' if display_cmd else "—"
            loc_chips = "".join(
                f'<code data-qpd-des="{esc(d)}" style="margin-right:4px;">{esc(d)}</code>'
                for d in r.affected_designators[:5]
            )
            loc_div = f"<div class='sub' style='margin-top:4px;'>涉及器件：{loc_chips}</div>" if loc_chips else ""
            risk_rows.append(
                f"<tr>"
                f"<td>{_badge(r.severity)}</td>"
                f"<td><strong>{esc(r.title)}</strong><div class='sub'>{esc(r.module_name)} · {esc(r.code)}</div>{loc_div}</td>"
                f"<td>{esc(r.measured_detail)}</td>"
                f"<td>{esc(r.root_cause)}</td>"
                f"<td>{cmd_html}</td>"
                f"</tr>"
            )
    else:
        risk_rows.append(
            f"<tr><td>{_badge('PASS')}</td><td colspan='4'>已仿真子模块与整板静态检查均未发现电气风险或 ERC 缺陷。</td></tr>"
        )

    is_snap, display_name, friendly_source = _format_snapshot_display(
        report.project_name, report.project_path
    )
    cir_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", (display_name or "subcircuit").strip()).strip("_") or "subcircuit"

    # Module cards
    module_cards: list[str] = []
    for mod_idx, m_res in enumerate(report.modules, start=1):
        mod = m_res.module
        status_badge = _badge(
            "PASS" if m_res.status == "PASS" else ("INFO" if m_res.status == "SIM_SKIPPED" else "HIGH")
        )
        cat_zh = cat_labels.get(mod.category, mod.category)
        dc_items = "".join(
            f"<li><code>V({esc(k)})</code> = <strong>{v:.4g} V</strong></li>"
            for k, v in list(m_res.dc_voltages.items())[:10]
        )
        ac_items = "".join(
            f"<li>{esc(ac_labels[k][0])} (<code>{esc(k)}</code>) = <strong>{v:.4g} {ac_labels[k][1]}</strong></li>"
            if k in ac_labels
            else f"<li><code>{esc(k)}</code> = <strong>{v:.4g}</strong></li>"
            for k, v in m_res.ac_metrics.items()
        )
        soa_fail = sum(1 for s in m_res.soa_checks if s.status == "FAIL")
        soa_warn = sum(1 for s in m_res.soa_checks if s.status == "WARN")
        eva_str = (
            f"最大漂移 {m_res.eva_max_drift_pct:.2f}%（共 {len(m_res.eva_corners)} 组极限 Corner）"
            if m_res.eva_max_drift_pct is not None
            else "暂无"
        )
        svg_block = (
            f'<div class="svg-box">{m_res.svg_topology}</div>'
            if m_res.svg_topology
            else ""
        )
        cir_text = m_res.netlist_cir.strip()
        if cir_text:
            cir_dom_id = f"qpd-cir-{mod_idx}"
            mod_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", mod.module_id.strip()).strip("_") or f"M{mod_idx}"
            cir_filename = f"{cir_stem}_{mod_slug}.cir"
            cir_block = (
                f'<details class="cir-box">'
                f'<summary>子电路 SPICE 网表（可直接导入嘉立创EDA官方「NGspice 仿真」插件）</summary>'
                f'<div class="cir-actions">'
                f'<button type="button" class="cir-btn" data-cir-copy="{cir_dom_id}">复制子电路 .cir</button>'
                f'<button type="button" class="cir-btn cir-btn-dl" data-cir-download="{cir_dom_id}" '
                f'data-cir-filename="{esc(cir_filename)}">下载 .cir</button>'
                f'<span class="cir-status" id="{cir_dom_id}-status" aria-live="polite"></span>'
                f"</div>"
                f'<pre class="cir-code" id="{cir_dom_id}">{esc(m_res.netlist_cir)}</pre>'
                f"</details>"
            )
        else:
            cir_block = ""
        skip_block = (
            f'<p class="warn-note">跳过仿真 (SIM_SKIPPED)：{esc(m_res.sim_skip_reason)}</p>'
            if m_res.status == "SIM_SKIPPED"
            else ""
        )
        module_cards.append(
            f"""
            <div class="card">
              <div class="card-head">
                <div>
                  <h3>{esc(mod.name)}</h3>
                  <div class="sub">{esc(mod.module_id)} · {esc(cat_zh)} · {mod.component_count} 个器件 · {mod.net_count} 条网络</div>
                </div>
                <div>{status_badge}</div>
              </div>
              <p>{esc(mod.summary)}</p>
              {skip_block}
              <div class="grid-2">
                <div>
                  <h4>真实 ngspice 直流工作点 (.op)</h4>
                  <ul class="kv">{dc_items or '<li>未记录到直流节点电压</li>'}</ul>
                </div>
                <div>
                  <h4>AC / SOA / EVA 综合校核</h4>
                  <ul class="kv">
                    {ac_items}
                    <li>SOA 降额校核：<strong>{len(m_res.soa_checks)} 项</strong>（不达标={soa_fail}，告警={soa_warn}）</li>
                    <li>EVA 最坏边界漂移：<strong>{esc(eva_str)}</strong></li>
                  </ul>
                </div>
              </div>
              {svg_block}
              {cir_block}
            </div>
            """
        )

    pcb_kpi = (
        f'<div class="kpi"><div class="kpi-val">{report.pcb_summary.track_count} / {report.pcb_summary.via_count}</div>'
        f'<div class="kpi-lbl">PCB 走线 / 过孔</div></div>'
        if report.pcb_summary
        else ""
    )

    mode_badge = (
        '<span class="mode-ro">只读安全体检（未修改原工程）</span>'
        if report.read_only
        else '<span class="mode-rw">已开启自动修复模式</span>'
    )

    degradation_block = ""
    if report.degradation_notes:
        deg_items = "".join(
            f"<li>{esc(_sanitize_snapshot_command(note))}</li>"
            for note in report.degradation_notes
        )
        degradation_block = (
            '<section class="degrade-box" role="alert">\n'
            '  <div class="degrade-title">分析降级说明</div>\n'
            f'  <ul class="degrade-list">{deg_items}</ul>\n'
            "</section>"
        )

    guidance_block = ""
    if report.topology_guidance:
        g_rows: list[str] = []
        for g in report.topology_guidance:
            nets_txt = " ↔ ".join(g.target_nets) if g.target_nets else "—"
            hl_txt = "、".join(g.highlight_designators) if g.highlight_designators else "—"
            g_rows.append(
                f"<tr>"
                f"<td>{_badge(g.severity)}</td>"
                f"<td><strong>{esc(g.title)}</strong><div class='sub'>{esc(g.code)} · 推荐位号 <code>{esc(g.recommended_designator)}</code></div></td>"
                f"<td><strong>{esc(g.recommended_value)}</strong><div class='sub'>{esc(g.lcsc_basic_part or '—')}</div></td>"
                f"<td><code>{esc(nets_txt)}</code><div class='sub'>画布定位器件：{esc(hl_txt)}</div></td>"
                f"<td>{esc(g.step_by_step)}</td>"
                f"</tr>"
            )
        guidance_block = (
            '<h2>2. <code>.epro2</code> 拓扑整改指引卡（画布加件 / 改线协同清单）</h2>\n'
            '<div class="guide-note">'
            "参数改值支持 <code>.epro2</code> 原子写回及嘉立创EDA画布「一键应用改参并对比」（支持 <code>Ctrl+Z</code> 撤销）；"
            "以下涉及<strong>新增器件或人工改线</strong>的拓扑整改已生成标准化动作清单与立创 SMT 基础库推荐料号，请在原理图画布中按位号/网络高亮定位完成："
            "</div>\n"
            "<table>\n"
            "  <thead>\n"
            "    <tr>\n"
            '      <th style="width:110px;">优先级</th>\n'
            '      <th style="width:230px;">整改动作 / 推荐位号</th>\n'
            '      <th style="width:230px;">推荐参数与立创基础库</th>\n'
            '      <th style="width:190px;">连接网络 / 画布定位</th>\n'
            "      <th>画布实操步骤</th>\n"
            "    </tr>\n"
            "  </thead>\n"
            f"  <tbody>{''.join(g_rows)}</tbody>\n"
            "</table>\n"
        )

    modules_sec_num = "3" if report.topology_guidance else "2"

    if is_snap:
        header_meta_html = (
            f"工程名称：<strong>{esc(display_name)}</strong> · 工程来源：{esc(friendly_source)}"
            if display_name != "嘉立创EDA当前打开工程"
            else f"工程来源：<strong>{esc(friendly_source)}</strong>"
        )
    else:
        header_meta_html = (
            f"工程名称：<strong>{esc(report.project_name)}</strong> · "
            f"工程路径：<code>{esc(report.project_path)}</code>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>清平调 · 全板主动体检报告 — {esc(display_name)}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  h1 {{ margin:0 0 6px 0; font-size:26px; color:#f8fafc; }}
  h2 {{ margin:28px 0 12px 0; font-size:19px; color:#f8fafc; border-left:4px solid var(--accent); padding-left:10px; }}
  h3 {{ margin:0; font-size:16px; color:#f8fafc; }}
  h4 {{ margin:10px 0 6px 0; font-size:13px; letter-spacing:0.03em; color:var(--accent); }}
  .sub {{ font-size:12px; color:var(--muted); }}
  .mode-ro {{ background:#064e3b; color:#6ee7b7; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .mode-rw {{ background:#7c2d12; color:#fdba74; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:14px; margin-bottom:24px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi-val {{ font-size:24px; font-weight:800; color:#f8fafc; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .degrade-box {{ background:#1e293b; border:1px solid #b45309; border-left:4px solid #f59e0b; border-radius:10px; padding:14px 16px; margin-bottom:20px; }}
  .degrade-title {{ font-size:14px; font-weight:700; color:#fbbf24; margin:0 0 8px 0; }}
  .degrade-list {{ margin:0; padding-left:20px; font-size:13px; color:#fde68a; }}
  .degrade-list li {{ margin-bottom:4px; }}
  .guide-note {{ background:#0f2942; border:1px solid #0284c7; border-left:4px solid #38bdf8; border-radius:10px; padding:12px 14px; margin-bottom:12px; font-size:13px; color:#bae6fd; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:12px; overflow:hidden; }}
  th, td {{ padding:12px 14px; text-align:left; border-bottom:1px solid var(--border); vertical-align:top; font-size:13px; }}
  th {{ background:#0b1220; color:#cbd5e1; font-size:12px; letter-spacing:0.03em; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; font-size:12px; }}
  code.cmd {{ display:inline-block; max-width:100%; white-space:pre-wrap; overflow-wrap:break-word; word-break:normal; line-height:1.45; color:#a7f3d0; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:16px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; margin-bottom:8px; }}
  .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:16px; }}
  ul.kv {{ margin:0; padding-left:18px; font-size:13px; }}
  .svg-box {{ margin-top:14px; background:#0b1220; border:1px solid var(--border); border-radius:8px; padding:10px; overflow-x:auto; }}
  .cir-box {{ margin-top:12px; background:#0b1220; border:1px solid var(--border); border-radius:8px; padding:10px 12px; }}
  .cir-box summary {{ cursor:pointer; font-size:13px; font-weight:600; color:var(--accent); user-select:none; }}
  .cir-actions {{ display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin:10px 0 8px 0; }}
  .cir-btn {{ background:#1e3a5f; color:#e0f2fe; border:1px solid #0284c7; border-radius:6px; padding:5px 11px; font-size:12px; font-weight:600; cursor:pointer; }}
  .cir-btn:hover {{ background:#0369a1; }}
  .cir-btn-dl {{ background:#14532d; color:#dcfce7; border-color:#16a34a; }}
  .cir-btn-dl:hover {{ background:#15803d; }}
  .cir-status {{ font-size:12px; color:#86efac; }}
  .cir-code {{ margin:0; padding:10px; background:#020617; border:1px solid #1e293b; border-radius:6px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12px; line-height:1.45; color:#cbd5e1; max-height:280px; overflow:auto; white-space:pre; }}
  .warn-note {{ background:#1e3a8a; color:#bfdbfe; padding:8px 12px; border-radius:8px; font-size:13px; }}
  footer {{ margin-top:32px; padding-top:14px; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>清平调 · 全板主动体检报告</h1>
      <div class="sub">{header_meta_html}</div>
    </div>
    <div>{mode_badge}</div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="kpi-val">{report.total_components}</div><div class="kpi-lbl">器件总数</div></div>
    <div class="kpi"><div class="kpi-val">{report.total_nets}</div><div class="kpi-lbl">电气网络</div></div>
    <div class="kpi"><div class="kpi-val">{sim_ok} / {len(report.modules)}</div><div class="kpi-lbl">功能模块（仿真成功 / 识别）</div></div>
    <div class="kpi"><div class="kpi-val" style="color:#f87171;">{crit_n}</div><div class="kpi-lbl">致命风险 (CRITICAL)</div></div>
    <div class="kpi"><div class="kpi-val" style="color:#fb923c;">{high_n}</div><div class="kpi-lbl">高危风险 (HIGH)</div></div>
    <div class="kpi"><div class="kpi-val" style="color:#facc15;">{med_n}</div><div class="kpi-lbl">中危 / 告警</div></div>
    {pcb_kpi}
  </section>

  {degradation_block}

  <h2>1. 风险排行榜（按严重程度排序）</h2>
  <table>
    <thead>
      <tr>
        <th style="width:120px;">风险等级</th>
        <th style="width:240px;">风险项 / 所属模块</th>
        <th style="width:220px;">实测数据（ngspice）</th>
        <th>根因诊断</th>
        <th style="width:290px;">一键修复命令</th>
      </tr>
    </thead>
    <tbody>
      {''.join(risk_rows)}
    </tbody>
  </table>

  {guidance_block}

  <h2>{modules_sec_num}. 自动识别的功能子模块（共 {len(report.modules)} 个）</h2>
  {''.join(module_cards) or '<div class="card"><p>当前工程未自动识别出独立的模拟/电源子电路模块。</p></div>'}

  <footer>
    由 清平调 (QingPingDiao) 离线生成 · 100% 真实嘉立创EDA工程解析 + ngspice-47 物理仿真（零预设/模拟结果）。
  </footer>
</div>
<script>
(function () {{
  function setStatus(id, msg) {{
    var el = document.getElementById(id + "-status");
    if (!el) return;
    el.textContent = msg;
    window.clearTimeout(el._qpdTimer);
    el._qpdTimer = window.setTimeout(function () {{ el.textContent = ""; }}, 2600);
  }}
  function fallbackCopy(text) {{
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    var ok = false;
    try {{ ok = document.execCommand("copy"); }} catch (e) {{ ok = false; }}
    document.body.removeChild(ta);
    return ok;
  }}
  document.addEventListener("click", function (ev) {{
    var copyBtn = ev.target.closest("[data-cir-copy]");
    if (copyBtn) {{
      var cid = copyBtn.getAttribute("data-cir-copy");
      var pre = document.getElementById(cid);
      if (!pre) return;
      var text = pre.textContent || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(text).then(function () {{
          setStatus(cid, "已复制 .cir 网表");
        }}).catch(function () {{
          setStatus(cid, fallbackCopy(text) ? "已复制 .cir 网表" : "复制失败，请手动全选复制");
        }});
      }} else {{
        setStatus(cid, fallbackCopy(text) ? "已复制 .cir 网表" : "复制失败，请手动全选复制");
      }}
      return;
    }}
    var dlBtn = ev.target.closest("[data-cir-download]");
    if (dlBtn) {{
      var did = dlBtn.getAttribute("data-cir-download");
      var preDl = document.getElementById(did);
      if (!preDl) return;
      var fname = dlBtn.getAttribute("data-cir-filename") || "subcircuit.cir";
      var blob = new Blob([preDl.textContent || ""], {{ type: "text/plain;charset=utf-8" }});
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.setTimeout(function () {{ URL.revokeObjectURL(url); }}, 1000);
      setStatus(did, "已下载 " + fname);
    }}
  }});
}})();
</script>
</body>
</html>
"""
