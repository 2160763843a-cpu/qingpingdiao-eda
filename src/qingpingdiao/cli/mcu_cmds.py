"""MCU pin-level (ADC/GPIO) and closed-loop control (PID/hysteretic/soft-start) CLI commands."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.table import Table

from qingpingdiao.analysis.embedded import (
    simulate_mcu_adc_pin_interface,
    simulate_mcu_back_powering,
    simulate_mcu_gpio_drive,
)
from qingpingdiao.analysis.mcu_control import (
    ControlMode,
    McuLoopStabilityResult,
    McuPidTuneResult,
    autotune_mcu_pid,
    render_pid_c_header,
    simulate_mcu_closed_loop_control,
    simulate_mcu_control_bode,
    simulate_mcu_foc_current_loop,
)
from qingpingdiao.analysis.power_stage_extract import (
    ExtractedPowerStage,
    extract_power_stage_from_project,
)
from qingpingdiao.cli.common import console
from qingpingdiao.eda.models import SchematicComponent
from qingpingdiao.spice.mcu_pins import McuElectricalProfile, infer_mcu_profile

_STATUS_COLOR = {
    "PASS": "green",
    "WARN": "yellow",
    "FAIL": "red",
}


def _status_badge(status: str) -> str:
    color = _STATUS_COLOR.get(status, "white")
    return f"[{color}]{status}[/{color}]"


def _resolve_mcu_profile(mcu: str) -> McuElectricalProfile:
    dummy = SchematicComponent(id="U_MCU", designator="U_MCU", value=mcu)
    profile = infer_mcu_profile(dummy)
    if profile is not None:
        return profile
    return McuElectricalProfile(family=mcu.strip() or "STM32", vdd_v=3.3)


def _write_json_out(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def mcu_pin_cmd(
    mode: Annotated[
        str,
        typer.Option("--mode", help="仿真模式：adc（ADC ESD/采样建立）、gpio（推挽驱动）或 backpower（上电时序与寄生反灌）"),
    ] = "adc",
    mcu: Annotated[
        str,
        typer.Option("--mcu", help="MCU 型号或家族（如 STM32F103、CW32F030、STC8G）"),
    ] = "STM32",
    v_source: Annotated[
        float,
        typer.Option("--v-source", help="ADC 信号源电压 (V)"),
    ] = 3.3,
    r_source: Annotated[
        float,
        typer.Option("--r-source", help="ADC 信号源内阻 (Ohm)"),
    ] = 1000.0,
    c_ext_pf: Annotated[
        float,
        typer.Option("--c-ext-pf", help="ADC 引脚外部并联电容 (pF)"),
    ] = 0.0,
    r_load: Annotated[
        float,
        typer.Option("--r-load", help="GPIO 负载电阻 (Ohm)"),
    ] = 1000.0,
    c_load_pf: Annotated[
        float,
        typer.Option("--c-load-pf", help="GPIO 负载电容 (pF)"),
    ] = 100.0,
    freq: Annotated[
        float,
        typer.Option("--freq", help="GPIO 推挽切换频率 (Hz)"),
    ] = 20000.0,
    t_ext_on_ms: Annotated[
        float,
        typer.Option("--t-ext-on-ms", help="backpower 模式：外设电源上电时刻 (ms)"),
    ] = 0.5,
    t_mcu_on_ms: Annotated[
        float,
        typer.Option("--t-mcu-on-ms", help="backpower 模式：MCU VDD 上电时刻 (ms)"),
    ] = 4.0,
    json_out: Annotated[
        Path | None,
        typer.Option("--json-out", help="可选输出结构化 JSON 结果路径"),
    ] = None,
) -> None:
    """运行真实 ngspice-47 的 MCU 引脚级仿真（ADC 钳位/建立、GPIO 驱动或上电寄生反灌）。"""
    mode_norm = mode.strip().lower()
    if mode_norm not in {"adc", "gpio", "backpower"}:
        console.print(f"[red]不支持的 --mode 参数:[/red] {mode}（仅支持 adc、gpio 或 backpower）")
        raise typer.Exit(code=1)

    profile = _resolve_mcu_profile(mcu)

    if mode_norm == "backpower":
        try:
            bp_res = simulate_mcu_back_powering(
                v_ext_v=v_source,
                r_series_ohm=r_source,
                profile=profile,
                t_ext_on_ms=t_ext_on_ms,
                t_mcu_on_ms=t_mcu_on_ms,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]MCU 上电寄生反灌仿真失败:[/red] {exc}")
            raise typer.Exit(code=1) from exc

        tbl = Table(title=f"MCU 上电时序与 IO 寄生反灌仿真 — {bp_res.mcu_family} ({bp_res.vdd_target_v:g}V)")
        tbl.add_column("指标", style="cyan", no_wrap=True)
        tbl.add_column("实测结果")
        tbl.add_row("评估状态", _status_badge(bp_res.status))
        tbl.add_row("外设 / MCU 时序", f"外设 {bp_res.v_ext_v:g}V @ {bp_res.t_ext_on_ms:g}ms → MCU {bp_res.vdd_target_v:g}V @ {bp_res.t_mcu_on_ms:g}ms")
        tbl.add_row("信号线串联阻抗", f"{bp_res.r_series_ohm:g} Ω")
        tbl.add_row("反灌峰值电流", f"{bp_res.peak_backpower_ma:.3f} mA")
        tbl.add_row("未上电 VDD 幽灵电压", f"{bp_res.vdd_ghost_peak_v:.3f} V")
        tbl.add_row("工程建议", bp_res.advice)
        if json_out is not None:
            payload_bp: dict[str, object] = {"mode": "backpower", **asdict(bp_res)}
            _write_json_out(json_out, payload_bp)
            tbl.add_row("JSON 输出", f"[green]{json_out.as_posix()}[/green]")
        console.print(tbl)
        return

    if mode_norm == "adc":
        try:
            adc_res = simulate_mcu_adc_pin_interface(
                v_source_v=v_source,
                r_source_ohm=r_source,
                profile=profile,
                c_ext_pf=c_ext_pf,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]MCU ADC 引脚仿真失败:[/red] {exc}")
            raise typer.Exit(code=1) from exc

        tbl = Table(title=f"MCU ADC 引脚接口仿真 — {adc_res.mcu_family} ({adc_res.vdd_v:g}V)")
        tbl.add_column("指标", style="cyan", no_wrap=True)
        tbl.add_column("实测结果")
        tbl.add_row("评估状态", _status_badge(adc_res.status))
        tbl.add_row("MCU 家族 / VDD", f"{adc_res.mcu_family} / {adc_res.vdd_v:g} V")
        tbl.add_row("信号源", f"{adc_res.v_source_v:g} V, R_src={adc_res.r_source_ohm:g} Ω, C_ext={adc_res.c_ext_pf:g} pF")
        tbl.add_row("引脚稳态电压 V_pin", f"{adc_res.v_pin_v:.4f} V")
        tbl.add_row("采样电容终值 V_sh", f"{adc_res.v_sh_end_v:.4f} V (t_sample={adc_res.sample_time_us:g} us)")
        tbl.add_row("ESD 钳位电流", f"{adc_res.clamp_current_ma:.4f} mA")
        tbl.add_row("SAR 建立误差", f"{adc_res.settling_error_pct:.4f}%")
        tbl.add_row("工程建议", adc_res.advice)
        if json_out is not None:
            payload: dict[str, object] = {"mode": "adc", **asdict(adc_res)}
            _write_json_out(json_out, payload)
            tbl.add_row("JSON 输出", f"[green]{json_out.as_posix()}[/green]")
        console.print(tbl)
        return

    try:
        gpio_res = simulate_mcu_gpio_drive(
            r_load_ohm=r_load,
            c_load_pf=c_load_pf,
            profile=profile,
            freq_hz=freq,
        )
    except (ValueError, RuntimeError) as exc:
        console.print(f"[red]MCU GPIO 驱动仿真失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    tbl = Table(title=f"MCU GPIO 推挽驱动仿真 — {gpio_res.mcu_family} ({gpio_res.vdd_v:g}V)")
    tbl.add_column("指标", style="cyan", no_wrap=True)
    tbl.add_column("实测结果")
    tbl.add_row("评估状态", _status_badge(gpio_res.status))
    tbl.add_row("MCU 家族 / VDD", f"{gpio_res.mcu_family} / {gpio_res.vdd_v:g} V")
    tbl.add_row("GPIO 内阻 R_out", f"{gpio_res.r_out_ohm:g} Ω")
    tbl.add_row(
        "负载条件",
        f"R_load={gpio_res.r_load_ohm:g} Ω, C_load={gpio_res.c_load_pf:g} pF, f={freq:g} Hz",
    )
    tbl.add_row("实测高电平 V_high", f"{gpio_res.v_high_actual_v:.4f} V")
    tbl.add_row("峰值输出电流 I_peak", f"{gpio_res.i_peak_ma:.3f} mA")
    tbl.add_row("10%-90% 上升时间", f"{gpio_res.rise_time_ns:.2f} ns")
    tbl.add_row("工程建议", gpio_res.advice)
    if json_out is not None:
        payload = {"mode": "gpio", "freq_hz": freq, **asdict(gpio_res)}
        _write_json_out(json_out, payload)
        tbl.add_row("JSON 输出", f"[green]{json_out.as_posix()}[/green]")
    console.print(tbl)


def _print_extracted_stage(stage: ExtractedPowerStage) -> None:
    tbl = Table(title=f"从工程提取功率级参数 — {stage.project_name}")
    tbl.add_column("参数", style="cyan", no_wrap=True)
    tbl.add_column("提取结果")
    tbl.add_row("detected", "[green]True[/green]" if stage.detected else "[yellow]False (fallback)[/yellow]")
    tbl.add_row("stage_kind", stage.stage_kind)
    tbl.add_row("v_in / v_target", f"{stage.v_in_v:g} V -> {stage.v_target_v:g} V")
    ind_tag = f" ({stage.inductor_designator})" if stage.inductor_designator else ""
    cap_tag = f" ({stage.capacitor_designator})" if stage.capacitor_designator else ""
    tbl.add_row("L / C", f"{stage.l_uh:g} uH{ind_tag} / {stage.c_uf:g} uF{cap_tag}")
    tbl.add_row("R_dcr / R_esr", f"{stage.r_dcr_ohm:g} Ω / {stage.r_esr_ohm:g} Ω")
    if stage.r_shunt_ohm is not None or stage.csa_gain is not None:
        shunt_tag = f" ({stage.shunt_designator})" if stage.shunt_designator else ""
        r_sh_str = f"{stage.r_shunt_ohm * 1e3:g} mΩ{shunt_tag}" if stage.r_shunt_ohm is not None else "N/A"
        csa_str = f"{stage.csa_gain:g}x" if stage.csa_gain is not None else "N/A"
        tbl.add_row("R_shunt / CSA Gain", f"{r_sh_str} / {csa_str}")
    if stage.notes:
        tbl.add_row("说明", "\n".join(stage.notes))
    console.print(tbl)


def _print_bode_table(bode: McuLoopStabilityResult) -> None:
    tbl = Table(title=f"MCU 数字闭环开环 Bode 稳定性分析 (f_ctrl={bode.f_ctrl_hz:g} Hz)")
    tbl.add_column("指标", style="cyan", no_wrap=True)
    tbl.add_column("实测结果")
    tbl.add_row("status", _status_badge(bode.status))
    tbl.add_row("dc_gain_db", f"{bode.dc_gain_db:.2f} dB")
    tbl.add_row(
        "crossover_hz",
        f"{bode.crossover_hz:.2f} Hz" if bode.crossover_hz is not None else "未穿越 0 dB",
    )
    tbl.add_row(
        "phase_margin_deg",
        f"{bode.phase_margin_deg:.2f}°" if bode.phase_margin_deg is not None else "N/A",
    )
    tbl.add_row(
        "gain_margin_db",
        f"{bode.gain_margin_db:.2f} dB" if bode.gain_margin_db is not None else "∞ (无 -180° 穿越)",
    )
    if bode.advice:
        tbl.add_row("advice", "\n".join(bode.advice))
    console.print(tbl)


def mcu_control_cmd(
    mode: Annotated[
        str,
        typer.Option("--mode", help="控制律模式：pid、hysteretic、soft_start 或 foc_current"),
    ] = "pid",
    project: Annotated[
        Path | None,
        typer.Option("--project", help="可选 JLCEDA .epro2/.eprj3/.esch2 工程路径，自动提取 Buck/FOC 功率级参数"),
    ] = None,
    vin: Annotated[
        float | None,
        typer.Option("--vin", help="功率级输入/母线电压 (V；默认 Buck=12V、FOC=24V，传入 --project 时自动提取)"),
    ] = None,
    vtarget: Annotated[
        float | None,
        typer.Option("--vtarget", help="Buck 目标输出电压 (V；默认 5V，传入 --project 时自动提取)"),
    ] = None,
    kp: Annotated[
        float,
        typer.Option("--kp", help="PID 比例增益 Kp"),
    ] = 0.025,
    ki: Annotated[
        float,
        typer.Option("--ki", help="PID 积分增益 Ki"),
    ] = 180.0,
    kd: Annotated[
        float,
        typer.Option("--kd", help="PID 微分增益 Kd"),
    ] = 0.0000025,
    hyst_v: Annotated[
        float,
        typer.Option("--hyst-v", help="滞环控制回差窗口 (V)"),
    ] = 0.08,
    soft_start_ms: Annotated[
        float,
        typer.Option("--soft-start-ms", help="软启动斜坡时间 (ms)"),
    ] = 1.0,
    load_step_a: Annotated[
        float,
        typer.Option("--load-step-a", help="动态负载阶跃电流幅值 (A，0 表示不施加)"),
    ] = 0.0,
    load_step_ms: Annotated[
        float,
        typer.Option("--load-step-ms", help="动态负载阶跃触发时刻 (ms)"),
    ] = 4.0,
    t_stop_ms: Annotated[
        float,
        typer.Option("--t-stop-ms", help="瞬态仿真总时长 (ms)"),
    ] = 8.0,
    f_ctrl_hz: Annotated[
        float,
        typer.Option("--f-ctrl-hz", help="数字控制环更新频率 (Hz，默认 50000)"),
    ] = 50_000.0,
    pwm_bits: Annotated[
        int,
        typer.Option("--pwm-bits", help="MCU PWM 定时器分辨率 (bit，默认 12)"),
    ] = 12,
    anti_windup: Annotated[
        bool,
        typer.Option("--anti-windup/--no-anti-windup", help="是否启用条件积分抗饱和 (Anti-Windup)"),
    ] = True,
    auto_tune: Annotated[
        bool,
        typer.Option("--auto-tune", help="自动整定数字 PID 参数并进行 Bode 稳定性复核"),
    ] = False,
    bode: Annotated[
        bool,
        typer.Option("--bode", help="运行真实 ngspice .ac 开环 Bode 扫频（PM/GM/fc）"),
    ] = False,
    export_header: Annotated[
        Path | None,
        typer.Option("--export-header", help="导出可直接编译的 C99 固件控制头文件 (.h)"),
    ] = None,
    i_target_a: Annotated[
        float,
        typer.Option("--i-target-a", help="foc_current 模式：目标相电流阶跃 (A)"),
    ] = 20.0,
    r_shunt_ohm: Annotated[
        float | None,
        typer.Option("--r-shunt-ohm", help="foc_current 模式：采样电阻阻值 (Ohm，默认 0.005)"),
    ] = None,
    csa_gain: Annotated[
        float | None,
        typer.Option("--csa-gain", help="foc_current 模式：电流采样运放增益 (默认 20.0)"),
    ] = None,
    vref: Annotated[
        float | None,
        typer.Option("--vref", help="foc_current 模式：双向电流采样中点偏置电压 (V；传入 --project 时自动检测 VREF，否则默认 0.0)"),
    ] = None,
    json_out: Annotated[
        Path | None,
        typer.Option("--json-out", help="可选输出结构化 JSON 结果路径"),
    ] = None,
) -> None:
    """运行真实 ngspice-47 的 MCU 闭环控制仿真（数字 PID / 滞环 / 软启动 / Bode / 自动整定 / FOC 电流环）。"""
    mode_norm = mode.strip().lower()
    if mode_norm not in {"pid", "hysteretic", "soft_start", "foc_current"}:
        console.print(
            f"[red]不支持的 --mode 参数:[/red] {mode}（仅支持 pid、hysteretic、soft_start 或 foc_current）"
        )
        raise typer.Exit(code=1)

    stage: ExtractedPowerStage | None = None
    if project is not None:
        try:
            stage = extract_power_stage_from_project(project)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            console.print(f"[red]从工程提取功率级参数失败:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        _print_extracted_stage(stage)

    effective_f_ctrl_hz = f_ctrl_hz

    if mode_norm == "foc_current":
        eff_v_bus = vin if vin is not None else (stage.v_in_v if stage and stage.detected else 24.0)
        eff_r_shunt = (
            r_shunt_ohm
            if r_shunt_ohm is not None
            else (stage.r_shunt_ohm if stage and stage.r_shunt_ohm is not None else 0.005)
        )
        eff_csa_gain = (
            csa_gain
            if csa_gain is not None
            else (stage.csa_gain if stage and stage.csa_gain is not None else 20.0)
        )
        eff_v_ref = (
            vref
            if vref is not None
            else (stage.v_ref_v if stage and stage.v_ref_v is not None else 0.0)
        )
        try:
            foc_res = simulate_mcu_foc_current_loop(
                v_bus_v=eff_v_bus,
                r_shunt_ohm=eff_r_shunt,
                csa_gain=eff_csa_gain,
                v_ref_v=eff_v_ref,
                i_target_a=i_target_a,
                f_ctrl_hz=effective_f_ctrl_hz,
                t_stop_ms=t_stop_ms if t_stop_ms != 8.0 else 4.0,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]MCU FOC 电流环仿真失败:[/red] {exc}")
            raise typer.Exit(code=1) from exc

        header_path_str: str | None = None
        if export_header is not None:
            export_header.parent.mkdir(parents=True, exist_ok=True)
            export_header.write_text(foc_res.c_header, encoding="utf-8")
            header_path_str = export_header.as_posix()

        tbl = Table(title=f"MCU FOC 电流环仿真 — {foc_res.v_bus_v:g}V Bus / {foc_res.i_target_a:g}A")
        tbl.add_column("指标", style="cyan", no_wrap=True)
        tbl.add_column("实测结果")
        tbl.add_row("status", _status_badge(foc_res.status))
        tbl.add_row("f_ctrl_hz", f"{foc_res.f_ctrl_hz:g} Hz")
        tbl.add_row("kp_i / ki_i", f"{foc_res.kp_i:g} / {foc_res.ki_i:g}")
        tbl.add_row("R_shunt / CSA", f"{foc_res.r_shunt_ohm * 1e3:g} mΩ / {foc_res.csa_gain:g}x")
        tbl.add_row("i_final_a", f"{foc_res.i_final_a:.4f} A (target {foc_res.i_target_a:g} A)")
        tbl.add_row("steady_error_pct", f"{foc_res.steady_error_pct:.3f}%")
        tbl.add_row("overshoot_pct", f"{foc_res.overshoot_pct:.3f}%")
        tbl.add_row(
            "settling_time_ms",
            f"{foc_res.settling_time_ms:.3f} ms" if foc_res.settling_time_ms is not None else "未建立",
        )
        tbl.add_row("v_sense_final_v", f"{foc_res.v_sense_final_v:.4f} V")
        tbl.add_row(
            "adc_saturated",
            "[red]True[/red]" if foc_res.adc_saturated else "[green]False[/green]",
        )
        tbl.add_row("advice", "\n".join(foc_res.advice))
        if header_path_str is not None:
            tbl.add_row("C99 Header", f"[green]{header_path_str}[/green]")
        if json_out is not None:
            payload_foc: dict[str, object] = {"mode": "foc_current", **asdict(foc_res)}
            if stage is not None:
                payload_foc["extracted_stage"] = asdict(stage)
            if header_path_str is not None:
                payload_foc["header_path"] = header_path_str
            _write_json_out(json_out, payload_foc)
            tbl.add_row("JSON 输出", f"[green]{json_out.as_posix()}[/green]")
        console.print(tbl)
        return

    eff_vin = vin if vin is not None else (stage.v_in_v if stage and stage.detected else 12.0)
    eff_vtarget = vtarget if vtarget is not None else (stage.v_target_v if stage and stage.detected else 5.0)
    eff_l_uh = stage.l_uh if stage and stage.detected else 47.0
    eff_c_uf = stage.c_uf if stage and stage.detected else 100.0
    eff_r_esr = stage.r_esr_ohm if stage and stage.detected else 0.05
    eff_r_dcr = stage.r_dcr_ohm if stage and stage.detected else 0.08

    tune_res: McuPidTuneResult | None = None
    bode_res: McuLoopStabilityResult | None = None
    header_path_str = None

    try:
        if auto_tune:
            tune_res = autotune_mcu_pid(
                v_in_v=eff_vin,
                v_target_v=eff_vtarget,
                l_uh=eff_l_uh,
                c_uf=eff_c_uf,
                r_esr_ohm=eff_r_esr,
                r_dcr_ohm=eff_r_dcr,
                load_step_a=load_step_a,
                load_step_ms=load_step_ms,
                f_ctrl_hz=effective_f_ctrl_hz,
                pwm_bits=pwm_bits,
                soft_start_ms=soft_start_ms,
                t_stop_ms=t_stop_ms,
                export_header_path=export_header,
            )
            res = tune_res.sim_result
            bode_res = tune_res.bode_result
            header_path_str = (
                Path(tune_res.header_path).as_posix() if tune_res.header_path else None
            )
        else:
            res = simulate_mcu_closed_loop_control(
                mode=cast(ControlMode, mode_norm),
                v_in_v=eff_vin,
                v_target_v=eff_vtarget,
                l_uh=eff_l_uh,
                c_uf=eff_c_uf,
                r_esr_ohm=eff_r_esr,
                r_dcr_ohm=eff_r_dcr,
                kp=kp,
                ki=ki,
                kd=kd,
                hyst_v=hyst_v,
                soft_start_ms=soft_start_ms,
                load_step_a=load_step_a,
                load_step_ms=load_step_ms,
                t_stop_ms=t_stop_ms,
                f_ctrl_hz=effective_f_ctrl_hz,
                pwm_bits=pwm_bits,
                anti_windup=anti_windup,
            )
            if bode:
                bode_res = simulate_mcu_control_bode(
                    v_in_v=eff_vin,
                    l_uh=eff_l_uh,
                    c_uf=eff_c_uf,
                    r_esr_ohm=eff_r_esr,
                    r_dcr_ohm=eff_r_dcr,
                    kp=kp,
                    ki=ki,
                    kd=kd,
                    f_ctrl_hz=effective_f_ctrl_hz,
                )
            if export_header is not None:
                c_hdr = render_pid_c_header(
                    kp=kp,
                    ki=ki,
                    kd=kd,
                    f_ctrl_hz=effective_f_ctrl_hz,
                    pwm_bits=pwm_bits,
                    v_target_v=eff_vtarget,
                )
                export_header.parent.mkdir(parents=True, exist_ok=True)
                export_header.write_text(c_hdr, encoding="utf-8")
                header_path_str = export_header.as_posix()
    except (ValueError, RuntimeError) as exc:
        console.print(f"[red]MCU 闭环控制仿真失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    tbl = Table(title=f"MCU 闭环控制仿真 — {res.mode} ({res.v_in_v:g}V -> {res.v_target_v:g}V)")
    tbl.add_column("指标", style="cyan", no_wrap=True)
    tbl.add_column("实测结果")
    tbl.add_row("status", _status_badge(res.status))
    tbl.add_row(
        "digital_cfg",
        f"f_ctrl={res.f_ctrl_hz:g} Hz, PWM={res.pwm_bits}-bit, anti_windup={res.anti_windup}",
    )
    if tune_res is not None:
        tbl.add_row(
            "auto_tuned_pid",
            f"Kp={tune_res.kp:g}, Ki={tune_res.ki:g}, Kd={tune_res.kd:g}",
        )
        tbl.add_row(
            "tustin_coeffs",
            f"b0={tune_res.b0:.6g}, b1={tune_res.b1:.6g}, b2={tune_res.b2:.6g}",
        )
    tbl.add_row("v_final", f"{res.v_final_v:.4f} V")
    tbl.add_row("steady_error_pct", f"{res.steady_error_pct:.3f}%")
    tbl.add_row("overshoot_pct", f"{res.overshoot_pct:.3f}%")
    tbl.add_row("undershoot_pct", f"{res.undershoot_pct:.3f}%")
    tbl.add_row("peak_inductor_current_a", f"{res.peak_inductor_current_a:.4f} A")
    tbl.add_row(
        "settling_time_ms",
        f"{res.settling_time_ms:.3f} ms" if res.settling_time_ms is not None else "未建立",
    )
    tbl.add_row("oscillating", "[red]True[/red]" if res.oscillating else "[green]False[/green]")
    tbl.add_row("advice", "\n".join(res.advice))
    if header_path_str is not None:
        tbl.add_row("C99 Header", f"[green]{header_path_str}[/green]")
    if json_out is not None:
        payload_ctrl: dict[str, object] = {**asdict(res)}
        if stage is not None:
            payload_ctrl["extracted_stage"] = asdict(stage)
        if bode_res is not None:
            payload_ctrl["bode"] = asdict(bode_res)
        if tune_res is not None:
            payload_ctrl["auto_tune"] = {
                "kp": tune_res.kp,
                "ki": tune_res.ki,
                "kd": tune_res.kd,
                "f_ctrl_hz": tune_res.f_ctrl_hz,
                "pwm_bits": tune_res.pwm_bits,
                "b0": tune_res.b0,
                "b1": tune_res.b1,
                "b2": tune_res.b2,
                "u_min": tune_res.u_min,
                "u_max": tune_res.u_max,
                "header_path": header_path_str,
            }
        if header_path_str is not None:
            payload_ctrl["header_path"] = header_path_str
        _write_json_out(json_out, payload_ctrl)
        tbl.add_row("JSON 输出", f"[green]{json_out.as_posix()}[/green]")
    console.print(tbl)

    if bode_res is not None:
        _print_bode_table(bode_res)


__all__ = ["mcu_control_cmd", "mcu_pin_cmd"]
