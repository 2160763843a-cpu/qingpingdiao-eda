"""Popular open-source .epro2 PCB regression & real-board integration tests.

Layer 1 (always runs in CI, zero external downloads):
- Regression for ground-like shield/pattern nets (e.g. ``GND_Pattern`` discovered on
  ``NRG24/NERVA_Ring``) being excluded from PDN power rail discovery.
- Synthetic multi-rail ESP32/LDO/voltage-divider + ``GND_Pattern`` board end-to-end
  audit and multi-rail PDN verification.

Layer 2 (runs automatically when real third-party open-source ``.epro2`` boards are
present under ``runs/``):
- ``ace-trump-tech/MindPaw`` (ESP8266 quadruped robot dog)
- ``NRG24/NERVA_Ring`` (wearable smart ring schematic-only & PCB)
- ``sayhellotojungle/openups`` (172-part ESP32-S3 smart lithium UPS/BMS)
- ``ZhaoXingPeng/TinyBot32`` (ESP32-S3 voice/vision robot)
- ``ScherbakovAl/PIANO_H7`` (STM32H7 audio synthesizer board)
- ``YUAXI/HomeAssistant-PWM-Fan-Controlx4`` (4-ch PWM fan controller)
"""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.analysis.audit import audit_board_project
from qingpingdiao.analysis.multidomain.pdn import analyze_multirail_pdn, discover_power_rails
from qingpingdiao.eda.epro2_parser import parse_epro2_project
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet

ROOT = Path(__file__).resolve().parent.parent


def _pin(num: str, name: str, net: str, spice: str) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=name,
        position=(0.0, 0.0),
        net_name=net,
        spice_node=spice,
    )


def _make_openups_style_schematic() -> SchematicModel:
    """Build a synthetic multi-rail board modeled on OpenUPS / MindPaw / NERVA_Ring patterns."""
    comps = [
        SchematicComponent(
            id="U1",
            designator="U1",
            value="AMS1117-3.3",
            footprint="SOT-223",
            pins=[
                _pin("1", "GND", "GND", "0"),
                _pin("2", "VOUT", "3V3", "3V3"),
                _pin("3", "VIN", "VBUS_5V", "VBUS_5V"),
            ],
        ),
        SchematicComponent(
            id="C1",
            designator="C1",
            value="10uF",
            footprint="C0805",
            pins=[
                _pin("1", "1", "VBUS_5V", "VBUS_5V"),
                _pin("2", "2", "GND", "0"),
            ],
        ),
        SchematicComponent(
            id="C2",
            designator="C2",
            value="100nF",
            footprint="C0402",
            pins=[
                _pin("1", "1", "3V3", "3V3"),
                _pin("2", "2", "GND", "0"),
            ],
        ),
        SchematicComponent(
            id="C3",
            designator="C3",
            value="100nF",
            footprint="C0402",
            pins=[
                _pin("1", "1", "GND_Pattern", "GND_PATTERN"),
                _pin("2", "2", "GND", "0"),
            ],
        ),
        SchematicComponent(
            id="R1",
            designator="R1",
            value="10k",
            footprint="R0603",
            pins=[
                _pin("1", "1", "VBUS_5V", "VBUS_5V"),
                _pin("2", "2", "VBAT_ADC", "VBAT_ADC"),
            ],
        ),
        SchematicComponent(
            id="R2",
            designator="R2",
            value="10k",
            footprint="R0603",
            pins=[
                _pin("1", "1", "VBAT_ADC", "VBAT_ADC"),
                _pin("2", "2", "GND", "0"),
            ],
        ),
        SchematicComponent(
            id="R_SHIELD",
            designator="R_SHIELD",
            value="0",
            footprint="R0603",
            pins=[
                _pin("1", "1", "GND_SHIELD", "GND_SHIELD"),
                _pin("2", "2", "GND", "0"),
            ],
        ),
    ]
    nets = {
        "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        "VBUS_5V": SchematicNet(name="VBUS_5V", spice_node="VBUS_5V", is_power=True),
        "3V3": SchematicNet(name="3V3", spice_node="3V3", is_power=True),
        "VBAT_ADC": SchematicNet(name="VBAT_ADC", spice_node="VBAT_ADC"),
        "GND_Pattern": SchematicNet(name="GND_Pattern", spice_node="GND_PATTERN"),
        "GND_SHIELD": SchematicNet(name="GND_SHIELD", spice_node="GND_SHIELD"),
    }
    return SchematicModel(project_name="openups_mindpaw_synthetic", components=comps, nets=nets)


