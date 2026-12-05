"""Command-line interface (`qpd`) for QingPingDiao."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.analysis import (
    DiagnosticReportData,
    MetricTarget,
    diagnose_topology,
    hunt_worst_corners,
    optimize_parameters,
    rank_sensitivity,
    write_html_report,
)
from qingpingdiao.config import load_config
from qingpingdiao.eda import apply_parameter_updates, parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    SimulationType,
    StimulusSpec,
    find_ngspice,
    provision_ngspice,
    resolve_models,
)

app = typer.Typer(
    name="qpd",
    help="清平调 (QingPingDiao) — 面向嘉立创EDA专业版的 AI 电路仿真与参数/拓扑自动调优 Agent",
    no_args_is_help=True,
)
console = Console()


def _probe_version(exe: str, args: list[str]) -> str | None:
    try:
        p = subprocess.run(
            [exe, *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        text = (p.stdout or p.stderr or "").strip()
        for line in text.splitlines():
            s = line.strip()
            if s and not s.startswith("*"):
                return s
            if "ngspice-" in s:
                return s.strip("* ")
        return text.splitlines()[0] if text else None
    except (OSError, subprocess.SubprocessError):
        return None


@app.command()
def version() -> None:
    """显示清平调版本号。"""
    console.print(f"[bold cyan]清平调 · QingPingDiao[/bold cyan] v{__version__}")


@app.command()
def doctor() -> None:
    """检测本地 JLCEDA Pro CLI 与 ngspice 仿真引擎状态。"""
    cfg = load_config()
    table = Table(title="清平调 (QingPingDiao) 环境自检")
    table.add_column("组件", style="cyan", no_wrap=True)
    table.add_column("状态", style="bold")
    table.add_column("路径 / 版本")

    if cfg.lceda_cli_path:
        ver = _probe_version(str(cfg.lceda_cli_path), ["--help"]) or "已找到"
        table.add_row("JLCEDA Pro CLI", "[green]READY[/green]", f"{cfg.lceda_cli_path.as_posix()} ({ver})")
    else:
        table.add_row("JLCEDA Pro CLI", "[yellow]NOT FOUND[/yellow]", "离线 .eprj3 模式仍可用；安装 v4.1.118+ 可开启在线桥接")

    if cfg.ngspice_path:
        ver = _probe_version(str(cfg.ngspice_path), ["--version"]) or "已找到"
        table.add_row("ngspice 仿真内核", "[green]READY[/green]", f"{cfg.ngspice_path.as_posix()} ({ver})")
    else:
        table.add_row("ngspice 仿真内核", "[red]MISSING[/red]", "请配置 NGSPICE_PATH 或运行后续 `qpd setup-ngspice`")

    console.print(table)


@app.command()
def inspect(
    path: Annotated[Path, typer.Argument(help="工程目录、.eprj3 或 .esch2 文件路径")],
) -> None:
    """离线解析 .eprj3 / .esch2 原理图并输出器件、网络与静态规则检查摘要。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    try:
        model = (
            parse_esch2_sheet(path)
            if path.is_file() and path.suffix.lower() == ".esch2"
            else parse_eprj3_project(path)
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]解析失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    comp_table = Table(title=f"器件列表 ({len(model.components)}) — {model.project_name or path.name}")
    comp_table.add_column("位号", style="cyan", no_wrap=True)
    comp_table.add_column("值 / 型号", style="green")
    comp_table.add_column("封装")
    comp_table.add_column("引脚连接")
    for comp in model.components:
        pins_str = ", ".join(f"{p.pin_number}:{p.net_name}" for p in comp.pins) or "-"
        comp_table.add_row(comp.designator, comp.value or "-", comp.footprint or "-", pins_str)
    console.print(comp_table)

    net_table = Table(title=f"电气网络 ({len(model.nets)})")
    net_table.add_column("网络名", style="cyan", no_wrap=True)
    net_table.add_column("SPICE 节点", style="magenta", no_wrap=True)
    net_table.add_column("成员")
    for net in model.nets.values():
        net_table.add_row(net.name, net.spice_node, ", ".join(net.members) or "-")
    console.print(net_table)

    issue_table = Table(title=f"静态规则检查 ({len(model.issues)})")
    issue_table.add_column("级别", style="bold", no_wrap=True)
    issue_table.add_column("代码", style="yellow", no_wrap=True)
    issue_table.add_column("详情")
    if model.issues:
        for issue in model.issues:
            color = {"error": "red", "warning": "yellow", "info": "blue"}.get(issue.severity, "white")
            issue_table.add_row(f"[{color}]{issue.severity.upper()}[/{color}]", issue.code, issue.message)
    else:
        issue_table.add_row("[green]OK[/green]", "-", "未发现静态电气异常")
    console.print(issue_table)


