"""Advanced real ngspice-47 tests for MCU digital PID, Bode, auto-tuner, and FOC current loop."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from qingpingdiao.analysis.mcu_control import (
    McuClosedLoopResult,
    McuFocCurrentLoopResult,
    McuLoopStabilityResult,
    McuPidTuneResult,
    autotune_mcu_pid,
    render_foc_pi_c_header,
    render_pid_c_header,
    simulate_mcu_closed_loop_control,
    simulate_mcu_control_bode,
    simulate_mcu_foc_current_loop,
)
from qingpingdiao.spice.runner import NgspiceRunner


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
class TestMcuDigitalPidAdvanced:
    def test_low_control_frequency_increases_overshoot_and_degrades_stability(self) -> None:
        fast = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            kp=0.35,
            ki=350.0,
            kd=0.00015,
            soft_start_ms=0.3,
            t_stop_ms=8.0,
            f_ctrl_hz=50_000.0,
            pwm_bits=12,
            anti_windup=True,
        )
        slow = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            kp=0.35,
            ki=350.0,
            kd=0.00015,
            soft_start_ms=0.3,
            t_stop_ms=8.0,
            f_ctrl_hz=2_000.0,
            pwm_bits=12,
            anti_windup=True,
        )
        assert isinstance(fast, McuClosedLoopResult)
        assert fast.f_ctrl_hz == 50_000.0
        assert slow.f_ctrl_hz == 2_000.0
        assert slow.overshoot_pct > fast.overshoot_pct + 2.0

    def test_low_pwm_bits_quantization_runs_cleanly(self) -> None:
        res = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            kp=0.015,
            ki=120.0,
            kd=0.0,
            f_ctrl_hz=20_000.0,
            pwm_bits=6,
            anti_windup=True,
        )
        assert res.pwm_bits == 6
        assert abs(res.v_final_v - 5.0) < 0.35

    def test_anti_windup_reduces_startup_overshoot_under_high_ki(self) -> None:
        no_aw = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            kp=0.15,
            ki=3500.0,
            kd=0.00005,
            soft_start_ms=0.05,
            t_stop_ms=8.0,
            f_ctrl_hz=20_000.0,
            pwm_bits=12,
            anti_windup=False,
        )
        with_aw = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            kp=0.15,
            ki=3500.0,
            kd=0.00005,
            soft_start_ms=0.05,
            t_stop_ms=8.0,
            f_ctrl_hz=20_000.0,
            pwm_bits=12,
            anti_windup=True,
        )
        assert no_aw.anti_windup is False
        assert with_aw.anti_windup is True
        assert with_aw.overshoot_pct < no_aw.overshoot_pct

    def test_bode_stability_metrics_and_digital_delay_phase_erosion(self) -> None:
        bode_fast = simulate_mcu_control_bode(
            v_in_v=12.0,
            l_uh=47.0,
            c_uf=100.0,
            kp=0.35,
            ki=280.0,
            kd=0.00015,
            f_ctrl_hz=50_000.0,
        )
        bode_slow = simulate_mcu_control_bode(
            v_in_v=12.0,
            l_uh=47.0,
            c_uf=100.0,
            kp=0.35,
            ki=280.0,
            kd=0.00015,
            f_ctrl_hz=2_000.0,
        )
        assert isinstance(bode_fast, McuLoopStabilityResult)
        assert bode_fast.crossover_hz is not None and math.isfinite(bode_fast.crossover_hz)
        assert bode_fast.phase_margin_deg is not None and math.isfinite(bode_fast.phase_margin_deg)
        assert bode_fast.gain_margin_db is not None and math.isfinite(bode_fast.gain_margin_db)
        assert bode_slow.phase_margin_deg is not None
        # Lower control frequency adds larger Ts delay -> measurably lower phase margin
        assert bode_slow.phase_margin_deg < bode_fast.phase_margin_deg - 10.0

    def test_autotune_pid_converges_to_pass_and_exports_c99_header(self, tmp_path: Path) -> None:
        out_header = tmp_path / "pid_cfg.h"
        res = autotune_mcu_pid(
            v_in_v=12.0,
            v_target_v=5.0,
            l_uh=47.0,
            c_uf=100.0,
            load_step_a=0.5,
            load_step_ms=4.0,
            f_ctrl_hz=20_000.0,
            pwm_bits=12,
            export_header_path=out_header,
        )
        assert isinstance(res, McuPidTuneResult)
        assert res.sim_result.status == "PASS"
        assert res.bode_result.status == "PASS"
        assert res.bode_result.crossover_hz is not None
        assert res.bode_result.phase_margin_deg is not None
        assert res.bode_result.phase_margin_deg >= 45.0
        assert res.header_path == str(out_header)
        assert out_header.exists()
        header_text = out_header.read_text(encoding="utf-8")
        assert "#ifndef QPD_PID_CFG_H" in header_text
        assert "QPD_PID_B0" in header_text
        assert "qpd_pid_step" in header_text
        assert header_text == res.c_header

    def test_foc_current_loop_tracks_20a_and_detects_adc_saturation(self) -> None:
        nominal = simulate_mcu_foc_current_loop(
            v_bus_v=24.0,
            r_phase_ohm=0.25,
            l_phase_uh=120.0,
            r_shunt_ohm=0.005,
            csa_gain=20.0,
            i_target_a=20.0,
            f_ctrl_hz=20_000.0,
        )
        assert isinstance(nominal, McuFocCurrentLoopResult)
        assert nominal.status == "PASS"
        assert nominal.adc_saturated is False
        assert abs(nominal.i_final_a - 20.0) < 0.6
        assert nominal.steady_error_pct < 3.0
        assert 1.5 < nominal.v_sense_final_v < 2.5
        assert "#ifndef QPD_FOC_PI_CFG_H" in nominal.c_header
        assert "qpd_foc_pi_step" in nominal.c_header

        saturated = simulate_mcu_foc_current_loop(
            v_bus_v=24.0,
            r_phase_ohm=0.25,
            l_phase_uh=120.0,
            r_shunt_ohm=0.005,
            csa_gain=40.0,
            i_target_a=20.0,
            f_ctrl_hz=20_000.0,
        )
        assert saturated.adc_saturated is True
        assert saturated.status == "FAIL"
        assert saturated.v_sense_final_v > 3.2

        # Bidirectional mid-rail biased FOC (v_ref_v=1.65V) shifts CSA output by +1.65V
        biased = simulate_mcu_foc_current_loop(
            v_bus_v=24.0,
            r_phase_ohm=0.25,
            l_phase_uh=120.0,
            r_shunt_ohm=0.005,
            csa_gain=10.0,
            v_ref_v=1.65,
            i_target_a=20.0,
            f_ctrl_hz=20_000.0,
        )
        assert biased.v_ref_v == pytest.approx(1.65)
        assert biased.status == "PASS"
        assert abs(biased.v_sense_final_v - 2.65) < 0.15

    def test_autotune_low_esr_high_q_buck_passes_both_transient_and_bode(self) -> None:
        """Low-ESR MLCC Buck (e.g. OpenUPS 4.7uH/54uF, ESR=5.8mOhm) must pass both transient and Bode."""
        res = autotune_mcu_pid(
            v_in_v=19.0,
            v_target_v=12.0,
            l_uh=4.7,
            c_uf=54.0,
            r_esr_ohm=0.0058,
            r_dcr_ohm=0.05,
            r_load_ohm=5.0,
            load_step_a=0.5,
            load_step_ms=4.0,
            f_ctrl_hz=20_000.0,
            pwm_bits=12,
        )
        assert res.sim_result.status == "PASS"
        assert res.bode_result.status == "PASS"
        assert res.bode_result.phase_margin_deg is not None
        assert res.bode_result.phase_margin_deg >= 45.0
        assert res.bode_result.gain_margin_db is not None
        assert res.bode_result.gain_margin_db >= 6.0

    def test_12bit_pwm_quantization_active_and_1p5_ts_delay(self) -> None:
        """12-bit PWM quantization must not be bypassed and digital delay must be 1.5 * Ts."""
        from qingpingdiao.analysis.mcu_control import _build_bode_netlist, _build_control_netlist

        cir = _build_control_netlist(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            l_uh=47.0,
            c_uf=100.0,
            r_esr_ohm=0.05,
            r_dcr_ohm=0.08,
            r_load_ohm=5.0,
            load_step_a=0.0,
            load_step_ms=4.0,
            kp=0.025,
            ki=180.0,
            kd=0.0000025,
            hyst_v=0.08,
            soft_start_ms=1.0,
            t_stop_ms=8.0,
            f_ctrl_hz=20_000.0,
            pwm_bits=12,
            anti_windup=True,
            wrdata_path=Path("out.dat"),
        )
        assert "TD=7.5e-05" in cir  # 1.5 / 20000 = 75 us
        assert "sin(" in cir  # 12-bit quantization staircase active

        bode_cir = _build_bode_netlist(
            v_in_v=12.0,
            l_uh=47.0,
            c_uf=100.0,
            r_esr_ohm=0.05,
            r_dcr_ohm=0.08,
            r_load_ohm=5.0,
            kp=0.025,
            ki=180.0,
            kd=0.0000025,
            f_ctrl_hz=20_000.0,
            wrdata_path=Path("bode.dat"),
        )
        assert "1.875e-08" in bode_cir  # (1.5 * 50us / 4) / 1000 Ohm = 18.75 nF


def test_c99_header_renderers_contain_expected_symbols() -> None:
    pid_h = render_pid_c_header(kp=0.35, ki=280.0, kd=0.00015, f_ctrl_hz=20_000.0, pwm_bits=12)
    assert "QPD_PID_CFG_H" in pid_h
    assert "QPD_PID_B0" in pid_h
    assert "QPD_PID_B1" in pid_h
    assert "QPD_PID_B2" in pid_h
    assert "qpd_pid_step" in pid_h

    foc_h = render_foc_pi_c_header(kp_i=0.9, ki_i=1800.0, f_ctrl_hz=20_000.0)
    assert "QPD_FOC_PI_CFG_H" in foc_h
    assert "QPD_FOC_KP_I" in foc_h
    assert "qpd_foc_pi_step" in foc_h
