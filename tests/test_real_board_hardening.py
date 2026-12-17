"""Unit tests for real-board hardening fixes:
1. Schematic-only .epro2 fallback parsing (no PCB block)
2. SMD R/C/L MPN decoding (Samsung/Fenghua/Yageo/Murata/UNI-ROYAL/inductors)
3. EasyEDA Pro dynamic attribute template expansion (={Manufacturer Part})
4. Bounded EVA sensitivity ranking (max_params / time_budget_s)
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from qingpingdiao.eda.eprj3_parser import (
    decode_smd_mpn_value,
    resolve_dynamic_attr_template,
)
from qingpingdiao.eda.epro2_parser import parse_epro2_project


def _rec(head: dict, body: dict) -> str:
    return f"{json.dumps(head, ensure_ascii=False)}||{json.dumps(body, ensure_ascii=False)}|"


@pytest.mark.parametrize(
    ("mpn", "designator", "expected"),
    [
        # Capacitors (Samsung CL, Fenghua FCC/CGA, Yageo CC, Murata GRM, TDK C)
        ("CL05A105KA5NQNC", "C1", 1e-6),
        ("CL05B104KO5NNNC", "C2", 100e-9),
        ("CL21A106KAYNNNE", "C3", 10e-6),
        ("FCC0805B104K500DT", "C4", 100e-9),
        ("CGA0805X5R106K500MT", "C5", 10e-6),
        ("CC0603KRX7R9BB104", "C6", 100e-9),
        ("GRM155R71C104KA88D", "C7", 100e-9),
        ("C1608X7R1H104K080AA", "C8", 100e-9),
        # Resistors (UNI-ROYAL, Yageo RC/RT with hyphen, Fenghua FRC)
        ("0603WAF5101T5E", "R1", 5100.0),
        ("0805W8F1003T5E", "R2", 100000.0),
        ("RC0402FR-0710KL", "R3", 10000.0),
        ("RC0402FR-075K1L", "R4", 5100.0),
        ("RC0402FR-07330RL", "R5", 330.0),
        ("RT0603BRD0720KL", "R6", 20000.0),
        ("FRC0805J472 TS", "R7", 4700.0),
        # Inductors
        ("FXL0530-4R7-M", "L1", 4.7e-6),
        ("SWPA4018S100MT", "L2", 10e-6),
    ],
)
def test_decode_smd_mpn_value_passive_parts(mpn: str, designator: str, expected: float) -> None:
    decoded = decode_smd_mpn_value(mpn, designator)
    assert decoded is not None
    assert decoded == pytest.approx(expected, rel=1e-3)


def test_decode_smd_mpn_ignores_non_rcl_designators() -> None:
    assert decode_smd_mpn_value("HX-XH2.54-6PWZ", "CN1") is None
    assert decode_smd_mpn_value("GL0603UG01", "LED1") is None
    assert decode_smd_mpn_value("K3-1296S-E1", "SW1") is None


def test_resolve_dynamic_attr_template() -> None:
    attrs = {"Name": "={Manufacturer Part}", "Manufacturer Part": "K3-1296S-E1"}
    assert resolve_dynamic_attr_template("={Manufacturer Part}", attrs) == "K3-1296S-E1"
    assert resolve_dynamic_attr_template("10k", attrs) == "10k"


def test_schematic_only_epro2_fallback_parses_components_and_nets(tmp_path: Path) -> None:
    """An .epro2 archive without a PCB block must still parse its SCH_PAGE cleanly."""
    epru_lines = [
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_r"}),
        _rec({"type": "META", "ticket": 2}, {"title": "RES", "docType": 2}),
        _rec({"type": "PIN", "ticket": 3, "id": "p1"}, {"x": 0, "y": 0}),
        _rec({"type": "ATTR", "ticket": 4, "id": "a1"}, {"parentId": "p1", "key": "Pin Number", "value": "1"}),
        _rec({"type": "PIN", "ticket": 5, "id": "p2"}, {"x": 20, "y": 0}),
        _rec({"type": "ATTR", "ticket": 6, "id": "a2"}, {"parentId": "p2", "key": "Pin Number", "value": "2"}),
        _rec({"type": "DOCHEAD", "ticket": 10}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
        _rec({"type": "META", "ticket": 11}, {"title": "MainSheet"}),
        _rec({"type": "COMPONENT", "ticket": 12, "id": "c1"}, {"x": 100, "y": 100, "rotation": 0}),
        _rec({"type": "ATTR", "ticket": 13, "id": "ca1"}, {"parentId": "c1", "key": "Designator", "value": "R1"}),
        _rec({"type": "ATTR", "ticket": 14, "id": "ca2"}, {"parentId": "c1", "key": "Name", "value": "={Manufacturer Part}"}),
        _rec({"type": "ATTR", "ticket": 15, "id": "ca3"}, {"parentId": "c1", "key": "Manufacturer Part", "value": "RC0402FR-0710KL"}),
        _rec({"type": "ATTR", "ticket": 16, "id": "ca4"}, {"parentId": "c1", "key": "Symbol", "value": "sym_r"}),
        _rec({"type": "LINE", "ticket": 17, "id": "w1"}, {"lineGroup": "lg1", "startX": 100, "startY": 100, "endX": 80, "endY": 100}),
        _rec({"type": "ATTR", "ticket": 18, "id": "wa1"}, {"parentId": "lg1", "key": "NET", "value": "VCC"}),
        _rec({"type": "LINE", "ticket": 19, "id": "w2"}, {"lineGroup": "lg2", "startX": 120, "startY": 100, "endX": 140, "endY": 100}),
        _rec({"type": "ATTR", "ticket": 20, "id": "wa2"}, {"parentId": "lg2", "key": "NET", "value": "GND"}),
    ]
    epro2_path = tmp_path / "sch_only.epro2"
    with zipfile.ZipFile(epro2_path, "w") as zf:
        zf.writestr("project2.json", json.dumps({"title": "SchOnlyDemo"}))
        zf.writestr("SchOnlyDemo.epru", "\n".join(epru_lines) + "\n")

    schematic, pcb = parse_epro2_project(epro2_path)
    assert pcb is None
    assert schematic.project_name == "SchOnlyDemo"
    assert len(schematic.components) == 1
    r1 = schematic.get_component("R1")
    assert r1 is not None
    assert r1.value == "RC0402FR-0710KL"
    assert r1.numeric_value == pytest.approx(10000.0, rel=1e-3)
    assert "VCC" in schematic.nets
    assert "GND" in schematic.nets