def test_discover_power_rails_excludes_ground_pattern_and_shield_nets() -> None:
    model = _make_openups_style_schematic()
    rails = discover_power_rails(model, max_rails=6)
    rail_uppers = {r.upper() for r in rails}
    assert "GND_PATTERN" not in rail_uppers
    assert "GND_SHIELD" not in rail_uppers
    assert "3V3" in rail_uppers or "VBUS_5V" in rail_uppers

    multi = analyze_multirail_pdn(model, max_rails=6)
    scanned = {r.rail_net.upper() for r in multi.results}
    assert "GND_PATTERN" not in scanned
    assert "GND_SHIELD" not in scanned


REAL_OPENSOURCE_EPRO2_BOARDS = [
    pytest.param(
        ROOT / "runs" / "popular_pcb_bench" / "MindPaw" / "SCH&PCB" / "MindPaw_SCH&PCB.epro2",
        30,
        id="MindPaw_ESP8266_RobotDog",
    ),
    pytest.param(
        ROOT / "runs" / "popular_pcb_bench" / "NERVA_Ring" / "hardware" / "pcb" / "NERVA_Ring_v2_schematic.epro2",
        50,
        id="NERVA_Ring_v2_SchematicOnly",
    ),
    pytest.param(
        ROOT / "runs" / "popular_pcb_bench" / "NERVA_Ring" / "hardware" / "pcb" / "NERVA_Ring_v2_pcb.epro2",
        50,
        id="NERVA_Ring_v2_PCB",
    ),
    pytest.param(
        ROOT / "runs" / "external_audit" / "github" / "sayhellotojungle__openups__openups_all.epro2",
        150,
        id="OpenUPS_ESP32S3_BMS_172p",
    ),
    pytest.param(
        ROOT / "runs" / "external_audit" / "github" / "ZhaoXingPeng__TinyBot32__ProPrj_max_min_esp32_2026-08-15.epro2",
        45,
        id="TinyBot32_ESP32S3_Robot",
    ),
    pytest.param(
        ROOT / "runs" / "external_audit" / "github" / "ScherbakovAl__PIANO_H7__ProPrj_piano_base_v1.0_H7.epro2",
        60,
        id="PIANO_H7_STM32H7_Audio",
    ),
    pytest.param(
        ROOT / "runs" / "external_audit" / "github" / "YUAXI__HomeAssistant-PWM-Fan-Controlx4__project.epro2",
        55,
        id="HA_PWM_Fan_Controlx4",
    ),
]


@pytest.mark.parametrize(("board_path", "min_components"), REAL_OPENSOURCE_EPRO2_BOARDS)
def test_real_popular_opensource_epro2_parse_audit_and_pdn(
    board_path: Path,
    min_components: int,
    tmp_path: Path,
) -> None:
    if not board_path.is_file():
        pytest.skip(f"Third-party open-source .epro2 not present locally: {board_path.name}")

    model, _pcb = parse_epro2_project(board_path)
    assert len(model.components) >= min_components

    total_pins = sum(len(c.pins) for c in model.components)
    matched_pins = sum(
        1
        for c in model.components
        for pin in c.pins
        if pin.net_name and not pin.net_name.startswith("UNCONNECTED")
    )
    assert total_pins > 0
    assert (matched_pins / total_pins) >= 0.90

    rails = discover_power_rails(model, max_rails=6)
    for rail in rails:
        assert "GND" not in rail.upper(), f"Ground-like net leaked into PDN rails: {rail}"

    report = audit_board_project(board_path, html_out=tmp_path / f"{board_path.stem}_audit.html")
    assert report.read_only is True
    assert report.total_components >= min_components
    assert report.html_path is not None and Path(report.html_path).is_file()
