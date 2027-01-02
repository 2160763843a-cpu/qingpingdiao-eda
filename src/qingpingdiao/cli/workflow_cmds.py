"""Optimization, AI agent orchestration, and multi-model benchmark CLI commands."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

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
from qingpingdiao.cli.common import (
    _build_default_ac_stimuli,
    _load_dotenv_if_present,
    _load_schematic_with_subcircuit,
    _save_verified_eco_best_effort,
    console,
)
from qingpingdiao.eda import apply_parameter_updates
from qingpingdiao.pipelines import (
    build_report_netlist_cir,
    capture_report_eva_waveforms,
)
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    resolve_models,
)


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
    dc_bias: Annotated[
        float | None,
        typer.Option("--dc-bias", help="AC 激励直流偏置 (V)；留空时单电源运放电路自动设为 1.5V"),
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
        stimuli=_build_default_ac_stimuli(model, resolved, in_node or "VIN", dc_bias),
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

    pre_apply_values: dict[str, tuple[str, str]] = {}
    for des in opt_res.tuned_values:
        pre_comp = model.get_component(des)
        pre_apply_values[des] = (
            pre_comp.value if pre_comp else "",
            (pre_comp.supplier_part or "") if pre_comp else "",
        )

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

    if opt_res.ok and opt_res.tuned_values:
        applied_old_map = {ch["designator"]: ch["old_value"] for ch in eco_changes_payload}
        verified_changes = []
        for des, new_val in opt_res.tuned_values.items():
            old_val_pre, lcsc_part = pre_apply_values.get(des, ("", ""))
            verified_changes.append(
                {
                    "designator": des,
                    "old_value": applied_old_map.get(des, old_val_pre),
                    "new_value": new_val,
                    "lcsc_part": lcsc_part,
                    "reason": f"{series_upper} 自动调优至 {out_node} fc={target_fc:g}Hz",
                }
            )
        _save_verified_eco_best_effort(
            project_name=model.project_name or path.stem,
            project_path=path.as_posix(),
            summary=f"qpd tune 验证通过 ({out_node} fc={target_fc:g}Hz ±{tolerance:g}%, {series_upper})",
            changes=verified_changes,
        )

    if report is not None:
        corners = hunt_worst_corners(
            model,
            resolved,
            req,
            [target],
            sim_runner,
            param_overrides=opt_res.tuned_values or None,
            sensitivity=sensitivity,
        )
        topo_findings = diagnose_topology(model, sim_result=after_sim)
        report_x, eva_waveforms = capture_report_eva_waveforms(
            model,
            resolved,
            req,
            sim_runner,
            sensitivity=sensitivity,
            target_nodes=[out_node],
            param_overrides=opt_res.tuned_values or None,
            base_sim=after_sim,
            reference_x=after_sim.x_values,
        )
        netlist_cir = build_report_netlist_cir(
            model,
            req,
            resolved=resolved,
            module_name=model.project_name or path.stem,
            param_overrides=opt_res.tuned_values or None,
            runner=sim_runner,
        )
        report_data = DiagnosticReportData(
            project_name=model.project_name or path.name,
            goal_summary=f"Optimize {out_node} cutoff_hz to {target_fc:g} Hz (±{tolerance:g}%, {series_upper})",
            passed=opt_res.ok,
            before_metrics=opt_res.before_metrics,
            after_metrics=opt_res.after_metrics,
            before_waveform=before_sim.waveforms,
            after_waveform=after_sim.waveforms,
            eva_waveforms=eva_waveforms,
            x_name=after_sim.x_name or "freq",
            x_values=report_x,
            netlist_cir=netlist_cir,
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

    if result.passed:
        merged_updates: dict[str, str] = {}
        for tc in result.tool_calls:
            if tc.tool_name == "apply_eco_and_verify" and tc.ok:
                raw_updates = tc.arguments.get("updates")
                if isinstance(raw_updates, dict):
                    for des, new_val in raw_updates.items():
                        des_str = str(des).strip()
                        val_str = str(new_val).strip()
                        if des_str and val_str:
                            merged_updates[des_str] = val_str
        if merged_updates:
            _save_verified_eco_best_effort(
                project_name=project_path.stem,
                project_path=project_path.as_posix(),
                summary=f"qpd run 验证通过: {goal}",
                changes=[
                    {
                        "designator": des,
                        "old_value": "",
                        "new_value": val,
                        "lcsc_part": "",
                        "reason": f"Agent ({result.provider}/{result.model}) 仿真验证通过",
                    }
                    for des, val in merged_updates.items()
                ],
            )

    if not result.passed:
        raise typer.Exit(code=1)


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
    matrix_table.add_column("Provider", style="cyan", overflow="fold")
    matrix_table.add_column("Model", style="green", min_width=14, overflow="fold")
    matrix_table.add_column("Case", overflow="fold")
    matrix_table.add_column("Result", style="bold", no_wrap=True)
    matrix_table.add_column("Turns", no_wrap=True)
    matrix_table.add_column("Time", no_wrap=True)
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