@app.command(name="setup-ngspice")
def setup_ngspice(
    target_dir: Annotated[
        Path | None,
        typer.Option("--target-dir", help="自定义 ngspice 安装目录（默认 .tools/ngspice）"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="强制重新下载并覆盖安装"),
    ] = False,
) -> None:
    """检测或自动下载配置内置 ngspice 仿真内核。"""
    if not force and target_dir is None:
        existing = find_ngspice()
        if existing.ready and existing.executable is not None:
            console.print(
                f"[green]ngspice 已就绪:[/green] {existing.executable.as_posix()} ({existing.version})"
            )
            return

    console.print("[cyan]正在配置 ngspice 仿真内核...[/cyan]")
    try:
        info = provision_ngspice(target_dir=target_dir, force=force)
    except RuntimeError as exc:
        console.print(f"[red]ngspice 配置失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    exe_str = info.executable.as_posix() if info.executable else "-"
    console.print(f"[green]ngspice 配置完成:[/green] {exe_str} ({info.version})")


@app.command()
def sim(
    path: Annotated[Path, typer.Argument(help="工程目录、.eprj3 或 .esch2 文件路径")],
    sim_type: Annotated[
        str,
        typer.Option("--type", "-t", help="仿真类型: op / tran / ac / temp_sweep / monte_carlo"),
    ] = "ac",
    vin_node: Annotated[
        str,
        typer.Option("--vin", help="默认激励注入节点（留空则自动匹配 VIN 或首个非地网络）"),
    ] = "",
    probe: Annotated[
        list[str] | None,
        typer.Option("--probe", "-p", help="观测节点，可多次指定"),
    ] = None,
) -> None:
    """解析原理图、执行三级模型补全并运行 ngspice 仿真。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    valid_types: set[str] = {"op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"}
    if sim_type not in valid_types:
        console.print(f"[red]不支持的仿真类型:[/red] {sim_type} (支持: {', '.join(sorted(valid_types))})")
        raise typer.Exit(code=1)

    try:
        model = (
            parse_esch2_sheet(path)
            if path.is_file() and path.suffix.lower() == ".esch2"
            else parse_eprj3_project(path)
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]解析失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    resolved = resolve_models(model)

    # Pick default input node for stimulus
    in_node = vin_node.strip()
    if not in_node:
        for net_name, net_obj in model.nets.items():
            if not net_obj.is_ground and net_name.upper() in ("VIN", "IN", "VCC", "VBUS"):
                in_node = net_obj.spice_node
                break
    if not in_node:
        for net_obj in model.nets.values():
            if not net_obj.is_ground:
                in_node = net_obj.spice_node
                break

    stimuli: list[StimulusSpec] = []
    if in_node:
        if sim_type in ("ac", "temp_sweep", "monte_carlo"):
            stimuli.append(StimulusSpec(name="V1", node_pos=in_node, node_neg="0", kind="ac", params={"mag": 1.0}))
        elif sim_type == "tran":
            stimuli.append(
                StimulusSpec(
                    name="V1",
                    node_pos=in_node,
                    node_neg="0",
                    kind="pulse",
                    params={"v1": 0, "v2": 3.3, "td": 0, "tr": "1n", "tf": "1n", "pw": "5m", "per": "10m"},
                )
            )
        else:
            stimuli.append(StimulusSpec(name="V1", node_pos=in_node, node_neg="0", kind="dc", params={"dc": 3.3}))

    typed_sim: SimulationType = sim_type  # type: ignore[assignment]
    req = SimulationRequest(
        sim_type=typed_sim,
        stimuli=stimuli,
        probe_nodes=list(probe) if probe else [],
    )

    try:
        sim_runner = NgspiceRunner()
        result = sim_runner.run_schematic(model, resolved, req)
    except RuntimeError as exc:
        console.print(f"[red]仿真执行失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    model_table = Table(title=f"SPICE 模型解析 ({len(resolved.models)})")
    model_table.add_column("位号", style="cyan", no_wrap=True)
    model_table.add_column("类型")
    model_table.add_column("模型名", style="green")
    model_table.add_column("置信度", style="magenta")
    for rm in resolved.models:
        model_table.add_row(rm.designator, rm.part_type or "-", rm.model_name or "-", rm.confidence)
    console.print(model_table)

    conv_table = Table(title=f"收敛自愈记录 ({len(result.convergence_attempts)})")
    conv_table.add_column("阶段", style="cyan", no_wrap=True)
    conv_table.add_column("策略")
    conv_table.add_column("结果", style="bold")
    conv_table.add_column("摘要")
    for att in result.convergence_attempts:
        status = "[green]OK[/green]" if att.succeeded else "[yellow]RETRY[/yellow]"
        conv_table.add_row(str(att.stage), att.strategy, status, att.error_summary or "-")
    console.print(conv_table)

    res_table = Table(title=f"仿真结果摘要 ({result.sim_type})")
    res_table.add_column("指标 / 波形", style="cyan")
    res_table.add_column("数值")
    if result.op_voltages:
        for node, volt in sorted(result.op_voltages.items()):
            res_table.add_row(f"OP V({node})", f"{volt:.6g} V")
    for wname, vals in sorted(result.waveforms.items()):
        if vals:
            res_table.add_row(
                wname,
                f"points={len(vals)}, min={min(vals):.4g}, max={max(vals):.4g}, end={vals[-1]:.4g}",
            )
    if result.corners:
        res_table.add_row("corners", f"{len(result.corners)} ({', '.join(list(result.corners.keys())[:5])})")
    if not result.ok:
        res_table.add_row("[red]ERROR[/red]", result.error or "Unknown simulation error")
    console.print(res_table)

    if not result.ok:
        raise typer.Exit(code=1)


@app.command()
def tune(
    path: Annotated[Path, typer.Argument(help="工程目录、.eprj3 或 .esch2 文件路径")],
    target_fc: Annotated[
        float,
        typer.Option("--target-fc", help="目标 -3dB 截止频率 (Hz)"),
    ] = 1000.0,
    node: Annotated[
        str,
        typer.Option("--node", help="目标输出观测节点（留空则自动匹配 VOUT/OUT）"),
    ] = "",
    tunable: Annotated[
        list[str] | None,
        typer.Option("--tunable", help="允许调参的器件位号，可多次指定（默认首个电阻）"),
    ] = None,
    series: Annotated[
        str,
        typer.Option("--series", help="标准件系列: E12 / E24 / E96"),
    ] = "E24",
    tolerance: Annotated[
        float,
        typer.Option("--tolerance", help="目标容差百分比 (%)"),
    ] = 5.0,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="将调优结果通过 ECO 回写到 .eprj3/.esch2 工程"),
    ] = False,
    report: Annotated[
        Path | None,
        typer.Option("--report", help="导出单文件离线交互式 HTML 诊断报告路径"),
    ] = None,
) -> None:
    """执行根因定位、E系列/SOA约束参数调优，并可选回写 ECO 与导出 HTML 报告。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    series_upper = series.strip().upper()
    if series_upper not in ("E12", "E24", "E96"):
        console.print(f"[red]不支持的标准件系列:[/red] {series} (支持: E12 / E24 / E96)")
        raise typer.Exit(code=1)

    try:
        model = (
            parse_esch2_sheet(path)
            if path.is_file() and path.suffix.lower() == ".esch2"
            else parse_eprj3_project(path)
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]解析失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    resolved = resolve_models(model)

    in_node = ""
    for net_name, net_obj in model.nets.items():
        if not net_obj.is_ground and net_name.upper() in ("VIN", "IN", "VCC", "VBUS"):
            in_node = net_obj.spice_node
            break
    if not in_node:
        for net_obj in model.nets.values():
            if not net_obj.is_ground:
                in_node = net_obj.spice_node
                break

    out_node = node.strip()
    if not out_node:
        for net_name, net_obj in model.nets.items():
            if not net_obj.is_ground and net_name.upper() in ("VOUT", "OUT"):
                out_node = net_obj.spice_node
                break
    if not out_node:
        non_gnd = [n.spice_node for n in model.nets.values() if not n.is_ground]
        out_node = non_gnd[-1] if non_gnd else "VOUT"

    tunable_list = list(tunable) if tunable else []
    if not tunable_list:
        for comp in model.components:
            if comp.designator.upper().startswith("R"):
                tunable_list.append(comp.designator)
                break
    if not tunable_list:
        console.print("[red]未找到可调优的被动器件，请通过 --tunable 指定位号。[/red]")
        raise typer.Exit(code=1)

    probe_nodes = sorted({n for n in (in_node, out_node) if n})
    req = SimulationRequest(
        sim_type="ac",
        stimuli=[
            StimulusSpec(name="V1", node_pos=in_node or "VIN", node_neg="0", kind="ac", params={"mag": 1.0})
        ],
        probe_nodes=probe_nodes,
        ac_points_per_dec=50,
    )
    target = MetricTarget(
        name="cutoff_hz",
        node=out_node,
        target_value=target_fc,
        unit="Hz",
        tolerance_pct=tolerance,
    )

    sim_runner = NgspiceRunner()
    try:
        before_sim = sim_runner.run_schematic(model, resolved, req)
        sensitivity = rank_sensitivity(model, resolved, req, target, sim_runner)
        typed_series: Literal["E12", "E24", "E96"] = series_upper  # type: ignore[assignment]
        opt_res = optimize_parameters(
            schematic=model,
            resolved=resolved,
            request=req,
            targets=[target],
            tunable_designators=tunable_list,
            runner=sim_runner,
            series=typed_series,
        )
        after_sim = sim_runner.run_schematic(
            model,
            resolved,
            req,
            param_overrides=opt_res.tuned_values,
        )
    except RuntimeError as exc:
        console.print(f"[red]调优执行失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    tune_table = Table(title=f"参数自动调优结果 ({series_upper}, iterations={opt_res.iterations})")
    tune_table.add_column("位号", style="cyan", no_wrap=True)
    tune_table.add_column("原值")
    tune_table.add_column("理想解")
    tune_table.add_column(f"{series_upper} 标称值", style="green bold")
    for des, new_val in opt_res.tuned_values.items():
        comp = model.get_component(des)
        old_val = comp.value if comp else "-"
        ideal_v = opt_res.ideal_values.get(des)
        tune_table.add_row(des, old_val, f"{ideal_v:.4g}" if ideal_v is not None else "-", new_val)
    console.print(tune_table)

    metric_table = Table(title="调优前后指标对比")
    metric_table.add_column("指标", style="cyan")
    metric_table.add_column("调优前")
    metric_table.add_column("调优后", style="bold")
    metric_table.add_column("状态")
    for bm, am in zip(opt_res.before_metrics, opt_res.after_metrics):
        status = "[green]PASS[/green]" if am.passed else "[red]FAIL[/red]"
        metric_table.add_row(
            bm.name,
            f"{bm.measured:.4g} {bm.unit}",
            f"{am.measured:.4g} {am.unit}",
            status,
        )
    console.print(metric_table)

    eco_changes_payload: list[dict[str, str]] = []
    if apply and opt_res.tuned_values:
        eco_rep = apply_parameter_updates(path, opt_res.tuned_values, backup=True)
        for ch in eco_rep.changes:
            eco_changes_payload.append(
                {
                    "designator": ch.designator,
                    "old_value": ch.old_value,
                    "new_value": ch.new_value,
                    "file_path": ch.file_path,
                }
            )
        console.print(
            f"[green]ECO 回写完成:[/green] 修改 {len(eco_rep.changes)} 处，"
            f"备份 {len(eco_rep.backup_paths)} 个文件。"
        )

    if report is not None:
        corners = hunt_worst_corners(model, resolved, req, [target], sim_runner)
        topo_findings = diagnose_topology(model, sim_result=after_sim)
        report_data = DiagnosticReportData(
            project_name=model.project_name or path.name,
            goal_summary=f"Optimize {out_node} cutoff_hz to {target_fc:g} Hz (±{tolerance:g}%, {series_upper})",
            passed=opt_res.ok,
            before_metrics=opt_res.before_metrics,
            after_metrics=opt_res.after_metrics,
            before_waveform=before_sim.waveforms,
            after_waveform=after_sim.waveforms,
            x_name=after_sim.x_name or "freq",
            x_values=after_sim.x_values,
            sensitivity=sensitivity,
            corners=corners,
            soa_checks=opt_res.soa_checks,
            topology_findings=topo_findings,
            eco_changes=eco_changes_payload,
            model_confidences={m.designator: m.confidence for m in resolved.models},
            convergence_summary=f"Stage {after_sim.convergence_attempts[-1].stage} ({after_sim.convergence_attempts[-1].strategy})"
            if after_sim.convergence_attempts
            else "",
        )
        written = write_html_report(report_data, report)
        console.print(
            f"[green]HTML 诊断报告已生成:[/green] {written.as_posix()} ({written.stat().st_size} bytes)"
        )

    if not opt_res.ok:
        raise typer.Exit(code=1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
