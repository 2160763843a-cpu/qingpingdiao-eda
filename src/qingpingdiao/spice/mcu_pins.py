"""Pin-level IBIS-lite MCU electrical boundary models and SPICE card generators.

When an analog/power subcircuit is extracted from a mixed-signal board, stripped MCUs
still impose real electrical loads on boundary nets: ESD clamp diodes to VDD/GND,
SAR ADC sampling impedance (R_AIN + C_SH), and finite GPIO drive / current limits.
This module infers MCU electrical profiles, identifies boundary signal pins connecting
stripped MCUs to an extracted analog subcircuit, and emits ngspice-compatible SPICE
cards for clamp current and settling verification.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from qingpingdiao.eda.eprj3_parser import is_ground_net, is_power_net
from qingpingdiao.eda.models import SchematicComponent, SchematicModel

McuPinRole = Literal["adc", "pwm_gpio", "i2c_od", "other"]

MCU_ESD_DIODE_MODEL = ".model D_MCU_ESD D(Is=1e-9 Rs=10 N=1.05)"


@dataclass(frozen=True)
class McuElectricalProfile:
    """IBIS-lite electrical parameters for an MCU/SoC I/O and ADC boundary."""

    family: str
    vdd_v: float
    gpio_ron_ohm: float = 33.0
    gpio_i_max_ma: float = 20.0
    adc_rain_ohm: float = 1000.0
    adc_csh_pf: float = 8.0
    esd_vf_v: float = 0.3
    esd_i_max_ma: float = 5.0


@dataclass(frozen=True)
class McuBoundaryPin:
    """A signal pin on a stripped MCU that borders an extracted analog subcircuit."""

    mcu_designator: str
    mcu_value: str
    pin_number: str
    pin_name: str
    net_name: str
    role: McuPinRole
    profile: McuElectricalProfile


# Ordered with more-specific prefixes before shorter ones (e.g. STC89 before STC8,
# LPC17/LPC11 before LPC8). Non-MCU digital parts (W25Q, OLED, USB, SWD, CH340, etc.)
# are intentionally excluded so infer_mcu_profile() returns None for them.
_MCU_FAMILY_PROFILES: tuple[tuple[str, float], ...] = (
    # 5.0 V classic 8-bit / AVR / USB-8051 MCUs
    ("STC89", 5.0),
    ("STC15", 5.0),
    ("STC12", 5.0),
    ("STC8", 5.0),
    ("ATMEGA", 5.0),
    ("ATTINY", 5.0),
    ("CH55", 5.0),
    # 3.3 V ARM / RISC-V / BLE / Wi-Fi / MSP430 MCUs & SoCs
    ("STM32", 3.3),
    ("CW32", 3.3),
    ("CH32", 3.3),
    ("CH58", 3.3),
    ("CH59", 3.3),
    ("PY32", 3.3),
    ("ESP32", 3.3),
    ("GD32", 3.3),
    ("AT32", 3.3),
    ("RP2040", 3.3),
    ("MM32", 3.3),
    ("APM32", 3.3),
    ("HC32", 3.3),
    ("AIR001", 3.3),
    ("AIR32", 3.3),
    ("N32G", 3.3),
    ("HK32", 3.3),
    ("STC32", 3.3),
    ("NRF52", 3.3),
    ("NRF51", 3.3),
    ("MSP430", 3.3),
    ("LPC17", 3.3),
    ("LPC11", 3.3),
    ("LPC8", 3.3),
    ("AB5301", 3.3),
)

_ADC_RE = re.compile(
    r"(?:^|[^A-Z0-9])("
    r"V?ADC\w*|AIN\d*|VSENSE\d*|ISENSE\d*|CSENSE\d*|SENSE\d*|NTC\d*|TEMP\d*|SHUNT\d*|ANALOG\w*|"
    r"V_SENSE\w*|I_SENSE\w*|VBAT_MON\w*|VBUS_MON\w*|VIN_MON\w*|VOUT_MON\w*|IOUT_MON\w*|BATT_MON\w*|"
    r"IA|IB|IC|IU|IV|IW|IBUS|I_A|I_B|I_C|I_U|I_V|I_W|I_BUS|IPHA|IPHB|IPHC|BEMF\w*|"
    r"VBUS_SENSE\w*|VBUS_ADC\w*"
    r")(?:[^A-Z0-9]|$)"
)
_I2C_OD_RE = re.compile(
    r"(?:^|[^A-Z0-9])(SDA\d*|SCL\d*|I2C\w*|IIC\w*|SMB\w*|OPEN_DRAIN|OD)(?:[^A-Z0-9]|$)"
)
_PWM_GPIO_EXPLICIT_RE = re.compile(
    r"(?:^|[^A-Z0-9])("
    r"PWM\d*|TIM\d*|GATE\d*|DRV\d*|CTRL\d*|EN\d*|ENABLE|LED\d*|BUZZ\w*|BEEP\w*|"
    r"RELAY\d*|GPIO\d*|IO\d+|KEY\d*|BTN\d*"
    r")(?:[^A-Z0-9]|$)"
)
_NON_GPIO_PERIPH_RE = re.compile(
    r"(?:^|[^A-Z0-9])("
    r"SWDIO|SWCLK|SWO|JTAG|TMS|TCK|TDI|TDO|NRST|RESET|RST|BOOT\d*|"
    r"OSC\w*|XTAL\w*|HSE\w*|LSE\w*|CLK\w*|"
    r"UART\d*|USART\d*|TXD\d*|RXD\d*|TX\d*|RX\d*|"
    r"SPI\d*|MOSI\d*|MISO\d*|SCK\d*|SCLK\d*|NSS\d*|"
    r"USB\w*|DP|DM|D_P|D_N|CAN\w*"
    r")(?:[^A-Z0-9]|$)"
)
_PORT_PIN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(P[A-K]\d{1,2}|P[0-7][._]\d)(?:[^A-Z0-9]|$)"
)
_SPICE_TAG_RE = re.compile(r"[^A-Za-z0-9_]")


def infer_mcu_profile(comp: SchematicComponent) -> McuElectricalProfile | None:
    """Infer an IBIS-lite electrical profile for an MCU/SoC component.

    Returns ``None`` for non-MCU digital boundary parts (e.g. ``W25Q``, ``OLED``,
    ``USB``, ``SWD``, ``CH340``) and for analog/passive components.
    """
    hay = f"{comp.value} {comp.manufacturer_part}".upper()
    for family, vdd_v in _MCU_FAMILY_PROFILES:
        if family in hay:
            return McuElectricalProfile(family=family, vdd_v=vdd_v)
    return None


def classify_mcu_pin_role(pin_name: str, net_name: str) -> McuPinRole:
    """Classify an MCU boundary pin into ``adc``, ``pwm_gpio``, ``i2c_od``, or ``other``."""
    combined = f"{pin_name} {net_name}".upper()
    if _ADC_RE.search(combined):
        return "adc"
    if _I2C_OD_RE.search(combined):
        return "i2c_od"
    if _PWM_GPIO_EXPLICIT_RE.search(combined):
        return "pwm_gpio"
    if _NON_GPIO_PERIPH_RE.search(combined):
        return "other"
    if _PORT_PIN_RE.search(combined):
        return "pwm_gpio"
    return "other"


def extract_mcu_boundary_pins(
    schematic: SchematicModel,
    subcircuit: SchematicModel,
) -> list[McuBoundaryPin]:
    """Find all non-power/non-ground signal nets in ``subcircuit`` bordering a stripped MCU."""
    sub_designators = {comp.designator for comp in subcircuit.components}

    sub_signal_nets: set[str] = set()
    for net_name, net in subcircuit.nets.items():
        if not net_name or net.is_ground or net.is_power:
            continue
        if is_ground_net(net_name) or is_power_net(net_name):
            continue
        sub_signal_nets.add(net_name)
    for comp in subcircuit.components:
        for pin in comp.pins:
            nn = pin.net_name
            if not nn or pin.no_connect or not pin.connected:
                continue
            if is_ground_net(nn) or is_power_net(nn):
                continue
            net_obj = subcircuit.nets.get(nn)
            if net_obj is not None and (net_obj.is_ground or net_obj.is_power):
                continue
            sub_signal_nets.add(nn)

    if not sub_signal_nets:
        return []

    boundary_pins: list[McuBoundaryPin] = []
    seen: set[tuple[str, str, str]] = set()
    for comp in schematic.components:
        if comp.designator in sub_designators:
            continue
        profile = infer_mcu_profile(comp)
        if profile is None:
            continue
        for pin in comp.pins:
            nn = pin.net_name
            if not nn or pin.no_connect or not pin.connected:
                continue
            if nn not in sub_signal_nets:
                continue
            key = (comp.designator, pin.pin_number, nn)
            if key in seen:
                continue
            seen.add(key)
            boundary_pins.append(
                McuBoundaryPin(
                    mcu_designator=comp.designator,
                    mcu_value=comp.value,
                    pin_number=pin.pin_number,
                    pin_name=pin.pin_name,
                    net_name=nn,
                    role=classify_mcu_pin_role(pin.pin_name, nn),
                    profile=profile,
                )
            )
    return boundary_pins


def _sanitize_tag(tag: str) -> str:
    cleaned = _SPICE_TAG_RE.sub("_", tag).strip("_")
    return cleaned or "ADC1"


def render_mcu_adc_pin_cards(
    node: str,
    profile: McuElectricalProfile,
    tag: str = "ADC1",
) -> list[str]:
    """Emit ngspice-47 SPICE cards modeling an MCU ADC pin's ESD clamps and SAR RC load.

    Nodes & ammeters emitted (for sanitized ``<tag>``):
    - ``V_VDD_<tag>``: dedicated clamp supply at ``profile.vdd_v`` on node ``mcu_vdd_<tag>``
    - ``D_ESD_HI_<tag>`` + ``V_CLAMP_HI_<tag>``: upper ESD clamp diode to ``mcu_vdd_<tag>``;
      ``i(v_clamp_hi_<tag>)`` is positive when ``V(node)`` injects current above VDD
    - ``V_CLAMP_LO_<tag>`` + ``D_ESD_LO_<tag>``: lower ESD clamp diode from ``0``;
      ``i(v_clamp_lo_<tag>)`` is positive when ``V(node)`` pulls current below GND
    - ``R_AIN_<tag>`` + ``C_SH_<tag>``: SAR ADC sampling RC to internal node ``mcu_sh_<tag>``

    Callers should emit ``MCU_ESD_DIODE_MODEL`` once in the netlist.
    """
    t = _sanitize_tag(tag)
    vdd_node = f"mcu_vdd_{t}"
    hi_node = f"mcu_esd_hi_{t}"
    lo_node = f"mcu_esd_lo_{t}"
    sh_node = f"mcu_sh_{t}"
    return [
        f"V_VDD_{t} {vdd_node} 0 DC {profile.vdd_v:g}",
        f"D_ESD_HI_{t} {node} {hi_node} D_MCU_ESD",
        f"V_CLAMP_HI_{t} {hi_node} {vdd_node} DC 0",
        f"V_CLAMP_LO_{t} 0 {lo_node} DC 0",
        f"D_ESD_LO_{t} {lo_node} {node} D_MCU_ESD",
        f"R_AIN_{t} {node} {sh_node} {profile.adc_rain_ohm:g}",
        f"C_SH_{t} {sh_node} 0 {profile.adc_csh_pf:g}p",
    ]
