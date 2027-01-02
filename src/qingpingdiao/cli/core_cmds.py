"""Core CLI commands: version, doctor, inspect, setup-ngspice, sim, export-cir."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.cli.common import (
    _build_default_ac_stimuli,
    _load_schematic_with_subcircuit,
    _parse_csv_options,
    _probe_version,
    console,
)
from qingpingdiao.config import load_config
from qingpingdiao.eda import EdaCliError
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    SimulationType,
    StimulusSpec,
    find_ngspice,
    provision_ngspice,
    resolve_models,
)
from qingpingdiao.spice.runner import _SKIPPED_UNPARSED_RE, export_subcircuit_cir
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

_ANALYSIS_LINE_RE = re.compile(r"^\s*\.(?:ac|tran|op|dc)\b.*$", re.IGNORECASE | re.MULTILINE)


def version() -> None:
    """显示清平调版本号。"""
    console.print(f"[bold cyan]清平调 · QingPingDiao[/bold cyan] v{__version__}")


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
    bom: Annotated[
        Path | None,
        typer.Option("--bom", help="可选离线 BOM CSV/TSV 文件路径，用于补全缺失器件参数与立创料号"),
    ] = None,
    dc_bias: Annotated[
        float | None,
        typer.Option("--dc-bias", help="AC/扫温/蒙特卡洛默认激励直流偏置 (V)；留空时单电源运放电路自动设为 1.5V"),
    ] = None,
) -> None:
    """离线解析 .eprj3 / .epro2 / .esch2 原理图并输出器件、网络与静态规则检查摘要。"""
    import qingpingdiao.cli as cli_pkg

    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(
        path, seed=seed, seed_net=seed_net, max_hops=max_hops, bom=bom
    )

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
        install = cli_pkg.detect_eda_cli()
        if install is None or install.executable is None:
            console.print("[yellow]在线 DRC 不可用: 未检测到本地 JLCEDA Pro CLI。[/yellow]")
            return
        try:
            client = cli_pkg.EdaCliClient(install.executable)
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
    bom: Annotated[
        Path | None,
        typer.Option("--bom", help="可选离线 BOM CSV/TSV 文件路径，用于补全缺失器件参数与立创料号"),
    ] = None,
    dc_bias: Annotated[
        float | None,
        typer.Option("--dc-bias", help="AC/扫温/蒙特卡洛默认激励直流偏置 (V)；留空时单电源运放电路自动设为 1.5V"),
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

    model = _load_schematic_with_subcircuit(
        path, seed=seed, seed_net=seed_net, max_hops=max_hops, bom=bom
    )

    resolved = resolve_models(model)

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
            stimuli.extend(_build_default_ac_stimuli(model, resolved, in_node, dc_bias))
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


def export_cir(
    path: Annotated[Path, typer.Argument(help="工程目录、.epro2、.epru、.eprj3 或 .esch2 文件路径")],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="导出 .cir 文件路径（默认 <project_stem>_subcircuit.cir）"),
    ] = None,
    stdout: Annotated[
        bool,
        typer.Option("--stdout", help="直接将标准 .cir 网表输出到标准输出（不写文件，不打印附加摘要）"),
    ] = False,
    seed: Annotated[
        list[str] | None,
        typer.Option("--seed", help="子电路提取种子器件位号（可多次指定或逗号分隔，例如 --seed U1,R1）"),
    ] = None,
    seed_net: Annotated[
        list[str] | None,
        typer.Option("--seed-net", help="子电路提取种子网络名（可多次指定或逗号分隔）"),
    ] = None,
    hops: Annotated[
        int,
        typer.Option("--hops", "--max-hops", min=0, help="子电路 BFS 最大跳数（默认 2，仅在指定种子时生效）"),
    ] = 2,
    analysis: Annotated[
        str,
        typer.Option("--analysis", "-a", help="分析类型: ac / tran / op / dc"),
    ] = "ac",
    target: Annotated[
        list[str] | None,
        typer.Option("--target", "-p", help="目标观测节点（写入 .save），可多次指定或逗号分隔"),
    ] = None,
    bom: Annotated[
        Path | None,
        typer.Option("--bom", help="可选离线 BOM CSV/TSV 文件路径，用于补全缺失器件参数与立创料号"),
    ] = None,
    vin_node: Annotated[
        str,
        typer.Option("--vin", help="默认激励注入节点（留空则自动推断）"),
    ] = "",
    dc_bias: Annotated[
        float | None,
        typer.Option("--dc-bias", help="AC 默认激励直流偏置 (V)；留空时单电源运放电路自动设为 1.5V"),
    ] = None,
) -> None:
    """导出标准独立 NGspice 子电路 `.cir` 网表（可直接导入嘉立创EDA专业版官方「NGspice 仿真」插件）。"""
    import qingpingdiao.cli as cli_pkg

    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    analysis_norm = analysis.strip().lower()
    valid_analyses = {"ac", "tran", "op", "dc"}
    if analysis_norm not in valid_analyses:
        console.print(
            f"[red]不支持的分析类型:[/red] {analysis} (支持: {', '.join(sorted(valid_analyses))})"
        )
        raise typer.Exit(code=1)

    if stdout:
        try:
            model = (
                cli_pkg.parse_esch2_sheet(path)
                if path.is_file() and path.suffix.lower() == ".esch2"
                else cli_pkg.parse_eprj3_project(path)
            )
        except (OSError, ValueError) as exc:
            console.print(f"[red]解析失败:[/red] {exc}")
            raise typer.Exit(code=1) from exc

        if bom is not None:
            if not bom.is_file():
                console.print(f"[red]BOM 文件不存在:[/red] {bom.as_posix()}")
                raise typer.Exit(code=1)
            from qingpingdiao.eda.bom_enrichment import enrich_schematic_from_bom_csv

            try:
                model, _ = enrich_schematic_from_bom_csv(model, bom)
            except (OSError, ValueError) as exc:
                console.print(f"[red]BOM 补全失败:[/red] {exc}")
                raise typer.Exit(code=1) from exc

        seed_des = _parse_csv_options(seed)
        seed_nets = _parse_csv_options(seed_net)
        if seed_des or seed_nets:
            model = extract_analog_subcircuit(
                model,
                seed_designators=seed_des or None,
                seed_nets=seed_nets or None,
                max_hops=hops,
            )
    else:
        model = _load_schematic_with_subcircuit(
            path, seed=seed, seed_net=seed_net, max_hops=hops, bom=bom
        )

    target_nodes = _parse_csv_options(target)
    typed_analysis: SimulationType = analysis_norm  # type: ignore[assignment]
    cir_text = export_subcircuit_cir(
        model,
        analysis_type=typed_analysis,
        target_nodes=target_nodes or None,
        vin_node=vin_node,
        dc_bias=dc_bias,
    )

    if stdout:
        typer.echo(cir_text, nl=False)
        return

    out_path = out if out is not None else Path(f"{path.stem}_subcircuit.cir")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(cir_text, encoding="utf-8")

    analysis_match = _ANALYSIS_LINE_RE.search(cir_text)
    analysis_line = analysis_match.group(0).strip() if analysis_match else f".{analysis_norm}"
    skipped_unparsed = _SKIPPED_UNPARSED_RE.findall(cir_text)

    summary = Table(title="子电路 SPICE (.cir) 网表导出完成")
    summary.add_column("项目", style="cyan", no_wrap=True)
    summary.add_column("值")
    summary.add_row("输出文件", out_path.as_posix())
    summary.add_row("器件 / 网络数", f"{len(model.components)} 个器件 / {len(model.nets)} 条网络")
    summary.add_row("分析指令", f"[green]{analysis_line}[/green]")
    if skipped_unparsed:
        summary.add_row(
            "跳过未解析器件",
            f"[yellow]{len(skipped_unparsed)} 颗[/yellow] ({', '.join(skipped_unparsed[:6])})",
        )
    summary.add_row(
        "协同提示",
        "可直接导入嘉立创EDA专业版官方「NGspice 仿真」插件或独立 ngspice 运行。",
    )
    console.print(summary)
