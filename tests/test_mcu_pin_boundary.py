"""Tests for Pin-Level IBIS-lite MCU boundary modeling and real ngspice-47 pin simulation."""
from __future__ import annotations

import pytest

from qingpingdiao.analysis.embedded import (
    build_mcu_gpio_stimulus,
    build_pwm_stimulus,
    simulate_mcu_adc_pin_interface,
    simulate_mcu_gpio_drive,
)
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet
from qingpingdiao.spice.mcu_pins import (
    McuElectricalProfile,
    classify_mcu_pin_role,
    extract_mcu_boundary_pins,
    infer_mcu_profile,
)
from qingpingdiao.spice.runner import NgspiceRunner, _format_stimulus_line
from qingpingdiao.spice.subcircuit import (
    extract_analog_subcircuit,
    is_digital_boundary_component,
)


def _pin(num: str, name: str, net: str) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node="0" if net.upper() == "GND" else net,
        position=(0, 0),
        connected=True,
    )


def _make_mcu_analog_schematic(mcu_value: str) -> SchematicModel:
    """Build a minimal mixed-signal schematic: MCU + resistor divider ADC sensor + PWM RC filter."""
    mcu = SchematicComponent(
        id="u1",
        designator="U1",
        value=mcu_value,
        manufacturer_part=mcu_value,
        pins=[
            _pin("1", "VDD", "VCC_3V3"),
            _pin("2", "VSS", "GND"),
            _pin("3", "PA0_ADC0", "VSENSE_ADC"),
            _pin("4", "PA8_TIM1_CH1", "PWM_GATE"),
            _pin("5", "PB6_SCL", "I2C_SCL"),
            _pin("6", "SWDIO", "SWD_IO"),
        ],
    )
    r1 = SchematicComponent(
        id="r1",
        designator="R1",
        value="10k",
        numeric_value=10_000.0,
        spice_value="10k",
        pins=[_pin("1", "1", "VIN_5V"), _pin("2", "2", "VSENSE_ADC")],
    )
    r2 = SchematicComponent(
        id="r2",
        designator="R2",
        value="10k",
        numeric_value=10_000.0,
        spice_value="10k",
        pins=[_pin("1", "1", "VSENSE_ADC"), _pin("2", "2", "GND")],
    )
    r3 = SchematicComponent(
        id="r3",
        designator="R3",
        value="1k",
        numeric_value=1_000.0,
        spice_value="1k",
        pins=[_pin("1", "1", "PWM_GATE"), _pin("2", "2", "GATE_RC")],
    )
    c1 = SchematicComponent(
        id="c1",
        designator="C1",
        value="1n",
        numeric_value=1e-9,
        spice_value="1n",
        pins=[_pin("1", "1", "GATE_RC"), _pin("2", "2", "GND")],
    )

    nets = {
        "VCC_3V3": SchematicNet(name="VCC_3V3", spice_node="VCC_3V3", is_power=True),
        "VIN_5V": SchematicNet(name="VIN_5V", spice_node="VIN_5V", is_power=True),
        "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        "VSENSE_ADC": SchematicNet(name="VSENSE_ADC", spice_node="VSENSE_ADC"),
        "PWM_GATE": SchematicNet(name="PWM_GATE", spice_node="PWM_GATE"),
        "GATE_RC": SchematicNet(name="GATE_RC", spice_node="GATE_RC"),
        "I2C_SCL": SchematicNet(name="I2C_SCL", spice_node="I2C_SCL"),
        "SWD_IO": SchematicNet(name="SWD_IO", spice_node="SWD_IO"),
    }
    return SchematicModel(
        project_name=f"test_{mcu_value}",
        components=[mcu, r1, r2, r3, c1],
        nets=nets,
    )


# ---------------------------------------------------------------------------
# 1. Chinese / maker MCU detection, profile inference & boundary extraction
# ---------------------------------------------------------------------------

_NEW_MCU_CASES: list[tuple[str, float]] = [
    ("CW32F030C8T6", 3.3),
    ("CH32V003F4P6", 3.3),
    ("PY32F002AF15P6", 3.3),
    ("STC8G1K08-36I-SOP8", 5.0),
    ("MM32F0140C4P", 3.3),
    ("APM32F103C8T6", 3.3),
    ("HC32L130E8PA", 3.3),
    ("AIR001", 3.3),
    ("NRF52840-QIAA", 3.3),
    ("ATMEGA328P-AU", 5.0),
]


