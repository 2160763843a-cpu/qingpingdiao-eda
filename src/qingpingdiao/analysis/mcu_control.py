"""MCU closed-loop control behavioral SPICE simulator (PID, Bode, auto-tune, FOC).

Models MCU digital control laws directly inside real ``ngspice-47`` transient
and AC simulations using smooth behavioral ``B`` sources, lossless transmission
line 1-cycle digital transport delay, Padé all-pass phase-delay networks, and
anti-windup integrators coupled to Buck LC or PMSM RL power stages.
"""
from __future__ import annotations

import math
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
    f_ctrl_hz: float = 50_000.0
    pwm_bits: int = 12
    anti_windup: bool = True


@dataclass(frozen=True)
class McuLoopStabilityResult:
    """Frequency-domain open-loop stability metrics from real ngspice-47 ``.ac`` sweep."""

    f_ctrl_hz: float
    crossover_hz: float | None
    phase_margin_deg: float | None
    gain_margin_db: float | None
    dc_gain_db: float
    status: ControlStatus
    advice: list[str] = field(default_factory=list)
    ok: bool = True


@dataclass(frozen=True)
class McuPidTuneResult:
    """Auto-tuned digital PID parameters, verification metrics, and C99 firmware header."""

    kp: float
    ki: float
    kd: float
    f_ctrl_hz: float
    pwm_bits: int
    b0: float
    b1: float
    b2: float
    u_min: float
    u_max: float
    sim_result: McuClosedLoopResult
    bode_result: McuLoopStabilityResult
    c_header: str
    header_path: str | None = None


@dataclass(frozen=True)
class McuFocCurrentLoopResult:
    """Measured real ngspice-47 transient metrics for an STM32G4 FOC digital PI current loop."""

    v_bus_v: float
    r_phase_ohm: float
    l_phase_uh: float
    r_shunt_ohm: float
    csa_gain: float
    i_target_a: float
    f_ctrl_hz: float
    kp_i: float
    ki_i: float
    i_final_a: float
    steady_error_pct: float
    overshoot_pct: float
    settling_time_ms: float | None
    v_sense_final_v: float
    adc_saturated: bool
    status: ControlStatus
    advice: list[str] = field(default_factory=list)
    c_header: str = ""
    v_ref_v: float = 0.0


def _parse_wrdata(path: Path) -> tuple[list[float], list[float], list[float]]:
    """Parse ngspice ``wrdata`` rows: ``time sig1 time sig2``."""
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


