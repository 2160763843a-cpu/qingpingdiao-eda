"""MCU closed-loop control behavioral SPICE simulator (PID, hysteretic, soft-start).

Models MCU digital control laws directly inside real ``ngspice-47`` transient
simulations using smooth behavioral ``B`` sources coupled to an LC power stage
and dynamic load step, verifying overshoot, settling, load-step droop, and
inrush current without needing an instruction-set CPU emulator.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from qingpingdiao.spice.runner import NgspiceRunner

ControlMode = Literal["pid", "hysteretic", "soft_start"]
ControlStatus = Literal["PASS", "WARN", "FAIL"]


@dataclass(frozen=True)
class McuClosedLoopResult:
    """Measured real ngspice-47 closed-loop transient metrics for an MCU control law."""

    mode: ControlMode
    v_in_v: float
    v_target_v: float
    v_final_v: float
    steady_error_pct: float
    overshoot_pct: float
    undershoot_pct: float
    peak_inductor_current_a: float
    settling_time_ms: float | None
    oscillating: bool
    status: ControlStatus
    advice: list[str] = field(default_factory=list)
    time_ms: list[float] = field(default_factory=list)
    vout_v: list[float] = field(default_factory=list)


def _parse_wrdata(path: Path) -> tuple[list[float], list[float], list[float]]:
    """Parse ngspice ``wrdata`` rows: ``time v(vout) time i(vl_sense)``."""
    ts: list[float] = []
    vs: list[float] = []
    il: list[float] = []
    if not path.exists():
        return ts, vs, il
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        try:
            t_val = float(parts[0])
            v_val = float(parts[1])
            i_val = float(parts[3])
        except ValueError:
            continue
        ts.append(t_val)
        vs.append(v_val)
        il.append(i_val)
    return ts, vs, il


def _build_control_netlist(
    *,
    mode: ControlMode,
    v_in_v: float,
    v_target_v: float,
    l_uh: float,
    c_uf: float,
    r_esr_ohm: float,
    r_dcr_ohm: float,
    r_load_ohm: float,
    load_step_a: float,
    load_step_ms: float,
    kp: float,
    ki: float,
    kd: float,
    hyst_v: float,
    soft_start_ms: float,
    t_stop_ms: float,
    wrdata_path: Path,
) -> str:
    t_stop_s = t_stop_ms * 1e-3
    t_step_s = max(t_stop_s / 600.0, 1e-7)
    ss_s = max(soft_start_ms * 1e-3, 1e-6)
    l_h = l_uh * 1e-6
    c_f = c_uf * 1e-6

    lines = [
        f"* QingPingDiao MCU Closed-Loop Control ({mode})",
        f"VIN vin 0 DC {v_in_v:g}",
        f"VREF vref 0 PWL(0 0 {ss_s:g} {v_target_v:g} {t_stop_s:g} {v_target_v:g})",
    ]

    if mode == "pid":
        # Continuous-time averaged PID matching digital MCU control loop:
        # e = V(vref) - V(vout); integrator via B_int -> C_int=1uF (scale Ki*1e-6),
        # filtered derivative via RC high-pass (tau_d = 5 us) so ngspice stays smooth.
        lines.extend([
            "B_ERR err 0 V = V(vref) - V(vout)",
            f"B_INT 0 n_int I = {ki * 1e-6:g} * V(err)",
            "C_INT n_int 0 1u IC=0",
            "R_INT_LEAK n_int 0 1e7",
            "R_D err n_d 500",
            "C_D n_d 0 10n IC=0",
            # Duty smoothly bounded in [0.02, 0.95] via tanh
            (
                f"B_DUTY duty 0 V = 0.485 + 0.465 * tanh(("
                f"{kp:g}*V(err) + V(n_int) + {kd / 5e-6:g}*(V(err) - V(n_d)) - 0.485) / 0.465)"
            ),
            "B_SW sw 0 V = V(duty) * V(vin)",
        ])
    elif mode == "hysteretic":
        # Smooth hysteretic bang-bang controller with positive feedback latch
        half_h = max(hyst_v * 0.5, 1e-3)
        lines.extend([
            f"B_CMP n_cmp 0 V = 0.5 * (1 + tanh((V(vref) - V(vout) + {half_h:g}*(2*V(n_lat)-1)) / {half_h * 0.15:g}))",
            "R_LAT n_cmp n_lat 100",
            "C_LAT n_lat 0 10n IC=0",
            "B_SW sw 0 V = V(n_lat) * V(vin)",
        ])
    else:
        # Open-loop soft-start ramp to nominal duty = V_target / V_in
        d_nom = min(max(v_target_v / max(v_in_v, 0.1), 0.02), 0.95)
        lines.extend([
            f"V_DUTY duty 0 PWL(0 0 {ss_s:g} {d_nom:g} {t_stop_s:g} {d_nom:g})",
            "B_SW sw 0 V = V(duty) * V(vin)",
        ])

    # Power stage: sw -> V_L_SENSE -> L_BUCK + R_DCR -> vout -> (C_OUT + R_ESR) || R_LOAD || I_STEP
    lines.extend([
        "VL_SENSE sw n_l1 DC 0",
        f"L_BUCK n_l1 n_l2 {l_h:g} IC=0",
        f"R_DCR n_l2 vout {r_dcr_ohm:g}",
        f"R_ESR vout n_c {r_esr_ohm:g}",
        f"C_OUT n_c 0 {c_f:g} IC=0",
        f"R_LOAD vout 0 {r_load_ohm:g}",
    ])

    if load_step_a > 0 and 0 < load_step_ms < t_stop_ms:
        t_ls = load_step_ms * 1e-3
        lines.append(
            f"I_STEP vout 0 PULSE(0 {load_step_a:g} {t_ls:g} 5u 5u {t_stop_s:g} {t_stop_s * 2:g})"
        )

    wr_posix = wrdata_path.as_posix()
    lines.extend([
        f".tran {t_step_s:g} {t_stop_s:g} uic",
        ".control",
        "set wr_vecnames",
        "run",
        f"wrdata {wr_posix} v(vout) i(vl_sense)",
        ".endc",
        ".end",
        "",
    ])
    return "\n".join(lines)


def simulate_mcu_closed_loop_control(
    *,
    mode: ControlMode = "pid",
    v_in_v: float = 12.0,
    v_target_v: float = 5.0,
    l_uh: float = 47.0,
    c_uf: float = 100.0,
    r_esr_ohm: float = 0.05,
    r_dcr_ohm: float = 0.08,
    r_load_ohm: float = 5.0,
    load_step_a: float = 0.0,
    load_step_ms: float = 4.0,
    kp: float = 0.35,
    ki: float = 280.0,
    kd: float = 0.00015,
    hyst_v: float = 0.08,
    soft_start_ms: float = 1.0,
    t_stop_ms: float = 8.0,
    runner: NgspiceRunner | None = None,
) -> McuClosedLoopResult:
    """Run a real ngspice-47 transient of an MCU control law driving a Buck LC power stage."""
    if v_in_v <= 0 or v_target_v <= 0 or v_target_v >= v_in_v:
        raise ValueError("Require 0 < v_target_v < v_in_v for Buck closed-loop simulation.")
    ng = runner if runner is not None else NgspiceRunner()
    if not ng.ready or ng.executable is None:
        raise RuntimeError("ngspice binary not available; run `qpd setup-ngspice` first.")

    with tempfile.TemporaryDirectory(prefix="qpd_mcu_ctrl_") as td:
        td_path = Path(td)
        wr_path = td_path / "wave.dat"
        cir_path = td_path / "ctrl.cir"
        netlist = _build_control_netlist(
            mode=mode,
            v_in_v=v_in_v,
            v_target_v=v_target_v,
            l_uh=l_uh,
            c_uf=c_uf,
            r_esr_ohm=r_esr_ohm,
            r_dcr_ohm=r_dcr_ohm,
            r_load_ohm=r_load_ohm,
            load_step_a=load_step_a,
            load_step_ms=load_step_ms,
            kp=kp,
            ki=ki,
            kd=kd,
            hyst_v=hyst_v,
            soft_start_ms=soft_start_ms,
            t_stop_ms=t_stop_ms,
            wrdata_path=wr_path,
        )
        cir_path.write_text(netlist, encoding="utf-8")
        proc = subprocess.run(
            [str(ng.executable), "-b", str(cir_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25.0,
            check=False,
        )
        ts, vs, il = _parse_wrdata(wr_path)
        if not ts:
            err_tail = re.sub(r"\s+", " ", f"{proc.stdout} {proc.stderr}")[-400:]
            raise RuntimeError(f"ngspice closed-loop control simulation produced no data: {err_tail}")

    v_max = max(vs)
    i_peak = max(abs(x) for x in il)
    overshoot_pct = max(0.0, (v_max - v_target_v) / v_target_v * 100.0)

    # Steady-state window = last 20% of simulation
    n_tail = max(5, len(vs) // 5)
    tail_v = vs[-n_tail:]
    v_final = sum(tail_v) / len(tail_v)
    tail_pp = max(tail_v) - min(tail_v)
    steady_error_pct = abs(v_final - v_target_v) / v_target_v * 100.0

    # Undershoot after load step (if applied) or after settling
    undershoot_pct = 0.0
    if load_step_a > 0 and 0 < load_step_ms < t_stop_ms:
        t_ls_s = load_step_ms * 1e-3
        post_step = [v for t, v in zip(ts, vs) if t >= t_ls_s]
        if post_step:
            undershoot_pct = max(0.0, (v_target_v - min(post_step)) / v_target_v * 100.0)

    # Settling time (last time |v - v_target| > 3% before load step)
    pre_limit_s = (load_step_ms * 1e-3) if (load_step_a > 0 and load_step_ms < t_stop_ms) else ts[-1]
    band = 0.03 * v_target_v
    settling_ms: float | None = None
    pre_pairs = [(t, v) for t, v in zip(ts, vs) if t <= pre_limit_s]
    if pre_pairs:
        last_out = None
        for idx, (t, v) in enumerate(pre_pairs):
            if abs(v - v_target_v) > band:
                last_out = idx
        if last_out is None:
            settling_ms = 0.0
        elif last_out < len(pre_pairs) - 1:
            settling_ms = round(pre_pairs[last_out + 1][0] * 1e3, 3)

    # Oscillation detection in tail (for PID / soft_start; hysteretic intentionally ripples ~hyst_v)
    ripple_thresh = max(hyst_v * 2.5, 0.05 * v_target_v) if mode == "hysteretic" else 0.04 * v_target_v
    oscillating = tail_pp > ripple_thresh

    advice: list[str] = []
    status: ControlStatus = "PASS"
    if oscillating:
        status = "FAIL"
        advice.append(
            f"输出末端持续震荡（峰峰值 {tail_pp * 1e3:.1f} mV），环路相位裕度不足；建议降低 Kp/Ki 或增大微分阻尼 Kd。"
        )
    if overshoot_pct > 15.0:
        status = "FAIL"
        advice.append(
            f"启动/阶跃过冲达 {overshoot_pct:.1f}%（峰值 {v_max:.2f} V > 目标 {v_target_v:.2f} V），建议延长软启动时间或降低积分增益 Ki。"
        )
    elif overshoot_pct > 5.0 and status == "PASS":
        status = "WARN"
        advice.append(
            f"存在轻微过冲（{overshoot_pct:.1f}%），可适当增大 Kd 或延长 soft_start_ms 进一步平滑。"
        )
    if steady_error_pct > 5.0:
        status = "FAIL" if status != "FAIL" else status
        advice.append(
            f"稳态误差 {steady_error_pct:.1f}%（终值 {v_final:.3f} V vs 目标 {v_target_v:.2f} V），建议检查占空比上限或适当提高积分增益 Ki。"
        )
    elif steady_error_pct > 2.0 and status == "PASS":
        status = "WARN"
        advice.append(f"稳态误差 {steady_error_pct:.1f}% 略偏大，可微调 PID 积分项消除静差。")

    if undershoot_pct > 8.0 and status != "FAIL":
        status = "WARN"
        advice.append(f"负载阶跃跌落 {undershoot_pct:.1f}%，建议增大输出电容 C_out 或提高环路带宽 Kp。")

    if not advice:
        advice.append(
            f"闭环响应平稳（过冲 {overshoot_pct:.1f}%，稳态误差 {steady_error_pct:.2f}%，电感峰值电流 {i_peak:.2f} A）。"
        )

    # Downsample waveform to <=200 points for compact serialization
    stride = max(1, len(ts) // 200)
    return McuClosedLoopResult(
        mode=mode,
        v_in_v=v_in_v,
        v_target_v=v_target_v,
        v_final_v=round(v_final, 4),
        steady_error_pct=round(steady_error_pct, 3),
        overshoot_pct=round(overshoot_pct, 3),
        undershoot_pct=round(undershoot_pct, 3),
        peak_inductor_current_a=round(i_peak, 4),
        settling_time_ms=settling_ms,
        oscillating=oscillating,
        status=status,
        advice=advice,
        time_ms=[round(t * 1e3, 4) for t in ts[::stride]],
        vout_v=[round(v, 4) for v in vs[::stride]],
    )


__all__ = ["ControlMode", "ControlStatus", "McuClosedLoopResult", "simulate_mcu_closed_loop_control"]
