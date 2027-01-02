"""Post-layout parasitic simulation and multidomain (thermal/PDN/EMI) CLI commands."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.analysis import (
    DiagnosticReportData,
    MetricTarget,
    optimize_parameters,
    write_html_report,
)
from qingpingdiao.cli.common import _load_schematic_with_subcircuit, console
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    StimulusSpec,
    resolve_models,
)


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
    from qingpingdiao.pipelines import build_report_netlist_cir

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

    req_ac = SimulationRequest(
        sim_type="ac",
        stimuli=stimuli,
        probe_nodes=[out_node, "ADC_PIN"] if any(n.upper() == "ADC_PIN" for n in model.nets) else [out_node],
    )
    targets = [
        MetricTarget(name="cutoff_hz", node=out_node, target_value=1000.0, unit="Hz", tolerance_pct=5.0),
        MetricTarget(name="peaking_db", node=out_node, target_value=0.0, unit="dB", max_value=0.5),
    ]

    tunables = [c.designator for c in model.components if c.designator.upper() in {"R1", "R2"}]
    opt_res = optimize_parameters(model, resolved, req_ac, targets, tunables or ["R1"], runner, series="E24")
    overrides = opt_res.tuned_values if opt_res.tuned_values else {}

    pl_cmp = run_post_layout_comparison(model, resolved, req_ac, targets, pcb_model, runner, param_overrides=overrides)
    mc_before = run_monte_carlo_yield(model, resolved, req_ac, targets, runner, n_runs=mc_runs)
    mc_after = run_monte_carlo_yield(model, resolved, req_ac, targets, runner, n_runs=mc_runs, param_overrides=overrides)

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

    orig_vals = {c.designator.upper(): c.value for c in model.components}
    orig_fps = {c.designator.upper(): c.footprint for c in model.components}
    eco_changes = [
        {"designator": d, "old_value": orig_vals.get(d.upper(), ""), "new_value": v, "footprint": orig_fps.get(d.upper(), "R0603")}
        for d, v in overrides.items()
    ]
    bom_eco = build_bom_eco_items(eco_changes, footprints=orig_fps)

    pre_ac = runner.run_schematic(model, resolved, req_ac)
    post_ac = runner.run_schematic(model, resolved, req_ac, param_overrides=overrides)
    netlist_cir = build_report_netlist_cir(
        model,
        req_ac,
        resolved=resolved,
        module_name=model.project_name or project_path.stem,
        param_overrides=overrides or None,
        runner=runner,
    )
    rep_data = DiagnosticReportData(
        project_name=model.project_name or project_path.stem,
        goal_summary=f"v{__version__} 全链路闭环：多级子系统耦合寻优 + PCB .epcb2 后仿真 + 蒙特卡洛量产良率 + 12-bit ADC/C99 联合波形 + 立创基础库 BOM 选型",
        passed=opt_res.ok,
        before_metrics=opt_res.before_metrics,
        after_metrics=opt_res.after_metrics,
        before_waveform=pre_ac.waveforms,
        after_waveform=post_ac.waveforms,
        x_name=post_ac.x_name or "freq",
        x_values=post_ac.x_values,
        netlist_cir=netlist_cir,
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
    written = write_html_report(rep_data, out, netlist_text=netlist_cir or post_ac.netlist)

    tbl = Table(title=f"Post-Layout & Yield 验收总览 (v{__version__}) — {model.project_name}")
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


def multidomain_cmd(
    project_path: Annotated[Path, typer.Argument(help="工程目录、.eprj3、.epro2 或 .esch2 文件路径")],
    rail: Annotated[
        str | None,
        typer.Option("--rail", help="目标 PDN 电源轨网络名（留空则自动多轨扫描 + 开关节点 EMI 频谱）"),
    ] = None,
    ambient_c: Annotated[
        float,
        typer.Option("--ambient-c", help="极限环境温度 Ta (°C，默认 85.0)"),
    ] = 85.0,
    target_z: Annotated[
        float,
        typer.Option("--target-z", help="PDN 目标阻抗阈值 (Ω，默认 0.5)"),
    ] = 0.5,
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
        typer.Option("--html", help="导出离线单文件中文 HTML+SVG 多物理场报告路径"),
    ] = None,
    json_out: Annotated[
        Path | None,
        typer.Option("--json", help="导出结构化 JSON 多物理场分析结果路径"),
    ] = None,
    bom: Annotated[
        Path | None,
        typer.Option("--bom", help="可选离线 BOM CSV/TSV 文件路径，用于补全缺失器件参数与立创料号"),
    ] = None,
) -> None:
    """运行真实 ngspice 直流结温审计 (Tj)、多轨 PDN 阻抗 Z(f) 扫描与开关节点 EMI FFT 联合分析。"""
    from qingpingdiao.analysis.multidomain import (
        analyze_multirail_pdn,
        analyze_pdn_impedance,
        auto_analyze_switching_emi,
        render_multidomain_html,
        run_partitioned_thermal_audit,
    )
    from qingpingdiao.pipelines import (
        load_optional_pcb as _load_optional_pcb,
    )
    from qingpingdiao.pipelines import (
        pick_primary_pdn_rail as _pick_primary_pdn_rail,
    )

    if not project_path.exists():
        console.print(f"[red]路径不存在:[/red] {project_path.as_posix()}")
        raise typer.Exit(code=1)

    model = _load_schematic_with_subcircuit(
        project_path, seed=seed, seed_net=seed_net, max_hops=max_hops, bom=bom
    )
    pcb_model = _load_optional_pcb(project_path)
    resolved = resolve_models(model)
    sim_runner = NgspiceRunner()

    try:
        thermal = run_partitioned_thermal_audit(
            model,
            resolved,
            sim_runner,
            ambient_temp_c=ambient_c,
        )
    except RuntimeError as exc:
        console.print(f"[red]ngspice 直流工作点仿真失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    simulation_ok = thermal.status != "N/A" or any(p.converged for p in thermal.partitions)
    simulation_error = (
        None
        if simulation_ok
        else (thermal.degradation_notes[0] if thermal.degradation_notes else (thermal.summary or None))
    )

    explicit_rail = (rail or "").strip()
    multi_pdn = None
    emi = None
    if explicit_rail:
        selected_rail = explicit_rail
        pdn = analyze_pdn_impedance(
            model,
            selected_rail,
            pcb_model=pcb_model,
            target_z_ohm=target_z,
        )
    else:
        multi_pdn = analyze_multirail_pdn(
            model,
            pcb_model=pcb_model,
            target_z_ohm=target_z,
        )
        emi = auto_analyze_switching_emi(model, sim_runner, resolved=resolved)
        preferred_rail = _pick_primary_pdn_rail(model)
        matched_pdn = next(
            (item for item in multi_pdn.results if item.rail_net == preferred_rail),
            None,
        )
        if matched_pdn is not None:
            selected_rail = matched_pdn.rail_net
            pdn = matched_pdn
        elif multi_pdn.results:
            pdn = multi_pdn.results[0]
            selected_rail = pdn.rail_net
        else:
            selected_rail = preferred_rail
            pdn = analyze_pdn_impedance(
                model,
                selected_rail,
                pcb_model=pcb_model,
                target_z_ohm=target_z,
            )

    project_title = model.project_name or project_path.stem
    html_written: Path | None = None
    if html is not None:
        html.parent.mkdir(parents=True, exist_ok=True)
        html_text = render_multidomain_html(
            project_title,
            thermal=thermal,
            pdn=pdn,
            multi_pdn=multi_pdn,
            emi=emi,
            project_path=project_path.as_posix(),
        )
        html.write_text(html_text, encoding="utf-8")
        html_written = html

    json_written: Path | None = None
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ok": True,
            "project_name": project_title,
            "simulation_ok": simulation_ok,
            "simulation_error": simulation_error,
            "rail_net": selected_rail,
            "pcb_found": pcb_model.pcb_path if pcb_model is not None else None,
            "thermal": thermal.model_dump(mode="json"),
            "pdn": pdn.model_dump(mode="json"),
            "multi_pdn": multi_pdn.model_dump(mode="json") if multi_pdn is not None else None,
            "emi": emi.model_dump(mode="json") if emi is not None else None,
            "html_path": html_written.as_posix() if html_written is not None else None,
        }
        json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        json_written = json_out

    status_style = {"PASS": "green", "WARN": "yellow", "FAIL": "red", "N/A": "dim"}

    summary_tbl = Table(title=f"多物理场联合分析总览 — {project_title}")
    summary_tbl.add_column("分析维度", style="cyan", no_wrap=True)
    summary_tbl.add_column("实测结果")
    summary_tbl.add_row("原理图规模", f"{len(model.components)} 器件, {len(model.nets)} 网络")
    if pcb_model is not None:
        summary_tbl.add_row(
            "配套 PCB 寄生",
            f"{pcb_model.track_count} 铜线, {pcb_model.via_count} 过孔 ({pcb_model.pcb_name or Path(pcb_model.pcb_path).name})",
        )
    th_color = status_style.get(thermal.status, "white")
    hottest = (
        f"{thermal.hottest_designator} ({thermal.max_junction_temp_c:.1f} °C)"
        if thermal.hottest_designator and thermal.max_junction_temp_c is not None
        else "-"
    )
    part_hint = (
        f" | 分区 {sum(1 for p in thermal.partitions if p.converged)}/{len(thermal.partitions)} 轨收敛"
        if thermal.partitioned and thermal.partitions
        else ""
    )
    summary_tbl.add_row(
        f"热-电结温审计 (Ta={ambient_c:g}°C)",
        f"[{th_color}]{thermal.status}[/{th_color}] | 最高结温 {hottest} | 总功耗 {thermal.total_power_w * 1e3:.1f} mW{part_hint}",
    )
    if multi_pdn is not None and multi_pdn.results:
        mp_color = status_style.get(multi_pdn.status, "white")
        summary_tbl.add_row(
            f"多轨 PDN 扫描 ({len(multi_pdn.results)} 轨)",
            f"[{mp_color}]{multi_pdn.status}[/{mp_color}] | 最差电源轨 {multi_pdn.worst_rail or '-'} "
            f"(Zpeak={multi_pdn.worst_z_peak_ohm:.3f} Ω @ {multi_pdn.worst_f_peak_hz / 1e6:.2f} MHz, 目标 ≤ {target_z:g} Ω)",
        )
    else:
        pdn_color = status_style.get(pdn.status, "white")
        summary_tbl.add_row(
            f"PDN 电源阻抗 ({selected_rail})",
            f"[{pdn_color}]{pdn.status}[/{pdn_color}] | 去耦电容 {pdn.cap_count} 颗 ({pdn.total_capacitance_uf:.2f} µF) | "
            f"峰值 Z={pdn.z_peak_ohm:.3f} Ω @ {pdn.f_peak_hz / 1e6:.2f} MHz (目标 ≤ {target_z:g} Ω)",
        )
    if emi is not None:
        emi_color = status_style.get(emi.status, "white")
        fund_str = f"{emi.fundamental_hz / 1e3:.1f} kHz" if emi.fundamental_hz else "-"
        hf_str = (
            f"{emi.worst_hf_dbuv:.1f} dBµV @ {emi.worst_hf_freq_hz / 1e6:.2f} MHz"
            if emi.worst_hf_freq_hz and emi.worst_hf_dbuv is not None
            else "无明显高频振铃"
        )
        summary_tbl.add_row(
            f"开关节点 EMI ({emi.node_name})",
            f"[{emi_color}]{emi.status}[/{emi_color}] | 基频 {fund_str} | 高频峰值 {hf_str}",
        )
    if html_written is not None:
        summary_tbl.add_row("中文 HTML 报告", f"[green]{html_written.as_posix()}[/green]")
    if json_written is not None:
        summary_tbl.add_row("JSON 报告", f"[green]{json_written.as_posix()}[/green]")
    console.print(summary_tbl)

    thermal_tbl = Table(title=f"发热器件结温评估明细 ({len(thermal.components)})")
    thermal_tbl.add_column("位号", style="cyan", no_wrap=True)
    thermal_tbl.add_column("类别", no_wrap=True)
    thermal_tbl.add_column("封装")
    thermal_tbl.add_column("RθJA (°C/W)", justify="right")
    thermal_tbl.add_column("压降 (V)", justify="right")
    thermal_tbl.add_column("功耗 (mW)", justify="right")
    thermal_tbl.add_column("结温 Tj (°C)", justify="right", style="bold")
    thermal_tbl.add_column("状态", style="bold", no_wrap=True)
    if thermal.components:
        for item in thermal.components:
            c_style = status_style.get(item.status, "white")
            thermal_tbl.add_row(
                item.designator,
                item.category,
                item.package,
                f"{item.r_theta_ja_c_per_w:.1f}",
                f"{item.voltage_drop_v:.3f}",
                f"{item.power_w * 1e3:.2f}",
                f"{item.junction_temp_c:.1f}",
                f"[{c_style}]{item.status}[/{c_style}]",
            )
    else:
        empty_badge = "[dim]N/A[/dim]" if thermal.status == "N/A" else "[green]PASS[/green]"
        thermal_tbl.add_row("-", "-", "未检出带功耗的发热器件", "-", "-", "-", "-", empty_badge)
    console.print(thermal_tbl)

    if multi_pdn is not None and multi_pdn.results:
        mp_tbl = Table(title=f"多轨 PDN 阻抗对比汇总 ({len(multi_pdn.results)} 轨)")
        mp_tbl.add_column("电源轨", style="cyan", no_wrap=True)
        mp_tbl.add_column("去耦电容数", justify="right")
        mp_tbl.add_column("总容值 (µF)", justify="right")
        mp_tbl.add_column("峰值阻抗 Zpeak (Ω)", justify="right", style="bold")
        mp_tbl.add_column("峰值频率 (MHz)", justify="right")
        mp_tbl.add_column("反谐振", no_wrap=True)
        mp_tbl.add_column("状态", style="bold", no_wrap=True)
        for r in multi_pdn.results:
            r_style = status_style.get(r.status, "white")
            mp_tbl.add_row(
                r.rail_net,
                str(r.cap_count),
                f"{r.total_capacitance_uf:.2f}",
                f"{r.z_peak_ohm:.3f}",
                f"{r.f_peak_hz / 1e6:.2f}",
                "是" if r.has_anti_resonance else "否",
                f"[{r_style}]{r.status}[/{r_style}]",
            )
        console.print(mp_tbl)

    pdn_tbl = Table(title=f"PDN 去耦电容清单 — {selected_rail} ({pdn.cap_count})")
    pdn_tbl.add_column("位号", style="cyan", no_wrap=True)
    pdn_tbl.add_column("容值")
    pdn_tbl.add_column("封装")
    pdn_tbl.add_column("ESR (mΩ)", justify="right")
    pdn_tbl.add_column("ESL (nH)", justify="right")
    pdn_tbl.add_column("自谐振 SRF (MHz)", justify="right")
    if pdn.capacitors:
        for cap in pdn.capacitors:
            pdn_tbl.add_row(
                cap.designator,
                cap.value_str,
                cap.package,
                f"{cap.esr_ohm * 1e3:.1f}",
                f"{cap.esl_nh:.2f}",
                f"{cap.srf_hz / 1e6:.2f}",
            )
    else:
        pdn_tbl.add_row("-", "该电源轨未发现对地去耦电容", "-", "-", "-", "-")
    console.print(pdn_tbl)

    if emi is not None:
        emi_tbl = Table(title=f"开关节点 EMI 频谱峰值 — {emi.node_name} ({len(emi.peaks)} 峰)")
        emi_tbl.add_column("频率", style="cyan", justify="right", no_wrap=True)
        emi_tbl.add_column("幅值 (dBµV)", justify="right", style="bold")
        emi_tbl.add_column("幅值 (mV)", justify="right")
        emi_tbl.add_column("分类")
        emi_tbl.add_column("高频振铃", no_wrap=True)
        if emi.peaks:
            for pk in emi.peaks[:8]:
                f_str = f"{pk.frequency_hz / 1e6:.2f} MHz" if pk.frequency_hz >= 1e6 else f"{pk.frequency_hz / 1e3:.1f} kHz"
                emi_tbl.add_row(
                    f_str,
                    f"{pk.amplitude_dbuv:.1f}",
                    f"{pk.amplitude_v * 1e3:.2f}",
                    pk.classification,
                    "[red]是[/red]" if pk.is_hf_ringing else "否",
                )
        else:
            emi_tbl.add_row("-", "-", "-", "未检出显著 EMI 峰值", "否")
        console.print(emi_tbl)