def _parse_ac_wrdata(path: Path) -> tuple[list[float], list[float], list[float]]:
    """Parse ngspice ``.ac`` ``wrdata`` rows: ``freq real(v) imag(v)``."""
    freqs: list[float] = []
    reals: list[float] = []
    imags: list[float] = []
    if not path.exists():
        return freqs, reals, imags
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            f_val = float(parts[0])
            re_val = float(parts[1])
            im_val = float(parts[2])
        except ValueError:
            continue
        freqs.append(f_val)
        reals.append(re_val)
        imags.append(im_val)
    return freqs, reals, imags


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
    f_ctrl_hz: float,
    pwm_bits: int,
    anti_windup: bool,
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
        ts_s = 1.0 / max(f_ctrl_hz, 500.0)
        # 1-cycle digital compute delay + 0.5-cycle ZOH transport delay = 1.5 * Ts
        t_delay_s = 1.5 * ts_s
        # Digital derivative filter time constant cannot be faster than 1 control period Ts
        tau_d = max(5e-6, ts_s)
        c_d = tau_d / 500.0
        q_step = 1.0 / max(2**pwm_bits, 16)
        q_amp = q_step / (2.0 * math.pi)
        q_omega = (2.0 * math.pi) / q_step

        # True digital PID with 1.5-cycle compute+ZOH transport delay, smooth PWM
        # quantization across all timer resolutions, and optional conditional anti-windup.
        lines.extend([
            "B_ERR err 0 V = V(vref) - V(vout)",
            "R_D err n_d 500",
            f"C_D n_d 0 {c_d:g} IC=0",
            (
                f"B_UNSAT u_unsat 0 V = {kp:g}*V(err) + V(n_int) "
                f"+ {kd / tau_d:g}*(V(err) - V(n_d))"
            ),
        ])
        if anti_windup:
            # Smooth conditional integration clamping: freeze integrator when
            # (u_unsat > 0.95 and err > 0) or (u_unsat < 0.02 and err < 0).
            lines.append(
                f"B_INT 0 n_int I = {ki * 1e-6:g} * V(err) * ("
                "1 - 0.5*(1 + tanh((V(u_unsat) - 0.95)/0.01)) * 0.5*(1 + tanh(V(err)/0.005)) "
                "- 0.5*(1 + tanh((0.02 - V(u_unsat))/0.01)) * 0.5*(1 + tanh(-V(err)/0.005)))"
            )
        else:
            lines.append(f"B_INT 0 n_int I = {ki * 1e-6:g} * V(err)")

        lines.extend([
            "C_INT n_int 0 1u IC=0",
            "R_INT_LEAK n_int 0 1e7",
            # Smooth duty clamp in [0.02, 0.95] via tanh
            "B_DUTY_RAW duty_raw 0 V = 0.485 + 0.465 * tanh((V(u_unsat) - 0.485) / 0.465)",
            # Exact 1.5-cycle digital compute + ZOH transport delay via matched lossless T-line
            f"T_DELAY duty_raw 0 duty_del 0 Z0=1k TD={t_delay_s:g}",
            "R_TD_IN duty_raw 0 1Meg",
            "R_TD_OUT duty_del 0 1k",
            # C-infinity smooth PWM quantization staircase (exact on average & LSB ripple)
            f"B_DUTY_Q duty_q 0 V = V(duty_del) - {q_amp:g} * sin({q_omega:g} * V(duty_del))",
            "B_SW sw 0 V = V(duty_q) * V(vin)",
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
    kp: float = 0.025,
    ki: float = 180.0,
    kd: float = 0.0000025,
    hyst_v: float = 0.08,
    soft_start_ms: float = 1.0,
    t_stop_ms: float = 8.0,
    f_ctrl_hz: float = 50_000.0,
    pwm_bits: int = 12,
    anti_windup: bool = True,
    runner: NgspiceRunner | None = None,
) -> McuClosedLoopResult:
    """Run a real ngspice-47 transient of an MCU control law driving a Buck LC power stage."""
    if v_in_v <= 0 or v_target_v <= 0 or v_target_v >= v_in_v:
        raise ValueError("Require 0 < v_target_v < v_in_v for Buck closed-loop simulation.")
    if l_uh <= 0 or c_uf <= 0 or r_load_ohm <= 0 or t_stop_ms <= 0:
        raise ValueError("l_uh, c_uf, r_load_ohm, and t_stop_ms must be positive.")
    if r_esr_ohm < 0 or r_dcr_ohm < 0:
        raise ValueError("r_esr_ohm and r_dcr_ohm must be non-negative.")
    if f_ctrl_hz <= 0:
        raise ValueError("f_ctrl_hz must be positive.")
    if pwm_bits < 4 or pwm_bits > 24:
        raise ValueError("pwm_bits must be between 4 and 24.")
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
            f_ctrl_hz=f_ctrl_hz,
            pwm_bits=pwm_bits,
            anti_windup=anti_windup,
            wrdata_path=wr_path,
        )
        cir_path.write_text(netlist, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(ng.executable), "-b", str(cir_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25.0,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("ngspice closed-loop control simulation timed out (25s).") from exc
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
        f_ctrl_hz=f_ctrl_hz,
        pwm_bits=pwm_bits,
        anti_windup=anti_windup,
    )


def _build_bode_netlist(
    *,
    v_in_v: float,
    l_uh: float,
    c_uf: float,
    r_esr_ohm: float,
    r_dcr_ohm: float,
    r_load_ohm: float,
    kp: float,
    ki: float,
    kd: float,
    f_ctrl_hz: float,
    wrdata_path: Path,
) -> str:
    ts_s = 1.0 / max(f_ctrl_hz, 500.0)
    t_delay_s = 1.5 * ts_s
    tau_d = max(5e-6, ts_s)
    c_d = tau_d / 500.0
    # Two cascaded 1st-order Padé all-pass stages, each with tau = t_delay / 4:
    # H(s) = ((1 - s*t_delay/4) / (1 + s*t_delay/4))^2 -> |H(jw)| = 1, phase ≈ -w*1.5*Ts.
    r_ap = 1000.0
    c_ap = (t_delay_s / 4.0) / r_ap
    l_h = l_uh * 1e-6
    c_f = c_uf * 1e-6
    f_stop = max(f_ctrl_hz * 2.0, 200_000.0)
    wr_posix = wrdata_path.as_posix()

    lines = [
        "* QingPingDiao MCU Open-Loop Small-Signal Bode Analysis",
        "V_AC err 0 AC 1",
        # PID compensator: Kp + Ki/s + Kd*s/(1 + s*tau_d)
        f"G_INT 0 n_int err 0 {ki * 1e-6:g}",
        "C_INT n_int 0 1u",
        "R_INT_LEAK n_int 0 1e7",
        "R_D err n_d 500",
        f"C_D n_d 0 {c_d:g}",
        f"E_P u_p 0 err 0 {kp:g}",
        "E_I u_i u_p n_int 0 1",
        f"E_D u_pid u_i err n_d {kd / tau_d:g}",
        # 2-stage Padé all-pass RC/VCVS network realizing e^(-s*Ts) with unity magnitude
        f"R_AP1 u_pid ap1_lp {r_ap:g}",
        f"C_AP1 ap1_lp 0 {c_ap:g}",
        "E_AP1A ap1_2 0 ap1_lp 0 2",
        "E_AP1B ap1_out ap1_2 u_pid 0 -1",
        f"R_AP2 ap1_out ap2_lp {r_ap:g}",
        f"C_AP2 ap2_lp 0 {c_ap:g}",
        "E_AP2A ap2_2 0 ap2_lp 0 2",
        "E_AP2B duty_del ap2_2 ap1_out 0 -1",
        # Small-signal Buck LC power stage: V_in * G_lc(s)
        f"E_SW sw 0 duty_del 0 {v_in_v:g}",
        f"L_BUCK sw n_l2 {l_h:g}",
        f"R_DCR n_l2 vout {r_dcr_ohm:g}",
        f"R_ESR vout n_c {r_esr_ohm:g}",
        f"C_OUT n_c 0 {c_f:g}",
        f"R_LOAD vout 0 {r_load_ohm:g}",
        f".ac dec 40 10 {f_stop:g}",
        ".control",
        "set wr_vecnames",
        "run",
        f"wrdata {wr_posix} v(vout)",
        ".endc",
        ".end",
        "",
    ]
    return "\n".join(lines)


def simulate_mcu_control_bode(
    *,
    v_in_v: float = 12.0,
    l_uh: float = 47.0,
    c_uf: float = 100.0,
    r_esr_ohm: float = 0.05,
    r_dcr_ohm: float = 0.08,
    r_load_ohm: float = 5.0,
    kp: float = 0.025,
    ki: float = 180.0,
    kd: float = 0.0000025,
    f_ctrl_hz: float = 50_000.0,
    runner: NgspiceRunner | None = None,
) -> McuLoopStabilityResult:
    """Run a real ngspice-47 ``.ac`` sweep to measure open-loop crossover, PM, and GM."""
    if v_in_v <= 0 or f_ctrl_hz <= 0:
        raise ValueError("v_in_v and f_ctrl_hz must be positive.")
    if l_uh <= 0 or c_uf <= 0 or r_load_ohm <= 0:
        raise ValueError("l_uh, c_uf, and r_load_ohm must be positive.")
    if r_esr_ohm < 0 or r_dcr_ohm < 0:
        raise ValueError("r_esr_ohm and r_dcr_ohm must be non-negative.")
    ng = runner if runner is not None else NgspiceRunner()
    if not ng.ready or ng.executable is None:
        raise RuntimeError("ngspice binary not available; run `qpd setup-ngspice` first.")

    with tempfile.TemporaryDirectory(prefix="qpd_mcu_bode_") as td:
        td_path = Path(td)
        wr_path = td_path / "bode.dat"
        cir_path = td_path / "bode.cir"
        netlist = _build_bode_netlist(
            v_in_v=v_in_v,
            l_uh=l_uh,
            c_uf=c_uf,
            r_esr_ohm=r_esr_ohm,
            r_dcr_ohm=r_dcr_ohm,
            r_load_ohm=r_load_ohm,
            kp=kp,
            ki=ki,
            kd=kd,
            f_ctrl_hz=f_ctrl_hz,
            wrdata_path=wr_path,
        )
        cir_path.write_text(netlist, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(ng.executable), "-b", str(cir_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20.0,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("ngspice Bode AC simulation timed out (20s).") from exc
        freqs, reals, imags = _parse_ac_wrdata(wr_path)
        if not freqs:
            err_tail = re.sub(r"\s+", " ", f"{proc.stdout} {proc.stderr}")[-400:]
            raise RuntimeError(f"ngspice Bode AC simulation produced no data: {err_tail}")

    mags_db: list[float] = []
    phases_deg: list[float] = []
    for re_v, im_v in zip(reals, imags):
        mag = math.hypot(re_v, im_v)
        mags_db.append(20.0 * math.log10(max(mag, 1e-18)))
        raw_ph = math.degrees(math.atan2(im_v, re_v))
        if not phases_deg:
            # At 10 Hz with positive gain and integrator, phase is in (-180, 0]
            if raw_ph > 90.0:
                raw_ph -= 360.0
            phases_deg.append(raw_ph)
        else:
            prev = phases_deg[-1]
            diff = raw_ph - prev
            while diff > 180.0:
                raw_ph -= 360.0
                diff = raw_ph - prev
            while diff < -180.0:
                raw_ph += 360.0
                diff = raw_ph - prev
            phases_deg.append(raw_ph)

    dc_gain_db = round(mags_db[0], 2)

    # Find highest-frequency downward 0 dB crossover for conservative phase margin
    crossover_hz: float | None = None
    phase_margin_deg: float | None = None
    for i in range(len(freqs) - 1):
        g0, g1 = mags_db[i], mags_db[i + 1]
        if g0 >= 0.0 > g1:
            frac = g0 / (g0 - g1)
            log_fc = math.log10(freqs[i]) + frac * (math.log10(freqs[i + 1]) - math.log10(freqs[i]))
            fc = 10.0**log_fc
            ph_fc = phases_deg[i] + frac * (phases_deg[i + 1] - phases_deg[i])
            crossover_hz = round(fc, 2)
            phase_margin_deg = round(180.0 + ph_fc, 2)

    # Find first downward -180 deg phase crossing for gain margin
    gain_margin_db: float | None = None
    for i in range(len(freqs) - 1):
        p0, p1 = phases_deg[i], phases_deg[i + 1]
        if p0 >= -180.0 > p1:
            frac = (p0 - (-180.0)) / (p0 - p1)
            g_at_180 = mags_db[i] + frac * (mags_db[i + 1] - mags_db[i])
            gain_margin_db = round(-g_at_180, 2)
            break

    advice: list[str] = []
    if crossover_hz is None or phase_margin_deg is None:
        status: ControlStatus = "FAIL"
        ok = False
        advice.append("开环增益在扫频范围内未穿越 0 dB，请检查 PID 增益 Kp/Ki 或输入电压设置。")
    elif phase_margin_deg >= 45.0:
        status = "PASS"
        ok = True
        advice.append(
            f"环路稳定裕度充足（穿越频率 {crossover_hz:.1f} Hz，相位裕度 {phase_margin_deg:.1f}°"
            + (f"，增益裕度 {gain_margin_db:.1f} dB" if gain_margin_db is not None else "")
            + "）。"
        )
        if gain_margin_db is not None and gain_margin_db < 6.0:
            advice.append(
                f"增益裕度 {gain_margin_db:.1f} dB 偏小（建议 ≥ 6 dB），建议略微降低 Kp 或提高控制频率 f_ctrl_hz。"
            )
    elif phase_margin_deg >= 30.0:
        status = "WARN"
        ok = True
        advice.append(
            f"相位裕度偏低（{phase_margin_deg:.1f}°，穿越频率 {crossover_hz:.1f} Hz），阶跃响应可能出现明显过冲；"
            "建议提高控制频率 f_ctrl_hz、适当增大 Kd 或降低 Kp/Ki。"
        )
    else:
        status = "FAIL"
        ok = False
        advice.append(
            f"相位裕度不足（{phase_margin_deg:.1f}° < 30°，穿越频率 {crossover_hz:.1f} Hz），数字延迟或 LC 谐振峰导致环路易震荡；"
            "建议降低带宽 Kp/Ki、增大微分阻尼 Kd 或提高 f_ctrl_hz。"
        )

    return McuLoopStabilityResult(
        f_ctrl_hz=f_ctrl_hz,
        crossover_hz=crossover_hz,
        phase_margin_deg=phase_margin_deg,
        gain_margin_db=gain_margin_db,
        dc_gain_db=dc_gain_db,
        status=status,
        advice=advice,
        ok=ok,
    )


def _compute_tustin_pid_coeffs(
    kp: float, ki: float, kd: float, f_ctrl_hz: float
) -> tuple[float, float, float]:
    """Compute Tustin bilinear discrete incremental PID coefficients (b0, b1, b2)."""
    ts = 1.0 / max(f_ctrl_hz, 500.0)
    b0 = kp + ki * ts * 0.5 + kd / ts
    b1 = -kp + ki * ts * 0.5 - 2.0 * kd / ts
    b2 = kd / ts
    return b0, b1, b2


def render_pid_c_header(
    *,
    kp: float,
    ki: float,
    kd: float,
    f_ctrl_hz: float = 50_000.0,
    pwm_bits: int = 12,
    u_min: float = 0.02,
    u_max: float = 0.95,
    v_target_v: float = 5.0,
) -> str:
    """Render a zero-dependency C99 ``pid_cfg.h`` header using Tustin incremental PID."""
    ts = 1.0 / max(f_ctrl_hz, 500.0)
    b0, b1, b2 = _compute_tustin_pid_coeffs(kp, ki, kd, f_ctrl_hz)
    return (
        "/* Auto-generated by QingPingDiao MCU PID Auto-Tuner (Tustin Bilinear C99) */\n"
        "#ifndef QPD_PID_CFG_H\n"
        "#define QPD_PID_CFG_H\n"
        "\n"
        f"#define QPD_PID_F_CTRL_HZ   ({f_ctrl_hz:.6f}f)\n"
        f"#define QPD_PID_TS_S        ({ts:.9e}f)\n"
        f"#define QPD_PID_PWM_BITS    ({pwm_bits}U)\n"
        f"#define QPD_PID_V_TARGET_V  ({v_target_v:.6f}f)\n"
        "\n"
        f"#define QPD_PID_KP          ({kp:.8g}f)\n"
        f"#define QPD_PID_KI          ({ki:.8g}f)\n"
        f"#define QPD_PID_KD          ({kd:.8g}f)\n"
        "\n"
        f"#define QPD_PID_B0          ({b0:.9e}f)\n"
        f"#define QPD_PID_B1          ({b1:.9e}f)\n"
        f"#define QPD_PID_B2          ({b2:.9e}f)\n"
        f"#define QPD_PID_U_MIN       ({u_min:.6f}f)\n"
        f"#define QPD_PID_U_MAX       ({u_max:.6f}f)\n"
        "\n"
        "typedef struct {\n"
        "    float u_prev;\n"
        "    float e_prev1;\n"
        "    float e_prev2;\n"
        "} qpd_pid_state_t;\n"
        "\n"
        "static inline void qpd_pid_init(qpd_pid_state_t *st) {\n"
        "    st->u_prev = QPD_PID_U_MIN;\n"
        "    st->e_prev1 = 0.0f;\n"
        "    st->e_prev2 = 0.0f;\n"
        "}\n"
        "\n"
        "static inline float qpd_pid_step(qpd_pid_state_t *st, float err) {\n"
        "    float du = QPD_PID_B0 * err + QPD_PID_B1 * st->e_prev1 + QPD_PID_B2 * st->e_prev2;\n"
        "    float u = st->u_prev + du;\n"
        "    if (u > QPD_PID_U_MAX) {\n"
        "        u = QPD_PID_U_MAX;\n"
        "    } else if (u < QPD_PID_U_MIN) {\n"
        "        u = QPD_PID_U_MIN;\n"
        "    }\n"
        "    st->e_prev2 = st->e_prev1;\n"
        "    st->e_prev1 = err;\n"
        "    st->u_prev = u;\n"
        "    return u;\n"
        "}\n"
        "\n"
        "#endif /* QPD_PID_CFG_H */\n"
    )


def autotune_mcu_pid(
    *,
    v_in_v: float = 12.0,
    v_target_v: float = 5.0,
    l_uh: float = 47.0,
    c_uf: float = 100.0,
    r_esr_ohm: float = 0.05,
    r_dcr_ohm: float = 0.08,
    r_load_ohm: float = 5.0,
    load_step_a: float = 0.5,
    load_step_ms: float = 4.0,
    f_ctrl_hz: float = 50_000.0,
    pwm_bits: int = 12,
    soft_start_ms: float = 1.0,
    t_stop_ms: float = 8.0,
    export_header_path: str | Path | None = None,
    runner: NgspiceRunner | None = None,
) -> McuPidTuneResult:
    """Auto-tune digital PID gains via real ngspice-47 transient + Bode simulations and emit C99 ``pid_cfg.h``."""
    if v_in_v <= 0 or v_target_v <= 0 or v_target_v >= v_in_v:
        raise ValueError("Require 0 < v_target_v < v_in_v for PID auto-tuning.")
    ng = runner if runner is not None else NgspiceRunner()
    if not ng.ready or ng.executable is None:
        raise RuntimeError("ngspice binary not available; run `qpd setup-ngspice` first.")

    # Scale candidate grid to plant DC gain (v_in_v), LC resonance, resonant peaking Q,
    # and control rate. Include physics-scaled below-resonance I/PI candidates so low-ESR
    # MLCC Buck stages (high Q) achieve both transient convergence and Bode PM/GM PASS.
    l_h = max(l_uh, 0.1) * 1e-6
    c_f = max(c_uf, 0.1) * 1e-6
    f_lc = 1.0 / (2.0 * math.pi * math.sqrt(l_h * c_f))
    z_lc = math.sqrt(l_h / c_f)
    r_damp = max(r_esr_ohm + r_dcr_ohm + (z_lc * z_lc) / max(r_load_ohm, 0.1), 1e-4)
    q_lc = max(z_lc / r_damp, 1.0)
    g_peak = max(v_in_v * q_lc, 1.0)
    vin_scale = 12.0 / max(v_in_v, 1.0)
    bw_ratio = f_ctrl_hz / max(f_lc, 100.0)

    # Below-resonance safe integrator gain placing LC resonant peak around -12 dB
    ki_safe = (2.0 * math.pi * f_lc) / max(g_peak * 4.0, 1.0)
    kp_safe = 0.25 / g_peak

    candidates: list[tuple[float, float, float]] = [
        (0.0, max(ki_safe * 0.6, 10.0), 0.0),
        (kp_safe * 0.5, max(ki_safe * 1.0, 15.0), 0.0),
        (kp_safe, max(ki_safe * 1.5, 25.0), 0.0),
        (kp_safe * 1.6, max(ki_safe * 2.0, 35.0), 0.0),
        (0.010 * vin_scale, 100.0 * vin_scale, 0.0),
        (0.015 * vin_scale, 120.0 * vin_scale, 0.0),
        (0.020 * vin_scale, 150.0 * vin_scale, 0.0),
        (0.015 * vin_scale, 150.0 * vin_scale, 2.0e-6 * vin_scale),
        (0.025 * vin_scale, 180.0 * vin_scale, 2.5e-6 * vin_scale),
        (0.030 * vin_scale, 200.0 * vin_scale, 4.0e-6 * vin_scale),
    ]
    if bw_ratio >= 20.0:
        candidates.extend([
            (0.15 * vin_scale, 240.0 * vin_scale, 5.0e-5 * vin_scale),
            (0.35 * vin_scale, 300.0 * vin_scale, 1.5e-4 * vin_scale),
        ])

    best_cost = float("inf")
    best_gains = candidates[1]
    best_sim: McuClosedLoopResult | None = None
    best_bode: McuLoopStabilityResult | None = None

    for kp_c, ki_c, kd_c in candidates:
        bode_c = simulate_mcu_control_bode(
            v_in_v=v_in_v,
            l_uh=l_uh,
            c_uf=c_uf,
            r_esr_ohm=r_esr_ohm,
            r_dcr_ohm=r_dcr_ohm,
            r_load_ohm=r_load_ohm,
            kp=kp_c,
            ki=ki_c,
            kd=kd_c,
            f_ctrl_hz=f_ctrl_hz,
            runner=ng,
        )
        sim = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=v_in_v,
            v_target_v=v_target_v,
            l_uh=l_uh,
            c_uf=c_uf,
            r_esr_ohm=r_esr_ohm,
            r_dcr_ohm=r_dcr_ohm,
            r_load_ohm=r_load_ohm,
            load_step_a=load_step_a,
            load_step_ms=load_step_ms,
            kp=kp_c,
            ki=ki_c,
            kd=kd_c,
            soft_start_ms=soft_start_ms,
            t_stop_ms=t_stop_ms,
            f_ctrl_hz=f_ctrl_hz,
            pwm_bits=pwm_bits,
            anti_windup=True,
            runner=ng,
        )
        settle_pen = sim.settling_time_ms if sim.settling_time_ms is not None else t_stop_ms * 1.5
        status_pen = 100.0 if sim.status == "FAIL" else (20.0 if sim.status == "WARN" else 0.0)
        osc_pen = 500.0 if sim.oscillating else 0.0
        bode_pen = 600.0 if bode_c.status == "FAIL" else (80.0 if bode_c.status == "WARN" else 0.0)
        if bode_c.phase_margin_deg is not None and bode_c.phase_margin_deg < 45.0:
            bode_pen += (45.0 - bode_c.phase_margin_deg) * 10.0
        if bode_c.gain_margin_db is not None and bode_c.gain_margin_db < 6.0:
            bode_pen += (6.0 - bode_c.gain_margin_db) * 20.0
        cost = (
            sim.overshoot_pct * 2.5
            + sim.steady_error_pct * 4.0
            + sim.undershoot_pct * 1.5
            + settle_pen * 2.0
            + status_pen
            + osc_pen
            + bode_pen
        )
        if cost < best_cost:
            best_cost = cost
            best_gains = (round(kp_c, 6), round(ki_c, 4), round(kd_c, 7))
            best_sim = sim
            best_bode = bode_c

    assert best_sim is not None and best_bode is not None
    kp_best, ki_best, kd_best = best_gains
    bode = best_bode

    u_min, u_max = 0.02, 0.95
    b0, b1, b2 = _compute_tustin_pid_coeffs(kp_best, ki_best, kd_best, f_ctrl_hz)
    c_header = render_pid_c_header(
        kp=kp_best,
        ki=ki_best,
        kd=kd_best,
        f_ctrl_hz=f_ctrl_hz,
        pwm_bits=pwm_bits,
        u_min=u_min,
        u_max=u_max,
        v_target_v=v_target_v,
    )

    header_path_str: str | None = None
    if export_header_path is not None:
        out_path = Path(export_header_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(c_header, encoding="utf-8")
        header_path_str = str(out_path)

    return McuPidTuneResult(
        kp=kp_best,
        ki=ki_best,
        kd=kd_best,
        f_ctrl_hz=f_ctrl_hz,
        pwm_bits=pwm_bits,
        b0=b0,
        b1=b1,
        b2=b2,
        u_min=u_min,
        u_max=u_max,
        sim_result=best_sim,
        bode_result=bode,
        c_header=c_header,
        header_path=header_path_str,
    )


def render_foc_pi_c_header(
    *,
    kp_i: float,
    ki_i: float,
    f_ctrl_hz: float = 20_000.0,
    v_bus_v: float = 24.0,
    r_shunt_ohm: float = 0.005,
    csa_gain: float = 20.0,
    v_ref_v: float = 0.0,
    v_adc_max_v: float = 3.3,
) -> str:
    """Render a zero-dependency C99 ``foc_pi_cfg.h`` header for STM32G4 FOC current loop."""
    ts = 1.0 / max(f_ctrl_hz, 500.0)
    ki_ts = ki_i * ts
    return (
        "/* Auto-generated by QingPingDiao STM32G4 FOC Current-Loop Simulator (C99) */\n"
        "#ifndef QPD_FOC_PI_CFG_H\n"
        "#define QPD_FOC_PI_CFG_H\n"
        "\n"
        f"#define QPD_FOC_F_CTRL_HZ    ({f_ctrl_hz:.6f}f)\n"
        f"#define QPD_FOC_TS_S         ({ts:.9e}f)\n"
        f"#define QPD_FOC_V_BUS_V      ({v_bus_v:.6f}f)\n"
        f"#define QPD_FOC_R_SHUNT_OHM  ({r_shunt_ohm:.6f}f)\n"
        f"#define QPD_FOC_CSA_GAIN     ({csa_gain:.6f}f)\n"
        f"#define QPD_FOC_V_REF_V      ({v_ref_v:.6f}f)\n"
        f"#define QPD_FOC_V_ADC_MAX_V  ({v_adc_max_v:.6f}f)\n"
        "\n"
        f"#define QPD_FOC_KP_I         ({kp_i:.8g}f)\n"
        f"#define QPD_FOC_KI_I         ({ki_i:.8g}f)\n"
        f"#define QPD_FOC_KI_TS        ({ki_ts:.9e}f)\n"
        "\n"
        "typedef struct {\n"
        "    float integ;\n"
        "} qpd_foc_pi_state_t;\n"
        "\n"
        "static inline void qpd_foc_pi_init(qpd_foc_pi_state_t *st) {\n"
        "    st->integ = 0.0f;\n"
        "}\n"
        "\n"
        "static inline float qpd_foc_pi_step(qpd_foc_pi_state_t *st, float i_ref, float i_meas) {\n"
        "    float err = i_ref - i_meas;\n"
        "    float u_unsat = QPD_FOC_KP_I * err + st->integ;\n"
        "    if (!((u_unsat > QPD_FOC_V_BUS_V && err > 0.0f) ||\n"
        "          (u_unsat < -QPD_FOC_V_BUS_V && err < 0.0f))) {\n"
        "        st->integ += QPD_FOC_KI_TS * err;\n"
        "    }\n"
        "    float u = QPD_FOC_KP_I * err + st->integ;\n"
        "    if (u > QPD_FOC_V_BUS_V) {\n"
        "        u = QPD_FOC_V_BUS_V;\n"
        "    } else if (u < -QPD_FOC_V_BUS_V) {\n"
        "        u = -QPD_FOC_V_BUS_V;\n"
        "    }\n"
        "    return u;\n"
        "}\n"
        "\n"
        "#endif /* QPD_FOC_PI_CFG_H */\n"
    )


def _build_foc_netlist(
    *,
    v_bus_v: float,
    r_phase_ohm: float,
    l_phase_uh: float,
    r_shunt_ohm: float,
    csa_gain: float,
    v_ref_v: float,
    v_adc_max_v: float,
    i_target_a: float,
    f_ctrl_hz: float,
    kp_i: float,
    ki_i: float,
    t_stop_ms: float,
    wrdata_path: Path,
) -> str:
    t_stop_s = t_stop_ms * 1e-3
    t_step_s = max(t_stop_s / 600.0, 1e-7)
    ts_s = 1.0 / max(f_ctrl_hz, 500.0)
    t_delay_s = 1.5 * ts_s
    l_h = l_phase_uh * 1e-6
    sense_scale = max(r_shunt_ohm * csa_gain, 1e-6)
    wr_posix = wrdata_path.as_posix()

    lines = [
        "* QingPingDiao STM32G4 FOC Digital PI Current-Loop Simulation",
        f"V_IREF iref 0 PWL(0 0 50u {i_target_a:g} {t_stop_s:g} {i_target_a:g})",
        # Current-sense amplifier output and smooth ADC rail clamping [0, v_adc_max_v]
        f"B_VSENSE v_sense 0 V = {v_ref_v:g} + I(VI_SENSE) * {sense_scale:g}",
        "B_VADC_LO v_adc_lo 0 V = 0.5 * (V(v_sense) + sqrt(V(v_sense)*V(v_sense) + 1e-4))",
        (
            f"B_VADC v_adc 0 V = 0.5 * (V(v_adc_lo) + {v_adc_max_v:g} "
            f"- sqrt((V(v_adc_lo) - {v_adc_max_v:g})*(V(v_adc_lo) - {v_adc_max_v:g}) + 1e-4))"
        ),
        # Digital PI current controller with conditional anti-windup in [-v_bus_v, +v_bus_v]
        f"B_ERR err 0 V = V(iref) - (V(v_adc) - {v_ref_v:g}) / {sense_scale:g}",
        f"B_UNSAT u_unsat 0 V = {kp_i:g} * V(err) + V(n_int)",
        (
            f"B_INT 0 n_int I = {ki_i * 1e-6:g} * V(err) * ("
            f"1 - 0.5*(1 + tanh((V(u_unsat) - {v_bus_v:g})/0.2)) * 0.5*(1 + tanh(V(err)/0.05)) "
            f"- 0.5*(1 + tanh((-{v_bus_v:g} - V(u_unsat))/0.2)) * 0.5*(1 + tanh(-V(err)/0.05)))"
        ),
        "C_INT n_int 0 1u IC=0",
        "R_INT_LEAK n_int 0 1e7",
        # Smooth bus voltage saturation [-v_bus_v, +v_bus_v]
        (
            f"B_VCMD_HI v_cmd_hi 0 V = 0.5 * (V(u_unsat) + {v_bus_v:g} "
            f"- sqrt((V(u_unsat) - {v_bus_v:g})*(V(u_unsat) - {v_bus_v:g}) + 1e-3))"
        ),
        (
            f"B_VCMD v_cmd 0 V = 0.5 * (V(v_cmd_hi) - {v_bus_v:g} "
            f"+ sqrt((V(v_cmd_hi) + {v_bus_v:g})*(V(v_cmd_hi) + {v_bus_v:g}) + 1e-3))"
        ),
        # Exact 1.5-cycle digital FOC compute + ZOH delay + zero-impedance inverter buffer
        f"T_DELAY v_cmd 0 v_del 0 Z0=1k TD={t_delay_s:g}",
        "R_TD_IN v_cmd 0 1Meg",
        "R_TD_OUT v_del 0 1k",
        "B_INV inv_out 0 V = V(v_del)",
        # PMSM phase RL winding + low-side current-sense shunt
        "VI_SENSE inv_out n_l1 DC 0",
        f"L_PHASE n_l1 n_l2 {l_h:g} IC=0",
        f"R_PHASE n_l2 n_shunt {r_phase_ohm:g}",
        f"R_SHUNT n_shunt 0 {r_shunt_ohm:g}",
        f".tran {t_step_s:g} {t_stop_s:g} uic",
        ".control",
        "set wr_vecnames",
        "run",
        f"wrdata {wr_posix} i(vi_sense) v(v_sense)",
        ".endc",
        ".end",
        "",
    ]
    return "\n".join(lines)


def simulate_mcu_foc_current_loop(
    *,
    v_bus_v: float = 24.0,
    r_phase_ohm: float = 0.25,
    l_phase_uh: float = 120.0,
    r_shunt_ohm: float = 0.005,
    csa_gain: float = 20.0,
    v_ref_v: float = 0.0,
    v_adc_max_v: float = 3.3,
    i_target_a: float = 20.0,
    f_ctrl_hz: float = 20_000.0,
    kp_i: float | None = None,
    ki_i: float | None = None,
    t_stop_ms: float = 4.0,
    runner: NgspiceRunner | None = None,
) -> McuFocCurrentLoopResult:
    """Run a real ngspice-47 transient of an STM32G4 FOC digital PI current loop."""
    if v_bus_v <= 0 or r_phase_ohm <= 0 or l_phase_uh <= 0 or r_shunt_ohm <= 0 or csa_gain <= 0:
        raise ValueError("v_bus_v, r_phase_ohm, l_phase_uh, r_shunt_ohm, and csa_gain must be positive.")
    if i_target_a <= 0 or f_ctrl_hz <= 0 or t_stop_ms <= 0:
        raise ValueError("i_target_a, f_ctrl_hz, and t_stop_ms must be positive.")
    if v_adc_max_v <= 0 or v_ref_v < 0 or v_ref_v >= v_adc_max_v:
        raise ValueError("Require 0 <= v_ref_v < v_adc_max_v for FOC current-loop simulation.")
    ng = runner if runner is not None else NgspiceRunner()
    if not ng.ready or ng.executable is None:
        raise RuntimeError("ngspice binary not available; run `qpd setup-ngspice` first.")

    # Default internal-model-control PI tuning: pole-zero cancellation of RL winding
    # sized for 1.5*Ts digital compute+ZOH delay (f_bw <= f_ctrl/20 -> PM >= 63 deg)
    r_tot = r_phase_ohm + r_shunt_ohm
    l_h = l_phase_uh * 1e-6
    omega_bw = 2.0 * math.pi * min(f_ctrl_hz / 20.0, 1000.0)
    kp_eff = round(l_h * omega_bw, 6) if kp_i is None else kp_i
    ki_eff = round(r_tot * omega_bw, 4) if ki_i is None else ki_i

    with tempfile.TemporaryDirectory(prefix="qpd_mcu_foc_") as td:
        td_path = Path(td)
        wr_path = td_path / "foc.dat"
        cir_path = td_path / "foc.cir"
        netlist = _build_foc_netlist(
            v_bus_v=v_bus_v,
            r_phase_ohm=r_phase_ohm,
            l_phase_uh=l_phase_uh,
            r_shunt_ohm=r_shunt_ohm,
            csa_gain=csa_gain,
            v_ref_v=v_ref_v,
            v_adc_max_v=v_adc_max_v,
            i_target_a=i_target_a,
            f_ctrl_hz=f_ctrl_hz,
            kp_i=kp_eff,
            ki_i=ki_eff,
            t_stop_ms=t_stop_ms,
            wrdata_path=wr_path,
        )
        cir_path.write_text(netlist, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(ng.executable), "-b", str(cir_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25.0,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("ngspice FOC current-loop simulation timed out (25s).") from exc
        ts, i_wave, vsense_wave = _parse_wrdata(wr_path)
        if not ts:
            err_tail = re.sub(r"\s+", " ", f"{proc.stdout} {proc.stderr}")[-400:]
            raise RuntimeError(f"ngspice FOC current-loop simulation produced no data: {err_tail}")

    i_max = max(i_wave)
    overshoot_pct = max(0.0, (i_max - i_target_a) / i_target_a * 100.0)

    n_tail = max(5, len(i_wave) // 5)
    i_final = sum(i_wave[-n_tail:]) / n_tail
    vsense_final = sum(vsense_wave[-n_tail:]) / n_tail
    vsense_peak = max(vsense_wave)
    steady_error_pct = abs(i_final - i_target_a) / i_target_a * 100.0
    adc_saturated = vsense_peak > (v_adc_max_v - 0.1)

    band = 0.03 * i_target_a
    settling_ms: float | None = None
    last_out = None
    for idx, i_val in enumerate(i_wave):
        if abs(i_val - i_target_a) > band:
            last_out = idx
    if last_out is None:
        settling_ms = 0.0
    elif last_out < len(ts) - 1:
        settling_ms = round(ts[last_out + 1] * 1e3, 3)

    advice: list[str] = []
    status: ControlStatus = "PASS"
    if adc_saturated:
        status = "FAIL"
        advice.append(
            f"电流采样运放输出峰值 {vsense_peak:.2f} V 接近或超过 ADC 量程 {v_adc_max_v:.2f} V（已饱和），"
            "建议降低运放增益 csa_gain 或减小采样电阻 r_shunt_ohm。"
        )
    if overshoot_pct > 15.0:
        status = "FAIL"
        advice.append(
            f"相电流阶跃过冲 {overshoot_pct:.1f}%（峰值 {i_max:.2f} A > 目标 {i_target_a:.2f} A），建议降低电流环带宽 Kp_i/Ki_i。"
        )
    elif overshoot_pct > 5.0 and status == "PASS":
        status = "WARN"
        advice.append(f"相电流存在轻微过冲（{overshoot_pct:.1f}%），可适当降低 Ki_i。")
    if steady_error_pct > 5.0:
        status = "FAIL"
        advice.append(
            f"相电流稳态误差 {steady_error_pct:.1f}%（终值 {i_final:.2f} A vs 目标 {i_target_a:.2f} A），请检查母线电压裕量或 ADC 饱和。"
        )
    elif steady_error_pct > 2.0 and status == "PASS":
        status = "WARN"
        advice.append(f"相电流稳态误差 {steady_error_pct:.1f}% 略偏大，可适当提高 Ki_i。")

    if not advice:
        advice.append(
            f"FOC 电流环响应良好（稳态 {i_final:.2f} A，过冲 {overshoot_pct:.1f}%，CSA 采样电压 {vsense_final:.2f} V 未饱和）。"
        )

    c_header = render_foc_pi_c_header(
        kp_i=kp_eff,
        ki_i=ki_eff,
        f_ctrl_hz=f_ctrl_hz,
        v_bus_v=v_bus_v,
        r_shunt_ohm=r_shunt_ohm,
        csa_gain=csa_gain,
        v_ref_v=v_ref_v,
        v_adc_max_v=v_adc_max_v,
    )

    return McuFocCurrentLoopResult(
        v_bus_v=v_bus_v,
        r_phase_ohm=r_phase_ohm,
        l_phase_uh=l_phase_uh,
        r_shunt_ohm=r_shunt_ohm,
        csa_gain=csa_gain,
        i_target_a=i_target_a,
        f_ctrl_hz=f_ctrl_hz,
        kp_i=kp_eff,
        ki_i=ki_eff,
        i_final_a=round(i_final, 4),
        steady_error_pct=round(steady_error_pct, 3),
        overshoot_pct=round(overshoot_pct, 3),
        settling_time_ms=settling_ms,
        v_sense_final_v=round(vsense_final, 4),
        adc_saturated=adc_saturated,
        status=status,
        advice=advice,
        c_header=c_header,
        v_ref_v=v_ref_v,
    )


__all__ = [
    "ControlMode",
    "ControlStatus",
    "McuClosedLoopResult",
    "McuFocCurrentLoopResult",
    "McuLoopStabilityResult",
    "McuPidTuneResult",
    "autotune_mcu_pid",
    "render_foc_pi_c_header",
    "render_pid_c_header",
    "simulate_mcu_closed_loop_control",
    "simulate_mcu_control_bode",
    "simulate_mcu_foc_current_loop",
]
