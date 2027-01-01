"""Board audit, firmware calibration, loop stability, and project diff CLI commands."""
from __future__ import annotations

import inspect as py_inspect
import json
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.panel import Panel
from rich.table import Table

from qingpingdiao.cli.common import (
    _load_schematic_with_subcircuit,
    _parse_eco_options,
    console,
)


def audit_cmd(
    project_path: Annotated[Path, typer.Argument(help="工程目录、.eprj3、.epro2 或 .esch2 文件路径")],
    max_modules: Annotated[
        int,
        typer.Option("--max-modules", min=1, max=32, help="最多自动发现并仿真的功能子模块数量"),
    ] = 6,
    no_eva: Annotated[
        bool,
        typer.Option("--no-eva", help="跳过最坏容差/温漂 (EVA) 角落扫描以加速体检"),
    ] = False,
    html: Annotated[
        Path | None,
        typer.Option("--html", help="导出离线单文件 HTML 全板主动体检报告路径"),
    ] = None,
    json_out: Annotated[
        Path | None,
        typer.Option("--json", help="导出结构化 JSON 全板体检结果路径"),
    ] = None,
    auto_fix: Annotated[
        bool,
        typer.Option("--auto-fix", help="允许安全自动修复（默认严格只读不改动工程文件）"),
    ] = False,
    bom: Annotated[
        Path | None,
        typer.Option("--bom", help="可选离线 BOM CSV/TSV 文件路径，用于补全缺失器件参数与立创料号"),
    ] = None,
) -> None:
    """零配置全板主动体检：自动发现模拟/电源子模块并运行真实 ngspice 仿真与风险排行。"""
    from qingpingdiao.analysis.board_audit import audit_board_project

    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    extra_kwargs: dict[str, Any] = {}
    if bom is not None:
        if not bom.is_file():
            console.print(f"[red]BOM 文件不存在:[/red] {bom.as_posix()}")
            raise typer.Exit(code=1)
        sig_params = py_inspect.signature(audit_board_project).parameters
        if "bom_csv_path" in sig_params:
            extra_kwargs["bom_csv_path"] = bom
        elif "bom_csv" in sig_params:
            extra_kwargs["bom_csv"] = bom
        # Print consistent Chinese BOM enrichment summary when applied
        _load_schematic_with_subcircuit(project_path, bom=bom)

    try:
        report = audit_board_project(
            project_path,
            max_modules=max_modules,
            run_eva=not no_eva,
            auto_fix=auto_fix,
            html_out=html,
            json_out=json_out,
            **extra_kwargs,
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]全板体检失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    summary_tbl = Table(title=f"清平调全板主动体检总览 — {report.project_name}")
    summary_tbl.add_column("项目", style="cyan", no_wrap=True)
    summary_tbl.add_column("实测结果")
    summary_tbl.add_row("工程规模", f"{report.total_components} 器件, {report.total_nets} 网络, {report.total_sheets} 页")
    summary_tbl.add_row("运行模式", "[green]严格只读 (READ-ONLY)[/green]" if report.read_only else "[yellow]AUTO-FIX[/yellow]")
    sim_ok = sum(1 for m in report.modules if m.status != "SIM_SKIPPED")
    summary_tbl.add_row("自动发现子模块", f"{len(report.modules)} 个（真实 ngspice 仿真成功 {sim_ok} 个）")
    if report.pcb_summary:
        summary_tbl.add_row(
            "配套 PCB (.epcb2/.epro2)",
            f"{report.pcb_summary.track_count} 铜线, {report.pcb_summary.via_count} 过孔, {report.pcb_summary.net_count} 寄生网络",
        )
    summary_tbl.add_row(
        "风险统计",
        f"CRITICAL={report.risk_counts.get('CRITICAL', 0)}, "
        f"HIGH={report.risk_counts.get('HIGH', 0)}, "
        f"MEDIUM={report.risk_counts.get('MEDIUM', 0)}, "
        f"WARN={report.risk_counts.get('WARN', 0)}, "
        f"INFO={report.risk_counts.get('INFO', 0)}",
    )
    if report.html_path:
        summary_tbl.add_row("HTML 体检报告", f"[green]{report.html_path}[/green]")
    if report.json_path:
        summary_tbl.add_row("JSON 体检报告", f"[green]{report.json_path}[/green]")
    console.print(summary_tbl)

    if report.modules:
        mod_tbl = Table(title=f"已发现功能子模块 ({len(report.modules)})")
        mod_tbl.add_column("ID", style="cyan", no_wrap=True)
        mod_tbl.add_column("模块名称")
        mod_tbl.add_column("状态", style="bold", no_wrap=True)
        mod_tbl.add_column("实测关键指标")
        for m_res in report.modules:
            st_color = {"PASS": "green", "RISK_FOUND": "red", "SIM_SKIPPED": "yellow"}[m_res.status]
            parts: list[str] = []
            if m_res.dc_voltages:
                dc_preview = ", ".join(f"V({k})={v:.2f}V" for k, v in list(m_res.dc_voltages.items())[:3])
                parts.append(dc_preview)
            if "cutoff_hz" in m_res.ac_metrics:
                parts.append(f"fc={m_res.ac_metrics['cutoff_hz']:.1f}Hz")
            if m_res.eva_max_drift_pct is not None:
                parts.append(f"EVA={m_res.eva_max_drift_pct:.1f}%")
            if m_res.status == "SIM_SKIPPED":
                parts.append(m_res.sim_skip_reason)
            mod_tbl.add_row(
                m_res.module.module_id,
                m_res.module.name,
                f"[{st_color}]{m_res.status}[/{st_color}]",
                " | ".join(parts) or "-",
            )
        console.print(mod_tbl)

    risk_tbl = Table(title=f"电气风险排行榜 ({len(report.risks)})")
    risk_tbl.add_column("级别", style="bold", no_wrap=True)
    risk_tbl.add_column("问题 / 模块", style="cyan")
    risk_tbl.add_column("实测详情")
    risk_tbl.add_column("可执行修复命令", style="green")
    if report.risks:
        sev_style = {
            "CRITICAL": "red",
            "HIGH": "bright_red",
            "MEDIUM": "yellow",
            "WARN": "yellow",
            "INFO": "blue",
            "PASS": "green",
        }
        for r in report.risks:
            c = sev_style.get(r.severity, "white")
            risk_tbl.add_row(
                f"[{c}]{r.severity}[/{c}]",
                f"{r.title} ({r.module_name})",
                r.measured_detail,
                r.action_command or "-",
            )
    else:
        risk_tbl.add_row("[green]PASS[/green]", "全板未发现显著电气风险", "-", "-")
    console.print(risk_tbl)

    action_cmds = [
        (r.severity, r.title, r.action_command)
        for r in report.risks
        if r.action_command
    ]
    if action_cmds:
        console.print("[bold green]可直接复制的建议修复命令:[/bold green]")
        for idx, (sev, title, cmd) in enumerate(action_cmds, start=1):
            console.print(f"  {idx}. [{sev}] {title}:")
            console.print(f"     {cmd}", soft_wrap=True)