@pytest.mark.parametrize(("mcu_part", "expected_vdd"), _NEW_MCU_CASES)
def test_chinese_and_maker_mcu_boundary_and_profile(mcu_part: str, expected_vdd: float) -> None:
    """All newly supported Chinese & maker MCUs are recognized, stripped, and profiled accurately."""
    schematic = _make_mcu_analog_schematic(mcu_part)
    mcu = schematic.get_component("U1")
    assert mcu is not None

    assert is_digital_boundary_component(mcu) is True

    profile = infer_mcu_profile(mcu)
    assert profile is not None
    assert profile.vdd_v == pytest.approx(expected_vdd)

    sub = extract_analog_subcircuit(schematic, seed_nets=["VSENSE_ADC", "PWM_GATE"])
    sub_des = {c.designator for c in sub.components}
    assert "U1" not in sub_des
    assert {"R1", "R2", "R3", "C1"}.issubset(sub_des)

    boundary_pins = extract_mcu_boundary_pins(schematic, sub)
    by_net = {bp.net_name: bp for bp in boundary_pins}
    assert "VSENSE_ADC" in by_net
    assert "PWM_GATE" in by_net
    assert "VCC_3V3" not in by_net
    assert "GND" not in by_net
    assert by_net["VSENSE_ADC"].role == "adc"
    assert by_net["PWM_GATE"].role == "pwm_gpio"
    assert by_net["VSENSE_ADC"].profile.vdd_v == pytest.approx(expected_vdd)


@pytest.mark.parametrize("non_mcu_part", ["W25Q64JV", "SSD1306_OLED", "CH340C", "USB_TYPE_C"])
def test_non_mcu_digital_parts_return_none_profile(non_mcu_part: str) -> None:
    comp = SchematicComponent(id="u_dig", designator="U2", value=non_mcu_part)
    assert infer_mcu_profile(comp) is None


def test_classify_mcu_pin_role_covers_all_roles() -> None:
    assert classify_mcu_pin_role("PA0", "VSENSE_BATT") == "adc"
    assert classify_mcu_pin_role("PB12", "IA") == "adc"
    assert classify_mcu_pin_role("PB13", "IB") == "adc"
    assert classify_mcu_pin_role("PB14", "IC") == "adc"
    assert classify_mcu_pin_role("PB1", "IBUS") == "adc"
    assert classify_mcu_pin_role("PA3", "VBUS_SENSE") == "adc"
    assert classify_mcu_pin_role("PB6", "I2C_SCL") == "i2c_od"
    assert classify_mcu_pin_role("PA8", "PWM_BUCK") == "pwm_gpio"
    assert classify_mcu_pin_role("SWDIO", "SWD_IO") == "other"


# ---------------------------------------------------------------------------
# 2. Stimulus formatting: backward-compatible PWM vs finite-Rout MCU GPIO
# ---------------------------------------------------------------------------


def test_pulse_stimulus_r_out_ohm_rendering() -> None:
    """Default r_out_ohm=0 keeps exact legacy card; r_out_ohm>0 emits internal node + R_OUT."""
    ideal = build_pwm_stimulus("PWM_OUT", freq_hz=10_000.0, duty=0.5, v_high=3.3, name="VPWM")
    assert "r_out_ohm" not in ideal.params
    ideal_card = _format_stimulus_line(ideal)
    assert "\n" not in ideal_card
    assert ideal_card.startswith("VPWM PWM_OUT 0 PULSE(")

    cw32 = McuElectricalProfile(family="CW32", vdd_v=3.3, gpio_ron_ohm=33.0)
    gpio = build_mcu_gpio_stimulus("GATE_IN", freq_hz=50_000.0, profile=cw32, name="VGPIO")
    assert gpio.params["r_out_ohm"] == pytest.approx(33.0)
    gpio_cards = _format_stimulus_line(gpio).splitlines()
    assert len(gpio_cards) == 2
    assert gpio_cards[0].startswith("VGPIO VGPIO_INT 0 PULSE(")
    assert gpio_cards[1] == "R_OUT_VGPIO VGPIO_INT GATE_IN 33"


# ---------------------------------------------------------------------------
# 3. Real ngspice-47 physics verification (zero mocks)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ngspice_runner() -> NgspiceRunner:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice binary not available")
    return runner


def test_real_ngspice_adc_esd_clamp_overvoltage_vs_safe(ngspice_runner: NgspiceRunner) -> None:
    """5.0V via 100 Ohm into 3.3V CW32/STM32 ADC conducts >5 mA (FAIL); 2.5V is safe (PASS)."""
    cw32_profile = McuElectricalProfile(family="CW32", vdd_v=3.3)

    overvolt = simulate_mcu_adc_pin_interface(
        v_source_v=5.0,
        r_source_ohm=100.0,
        profile=cw32_profile,
        sample_time_us=1.0,
        runner=ngspice_runner,
    )
    assert overvolt.op_ok and overvolt.tran_ok
    assert overvolt.clamp_current_ma > 5.0
    assert overvolt.v_pin_v < 4.3  # clamped near VDD + Vf + I*Rs
    assert overvolt.status == "FAIL"
    assert "ESD" in overvolt.advice or "钳位" in overvolt.advice

    safe = simulate_mcu_adc_pin_interface(
        v_source_v=2.5,
        r_source_ohm=100.0,
        profile=cw32_profile,
        sample_time_us=1.0,
        runner=ngspice_runner,
    )
    assert safe.op_ok and safe.tran_ok
    assert safe.clamp_current_ma < 0.01
    assert safe.v_pin_v == pytest.approx(2.5, abs=1e-2)
    assert safe.status == "PASS"

    # 5.0V AVR/STC8 MCU tolerates 4.5V safely without ESD conduction
    avr_profile = McuElectricalProfile(family="ATMEGA", vdd_v=5.0)
    avr_safe = simulate_mcu_adc_pin_interface(
        v_source_v=4.5,
        r_source_ohm=100.0,
        profile=avr_profile,
        sample_time_us=1.0,
        runner=ngspice_runner,
    )
    assert avr_safe.clamp_current_ma < 0.01
    assert avr_safe.status == "PASS"


