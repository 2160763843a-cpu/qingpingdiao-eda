"""Command-line interface (`qpd`) for QingPingDiao."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.agent import (
    AgentOrchestrator,
    ProviderConfig,
    load_benchmark_cases,
    load_provider_configs,
    run_multi_model_benchmark,
)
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
from qingpingdiao.eda import (
    EdaCliClient,
    EdaCliError,
    SchematicModel,
    apply_parameter_updates,
    detect_eda_cli,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    SimulationType,
    StimulusSpec,
    find_ngspice,
    provision_ngspice,
    resolve_models,
)
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

app = typer.Typer(
    name="qpd",
    help="清平调 (QingPingDiao) — 面向嘉立创EDA专业版的 AI 电路仿真与参数/拓扑自动调优 Agent",
    no_args_is_help=True,
)
console = Console()


def _load_dotenv_if_present() -> None:
    """Load key=value pairs from local .env into os.environ without overwriting existing vars."""
    env_path = Path(".env")
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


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


def _parse_csv_options(values: list[str] | None) -> list[str]:
    """Flatten repeatable or comma-separated CLI option values into a clean list."""
    parsed: list[str] = []
    for raw in values or []:
        for part in raw.split(","):
            item = part.strip()
            if item:
                parsed.append(item)
    return parsed


def _load_schematic_with_subcircuit(
    path: Path,
    *,
    seed: list[str] | None = None,
    seed_net: list[str] | None = None,
    max_hops: int = 3,
) -> SchematicModel:
    """Parse schematic/project and optionally extract an analog/power subcircuit."""
    try:
        model = (
            parse_esch2_sheet(path)
            if path.is_file() and path.suffix.lower() == ".esch2"
            else parse_eprj3_project(path)
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]解析失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    seed_designators = _parse_csv_options(seed)
    seed_nets = _parse_csv_options(seed_net)
    if seed_designators or seed_nets:
        before_comps = len(model.components)
        before_nets = len(model.nets)
        model = extract_analog_subcircuit(
            model,
            seed_designators=seed_designators or None,
            seed_nets=seed_nets or None,
            max_hops=max_hops,
        )
        console.print(
            f"[cyan]子电路提取:[/cyan] 器件 {before_comps} -> {len(model.components)}, "
            f"网络 {before_nets} -> {len(model.nets)} (max_hops={max_hops})"
        )
        if not model.components:
            console.print("[yellow]警告: 未匹配到任何种子器件或网络，提取的子电路为空。[/yellow]")
    return model


@app.command()
def inspect(
    path: Annotated[Path, typer.Argument(help="工程目录、.eprj3、.epro2 或 .esch2 文件路径")],
    online: Annotated[
        bool,
        typer.Option("--online", help="通过本地 JLCEDA Pro CLI 执行在线原理图 DRC 检查"),
    ] = False,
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
) -> None:
    """离线解析 .eprj3 / .epro2 / .esch2 原理图并输出器件、网络与静态规则检查摘要。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(path, seed=seed, seed_net=seed_net, max_hops=max_hops)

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

    if online:
        install = detect_eda_cli()
        if install is None or install.executable is None:
            console.print("[yellow]在线 DRC 不可用: 未检测到本地 JLCEDA Pro CLI。[/yellow]")
            return
        try:
            client = EdaCliClient(install.executable)
            with client.session_context(project_path=path, headless=True) as sid:
                drc_res = client.run_sch_drc(sid)
            drc_table = Table(title="在线 JLCEDA Pro DRC 摘要")
            drc_table.add_column("项目", style="cyan", no_wrap=True)
            drc_table.add_column("结果")
            if isinstance(drc_res, dict):
                for k, v in drc_res.items():
                    drc_table.add_row(str(k), str(v))
            else:
                drc_table.add_row("DRC Result", str(drc_res))
            console.print(drc_table)
        except (EdaCliError, OSError, RuntimeError) as exc:
            console.print(f"[yellow]在线 DRC 执行失败（已保留离线解析结果）:[/yellow] {exc}")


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
) -> None:
    """解析原理图、执行三级模型补全并运行 ngspice 仿真。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    valid_types: set[str] = {"op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"}
    if sim_type not in valid_types:
        console.print(f"[red]不支持的仿真类型:[/red] {sim_type} (支持: {', '.join(sorted(valid_types))})")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(path, seed=seed, seed_net=seed_net, max_hops=max_hops)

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
) -> None:
    """执行根因定位、E系列/SOA约束参数调优，并可选回写 ECO 与导出 HTML 报告。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    series_upper = series.strip().upper()
    if series_upper not in ("E12", "E24", "E96"):
        console.print(f"[red]不支持的标准件系列:[/red] {series} (支持: E12 / E24 / E96)")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(path, seed=seed, seed_net=seed_net, max_hops=max_hops)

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