def fw_cal_cmd(
    project_path: Annotated[Path, typer.Argument(help="工程目录、.eprj3、.epro2 或 .esch2 文件路径")],
    eco: Annotated[
        list[str],
        typer.Option("--eco", help="硬件 ECO 参数变更，格式 `位号=新阻值`（如 R1=16k，可多次指定）"),
    ],
    adc_bits: Annotated[
        int,
        typer.Option("--adc-bits", min=6, max=24, help="MCU ADC 分辨率位数（默认 12）"),
    ] = 12,
    vref: Annotated[
        float,
        typer.Option("--vref", help="ADC 参考电压 VREF (V，默认 3.3)"),
    ] = 3.3,
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="输出 C/C++ 固件标定头文件路径"),
    ] = Path("board_cal_patch.h"),
    bom_csv: Annotated[
        Path | None,
        typer.Option("--bom-csv", help="可选导出嘉立创 SMT 基础库优先 BOM ECO CSV 路径"),
    ] = None,
) -> None:
    """根据硬件 ECO 自动生成 C/C++ 固件 ADC/增益标定头文件与嘉立创基础库 BOM ECO CSV。"""
    from qingpingdiao.analysis.firmware_cal import generate_firmware_cal_patch
    from qingpingdiao.eda.lcsc_catalog import build_bom_eco_items, export_lcsc_bom_eco_csv

    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    try:
        eco_updates = _parse_eco_options(eco)
    except ValueError as exc:
        console.print(f"[red]参数错误:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if not eco_updates:
        console.print("[red]请至少通过 --eco 指定一项硬件参数变更（例如 --eco R1=16k）。[/red]")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(project_path)
    patch = generate_firmware_cal_patch(
        model,
        eco_updates,
        adc_bits=adc_bits,
        vref_v=vref,
        out_path=out,
    )

    orig_vals = {c.designator.upper(): c.value for c in model.components}
    orig_fps = {c.designator.upper(): c.footprint for c in model.components}
    eco_changes = [
        {
            "designator": des,
            "old_value": orig_vals.get(des.upper(), ""),
            "new_value": new_val,
            "footprint": orig_fps.get(des.upper(), ""),
        }
        for des, new_val in eco_updates.items()
    ]
    bom_items = build_bom_eco_items(eco_changes, footprints=orig_fps, prefer_basic=True)
    csv_written = export_lcsc_bom_eco_csv(bom_items, bom_csv) if bom_csv is not None else None

    stage_tbl = Table(title=f"软硬联动固件标定补丁 — {patch.project_name or project_path.stem}")
    stage_tbl.add_column("级标识", style="cyan", no_wrap=True)
    stage_tbl.add_column("电路类型")
    stage_tbl.add_column("硬件 ECO 变更")
    stage_tbl.add_column("增益 (前 -> 后)", justify="right")
    stage_tbl.add_column("满量程 Vfs (前 -> 后)", justify="right")
    stage_tbl.add_column("变化率", justify="right", style="bold")
    if patch.stages:
        for st in patch.stages:
            diffs_str = ", ".join(f"{d.designator}:{d.old_value}->{d.new_value}" for d in st.eco_diffs)
            stage_tbl.add_row(
                st.stage_id,
                st.stage_label_zh,
                diffs_str or f"{st.primary_resistor}/{st.secondary_resistor}",
                f"{st.gain_before:.4g} -> {st.gain_after:.4g}",
                f"{st.full_scale_before_v:.3f}V -> {st.full_scale_after_v:.3f}V",
                f"{st.gain_change_pct:+.2f}%",
            )
    else:
        stage_tbl.add_row("-", "未匹配到分压/运放增益级（已写入通用 ECO 注释头文件）", str(eco_updates), "-", "-", "-")
    console.print(stage_tbl)

    bom_tbl = Table(title=f"立创 SMT 基础库优先 BOM ECO 选型 ({len(bom_items)})")
    bom_tbl.add_column("位号", style="cyan", no_wrap=True)
    bom_tbl.add_column("参数变更")
    bom_tbl.add_column("封装", no_wrap=True)
    bom_tbl.add_column("立创编号", style="green", no_wrap=True)
    bom_tbl.add_column("SMT 库类型")
    bom_tbl.add_column("参考单价", justify="right")
    for item in bom_items:
        price_str = f"¥{item.unit_price_cny:.3f}" if item.unit_price_cny is not None else "-"
        bom_tbl.add_row(
            item.designator,
            f"{item.old_value or '-'} -> {item.new_value}",
            item.footprint,
            item.lcsc_part,
            item.smt_library_type,
            price_str,
        )
    console.print(bom_tbl)

    console.print(f"[green]C/C++ 固件标定头文件已生成:[/green] {out.as_posix()}")
    if csv_written is not None:
        console.print(f"[green]嘉立创 BOM ECO CSV 已导出:[/green] {csv_written.as_posix()}")


def stability_cmd(
    project_path: Annotated[Path, typer.Argument(help="工程目录、.eprj3、.epro2 或 .esch2 文件路径")],
    ic: Annotated[
        str | None,
        typer.Option("--ic", help="指定待测运放或稳压器位号（如 U1；留空自动发现）"),
    ] = None,
    break_node: Annotated[
        str | None,
        typer.Option("--break-node", help="指定 AC 断环注入网络名（留空自动定位反馈节点）"),
    ] = None,
    seed: Annotated[
        list[str] | None,
        typer.Option("--seed", help="子电路提取种子器件位号（可多次指定或逗号分隔）"),
    ] = None,
    seed_net: Annotated[
        list[str] | None,
        typer.Option("--seed-net", help="子电路提取种子网络名（可多次指定或逗号分隔）"),
    ] = None,
    max_hops: Annotated[
        int,
        typer.Option("--max-hops", min=0, help="子电路 BFS 最大跳数（默认 3，仅在指定种子时生效）"),
    ] = 3,
    html: Annotated[
        Path | None,
        typer.Option("--html", help="导出离线单文件中文 HTML+SVG 开环波特图报告路径"),
    ] = None,
    json_out: Annotated[
        Path | None,
        typer.Option("--json", help="导出结构化 JSON 环路稳定性结果路径"),
    ] = None,
) -> None:
    """执行经典 1GH/1TF SPICE AC 断环环路稳定性分析，实测相位裕度 (PM)、增益裕度 (GM) 与波特图。"""
    from qingpingdiao.analysis.stability import (
        analyze_loop_stability,
        render_stability_html,
    )

    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(project_path, seed=seed, seed_net=seed_net, max_hops=max_hops)
    result = analyze_loop_stability(model, target_ic=ic, break_node=break_node)
    project_title = model.project_name or project_path.stem

    html_written: Path | None = None
    if html is not None:
        html.parent.mkdir(parents=True, exist_ok=True)
        html.write_text(
            render_stability_html(
                project_title,
                result,
                project_path=project_path.as_posix(),
            ),
            encoding="utf-8",
        )
        html_written = html

    json_written: Path | None = None
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = result.model_dump(mode="json")
        payload["project_name"] = project_title
        payload["html_path"] = html_written.as_posix() if html_written is not None else None
        json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        json_written = json_out

    status_style = {"PASS": "green", "WARN": "yellow", "FAIL": "red", "UNCONVERGED": "magenta"}
    st_color = status_style.get(result.status, "white")

    def _fmt_freq(hz: float | None) -> str:
        if hz is None:
            return "-"
        if hz >= 1e6:
            return f"{hz / 1e6:.3g} MHz"
        if hz >= 1e3:
            return f"{hz / 1e3:.3g} kHz"
        return f"{hz:.3g} Hz"

    tbl = Table(title=f"环路稳定性分析总览 (AC 断环波特图) — {project_title}")
    tbl.add_column("项目", style="cyan", no_wrap=True)
    tbl.add_column("实测结果")
    tbl.add_row("稳定性状态", f"[{st_color}]{result.status}[/{st_color}]")
    tbl.add_row("目标器件", f"{result.target_ic or '-'} ({result.target_ic_value or '-'}, {result.ic_kind})")
    tbl.add_row("断环节点 / 引脚", f"{result.break_node or '-'} / {result.break_pin or '-'} ({result.break_mode})")
    tbl.add_row(
        "直流开环增益 (DC)",
        f"{result.dc_loop_gain_db:.2f} dB" if result.dc_loop_gain_db is not None else "-",
    )
    tbl.add_row("穿越频率 fc (0 dB)", _fmt_freq(result.crossover_hz))
    tbl.add_row(
        "相位裕度 (PM)",
        f"[bold]{result.phase_margin_deg:.2f}°[/bold]" if result.phase_margin_deg is not None else "-",
    )
    tbl.add_row(
        "增益裕度 (GM)",
        f"{result.gain_margin_db:.2f} dB" if result.gain_margin_db is not None else "∞ (相位未达 -180°)",
    )
    if result.error:
        tbl.add_row("[red]诊断说明[/red]", result.error)
    if html_written is not None:
        tbl.add_row("中文 HTML 报告", f"[green]{html_written.as_posix()}[/green]")
    if json_written is not None:
        tbl.add_row("JSON 报告", f"[green]{json_written.as_posix()}[/green]")
    console.print(tbl)

    if result.recommendation_zh:
        console.print(
            Panel(
                result.recommendation_zh,
                title="[bold cyan]中文环路补偿与稳定性建议[/bold cyan]",
                border_style="cyan",
            )
        )


def diff_cmd(
    before_path: Annotated[Path, typer.Argument(help="变更前（旧版）工程目录、.eprj3、.epro2 或 .esch2 路径")],
    after_path: Annotated[Path, typer.Argument(help="变更后（新版）工程目录、.eprj3、.epro2 或 .esch2 路径")],
    no_sim: Annotated[
        bool,
        typer.Option("--no-sim", help="跳过 ngspice 仿真回归，仅执行器件/网络/PCB 结构对比"),
    ] = False,
    official_drc: Annotated[
        bool,
        typer.Option("--official-drc/--no-official-drc", help="改版后联动本机嘉立创EDA官方 lceda-pro CLI 执行原生 DRC/格式复验"),
    ] = False,
    html: Annotated[
        Path | None,
        typer.Option("--html", help="导出离线单文件中文 HTML+SVG 工程改版对比报告路径"),
    ] = None,
    json_out: Annotated[
        Path | None,
        typer.Option("--json", help="导出结构化 JSON 工程改版对比结果路径"),
    ] = None,
) -> None:
    """对比两版嘉立创EDA工程的器件参数、网络拓扑、PCB 及真实 ngspice 仿真指标变化。"""
    from qingpingdiao.analysis.project_diff import diff_projects

    if not before_path.exists():
        console.print(f"[red]变更前工程路径不存在:[/red] {before_path.as_posix()}")
        raise typer.Exit(code=1)
    if not after_path.exists():
        console.print(f"[red]变更后工程路径不存在:[/red] {after_path.as_posix()}")
        raise typer.Exit(code=1)

    try:
        report = diff_projects(
            before_path,
            after_path,
            run_sim=not no_sim,
            verify_official_cli=official_drc,
            html_out=html,
            json_out=json_out,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        console.print(f"[red]工程对比执行失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    overview = Table(
        title=f"工程改版全维度对比总览 — {report.before_project_name} → {report.after_project_name}"
    )
    overview.add_column("维度", style="cyan", no_wrap=True)
    overview.add_column("对比摘要")
    overview.add_row(
        "器件变更",
        f"总数 {report.before_component_count} → {report.after_component_count} "
        f"(新增 {len(report.added_components)} / 删除 {len(report.removed_components)} / "
        f"修改 {len(report.modified_components)})",
    )
    overview.add_row(
        "网络拓扑变更",
        f"总数 {report.before_net_count} → {report.after_net_count} "
        f"(新增 {len(report.added_nets)} / 删除 {len(report.removed_nets)} / "
        f"连接变更 {len(report.changed_nets)})",
    )
    pcb_text = (
        report.pcb_diff.summary_zh
        if report.pcb_diff is not None and report.pcb_diff.summary_zh
        else "未检测到可比对的伴随 PCB 文件"
    )
    overview.add_row("PCB 伴随变更", pcb_text)
    if report.sim_enabled:
        risk_color = (
            "green"
            if report.risk_delta < 0
            else ("red" if report.risk_delta > 0 else "white")
        )
        overview.add_row(
            "仿真回归风险",
            f"[{risk_color}]{report.before_total_risks} → {report.after_total_risks} "
            f"(Δ {report.risk_delta:+d})[/{risk_color}]，共采集 {len(report.sim_deltas)} 项指标",
        )
    else:
        overview.add_row("仿真回归", "[yellow]已跳过 (--no-sim)[/yellow]")
    if report.official_drc is not None:
        drc_style = {"PASS": "green", "WARN": "green", "FAIL": "red", "SKIPPED": "yellow"}.get(
            report.official_drc.status, "white"
        )
        overview.add_row(
            "嘉立创官方 DRC",
            f"[{drc_style}]{report.official_drc.status}[/{drc_style}] — {report.official_drc.summary_zh}",
        )
    if report.html_path:
        overview.add_row("中文 HTML 报告", f"[green]{report.html_path}[/green]")
    if report.json_path:
        overview.add_row("JSON 报告", f"[green]{report.json_path}[/green]")
    console.print(overview)

    all_comp_diffs = [
        *report.added_components,
        *report.removed_components,
        *report.modified_components,
    ]
    if all_comp_diffs:
        comp_tbl = Table(title=f"器件参数与引脚变更明细 ({len(all_comp_diffs)})")
        comp_tbl.add_column("位号", style="cyan", no_wrap=True)
        comp_tbl.add_column("类型", no_wrap=True)
        comp_tbl.add_column("变更前")
        comp_tbl.add_column("变更后", style="bold")
        comp_tbl.add_column("变更说明")
        type_labels = {
            "added": "[green]新增[/green]",
            "removed": "[red]删除[/red]",
            "modified": "[yellow]修改[/yellow]",
        }
        for item in all_comp_diffs[:25]:
            before_v = item.before_display_value or item.before_value or "-"
            after_v = item.after_display_value or item.after_value or "-"
            comp_tbl.add_row(
                item.designator,
                type_labels.get(item.change_type, item.change_type),
                before_v,
                after_v,
                item.summary_zh or ", ".join(item.changed_fields) or "-",
            )
        console.print(comp_tbl)

    all_net_diffs = [*report.added_nets, *report.removed_nets, *report.changed_nets]
    if all_net_diffs:
        net_tbl = Table(title=f"网络与拓扑连线变更 ({len(all_net_diffs)})")
        net_tbl.add_column("网络名", style="cyan", no_wrap=True)
        net_tbl.add_column("类型", no_wrap=True)
        net_tbl.add_column("变更说明")
        net_labels = {
            "added": "[green]新增[/green]",
            "removed": "[red]删除[/red]",
            "modified": "[yellow]变更[/yellow]",
        }
        for net_item in all_net_diffs[:20]:
            net_tbl.add_row(
                net_item.net_name,
                net_labels.get(net_item.change_type, net_item.change_type),
                net_item.summary_zh or "-",
            )
        console.print(net_tbl)

    if report.sim_deltas:
        sim_tbl = Table(title=f"Before → After 真实仿真指标对比 ({len(report.sim_deltas)})")
        sim_tbl.add_column("类别", style="cyan", no_wrap=True)
        sim_tbl.add_column("指标")
        sim_tbl.add_column("变更前", justify="right")
        sim_tbl.add_column("变更后", justify="right", style="bold")
        sim_tbl.add_column("变化量", justify="right")
        sim_tbl.add_column("评估", no_wrap=True)
        status_map = {
            "improved": "[green]改善[/green]",
            "regressed": "[red]退化[/red]",
            "changed": "[yellow]变化[/yellow]",
            "unchanged": "[dim]持平[/dim]",
        }
        for delta in report.sim_deltas:
            sim_tbl.add_row(
                delta.category,
                delta.label_zh,
                delta.before_text,
                delta.after_text,
                delta.delta_text,
                status_map.get(delta.status, delta.status),
            )
        console.print(sim_tbl)

    if report.summary_zh:
        console.print(
            Panel(
                report.summary_zh,
                title="[bold cyan]工程改版中文总结[/bold cyan]",
                border_style="cyan",
            )
        )