def test_real_ngspice_adc_high_source_impedance_settling(ngspice_runner: NgspiceRunner) -> None:
    """100k source into 8 pF SAR ADC with 1 us window fails settling; 1k source passes."""
    stm32_profile = McuElectricalProfile(family="STM32", vdd_v=3.3, adc_rain_ohm=1000.0, adc_csh_pf=8.0)

    high_z = simulate_mcu_adc_pin_interface(
        v_source_v=2.0,
        r_source_ohm=100_000.0,
        profile=stm32_profile,
        sample_time_us=1.0,
        runner=ngspice_runner,
    )
    assert high_z.op_ok and high_z.tran_ok
    assert high_z.clamp_current_ma < 0.01
    assert high_z.settling_error_pct > 10.0  # exp(-1us / (101k*8pF)) ~= 29%
    assert high_z.status in ("WARN", "FAIL")
    assert "采样" in high_z.advice or "源阻抗" in high_z.advice

    low_z = simulate_mcu_adc_pin_interface(
        v_source_v=2.0,
        r_source_ohm=1_000.0,
        profile=stm32_profile,
        sample_time_us=1.0,
        runner=ngspice_runner,
    )
    assert low_z.op_ok and low_z.tran_ok
    assert low_z.settling_error_pct < 0.1
    assert low_z.status == "PASS"

    # Adding a 1 nF external reservoir capacitor dramatically improves settling even at 100k source
    with_cap = simulate_mcu_adc_pin_interface(
        v_source_v=2.0,
        r_source_ohm=100_000.0,
        c_ext_pf=1000.0,
        profile=stm32_profile,
        sample_time_us=1.0,
        runner=ngspice_runner,
    )
    assert with_cap.op_ok and with_cap.tran_ok
    assert with_cap.settling_error_pct < high_z.settling_error_pct / 5.0


def test_real_ngspice_gpio_heavy_load_vs_light_load_and_gate_rise_time(
    ngspice_runner: NgspiceRunner,
) -> None:
    """33 Ohm GPIO into 50 Ohm sags & exceeds 20 mA; 1 kOhm passes; 33 Ohm slows 1 nF gate edge."""
    stm32_profile = McuElectricalProfile(family="STM32", vdd_v=3.3, gpio_ron_ohm=33.0, gpio_i_max_ma=20.0)

    heavy = simulate_mcu_gpio_drive(
        r_load_ohm=50.0,
        c_load_pf=20.0,
        profile=stm32_profile,
        runner=ngspice_runner,
    )
    assert heavy.ok
    assert heavy.v_high_actual_v < 2.2  # 3.3 * 50 / 83 ~= 1.99 V
    assert heavy.i_peak_ma > 20.0
    assert heavy.status in ("WARN", "FAIL")
    assert heavy.status == "FAIL"
    assert "电流" in heavy.advice or "跌落" in heavy.advice

    light = simulate_mcu_gpio_drive(
        r_load_ohm=1000.0,
        c_load_pf=20.0,
        profile=stm32_profile,
        runner=ngspice_runner,
    )
    assert light.ok
    assert light.v_high_actual_v > 3.1
    assert light.i_peak_ma < 20.0
    assert light.status == "PASS"

    # 1 nF MOSFET gate load: finite 33 Ohm output resistance measurably slows rise time vs 0 Ohm
    gate_real = simulate_mcu_gpio_drive(
        r_load_ohm=10_000.0,
        c_load_pf=1000.0,
        profile=stm32_profile,
        r_out_ohm=33.0,
        rise_ns=5.0,
        runner=ngspice_runner,
    )
    gate_ideal = simulate_mcu_gpio_drive(
        r_load_ohm=10_000.0,
        c_load_pf=1000.0,
        profile=stm32_profile,
        r_out_ohm=0.0,
        rise_ns=5.0,
        runner=ngspice_runner,
    )
    assert gate_real.ok and gate_ideal.ok
    assert gate_real.rise_time_ns > gate_ideal.rise_time_ns * 5.0
    assert gate_real.rise_time_ns > 40.0  # ~2.2 * 33 Ohm * 1 nF ~= 72.6 ns
