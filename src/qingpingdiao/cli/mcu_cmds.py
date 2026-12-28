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
    simulate_mcu_closed_loop_control,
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


def mcu_control_cmd(
    mode: Annotated[
        str,
        typer.Option("--mode", help="控制律模式：pid、hysteretic 或 soft_start"),
    ] = "pid",
    vin: Annotated[
        float,
        typer.Option("--vin", help="Buck 功率级输入电压 (V)"),
    ] = 12.0,
    vtarget: Annotated[
        float,
        typer.Option("--vtarget", help="目标输出电压 (V)"),
    ] = 5.0,
    kp: Annotated[
        float,
        typer.Option("--kp", help="PID 比例增益 Kp"),
    ] = 0.35,
    ki: Annotated[
        float,
        typer.Option("--ki", help="PID 积分增益 Ki"),
    ] = 280.0,
    kd: Annotated[
        float,
        typer.Option("--kd", help="PID 微分增益 Kd"),
    ] = 0.00015,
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
    json_out: Annotated[
        Path | None,
        typer.Option("--json-out", help="可选输出结构化 JSON 结果路径"),
    ] = None,
) -> None:
    """运行真实 ngspice-47 的 MCU 闭环控制行为仿真（PID / 滞环 / 软启动）。"""
    mode_norm = mode.strip().lower()
    if mode_norm not in {"pid", "hysteretic", "soft_start"}:
        console.print(f"[red]不支持的 --mode 参数:[/red] {mode}（仅支持 pid、hysteretic 或 soft_start）")
        raise typer.Exit(code=1)

    try:
        res = simulate_mcu_closed_loop_control(
            mode=cast(ControlMode, mode_norm),
            v_in_v=vin,
            v_target_v=vtarget,
            kp=kp,
            ki=ki,
            kd=kd,
            hyst_v=hyst_v,
            soft_start_ms=soft_start_ms,
            load_step_a=load_step_a,
            load_step_ms=load_step_ms,
            t_stop_ms=t_stop_ms,
        )
    except (ValueError, RuntimeError) as exc:
        console.print(f"[red]MCU 闭环控制仿真失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    tbl = Table(title=f"MCU 闭环控制仿真 — {res.mode} ({res.v_in_v:g}V -> {res.v_target_v:g}V)")
    tbl.add_column("指标", style="cyan", no_wrap=True)
    tbl.add_column("实测结果")
    tbl.add_row("status", _status_badge(res.status))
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
    if json_out is not None:
        _write_json_out(json_out, asdict(res))
        tbl.add_row("JSON 输出", f"[green]{json_out.as_posix()}[/green]")
    console.print(tbl)


__all__ = ["mcu_control_cmd", "mcu_pin_cmd"]
