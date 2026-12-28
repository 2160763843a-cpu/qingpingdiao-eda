"""Tests for Item 2: Pin-Level IBIS-lite MCU ADC boundary link inside qpd audit."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from qingpingdiao.analysis.audit.mcu_minimal import audit_module_mcu_pin_interfaces
from qingpingdiao.analysis.audit.runner import _audit_single_module
from qingpingdiao.analysis.audit.schemas import DiscoveredModule
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet
from qingpingdiao.spice.runner import NgspiceRunner

pytestmark = pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")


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
                spice_node="0" if net.upper() == "GND" else net.lower(),
                position=(0, 0),
            )
            for pn, name, net in pins
        ],
    )


def _sch(components: list[SchematicComponent], name: str = "mcu_boundary_test") -> SchematicModel:
    nets: dict[str, SchematicNet] = {}
    for comp in components:
        for pin in comp.pins:
            nn = pin.net_name
            if not nn:
                continue
            if nn not in nets:
                up = nn.upper()
                nets[nn] = SchematicNet(
                    name=nn,
                    spice_node="0" if up == "GND" else nn.lower(),
                    is_ground=(up == "GND"),
                    is_power=(up in {"+3V3", "3V3", "+5V", "5V", "+12V", "12V", "VDD", "VCC"}),
                )
            nets[nn].members.append(f"{comp.designator}.{pin.pin_number}")
    return SchematicModel(project_name=name, components=components, nets=nets)


class TestAuditModuleMcuPinInterfaces:
    def test_5v_output_into_3v3_cw32_adc_emits_esd_clamp_with_real_ngspice_current(self) -> None:
        r_ser = _comp("R1", "100", [("1", "1", "+5V"), ("2", "2", "ADC_SENSE")])
        mcu = _comp(
            "U1",
            "CW32F030C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA0/ADC_IN0", "ADC_SENSE"),
            ],
        )
        full_sch = _sch([r_ser, mcu])
        sub_sch = _sch([r_ser])

        risks = audit_module_mcu_pin_interfaces(
            full_sch,
            sub_sch,
            {"adc_sense": 5.0},
            module_id="MOD_1",
            module_name="5V Sense Stage",
        )
        esd_risks = [r for r in risks if r.code == "MCU_ADC_ESD_CLAMP"]
        assert len(esd_risks) == 1
        risk = esd_risks[0]
        assert risk.severity == "HIGH"
        assert "U1" in risk.affected_designators
        assert "ADC_SENSE" in risk.affected_nets

        m_curr = re.search(r"I_clamp=([0-9.]+)\s*mA", risk.measured_detail)
        assert m_curr is not None
        assert float(m_curr.group(1)) > 1.0
        assert "v_pin=" in risk.measured_detail

    def test_high_z_100k_100k_divider_into_stm32_adc_emits_settling_risk(self) -> None:
        r_top = _comp("R1", "100k", [("1", "1", "+3V3"), ("2", "2", "ADC_DIV")])
        r_bot = _comp("R2", "100k", [("1", "1", "ADC_DIV"), ("2", "2", "GND")])
        mcu = _comp(
            "U1",
            "STM32F103C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA1/ADC_IN1", "ADC_DIV"),
            ],
        )
        full_sch = _sch([r_top, r_bot, mcu])
        sub_sch = _sch([r_top, r_bot])

        risks = audit_module_mcu_pin_interfaces(
            full_sch,
            sub_sch,
            {"adc_div": 1.65},
            module_id="MOD_2",
            module_name="100k/100k Divider",
        )
        settling_risks = [r for r in risks if r.code == "MCU_ADC_HIGH_Z_SETTLING"]
        assert len(settling_risks) == 1
        risk = settling_risks[0]
        assert risk.severity == "WARN"
        assert "U1" in risk.affected_designators
        assert "ADC_DIV" in risk.affected_nets
        assert "50000" in risk.measured_detail
        assert not any(r.code == "MCU_ADC_ESD_CLAMP" for r in risks)

    def test_safe_2v_1k_source_into_stm32_adc_emits_zero_risks(self) -> None:
        r_ser = _comp("R1", "1k", [("1", "1", "VIN"), ("2", "2", "ADC_SAFE")])
        mcu = _comp(
            "U1",
            "STM32F103C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA2/ADC_IN2", "ADC_SAFE"),
            ],
        )
        full_sch = _sch([r_ser, mcu])
        sub_sch = _sch([r_ser])

        risks = audit_module_mcu_pin_interfaces(
            full_sch,
            sub_sch,
            {"adc_safe": 2.0},
            module_id="MOD_3",
            module_name="Safe 2V/1k Source",
        )
        assert risks == []

    def test_5v_tolerant_digital_pin_not_flagged_as_adc_esd_risk(self) -> None:
        r_pu = _comp("R1", "100k", [("1", "1", "+5V"), ("2", "2", "UART1_RX")])
        mcu = _comp(
            "U1",
            "STM32F103C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA10/USART1_RX", "UART1_RX"),
            ],
        )
        full_sch = _sch([r_pu, mcu])
        sub_sch = _sch([r_pu])

        risks = audit_module_mcu_pin_interfaces(
            full_sch,
            sub_sch,
            {"uart1_rx": 5.0},
            module_id="MOD_4",
            module_name="5V-Tolerant Digital UART",
        )
        assert risks == []


class TestAuditSingleModuleMcuLink:
    def test_audit_single_module_auto_links_esd_clamp_for_5v_divider(self) -> None:
        # 12V -> 5.0V divider (1.4k / 1k -> R_th = 583 Ω, V_out = 5.0V) feeding 3.3V STM32 ADC
        r1 = _comp("R1", "1.4k", [("1", "1", "+12V"), ("2", "2", "ADC_OV")])
        r2 = _comp("R2", "1k", [("1", "1", "ADC_OV"), ("2", "2", "GND")])
        mcu = _comp(
            "U1",
            "STM32F103C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA0/ADC_IN0", "ADC_OV"),
            ],
        )
        full_sch = _sch([r1, r2, mcu])
        mod = DiscoveredModule(
            module_id="DIV_OV",
            name="12V 分压采样电路",
            category="voltage_divider",
            seed_designators=["R1", "R2"],
            seed_nets=["ADC_OV"],
            component_designators=["R1", "R2"],
            net_names=["+12V", "ADC_OV", "GND"],
            component_count=2,
            net_count=3,
        )
        res = _audit_single_module(
            full_sch,
            mod,
            Path("dummy.eprj3"),
            NgspiceRunner(),
            run_eva=False,
            render_svg=False,
        )
        assert res.status == "RISK_FOUND"
        codes = {r.code for r in res.risks}
        assert "MCU_ADC_ESD_CLAMP" in codes

    def test_audit_single_module_auto_links_high_z_settling_for_100k_divider(self) -> None:
        r1 = _comp("R1", "100k", [("1", "1", "+3V3"), ("2", "2", "ADC_HZ")])
        r2 = _comp("R2", "100k", [("1", "1", "ADC_HZ"), ("2", "2", "GND")])
        mcu = _comp(
            "U1",
            "STM32F103C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA1/ADC_IN1", "ADC_HZ"),
            ],
        )
        full_sch = _sch([r1, r2, mcu])
        mod = DiscoveredModule(
            module_id="DIV_HZ",
            name="高阻分压采样电路",
            category="voltage_divider",
            seed_designators=["R1", "R2"],
            seed_nets=["ADC_HZ"],
            component_designators=["R1", "R2"],
            net_names=["+3V3", "ADC_HZ", "GND"],
            component_count=2,
            net_count=3,
        )
        res = _audit_single_module(
            full_sch,
            mod,
            Path("dummy.eprj3"),
            NgspiceRunner(),
            run_eva=False,
            render_svg=False,
        )
        assert res.status == "RISK_FOUND"
        codes = {r.code for r in res.risks}
        assert "MCU_ADC_HIGH_Z_SETTLING" in codes
        assert "MCU_ADC_ESD_CLAMP" not in codes

    def test_audit_single_module_safe_low_z_divider_emits_no_mcu_adc_risk(self) -> None:
        r1 = _comp("R1", "1k", [("1", "1", "+3V3"), ("2", "2", "ADC_OK")])
        r2 = _comp("R2", "1k", [("1", "1", "ADC_OK"), ("2", "2", "GND")])
        mcu = _comp(
            "U1",
            "STM32F103C8T6",
            [
                ("1", "VDD", "+3V3"),
                ("2", "VSS", "GND"),
                ("3", "PA2/ADC_IN2", "ADC_OK"),
            ],
        )
        full_sch = _sch([r1, r2, mcu])
        mod = DiscoveredModule(
            module_id="DIV_OK",
            name="安全低阻分压电路",
            category="voltage_divider",
            seed_designators=["R1", "R2"],
            seed_nets=["ADC_OK"],
            component_designators=["R1", "R2"],
            net_names=["+3V3", "ADC_OK", "GND"],
            component_count=2,
            net_count=3,
        )
        res = _audit_single_module(
            full_sch,
            mod,
            Path("dummy.eprj3"),
            NgspiceRunner(),
            run_eva=False,
            render_svg=False,
        )
        codes = {r.code for r in res.risks}
        assert "MCU_ADC_ESD_CLAMP" not in codes
        assert "MCU_ADC_HIGH_Z_SETTLING" not in codes