@app.command()
def run(
    project_path: Annotated[Path, typer.Argument(help="工程目录、.eprj3 或 .esch2 文件路径")],
    goal: Annotated[
        str,
        typer.Option("--goal", "-g", help="电路仿真、诊断或参数/拓扑调优目标描述"),
    ],
    provider: Annotated[
        str,
        typer.Option("--provider", "-p", help="厂商名称（与 models YAML 中的 name 对应）"),
    ] = "openai",
    models: Annotated[
        Path | None,
        typer.Option("--models", "-m", help="多模型 YAML 配置文件路径（如 benchmarks/models.yaml）"),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="可选覆盖模型名称"),
    ] = None,
    base_url: Annotated[
        str | None,
        typer.Option("--base-url", help="可选覆盖 API Base URL"),
    ] = None,
    api_key_env: Annotated[
        str | None,
        typer.Option("--api-key-env", help="可选覆盖 API Key 环境变量名"),
    ] = None,
    protocol: Annotated[
        str | None,
        typer.Option("--protocol", help="可选覆盖协议: openai / anthropic"),
    ] = None,
    report: Annotated[
        Path | None,
        typer.Option("--report", help="可选输出 HTML 诊断报告路径"),
    ] = None,
) -> None:
    """运行模型无关 AI Agent 编排器完成电路诊断、优化与 ECO 验证闭环。"""
    _load_dotenv_if_present()
    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    cfg: ProviderConfig | None = None
    if models is not None:
        try:
            all_cfgs = load_provider_configs(models, only_enabled=False)
        except (OSError, TypeError, ValueError) as exc:
            console.print(f"[red]加载模型配置失败:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        for item in all_cfgs:
            if item.name == provider:
                cfg = item
                break
        if cfg is None:
            console.print(f"[red]未在配置文件中找到厂商:[/red] {provider}")
            raise typer.Exit(code=1)
    elif model and base_url and api_key_env:
        proto = (protocol or "openai").strip().lower()
        if proto not in ("openai", "anthropic"):
            console.print(f"[red]不支持的协议:[/red] {protocol}")
            raise typer.Exit(code=1)
        typed_proto: Literal["openai", "anthropic"] = proto  # type: ignore[assignment]
        cfg = ProviderConfig(
            name=provider,
            model=model,
            base_url=base_url,
            api_key_env=api_key_env,
            protocol=typed_proto,
        )
    else:
        console.print("[red]请通过 --models 指定 YAML 配置文件，或同时指定 --model / --base-url / --api-key-env。[/red]")
        raise typer.Exit(code=1)

    overrides: dict[str, object] = {}
    if model:
        overrides["model"] = model
    if base_url:
        overrides["base_url"] = base_url
    if api_key_env:
        overrides["api_key_env"] = api_key_env
    if protocol:
        proto = protocol.strip().lower()
        if proto not in ("openai", "anthropic"):
            console.print(f"[red]不支持的协议:[/red] {protocol}")
            raise typer.Exit(code=1)
        overrides["protocol"] = proto
    if overrides:
        cfg = cfg.model_copy(update=overrides)

    orchestrator = AgentOrchestrator(cfg)
    result = orchestrator.run(
        project_path=project_path.as_posix(),
        goal=goal,
        report_output_path=report.as_posix() if report is not None else None,
    )

    tc_table = Table(title=f"Agent 工具调用轨迹 ({len(result.tool_calls)} calls, {result.turns} turns)")
    tc_table.add_column("步骤", style="cyan", no_wrap=True)
    tc_table.add_column("工具", style="green", no_wrap=True)
    tc_table.add_column("状态", style="bold", no_wrap=True)
    tc_table.add_column("耗时 (ms)", no_wrap=True)
    tc_table.add_column("摘要")
    for tc in result.tool_calls:
        status_str = "[green]OK[/green]" if tc.ok else "[red]FAIL[/red]"
        tc_table.add_row(str(tc.step), tc.tool_name, status_str, f"{tc.duration_ms:.1f}", tc.result_summary)
    console.print(tc_table)

    summary_table = Table(title=f"Agent 执行汇总 — {result.provider} / {result.model}")
    summary_table.add_column("项目", style="cyan", no_wrap=True)
    summary_table.add_column("结果")
    summary_table.add_row("状态", "[green]PASS[/green]" if result.passed else "[red]FAIL[/red]")
    summary_table.add_row("ECO 已回写", "是" if result.eco_applied else "否")
    summary_table.add_row("HTML 报告", result.report_path or "-")
    summary_table.add_row("耗时", f"{result.duration_s:.2f}s")
    if result.error:
        summary_table.add_row("[red]错误[/red]", result.error)
    console.print(summary_table)

    if result.final_answer:
        console.print(
            Panel(
                Markdown(result.final_answer),
                title="[bold cyan]Agent 最终工程结论[/bold cyan]",
                border_style="cyan",
            )
        )

    if not result.passed:
        raise typer.Exit(code=1)


@app.command()
def bench(
    models: Annotated[
        Path,
        typer.Option("--models", "-m", help="多模型 YAML 配置文件路径"),
    ],
    cases: Annotated[
        Path,
        typer.Option("--cases", "-c", help="测试样例清单 (cases.yaml) 或样例目录"),
    ],
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="实测证据与 SUMMARY.md 输出目录"),
    ] = Path("benchmarks/results"),
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="跳过 LLM HTTP 请求，仅校验配置、沙箱与归档管线"),
    ] = False,
) -> None:
    """运行多厂商模型兼容性批测，生成可复现证据归档与 SUMMARY.md 矩阵。"""
    _load_dotenv_if_present()
    try:
        providers = load_provider_configs(models, only_enabled=not dry_run)
        if not providers and dry_run:
            providers = load_provider_configs(models, only_enabled=False)
        bench_cases = load_benchmark_cases(cases)
    except (OSError, TypeError, ValueError) as exc:
        console.print(f"[red]加载批测配置失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if not providers:
        console.print("[yellow]未发现已启用的模型厂商（请在 YAML 中设置 enabled: true 或使用 --dry-run）。[/yellow]")
        raise typer.Exit(code=1)

    summary = run_multi_model_benchmark(
        providers=providers,
        cases=bench_cases,
        output_dir=out,
        dry_run=dry_run,
    )

    matrix_table = Table(
        title=f"多厂商模型兼容性矩阵 — Passed Providers: {summary.passed_providers}/{summary.total_providers}"
    )
    matrix_table.add_column("Provider", style="cyan", no_wrap=True)
    matrix_table.add_column("Model", style="green")
    matrix_table.add_column("Case", no_wrap=True)
    matrix_table.add_column("Result", style="bold", no_wrap=True)
    matrix_table.add_column("Turns", no_wrap=True)
    matrix_table.add_column("Duration", no_wrap=True)
    for row in summary.rows:
        badge = "[green]PASS[/green]" if row.passed else "[red]FAIL[/red]"
        matrix_table.add_row(
            row.provider,
            row.model,
            row.case_id,
            badge,
            str(row.turns),
            f"{row.duration_s:.2f}s",
        )
    console.print(matrix_table)
    console.print(f"[green]汇总报告已生成:[/green] {(out / 'SUMMARY.md').as_posix()}")


@app.command(name="post-layout")
def post_layout_cmd(
    project_path: Annotated[Path, typer.Argument(help="含配套 pcb/*.epcb2 的 .eprj3 工程路径")],
    pcb: Annotated[Path | None, typer.Option("--pcb", help="可选显式指定 .epcb2 文件路径")] = None,
    out: Annotated[Path, typer.Option("--out", "-o", help="输出综合 HTML 诊断报告路径")] = Path(
        "runs/v03_post_layout_report.html"
    ),
    mc_runs: Annotated[int, typer.Option("--mc-runs", help="蒙特卡洛容差抽样次数")] = 30,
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
) -> None:
    """一键离线复现 PCB .epcb2 后仿真、蒙特卡洛良率直方图、ADC/C99 联合波形与立创 BOM 选型。"""
    from qingpingdiao.analysis.embedded import (
        derive_firmware_recommendations,
        simulate_adc_firmware_cosim,
    )
    from qingpingdiao.analysis.post_layout import run_post_layout_comparison
    from qingpingdiao.analysis.root_cause import run_monte_carlo_yield
    from qingpingdiao.eda.epcb2_parser import find_project_pcb, parse_epcb2
    from qingpingdiao.eda.lcsc_catalog import build_bom_eco_items

    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(project_path, seed=seed, seed_net=seed_net, max_hops=max_hops)
    resolved = resolve_models(model)
    pcb_file = pcb or find_project_pcb(project_path)
    if pcb_file is None or not pcb_file.is_file():
        console.print("[red]未找到配套 .epcb2 PCB 文件，请通过 --pcb 指定。[/red]")
        raise typer.Exit(code=1)

    pcb_model = parse_epcb2(pcb_file)
    runner = NgspiceRunner()

    # Auto-detect stimuli & targets for Case 5 / generic AC filter
    has_v12 = any(n.upper() == "V12_IN" for n in model.nets)
    has_vsig = any(n.upper() == "VSIG_IN" for n in model.nets)
    has_vfilt = any(n.upper() == "VFILT" for n in model.nets)
    out_node = "VFILT" if has_vfilt else ("VOUT" if any(n.upper() == "VOUT" for n in model.nets) else "ADC_PIN")

    stimuli: list[StimulusSpec] = []
    if has_v12:
        stimuli.append(StimulusSpec(name="V12", node_pos="V12_IN", node_neg="0", kind="dc", params={"dc": 12.0}))
    if has_vsig:
        stimuli.append(StimulusSpec(name="VSIG", node_pos="VSIG_IN", node_neg="0", kind="ac", params={"dc": 1.2, "mag": 1.0}))
    elif not stimuli:
        stimuli.append(StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="ac", params={"dc": 1.5, "mag": 1.0}))

    req_ac = SimulationRequest(sim_type="ac", stimuli=stimuli, probe_nodes=[out_node, "ADC_PIN"] if any(n.upper() == "ADC_PIN" for n in model.nets) else [out_node])
    targets = [
        MetricTarget(name="cutoff_hz", node=out_node, target_value=1000.0, unit="Hz", tolerance_pct=5.0),
        MetricTarget(name="peaking_db", node=out_node, target_value=0.0, unit="dB", max_value=0.5),
    ]

    # Run coupled optimization if R1 & R2 exist
    tunables = [c.designator for c in model.components if c.designator.upper() in {"R1", "R2"}]
    opt_res = optimize_parameters(model, resolved, req_ac, targets, tunables or ["R1"], runner, series="E24")
    overrides = opt_res.tuned_values if opt_res.tuned_values else {}

    pl_cmp = run_post_layout_comparison(model, resolved, req_ac, targets, pcb_model, runner, param_overrides=overrides)
    mc_before = run_monte_carlo_yield(model, resolved, req_ac, targets, runner, n_runs=mc_runs)
    mc_after = run_monte_carlo_yield(model, resolved, req_ac, targets, runner, n_runs=mc_runs, param_overrides=overrides)

    # Embedded ADC + C99 IIR co-simulation using transient noisy stimulus
    emb_rec = derive_firmware_recommendations(source_impedance_ohm=1000.0, target_cutoff_hz=200.0, sample_rate_hz=10000.0)
    tran_stims: list[StimulusSpec] = []
    if has_v12:
        tran_stims.append(StimulusSpec(name="V12", node_pos="V12_IN", node_neg="0", kind="dc", params={"dc": 12.0}))
    sig_node = "VSIG_IN" if has_vsig else "VIN"
    tran_stims.append(
        StimulusSpec(
            name="VSIG_TR",
            node_pos=sig_node,
            node_neg="0",
            kind="sine",
            params={"vo": 1.2, "va": 0.25, "freq": 1500.0},
        )
    )
    adc_node = "ADC_PIN" if any(n.upper() == "ADC_PIN" for n in model.nets) else out_node
    req_tr = SimulationRequest(sim_type="tran", stimuli=tran_stims, probe_nodes=[adc_node], tran_step="20u", tran_stop="5m")
    tr_res = runner.run_schematic(model, resolved, req_tr, param_overrides=overrides)
    adc_cosim = None
    if tr_res.ok and tr_res.x_values:
        wave_y = next((v for k, v in tr_res.waveforms.items() if adc_node.lower() in k.lower()), next(iter(tr_res.waveforms.values()), []))
        if wave_y:
            adc_cosim = simulate_adc_firmware_cosim(tr_res.x_values, wave_y, node_name=adc_node, iir_alpha=emb_rec.iir_alpha)

    # Build LCSC Basic-Library BOM ECO diff
    orig_vals = {c.designator.upper(): c.value for c in model.components}
    orig_fps = {c.designator.upper(): c.footprint for c in model.components}
    eco_changes = [
        {"designator": d, "old_value": orig_vals.get(d.upper(), ""), "new_value": v, "footprint": orig_fps.get(d.upper(), "R0603")}
        for d, v in overrides.items()
    ]
    bom_eco = build_bom_eco_items(eco_changes, footprints=orig_fps)

    # Pre/Post AC waveforms for main chart
    pre_ac = runner.run_schematic(model, resolved, req_ac)
    post_ac = runner.run_schematic(model, resolved, req_ac, param_overrides=overrides)
    rep_data = DiagnosticReportData(
        project_name=model.project_name or project_path.stem,
        goal_summary="v0.3 全链路闭环：多级子系统耦合寻优 + PCB .epcb2 后仿真 + 蒙特卡洛量产良率 + 12-bit ADC/C99 联合波形 + 立创基础库 BOM 选型",
        passed=opt_res.ok,
        before_metrics=opt_res.before_metrics,
        after_metrics=opt_res.after_metrics,
        before_waveform=pre_ac.waveforms,
        after_waveform=post_ac.waveforms,
        x_name=post_ac.x_name or "freq",
        x_values=post_ac.x_values,
        soa_checks=opt_res.soa_checks,
        eco_changes=eco_changes,
        model_confidences={m.designator: m.confidence for m in resolved.models},
        embedded=emb_rec,
        post_layout=pl_cmp,
        monte_carlo_before=mc_before,
        monte_carlo_after=mc_after,
        adc_cosim=adc_cosim,
        bom_eco=bom_eco,
    )
    written = write_html_report(rep_data, out, netlist_text=post_ac.netlist)

    tbl = Table(title=f"v0.3 Post-Layout & Yield 验收总览 — {model.project_name}")
    tbl.add_column("模块", style="cyan")
    tbl.add_column("实测结果", style="green")
    tbl.add_row("原理图规模", f"{len(model.components)} 器件, {len(model.nets)} 网络")
    tbl.add_row("PCB 寄生提取 (.epcb2)", f"{pcb_model.track_count} 段铜线, {pcb_model.via_count} 个过孔, 反标网络 {len(pl_cmp.injected_nets)} 条")
    tbl.add_row("耦合寻优 (E24)", str(overrides))
    if mc_after:
        tbl.add_row("蒙特卡洛量产良率", ", ".join(f"{r.metric_name}: {r.yield_pct:.1f}% (Cpk={r.cpk})" for r in mc_after))
    if adc_cosim:
        tbl.add_row("ADC 12-bit + C99 滤波", f"纹波 {adc_cosim.raw_ripple_vpp*1e3:.1f}mV → {adc_cosim.filtered_ripple_vpp*1e3:.1f}mV (抑制 {adc_cosim.ripple_reduction_pct:.1f}%)")
    if bom_eco:
        tbl.add_row("立创基础库选型", ", ".join(f"{b.designator}->{b.lcsc_part}({b.new_value})" for b in bom_eco))
    tbl.add_row("离线报告 & 网表", f"{written.as_posix()} & {written.with_suffix('.cir').as_posix()}")
    console.print(tbl)


@app.command(name="audit")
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
) -> None:
    """零配置全板主动体检：自动发现模拟/电源子模块并运行真实 ngspice 仿真与风险排行。"""
    from qingpingdiao.analysis.board_audit import audit_board_project

    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    try:
        report = audit_board_project(
            project_path,
            max_modules=max_modules,
            run_eva=not no_eva,
            auto_fix=auto_fix,
            html_out=html,
            json_out=json_out,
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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
