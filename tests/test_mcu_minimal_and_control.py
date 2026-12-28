"""Tests for Item 3 (MCU minimal-system audit) and Item 4 (MCU closed-loop control SPICE)."""
from __future__ import annotations

import pytest

from qingpingdiao.analysis import (
    McuClosedLoopResult,
    simulate_mcu_closed_loop_control,
)
from qingpingdiao.analysis.audit import audit_mcu_minimal_system
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel
from qingpingdiao.spice.runner import NgspiceRunner


def _comp(des: str, val: str, pins: list[tuple[str, str, str]]) -> SchematicComponent:
    return SchematicComponent(
        id=des,
        designator=des,
        value=val,
        pins=[
            PinConnection(
                pin_number=pn,
                pin_name=name,
                net_name=net,
                spice_node="0" if net.upper() == "GND" else net,
                position=(0.0, 0.0),
            )
            for pn, name, net in pins
        ],
    )


def _sch(components: list[SchematicComponent]) -> SchematicModel:
    return SchematicModel(project_name="mcu_test", components=components)


class TestMcuMinimalSystemAudit:
    def test_no_mcu_returns_empty(self) -> None:
        sch = _sch([_comp("R1", "10k", [("1", "1", "VIN"), ("2", "2", "GND")])])
        assert audit_mcu_minimal_system(sch) == []

    def test_detects_all_five_defects_on_faulty_cw32_board(self) -> None:
        sch = _sch([
            _comp(
                "U1",
                "CW32F030C8T6",
                [
                    ("1", "VDD", "+3V3"),
                    ("2", "VDDA", "VDDA_3V3"),
                    ("3", "BOOT0", "MCU_BOOT0"),
                    ("4", "NRST", "MCU_NRST"),
                    ("5", "I2C1_SDA", "I2C_SDA"),
                    ("6", "I2C1_SCL", "I2C_SCL"),
                    ("7", "OSC_IN", "HSE_IN"),
                    ("8", "OSC_OUT", "HSE_OUT"),
                    ("9", "VSS", "GND"),
                ],
            ),
            # I2C_SCL has an oversized 47k pull-up (too slow for 400 kHz), I2C_SDA has none
            _comp("R_SCL", "47k", [("1", "1", "+3V3"), ("2", "2", "I2C_SCL")]),
            # External crystal without load capacitors
            _comp("Y1", "8MHz", [("1", "1", "HSE_IN"), ("2", "2", "HSE_OUT")]),
        ])
        risks = audit_mcu_minimal_system(sch)
        codes = {r.code for r in risks}
        assert "MCU_BOOT0_FLOATING" in codes
        assert "MCU_NRST_MISSING_CAP" in codes
        assert "MCU_I2C_MISSING_PULLUP" in codes
        assert "MCU_I2C_RISE_TIME_HIGH" in codes
        assert "MCU_VDDA_NO_DECOUPLING" in codes
        assert "MCU_VDD_NO_DECOUPLING" in codes
        assert "MCU_HSE_MISSING_LOAD_CAP" in codes

    def test_clean_stm32_minimal_system_has_zero_risks(self) -> None:
        sch = _sch([
            _comp(
                "U1",
                "STM32F103C8T6",
                [
                    ("1", "VDD", "+3V3"),
                    ("2", "VDDA", "VDDA"),
                    ("3", "BOOT0", "BOOT0_NET"),
                    ("4", "NRST", "NRST_NET"),
                    ("5", "I2C1_SDA", "I2C_SDA"),
                    ("6", "I2C1_SCL", "I2C_SCL"),
                    ("7", "OSC_IN", "OSC_IN"),
                    ("8", "OSC_OUT", "OSC_OUT"),
                    ("9", "VSS", "GND"),
                ],
            ),
            _comp("R_BOOT", "10k", [("1", "1", "BOOT0_NET"), ("2", "2", "GND")]),
            _comp("R_RST", "10k", [("1", "1", "+3V3"), ("2", "2", "NRST_NET")]),
            _comp("C_RST", "100nF", [("1", "1", "NRST_NET"), ("2", "2", "GND")]),
            _comp("R_SDA", "4.7k", [("1", "1", "+3V3"), ("2", "2", "I2C_SDA")]),
            _comp("R_SCL", "4.7k", [("1", "1", "+3V3"), ("2", "2", "I2C_SCL")]),
            _comp("C_VDD", "100nF", [("1", "1", "+3V3"), ("2", "2", "GND")]),
            _comp("C_VDDA", "100nF", [("1", "1", "VDDA"), ("2", "2", "GND")]),
            _comp("Y1", "8MHz", [("1", "1", "OSC_IN"), ("2", "2", "OSC_OUT")]),
            _comp("C_OSC1", "20pF", [("1", "1", "OSC_IN"), ("2", "2", "GND")]),
            _comp("C_OSC2", "20pF", [("1", "1", "OSC_OUT"), ("2", "2", "GND")]),
        ])
        assert audit_mcu_minimal_system(sch) == []

    def test_detects_asymmetric_crystal_caps_and_abnormal_nrst_rc(self) -> None:
        sch = _sch([
            _comp(
                "U1",
                "CH32V203C8T6",
                [
                    ("1", "VDD", "+3V3"),
                    ("2", "NRST", "NRST_NET"),
                    ("3", "OSC_IN", "OSC_IN"),
                    ("4", "OSC_OUT", "OSC_OUT"),
                ],
            ),
            _comp("C_VDD", "100nF", [("1", "1", "+3V3"), ("2", "2", "GND")]),
            # Huge 1M * 10uF = 10s RC constant
            _comp("R_RST", "1M", [("1", "1", "+3V3"), ("2", "2", "NRST_NET")]),
            _comp("C_RST", "10uF", [("1", "1", "NRST_NET"), ("2", "2", "GND")]),
            _comp("Y1", "8MHz", [("1", "1", "OSC_IN"), ("2", "2", "OSC_OUT")]),
            _comp("C_OSC1", "10pF", [("1", "1", "OSC_IN"), ("2", "2", "GND")]),
            _comp("C_OSC2", "47pF", [("1", "1", "OSC_OUT"), ("2", "2", "GND")]),
        ])
        codes = {r.code for r in audit_mcu_minimal_system(sch)}
        assert "MCU_NRST_RC_ABNORMAL" in codes
        assert "MCU_HSE_ASYMMETRIC_CAP" in codes

    def test_decodes_smd_mpns_and_ignores_peripheral_reset_and_spi_lcd_sda(self) -> None:
        sch = _sch([
            _comp(
                "U1",
                "STM32G431RBT6",
                [
                    ("1", "VDD", "+3V3"),
                    ("2", "NRST", "NRST"),
                    ("3", "PB1", "LCD_RESET"),
                    ("4", "PB2", "CTP_RST"),
                    ("5", "PB3", "LCD_SDA"),
                    ("6", "PB4", "LCD_SCK"),
                    ("7", "I2C1_SCL", "IIC1_SCL"),
                    ("8", "OSC_IN", "O_IN"),
                    ("9", "OSC_OUT", "O_OUT"),
                ],
            ),
            _comp("C_VDD", "0603B104K500NT", [("1", "1", "+3V3"), ("2", "2", "GND")]),
            _comp("R_RST", "0603WAF1002T5E", [("1", "1", "+3V3"), ("2", "2", "NRST")]),
            _comp("C_RST", "CGA0603X7R104K500JT", [("1", "1", "NRST"), ("2", "2", "GND")]),
            _comp("R_SCL", "2kΩ", [("1", "1", "+3V3"), ("2", "2", "IIC1_SCL")]),
            _comp("X1", "X32258MSB4SI", [("1", "1", "O_IN"), ("2", "2", "O_OUT")]),
            _comp("C_OSC1", "0603CG220J500NT", [("1", "1", "O_IN"), ("2", "2", "GND")]),
            _comp("C_OSC2", "CAI0603C0G220J500JT", [("1", "1", "O_OUT"), ("2", "2", "GND")]),
        ])
        assert audit_mcu_minimal_system(sch) == []


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
class TestMcuClosedLoopControlSpice:
    def test_pid_closed_loop_regulates_and_handles_load_step(self) -> None:
        res = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            load_step_a=0.5,
            load_step_ms=4.0,
            kp=0.35,
            ki=300.0,
            kd=0.00015,
            f_ctrl_hz=200_000.0,
            soft_start_ms=1.0,
            t_stop_ms=8.0,
        )
        assert isinstance(res, McuClosedLoopResult)
        assert res.status == "PASS"
        assert abs(res.v_final_v - 5.0) < 0.15
        assert res.steady_error_pct < 3.0
        assert res.overshoot_pct < 8.0
        assert not res.oscillating
        assert len(res.time_ms) > 20

    def test_aggressive_pid_triggers_overshoot_or_oscillation_warning(self) -> None:
        res = simulate_mcu_closed_loop_control(
            mode="pid",
            v_in_v=12.0,
            v_target_v=5.0,
            kp=0.05,
            ki=8000.0,
            kd=0.0,
            soft_start_ms=0.05,
            t_stop_ms=8.0,
        )
        assert res.status in ("WARN", "FAIL")
        assert res.overshoot_pct > 5.0 or res.oscillating

    def test_hysteretic_control_regulates_within_band(self) -> None:
        res = simulate_mcu_closed_loop_control(
            mode="hysteretic",
            v_in_v=12.0,
            v_target_v=5.0,
            hyst_v=0.1,
            soft_start_ms=0.8,
            t_stop_ms=6.0,
        )
        assert abs(res.v_final_v - 5.0) < 0.25
        assert res.peak_inductor_current_a > 0.5

    def test_soft_start_reduces_inrush_and_overshoot(self) -> None:
        hard = simulate_mcu_closed_loop_control(
            mode="soft_start",
            v_in_v=12.0,
            v_target_v=5.0,
            soft_start_ms=0.01,
            t_stop_ms=5.0,
        )
        soft = simulate_mcu_closed_loop_control(
            mode="soft_start",
            v_in_v=12.0,
            v_target_v=5.0,
            soft_start_ms=1.5,
            t_stop_ms=5.0,
        )
        assert soft.peak_inductor_current_a < hard.peak_inductor_current_a
        assert soft.overshoot_pct < hard.overshoot_pct
