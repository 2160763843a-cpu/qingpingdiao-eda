"""Embedded / mixed-signal co-design helpers: PWM/load-step stimuli and ADC firmware guidance."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from qingpingdiao.analysis.schemas import AdcCosimWaveform, EmbeddedRecommendation
from qingpingdiao.eda.eprj3_parser import format_spice_value
from qingpingdiao.spice.mcu_pins import (
    MCU_ESD_DIODE_MODEL,
    McuElectricalProfile,
    render_mcu_adc_pin_cards,
)
from qingpingdiao.spice.runner import NgspiceRunner, _format_stimulus_line, _parse_op_output
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

STANDARD_ADC_SAMPLE_CYCLES: tuple[int, ...] = (3, 15, 28, 56, 84, 112, 144, 480)
McuPinStatus = Literal["PASS", "WARN", "FAIL"]


@dataclass(frozen=True)
class McuAdcPinSimResult:
    """Real ngspice-47 simulation result for an MCU ADC pin interface."""

    mcu_family: str
    vdd_v: float
    v_source_v: float
    r_source_ohm: float
    c_ext_pf: float
    sample_time_us: float
    v_pin_v: float
    v_sh_end_v: float
    clamp_current_ma: float
    settling_error_pct: float
    status: McuPinStatus
    advice: str
    op_ok: bool = True
    tran_ok: bool = True


@dataclass(frozen=True)
class McuGpioDriveSimResult:
    """Real ngspice-47 simulation result for an MCU push-pull GPIO driving a load."""

    mcu_family: str
    vdd_v: float
    r_out_ohm: float
    r_load_ohm: float | None
    c_load_pf: float
    v_high_actual_v: float
    i_peak_ma: float
    rise_time_ns: float
    status: McuPinStatus
    advice: str
    ok: bool = True


def build_pwm_stimulus(
    node_pos: str,
    freq_hz: float,
    duty: float = 0.5,
    v_high: float = 3.3,
    v_low: float = 0.0,
    rise_ns: float = 20.0,
    fall_ns: float = 20.0,
    name: str = "VPWM",
    r_out_ohm: float = 0.0,
) -> StimulusSpec:
    """Build a SPICE PULSE voltage stimulus representing an MCU PWM output."""
    if freq_hz <= 0:
        raise ValueError("freq_hz must be positive")
    if not (0.0 < duty < 1.0):
        raise ValueError("duty must be strictly between 0 and 1")
    if rise_ns < 0 or fall_ns < 0:
        raise ValueError("rise_ns and fall_ns must be non-negative")
    if r_out_ohm < 0:
        raise ValueError("r_out_ohm must be non-negative")

    period_s = 1.0 / freq_hz
    pulse_width_s = period_s * duty
    rise_s = rise_ns * 1e-9
    fall_s = fall_ns * 1e-9

    params: dict[str, object] = {
        "v1": v_low,
        "v2": v_high,
        "td": 0.0,
        "tr": format_spice_value(rise_s) if rise_s > 0 else "0",
        "tf": format_spice_value(fall_s) if fall_s > 0 else "0",
        "pw": format_spice_value(pulse_width_s),
        "per": format_spice_value(period_s),
        "freq": freq_hz,
        "duty": duty,
    }
    if r_out_ohm > 0:
        params["r_out_ohm"] = r_out_ohm

    return StimulusSpec(
        name=name,
        node_pos=node_pos,
        node_neg="0",
        kind="pulse",
        params=params,
    )


def build_mcu_gpio_stimulus(
    node_pos: str,
    freq_hz: float,
    *,
    profile: McuElectricalProfile | None = None,
    duty: float = 0.5,
    rise_ns: float = 10.0,
    fall_ns: float = 10.0,
    name: str = "VGPIO",
) -> StimulusSpec:
    """Build a push-pull MCU GPIO PULSE stimulus with realistic VDD and output resistance."""
    vdd_v = profile.vdd_v if profile is not None else 3.3
    r_out_ohm = profile.gpio_ron_ohm if profile is not None else 33.0
    return build_pwm_stimulus(
        node_pos=node_pos,
        freq_hz=freq_hz,
        duty=duty,
        v_high=vdd_v,
        v_low=0.0,
        rise_ns=rise_ns,
        fall_ns=fall_ns,
        name=name,
        r_out_ohm=r_out_ohm,
    )


def build_load_step_stimulus(
    node_pos: str,
    i_low_a: float,
    i_high_a: float,
    step_time_s: float = 1e-3,
    pulse_width_s: float = 2e-3,
    name: str = "ILOAD",
) -> StimulusSpec:
    """Build a SPICE PULSE current-sink stimulus representing a dynamic load step."""
    if step_time_s < 0:
        raise ValueError("step_time_s must be non-negative")
    if pulse_width_s <= 0:
        raise ValueError("pulse_width_s must be positive")

    edge_s = min(1e-6, pulse_width_s * 0.01)
    period_s = step_time_s + pulse_width_s * 2.0

    return StimulusSpec(
        name=name,
        node_pos=node_pos,
        node_neg="0",
        kind="load_step",
        params={
            "i1": i_low_a,
            "i2": i_high_a,
            "td": format_spice_value(step_time_s) if step_time_s > 0 else "0",
            "tr": format_spice_value(edge_s),
            "tf": format_spice_value(edge_s),
            "pw": format_spice_value(pulse_width_s),
            "per": format_spice_value(period_s),
        },
    )


def _render_firmware_snippet_c(
    *,
    adc_bits: int,
    adc_clock_mhz: float,
    sample_cycles: int,
    iir_alpha: float,
    moving_avg_window: int,
    cutoff_hz: float,
    sample_rate_hz: float,
) -> str:
    """Generate a self-contained, ready-to-paste C99 header snippet for MCU firmware."""
    return (
        "/* Auto-generated by QingPingDiao Embedded Co-Design */\n"
        "#ifndef QPD_ADC_FILTER_H\n"
        "#define QPD_ADC_FILTER_H\n"
        "\n"
        "#include <stdint.h>\n"
        "\n"
        f"#define QPD_ADC_BITS             ({adc_bits}u)\n"
        f"#define QPD_ADC_CLOCK_MHZ        ({adc_clock_mhz:.3f}f)\n"
        f"#define QPD_ADC_SAMPLE_CYCLES    ({sample_cycles}u)\n"
        f"#define QPD_SAMPLE_RATE_HZ       ({sample_rate_hz:.1f}f)\n"
        f"#define QPD_TARGET_CUTOFF_HZ     ({cutoff_hz:.2f}f)\n"
        f"#define QPD_IIR_ALPHA            ({iir_alpha:.6f}f)\n"
        f"#define QPD_MA_WINDOW            ({moving_avg_window}u)\n"
        "\n"
        "static inline float qpd_iir_update(float prev_y, float raw_sample) {\n"
        "    return prev_y + QPD_IIR_ALPHA * (raw_sample - prev_y);\n"
        "}\n"
        "\n"
        "typedef struct {\n"
        "    float buf[QPD_MA_WINDOW];\n"
        "    float sum;\n"
        "    uint32_t idx;\n"
        "    uint32_t count;\n"
        "} qpd_ma_filter_t;\n"
        "\n"
        "static inline float qpd_ma_update(qpd_ma_filter_t *f, float sample) {\n"
        "    if (f->count < QPD_MA_WINDOW) {\n"
        "        f->count++;\n"
        "    } else {\n"
        "        f->sum -= f->buf[f->idx];\n"
        "    }\n"
        "    f->buf[f->idx] = sample;\n"
        "    f->sum += sample;\n"
        "    f->idx = (f->idx + 1u) % QPD_MA_WINDOW;\n"
        "    return f->sum / (float)f->count;\n"
        "}\n"
        "\n"
        "#endif /* QPD_ADC_FILTER_H */\n"
    )


def derive_firmware_recommendations(
    source_impedance_ohm: float,
    adc_cap_pf: float = 8.0,
    adc_bits: int = 12,
    adc_clock_mhz: float = 14.0,
    target_cutoff_hz: float | None = None,
    sample_rate_hz: float = 10000.0,
    measured_settling_us: float | None = None,
) -> EmbeddedRecommendation:
    """Derive ADC sampling-time cycles and digital IIR / moving-average firmware config.

    Uses exact 0.5 LSB RC settling:
        tau = R_src * C_SH
        t_settle = (N + 1) * ln(2) * tau
    and maps the required acquisition time to standard STM32/ESP32 ADC sample cycles.
    """
    if source_impedance_ohm < 0:
        raise ValueError("source_impedance_ohm must be non-negative")
    if adc_cap_pf <= 0:
        raise ValueError("adc_cap_pf must be positive")
    if adc_bits < 1:
        raise ValueError("adc_bits must be >= 1")
    if adc_clock_mhz <= 0:
        raise ValueError("adc_clock_mhz must be positive")
    if sample_rate_hz <= 0:
        raise ValueError("sample_rate_hz must be positive")

    notes: list[str] = []

    c_sh_f = adc_cap_pf * 1e-12
    tau_s = source_impedance_ohm * c_sh_f
    t_settle_rc_s = (adc_bits + 1) * math.log(2.0) * tau_s
    t_settle_rc_us = t_settle_rc_s * 1e6

    settling_us = t_settle_rc_us
    if measured_settling_us is not None and measured_settling_us > t_settle_rc_us:
        settling_us = measured_settling_us
        notes.append(
            f"Measured settling time ({measured_settling_us:.3f} us) exceeds analytical RC "
            f"settling ({t_settle_rc_us:.3f} us); using measured value for cycle sizing."
        )

    required_cycles = math.ceil(settling_us * adc_clock_mhz) if settling_us > 0 else 1
    recommended_cycles = STANDARD_ADC_SAMPLE_CYCLES[-1]
    for cyc in STANDARD_ADC_SAMPLE_CYCLES:
        if cyc >= required_cycles:
            recommended_cycles = cyc
            break

    if required_cycles > STANDARD_ADC_SAMPLE_CYCLES[-1]:
        notes.append(
            f"Required {required_cycles} ADC cycles exceeds max standard setting "
            f"({STANDARD_ADC_SAMPLE_CYCLES[-1]}); lower source impedance or add a unity-gain "
            "op-amp buffer ahead of the ADC input."
        )
    else:
        notes.append(
            f"0.5 LSB settling requires {settling_us:.3f} us (~{required_cycles} cycles at "
            f"{adc_clock_mhz:g} MHz); selected {recommended_cycles} ADC sample cycles."
        )

    # First-order digital IIR low-pass filter & equivalent moving-average window
    if target_cutoff_hz is None:
        cutoff_hz = sample_rate_hz / 20.0
    else:
        nyquist_safe = sample_rate_hz * 0.45
        if target_cutoff_hz > nyquist_safe:
            notes.append(
                f"Requested cutoff {target_cutoff_hz:g} Hz clamped to {nyquist_safe:g} Hz "
                f"(0.45 * fs) for digital filter stability."
            )
            cutoff_hz = nyquist_safe
        elif target_cutoff_hz <= 0:
            raise ValueError("target_cutoff_hz must be positive when provided")
        else:
            cutoff_hz = target_cutoff_hz

    ts = 1.0 / sample_rate_hz
    omega_t = 2.0 * math.pi * cutoff_hz * ts
    iir_alpha = omega_t / (1.0 + omega_t)
    moving_avg_window = max(2, min(64, round(0.443 * sample_rate_hz / cutoff_hz)))

    snippet = _render_firmware_snippet_c(
        adc_bits=adc_bits,
        adc_clock_mhz=adc_clock_mhz,
        sample_cycles=recommended_cycles,
        iir_alpha=iir_alpha,
        moving_avg_window=moving_avg_window,
        cutoff_hz=cutoff_hz,
        sample_rate_hz=sample_rate_hz,
    )

    return EmbeddedRecommendation(
        adc_bits=adc_bits,
        adc_clock_mhz=adc_clock_mhz,
        source_impedance_ohm=source_impedance_ohm,
        settling_time_us=round(settling_us, 6),
        recommended_sample_cycles=recommended_cycles,
        iir_alpha=round(iir_alpha, 6),
        moving_avg_window=moving_avg_window,
        firmware_snippet_c=snippet,
        notes=notes,
    )


def simulate_adc_firmware_cosim(
    time_s: list[float],
    analog_v: list[float],
    *,
    node_name: str = "ADC_PIN",
    adc_bits: int = 12,
    vref_v: float = 3.3,
    iir_alpha: float = 0.15,
    max_points: int = 240,
) -> AdcCosimWaveform:
    """Co-simulate 12-bit SAR ADC quantization + generated C99 IIR filter on an analog ngspice waveform.

    Uses the exact recurrence emitted in ``QPD_ADC_FILTER_H``:
        ``qpd_iir_update(prev_y, raw_sample) = prev_y + alpha * (raw_sample - prev_y)``
    """
    n = min(len(time_s), len(analog_v))
    if n == 0:
        return AdcCosimWaveform(
            node_name=node_name,
            adc_bits=adc_bits,
            vref_v=vref_v,
            iir_alpha=iir_alpha,
            effective_lsb_mv=round((vref_v / max((1 << adc_bits) - 1, 1)) * 1e3, 4),
        )

    # Downsample uniformly if waveform is very dense (preserving visual & statistical fidelity)
    if n > max_points:
        step = (n - 1) / float(max_points - 1)
        idxs = [min(n - 1, round(i * step)) for i in range(max_points)]
        t_out = [float(time_s[i]) for i in idxs]
        a_out = [float(analog_v[i]) for i in idxs]
    else:
        t_out = [float(x) for x in time_s[:n]]
        a_out = [float(x) for x in analog_v[:n]]

    levels = max((1 << adc_bits) - 1, 1)
    lsb_v = vref_v / float(levels)

    quantized: list[float] = []
    filtered: list[float] = []
    prev_y: float | None = None
    alpha = max(0.001, min(1.0, float(iir_alpha)))

    for v in a_out:
        v_clamped = max(0.0, min(vref_v, v))
        code = round(v_clamped / lsb_v)
        q_v = code * lsb_v
        quantized.append(round(q_v, 6))
        if prev_y is None:
            y = q_v
        else:
            y = prev_y + alpha * (q_v - prev_y)
        prev_y = y
        filtered.append(round(y, 6))

    # Measure steady-state ripple on the second half of the trace
    half = len(a_out) // 2
    raw_tail = a_out[half:] if len(a_out) >= 4 else a_out
    flt_tail = filtered[half:] if len(filtered) >= 4 else filtered
    raw_vpp = max(raw_tail) - min(raw_tail) if raw_tail else 0.0
    flt_vpp = max(flt_tail) - min(flt_tail) if flt_tail else 0.0
    red_pct = ((raw_vpp - flt_vpp) / raw_vpp * 100.0) if raw_vpp > 1e-9 else 0.0

    return AdcCosimWaveform(
        node_name=node_name,
        adc_bits=adc_bits,
        vref_v=vref_v,
        iir_alpha=round(alpha, 6),
        effective_lsb_mv=round(lsb_v * 1e3, 4),
        raw_ripple_vpp=round(raw_vpp, 6),
        filtered_ripple_vpp=round(flt_vpp, 6),
        ripple_reduction_pct=round(max(0.0, red_pct), 2),
        time_s=t_out,
        analog_v=[round(x, 6) for x in a_out],
        adc_quantized_v=quantized,
        firmware_filtered_v=filtered,
    )


def _worst_status(*statuses: McuPinStatus) -> McuPinStatus:
    order: dict[McuPinStatus, int] = {"PASS": 0, "WARN": 1, "FAIL": 2}
    worst: McuPinStatus = "PASS"
    for st in statuses:
        if order[st] > order[worst]:
            worst = st
    return worst


def _lookup_waveform(waveforms: dict[str, list[float]], *candidates: str) -> list[float]:
    low_map = {k.lower(): v for k, v in waveforms.items()}
    for name in candidates:
        series = low_map.get(name.lower())
        if series:
            return series
    return []


def _extract_rise_time_ns(time_s: list[float], values: list[float], v_final: float) -> float:
    """Compute 10%-to-90% rise time in nanoseconds using linear interpolation."""
    n = min(len(time_s), len(values))
    if n < 2 or v_final <= 1e-6:
        return 0.0

    v10 = 0.1 * v_final
    v90 = 0.9 * v_final
    t10: float | None = None
    t90: float | None = None

    for i in range(n):
        v = values[i]
        t = time_s[i]
        if t10 is None and v >= v10:
            if i > 0 and values[i] > values[i - 1]:
                frac = (v10 - values[i - 1]) / (values[i] - values[i - 1])
                t10 = time_s[i - 1] + frac * (t - time_s[i - 1])
            else:
                t10 = t
        if t90 is None and v >= v90:
            if i > 0 and values[i] > values[i - 1]:
                frac = (v90 - values[i - 1]) / (values[i] - values[i - 1])
                t90 = time_s[i - 1] + frac * (t - time_s[i - 1])
            else:
                t90 = t
            break

    if t10 is None or t90 is None:
        return 0.0
    return max(0.0, (t90 - t10) * 1e9)


def simulate_mcu_adc_pin_interface(
    v_source_v: float,
    r_source_ohm: float,
    *,
    profile: McuElectricalProfile | None = None,
    c_ext_pf: float = 0.0,
    sample_time_us: float = 1.0,
    tag: str = "ADC1",
    runner: NgspiceRunner | None = None,
) -> McuAdcPinSimResult:
    """Run real ngspice-47 ``.op`` + ``.tran`` on an analog source driving an MCU ADC pin.

    Verifies two physical MCU boundary hazards:
    1. ESD clamp diode conduction (over-voltage above VDD or under-voltage below GND).
    2. SAR ADC sampling-capacitor (``C_SH``) settling error within ``sample_time_us``.
    """
    if r_source_ohm < 0:
        raise ValueError("r_source_ohm must be non-negative")
    if c_ext_pf < 0:
        raise ValueError("c_ext_pf must be non-negative")
    if sample_time_us <= 0:
        raise ValueError("sample_time_us must be positive")

    prof = profile or McuElectricalProfile(family="STM32", vdd_v=3.3)
    sim_runner = runner or NgspiceRunner()
    clean_tag = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in tag).strip("_") or "ADC1"
    tag_low = clean_tag.lower()
    r_src_eff = max(r_source_ohm, 1e-3)

    adc_cards = render_mcu_adc_pin_cards("adc_pin", prof, tag=clean_tag)

    # 1. DC operating point: measure pin voltage and upper/lower ESD clamp injection current
    op_lines: list[str] = [
        f"* QingPingDiao MCU ADC Pin OP ({prof.family} {prof.vdd_v:g}V)",
        f"V_SRC src_in 0 DC {v_source_v:g}",
        f"R_SRC src_in adc_pin {r_src_eff:g}",
    ]
    if c_ext_pf > 0:
        op_lines.append(f"C_EXT adc_pin 0 {c_ext_pf:g}p")
    op_lines.extend(adc_cards)
    op_lines.extend([MCU_ESD_DIODE_MODEL, ".end"])
    op_netlist = "\n".join(op_lines) + "\n"

    op_res = sim_runner.run_netlist(
        op_netlist,
        SimulationRequest(sim_type="op", use_cache=False),
    )

    v_pin_v = op_res.op_voltages.get("adc_pin", 0.0) if op_res.ok else 0.0
    _, op_currents = _parse_op_output(op_res.raw_stdout) if op_res.ok else ({}, {})
    i_hi_a = op_currents.get(f"v_clamp_hi_{tag_low}", 0.0)
    i_lo_a = op_currents.get(f"v_clamp_lo_{tag_low}", 0.0)
    clamp_current_ma = max(abs(i_hi_a), abs(i_lo_a)) * 1e3

    # 2. Transient SAR sampling window: C_SH starts discharged (uic), C_EXT pre-charged to v_pin_v
    t_stop_s = sample_time_us * 1e-6
    t_step_s = max(t_stop_s / 200.0, 1e-11)
    step_str = format_spice_value(t_step_s)
    stop_str = format_spice_value(t_stop_s)

    tran_lines: list[str] = [
        f"* QingPingDiao MCU ADC Pin SAR Settling ({prof.family} {prof.vdd_v:g}V)",
        f"V_SRC src_in 0 DC {v_source_v:g}",
        f"R_SRC src_in adc_pin {r_src_eff:g}",
    ]
    if c_ext_pf > 0:
        tran_lines.append(f"C_EXT adc_pin 0 {c_ext_pf:g}p IC={v_pin_v:g}")
    tran_lines.extend(adc_cards)
    tran_lines.extend(
        [
            MCU_ESD_DIODE_MODEL,
            ".control",
            "set wr_vecnames",
            "set wr_singlescale",
            "option numdgt=7",
            f"tran {step_str} {stop_str} uic",
            f"wrdata qpd_out.dat v(adc_pin) v(mcu_sh_{clean_tag})",
            "quit",
            ".endc",
            ".end",
        ]
    )
    tran_netlist = "\n".join(tran_lines) + "\n"

    tran_res = sim_runner.run_netlist(
        tran_netlist,
        SimulationRequest(
            sim_type="tran",
            tran_step=step_str,
            tran_stop=stop_str,
            use_cache=False,
        ),
    )

    sh_series = (
        _lookup_waveform(tran_res.waveforms, f"v(mcu_sh_{tag_low})", f"mcu_sh_{tag_low}")
        if tran_res.ok
        else []
    )
    v_sh_end_v = sh_series[-1] if sh_series else 0.0
    if abs(v_pin_v) > 1e-3:
        settling_error_pct = abs(v_pin_v - v_sh_end_v) / abs(v_pin_v) * 100.0
    else:
        settling_error_pct = 0.0

    # Evaluate ESD clamp and SAR settling statuses
    esd_status: McuPinStatus = "PASS"
    if clamp_current_ma > prof.esd_i_max_ma:
        esd_status = "FAIL"
    elif clamp_current_ma > 1.0:
        esd_status = "WARN"

    settling_status: McuPinStatus = "PASS"
    if settling_error_pct > 1.0:
        settling_status = "FAIL"
    elif settling_error_pct > 0.1:
        settling_status = "WARN"

    status = _worst_status(esd_status, settling_status)
    if not (op_res.ok and tran_res.ok):
        status = "FAIL"

    advice_parts: list[str] = []
    if esd_status != "PASS":
        direction = "过压（高于 VDD）" if abs(i_hi_a) >= abs(i_lo_a) else "欠压（低于 GND）"
        advice_parts.append(
            f"检测到 {prof.family}({prof.vdd_v:g}V) ADC 引脚 ESD 钳位二极管{direction}导通，"
            f"注入电流 {clamp_current_ma:.2f} mA（引脚电压 {v_pin_v:.2f} V，上限 {prof.esd_i_max_ma:g} mA）；"
            "建议增加电阻分压、串联限流电阻或电平转换电路，防止烧毁 IO 或干扰片内 ADC 基准。"
        )
    if settling_status != "PASS":
        advice_parts.append(
            f"源阻抗 {r_source_ohm:g} Ω 导致 SAR ADC 在 {sample_time_us:g} us 采样窗口内未充分建立"
            f"（建立误差 {settling_error_pct:.2f}%，C_SH={prof.adc_csh_pf:g} pF）；"
            "建议降低源阻抗、增加电压跟随器缓冲、延长 ADC 采样周期或在引脚端并联滤波电容。"
        )
    if not (op_res.ok and tran_res.ok):
        advice_parts.append("ngspice 仿真未正常收敛，请检查输入激励与元件参数。")
    if not advice_parts:
        advice_parts.append(
            f"{prof.family}({prof.vdd_v:g}V) ADC 引脚接口正常：引脚电压 {v_pin_v:.3f} V，"
            f"ESD 钳位电流 {clamp_current_ma:.4f} mA，{sample_time_us:g} us 采样建立误差 {settling_error_pct:.3f}%。"
        )

    return McuAdcPinSimResult(
        mcu_family=prof.family,
        vdd_v=prof.vdd_v,
        v_source_v=v_source_v,
        r_source_ohm=r_source_ohm,
        c_ext_pf=c_ext_pf,
        sample_time_us=sample_time_us,
        v_pin_v=round(v_pin_v, 6),
        v_sh_end_v=round(v_sh_end_v, 6),
        clamp_current_ma=round(clamp_current_ma, 6),
        settling_error_pct=round(settling_error_pct, 4),
        status=status,
        advice=" ".join(advice_parts),
        op_ok=op_res.ok,
        tran_ok=tran_res.ok,
    )


def simulate_mcu_gpio_drive(
    *,
    r_load_ohm: float | None = 1000.0,
    c_load_pf: float = 20.0,
    profile: McuElectricalProfile | None = None,
    r_out_ohm: float | None = None,
    freq_hz: float = 100_000.0,
    duty: float = 0.5,
    rise_ns: float = 10.0,
    fall_ns: float = 10.0,
    runner: NgspiceRunner | None = None,
) -> McuGpioDriveSimResult:
    """Run real ngspice-47 ``.tran`` for an MCU push-pull GPIO driving an R/C load.

    Uses ``build_pwm_stimulus(..., r_out_ohm=...)`` and measures actual high-level voltage,
    peak IO current via ``i(vgpio)``, and 10%-90% rise time.
    """
    if r_load_ohm is not None and r_load_ohm <= 0:
        raise ValueError("r_load_ohm must be positive when provided")
    if c_load_pf < 0:
        raise ValueError("c_load_pf must be non-negative")
    if r_out_ohm is not None and r_out_ohm < 0:
        raise ValueError("r_out_ohm must be non-negative")

    prof = profile or McuElectricalProfile(family="STM32", vdd_v=3.3)
    eff_r_out = prof.gpio_ron_ohm if r_out_ohm is None else r_out_ohm
    sim_runner = runner or NgspiceRunner()

    stim = build_pwm_stimulus(
        "gpio_out",
        freq_hz=freq_hz,
        duty=duty,
        v_high=prof.vdd_v,
        v_low=0.0,
        rise_ns=rise_ns,
        fall_ns=fall_ns,
        name="VGPIO",
        r_out_ohm=eff_r_out,
    )
    stim_cards = _format_stimulus_line(stim)

    pulse_width_s = (1.0 / freq_hz) * duty
    edge_s = max(rise_ns * 1e-9, 1e-9)
    r_eff_rc = max(eff_r_out, 1.0)
    if r_load_ohm is not None and eff_r_out > 0:
        r_eff_rc = (eff_r_out * r_load_ohm) / (eff_r_out + r_load_ohm)
    tau_est_s = r_eff_rc * max(c_load_pf, 1.0) * 1e-12
    t_stop_s = min(pulse_width_s * 0.9, max(15.0 * tau_est_s, 30.0 * edge_s, 200e-9))
    t_step_s = max(min(edge_s / 10.0, t_stop_s / 400.0), t_stop_s / 2000.0, 1e-11)
    step_str = format_spice_value(t_step_s)
    stop_str = format_spice_value(t_stop_s)

    lines: list[str] = [
        f"* QingPingDiao MCU GPIO Drive ({prof.family} {prof.vdd_v:g}V, Rout={eff_r_out:g} Ohm)",
        stim_cards,
    ]
    if r_load_ohm is not None:
        lines.append(f"R_LOAD gpio_out 0 {r_load_ohm:g}")
    else:
        lines.append("R_LEAK gpio_out 0 10Meg")
    if c_load_pf > 0:
        lines.append(f"C_LOAD gpio_out 0 {c_load_pf:g}p")

    lines.extend(
        [
            ".control",
            "set wr_vecnames",
            "set wr_singlescale",
            "option numdgt=7",
            f"tran {step_str} {stop_str}",
            "wrdata qpd_out.dat v(gpio_out) i(vgpio)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    netlist = "\n".join(lines) + "\n"

    res = sim_runner.run_netlist(
        netlist,
        SimulationRequest(
            sim_type="tran",
            tran_step=step_str,
            tran_stop=stop_str,
            use_cache=False,
        ),
    )

    v_series = _lookup_waveform(res.waveforms, "v(gpio_out)", "gpio_out") if res.ok else []
    i_series = _lookup_waveform(res.waveforms, "i(vgpio)", "vgpio#branch", "vgpio") if res.ok else []

    if v_series:
        tail_n = max(1, len(v_series) // 20)
        v_high_actual_v = sum(v_series[-tail_n:]) / float(tail_n)
    else:
        v_high_actual_v = 0.0

    i_peak_ma = max((abs(x) for x in i_series), default=0.0) * 1e3
    rise_time_ns = _extract_rise_time_ns(res.x_values, v_series, v_high_actual_v) if res.ok else 0.0

    sag_pct = (
        max(0.0, (prof.vdd_v - v_high_actual_v) / prof.vdd_v * 100.0)
        if prof.vdd_v > 1e-6
        else 0.0
    )

    curr_status: McuPinStatus = "PASS"
    if i_peak_ma > prof.gpio_i_max_ma:
        curr_status = "FAIL"
    elif i_peak_ma > prof.gpio_i_max_ma * 0.8:
        curr_status = "WARN"

    sag_status: McuPinStatus = "PASS"
    if sag_pct > 25.0:
        sag_status = "FAIL"
    elif sag_pct > 15.0:
        sag_status = "WARN"

    status = _worst_status(curr_status, sag_status)
    if not res.ok:
        status = "FAIL"

    advice_parts: list[str] = []
    if curr_status != "PASS":
        advice_parts.append(
            f"{prof.family} GPIO 峰值输出电流达 {i_peak_ma:.1f} mA，超过单引脚额定上限 {prof.gpio_i_max_ma:g} mA；"
            "建议串联限流电阻或增加 MOSFET/三极管/专用栅极驱动级，避免拉坏 IO 口。"
        )
    if sag_status != "PASS":
        advice_parts.append(
            f"在 {eff_r_out:g} Ω 内阻驱动下，高电平跌落至 {v_high_actual_v:.2f} V（相对 {prof.vdd_v:g} V 跌落 {sag_pct:.1f}%）；"
            "负载过重，建议提高负载阻抗或增加缓冲驱动。"
        )
    if not res.ok:
        advice_parts.append("ngspice 瞬态仿真未正常完成，请检查负载与激励参数。")
    if not advice_parts:
        advice_parts.append(
            f"{prof.family} GPIO 驱动正常：实际高电平 {v_high_actual_v:.3f} V，"
            f"峰值电流 {i_peak_ma:.2f} mA，10%-90% 上升时间 {rise_time_ns:.1f} ns。"
        )

    return McuGpioDriveSimResult(
        mcu_family=prof.family,
        vdd_v=prof.vdd_v,
        r_out_ohm=eff_r_out,
        r_load_ohm=r_load_ohm,
        c_load_pf=c_load_pf,
        v_high_actual_v=round(v_high_actual_v, 6),
        i_peak_ma=round(i_peak_ma, 4),
        rise_time_ns=round(rise_time_ns, 3),
        status=status,
        advice=" ".join(advice_parts),
        ok=res.ok,
    )


@dataclass(frozen=True)
class McuBackPowerSimResult:
    """Real ngspice-47 power-on sequencing & IO parasitic back-powering result."""

    mcu_family: str
    vdd_target_v: float
    v_ext_v: float
    r_series_ohm: float
    t_ext_on_ms: float
    t_mcu_on_ms: float
    peak_backpower_ma: float
    vdd_ghost_peak_v: float
    status: McuPinStatus
    advice: str
    ok: bool


def simulate_mcu_back_powering(
    *,
    v_ext_v: float = 5.0,
    r_series_ohm: float = 100.0,
    profile: McuElectricalProfile | None = None,
    t_ext_on_ms: float = 0.5,
    t_mcu_on_ms: float = 4.0,
    c_vdd_uf: float = 10.0,
    r_vdd_leak_ohm: float = 1000.0,
    t_stop_ms: float = 6.0,
    runner: NgspiceRunner | None = None,
) -> McuBackPowerSimResult:
    """Simulate dual-rail power-on sequencing and IO ESD-diode back-powering in ngspice-47.

    Models an external peripheral rail rising at ``t_ext_on_ms`` while the MCU VDD rail
    remains unpowered until ``t_mcu_on_ms``, measuring peak reverse clamp injection
    current and the parasitic 'ghost voltage' lifted onto the unpowered MCU VDD rail.
    """
    if v_ext_v <= 0.0:
        raise ValueError("v_ext_v must be positive")
    if r_series_ohm <= 0.0:
        raise ValueError("r_series_ohm must be positive")
    if t_ext_on_ms < 0.0 or t_mcu_on_ms < 0.0 or t_stop_ms <= 0.0:
        raise ValueError("timing parameters must be non-negative and t_stop_ms > 0")

    prof = profile if profile is not None else McuElectricalProfile(family="STM32", vdd_v=3.3)
    sim_runner = runner if runner is not None else NgspiceRunner()
    if not sim_runner.ready:
        raise RuntimeError("ngspice binary not available; run `qpd setup-ngspice` first.")

    stop_ms = max(t_stop_ms, t_ext_on_ms + 1.0, t_mcu_on_ms + 1.0)
    t_stop_s = stop_ms * 1e-3
    t_step_s = max(t_stop_s / 600.0, 1e-6)
    t_ext_s = t_ext_on_ms * 1e-3
    t_mcu_s = t_mcu_on_ms * 1e-3
    ramp_s = 100e-6

    # Reverse-blocking regulator output diode prevents unpowered LDO from sinking back-power
    # while allowing normal forward regulation once V_REG_SRC rises to prof.vdd_v.
    netlist = "\n".join([
        "* QingPingDiao MCU Power-On Sequencing & IO Back-Powering Simulation",
        MCU_ESD_DIODE_MODEL,
        ".model D_REG_IDEAL D(Is=1e-6 Rs=0.05 N=0.05)",
        f"V_EXT ext_src 0 PWL(0 0 {t_ext_s:g} 0 {t_ext_s + ramp_s:g} {v_ext_v:g} {t_stop_s:g} {v_ext_v:g})",
        f"R_SER ext_src io_pin {r_series_ohm:g}",
        "D_ESD_HI io_pin esd_hi D_MCU_ESD",
        "V_CLAMP_HI esd_hi vdd_mcu DC 0",
        "D_ESD_LO 0 io_pin D_MCU_ESD",
        f"V_REG_SRC reg_src 0 PWL(0 0 {t_mcu_s:g} 0 {t_mcu_s + ramp_s:g} {prof.vdd_v:g} {t_stop_s:g} {prof.vdd_v:g})",
        "D_REG reg_src vdd_mcu D_REG_IDEAL",
        f"C_VDD vdd_mcu 0 {c_vdd_uf:g}u IC=0",
        f"R_LEAK vdd_mcu 0 {r_vdd_leak_ohm:g}",
        ".control",
        "set wr_vecnames",
        "set wr_singlescale",
        "option numdgt=7",
        f"tran {t_step_s:g} {t_stop_s:g} uic",
        "wrdata qpd_out.dat v(vdd_mcu) v(io_pin) i(v_clamp_hi)",
        "quit",
        ".endc",
        ".end",
        "",
    ])

    res = sim_runner.run_netlist(
        netlist,
        SimulationRequest(
            sim_type="tran",
            tran_step=format_spice_value(t_step_s),
            tran_stop=format_spice_value(t_stop_s),
            use_cache=False,
        ),
    )

    vdd_series = _lookup_waveform(res.waveforms, "v(vdd_mcu)", "vdd_mcu") if res.ok else []
    i_clamp_series = (
        _lookup_waveform(res.waveforms, "i(v_clamp_hi)", "v_clamp_hi#branch", "v_clamp_hi")
        if res.ok
        else []
    )
    xs = res.x_values if res.ok else []

    peak_backpower_ma = max((max(0.0, x) for x in i_clamp_series), default=0.0) * 1e3

    # Measure parasitic ghost voltage lifted on VDD strictly BEFORE MCU regulator turns on
    pre_vdd = [v for t, v in zip(xs, vdd_series) if t < max(t_mcu_s, 1e-9)]
    vdd_ghost_peak_v = max(pre_vdd, default=0.0) if t_ext_on_ms < t_mcu_on_ms else 0.0

    status: McuPinStatus = "PASS"
    if not res.ok or peak_backpower_ma > prof.esd_i_max_ma or vdd_ghost_peak_v >= 1.2:
        status = "FAIL"
    elif peak_backpower_ma > 1.0 or vdd_ghost_peak_v >= 0.6:
        status = "WARN"

    advice_parts: list[str] = []
    if not res.ok:
        advice_parts.append("ngspice 错峰上电瞬态仿真未收敛，请检查参数配置。")
    elif status == "FAIL":
        advice_parts.append(
            f"检测到严重 IO 寄生反灌：外设在 {t_ext_on_ms:g} ms 先于 MCU（{t_mcu_on_ms:g} ms）上电，"
            f"ESD 钳位二极管反灌峰值电流达 {peak_backpower_ma:.2f} mA（上限 {prof.esd_i_max_ma:g} mA），"
            f"未上电 VDD 轨被抬升至 {vdd_ghost_peak_v:.2f} V（可能导致上电复位死锁或烧毁 IO）。"
            "建议：1) 信号线串联 >=10 kΩ 限流电阻；2) 改用支持 Ioff 断电隔离的电平转换芯片（如 TXU0104 / SN74AXC）；"
            "3) 调整上电时序让 MCU VDD 先于外设建立。"
        )
    elif status == "WARN":
        advice_parts.append(
            f"存在轻微 IO 寄生反灌（峰值 {peak_backpower_ma:.2f} mA，VDD 幽灵抬升 {vdd_ghost_peak_v:.2f} V）；"
            "建议适当增大串联限流电阻至 10 kΩ 以上或优化双轨上电时序。"
        )
    else:
        advice_parts.append(
            f"上电时序与防反灌安全：反灌峰值电流仅 {peak_backpower_ma:.3f} mA，"
            f"MCU 未上电阶段 VDD 幽灵电压 {vdd_ghost_peak_v:.3f} V。"
        )

    return McuBackPowerSimResult(
        mcu_family=prof.family,
        vdd_target_v=prof.vdd_v,
        v_ext_v=v_ext_v,
        r_series_ohm=r_series_ohm,
        t_ext_on_ms=t_ext_on_ms,
        t_mcu_on_ms=t_mcu_on_ms,
        peak_backpower_ma=round(peak_backpower_ma, 4),
        vdd_ghost_peak_v=round(vdd_ghost_peak_v, 4),
        status=status,
        advice=" ".join(advice_parts),
        ok=res.ok,
    )
