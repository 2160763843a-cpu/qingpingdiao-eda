"""Tests for EasyEDA Pro NO_CONNECT ('X') marker and NC/DNC pin recognition."""
from __future__ import annotations

import json
from pathlib import Path

from qingpingdiao.analysis.topology import _check_fatal_wiring
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, StaticIssue


def _rec(head: dict, body: dict) -> str:
    return f"{json.dumps(head, ensure_ascii=False)}||{json.dumps(body, ensure_ascii=False)}|"


def test_esch2_no_connect_attr_and_nc_pin_metadata(tmp_path: Path) -> None:
    """NO_CONNECT='yes' ATTR, NC-named pins, and NC-typed pins must not emit FLOATING_PIN."""
    lines = [
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_ic"}),
        _rec({"type": "META", "ticket": 2}, {"title": "TEST_IC", "docType": 2}),
        # Pin 1: connected to VCC
        _rec({"type": "PIN", "ticket": 3, "id": "p1"}, {"x": 0, "y": 0}),
        _rec({"type": "ATTR", "ticket": 4, "id": "a1"}, {"parentId": "p1", "key": "Pin Number", "value": "1"}),
        _rec({"type": "ATTR", "ticket": 5, "id": "a2"}, {"parentId": "p1", "key": "Pin Name", "value": "VCC"}),
        _rec({"type": "ATTR", "ticket": 50, "id": "a2t"}, {"parentId": "p1", "key": "Pin Type", "value": "POWER"}),
        # Pin 2: has EDA NO_CONNECT='yes' ATTR on SCH_PAGE
        _rec({"type": "PIN", "ticket": 6, "id": "p2"}, {"x": 0, "y": 10}),
        _rec({"type": "ATTR", "ticket": 7, "id": "a3"}, {"parentId": "p2", "key": "Pin Number", "value": "2"}),
        _rec({"type": "ATTR", "ticket": 8, "id": "a4"}, {"parentId": "p2", "key": "Pin Name", "value": "GPIO0"}),
        # Pin 3: named NC in symbol
        _rec({"type": "PIN", "ticket": 9, "id": "p3"}, {"x": 0, "y": 20}),
        _rec({"type": "ATTR", "ticket": 10, "id": "a5"}, {"parentId": "p3", "key": "Pin Number", "value": "3"}),
        _rec({"type": "ATTR", "ticket": 11, "id": "a6"}, {"parentId": "p3", "key": "Pin Name", "value": "NC"}),
        # Pin 4: electrical type NC in symbol
        _rec({"type": "PIN", "ticket": 12, "id": "p4"}, {"x": 0, "y": 30}),
        _rec({"type": "ATTR", "ticket": 13, "id": "a7"}, {"parentId": "p4", "key": "Pin Number", "value": "4"}),
        _rec({"type": "ATTR", "ticket": 14, "id": "a8"}, {"parentId": "p4", "key": "Pin Name", "value": "RSVD"}),
        _rec({"type": "ATTR", "ticket": 51, "id": "a8t"}, {"parentId": "p4", "key": "Pin Type", "value": "NC"}),
        # Pin 5: NO_CONNECT='no' (explicitly removed) -> MUST still trigger FLOATING_PIN
        _rec({"type": "PIN", "ticket": 15, "id": "p5"}, {"x": 0, "y": 40}),
        _rec({"type": "ATTR", "ticket": 16, "id": "a9"}, {"parentId": "p5", "key": "Pin Number", "value": "5"}),
        _rec({"type": "ATTR", "ticket": 17, "id": "a10"}, {"parentId": "p5", "key": "Pin Name", "value": "OUT"}),
        # Resistor symbol for NC/DNP value test
        _rec({"type": "DOCHEAD", "ticket": 20}, {"docType": "SYMBOL", "uuid": "sym_r"}),
        _rec({"type": "META", "ticket": 21}, {"title": "RES", "docType": 2}),
        _rec({"type": "PIN", "ticket": 22, "id": "rp1"}, {"x": 0, "y": 0}),
        _rec({"type": "ATTR", "ticket": 23, "id": "ra1"}, {"parentId": "rp1", "key": "Pin Number", "value": "1"}),
        _rec({"type": "PIN", "ticket": 24, "id": "rp2"}, {"x": 20, "y": 0}),
        _rec({"type": "ATTR", "ticket": 25, "id": "ra2"}, {"parentId": "rp2", "key": "Pin Number", "value": "2"}),
        # SCH_PAGE
        _rec({"type": "DOCHEAD", "ticket": 30}, {"docType": "SCH_PAGE"}),
        _rec({"type": "META", "ticket": 31}, {"title": "Sheet1"}),
        _rec({"type": "COMPONENT", "ticket": 32, "id": "c_u1"}, {"x": 100, "y": 100, "rotation": 0}),
        _rec({"type": "ATTR", "ticket": 33, "id": "ca1"}, {"parentId": "c_u1", "key": "Designator", "value": "U1"}),
        _rec({"type": "ATTR", "ticket": 34, "id": "ca2"}, {"parentId": "c_u1", "key": "Symbol", "value": "sym_ic"}),
        # Wire connecting U1.1 to explicit net VCC (shared with R1.1)
        _rec({"type": "LINE", "ticket": 35, "id": "w1"}, {"lineGroup": "lg1", "startX": 100, "startY": 100, "endX": 200, "endY": 100}),
        _rec({"type": "ATTR", "ticket": 36, "id": "wa1"}, {"parentId": "lg1", "key": "NET", "value": "VCC"}),
        # JLCEDA Pro NO_CONNECT='yes' on U1.2 (parentId = componentId-pinId)
        _rec({"type": "ATTR", "ticket": 37, "id": "nc1"}, {"parentId": "c_u1-p2", "key": "NO_CONNECT", "value": "yes", "x": 100, "y": 110}),
        # NO_CONNECT='no' on U1.5 (should NOT exempt)
        _rec({"type": "ATTR", "ticket": 38, "id": "nc2"}, {"parentId": "c_u1-p5", "key": "NO_CONNECT", "value": "no", "x": 100, "y": 140}),
        # DNP/NC resistor R1 connected between VCC and GND (should NOT emit MISSING_VALUE)
        _rec({"type": "COMPONENT", "ticket": 39, "id": "c_r1"}, {"x": 200, "y": 100, "rotation": 0}),
        _rec({"type": "ATTR", "ticket": 40, "id": "ra3"}, {"parentId": "c_r1", "key": "Designator", "value": "R1"}),
        _rec({"type": "ATTR", "ticket": 41, "id": "ra4"}, {"parentId": "c_r1", "key": "Value", "value": "NC"}),
        _rec({"type": "ATTR", "ticket": 42, "id": "ra5"}, {"parentId": "c_r1", "key": "Symbol", "value": "sym_r"}),
        _rec({"type": "LINE", "ticket": 43, "id": "w2"}, {"lineGroup": "lg2", "startX": 220, "startY": 100, "endX": 240, "endY": 100}),
        _rec({"type": "ATTR", "ticket": 44, "id": "wa2"}, {"parentId": "lg2", "key": "NET", "value": "GND"}),
    ]
    sheet = tmp_path / "nc_test.esch2"
    sheet.write_text("\n".join(lines) + "\n", encoding="utf-8")

    model = parse_esch2_sheet(sheet)
    u1 = model.get_component("U1")
    assert u1 is not None
    pins = {p.pin_number: p for p in u1.pins}
    assert pins["1"].no_connect is False
    assert pins["2"].no_connect is True
    assert pins["3"].no_connect is True
    assert pins["4"].no_connect is True
    assert pins["5"].no_connect is False

    floating_pins = {(i.component, i.pin) for i in model.issues if i.code == "FLOATING_PIN"}
    assert floating_pins == {("U1", "5")}

    missing_vals = [i for i in model.issues if i.code == "MISSING_VALUE"]
    assert missing_vals == []


def test_topology_erc_exempts_no_connect_and_keeps_real_fault() -> None:
    """Topology audit suppresses NC pins while preserving real fatal floating pins."""
    schematic = SchematicModel(
        project_name="nc_erc",
        project_path="nc_erc.eprj3",
        sheets=["S1"],
        components=[
            SchematicComponent(
                id="c1",
                designator="U1",
                value="TEST",
                pins=[
                    PinConnection(
                        pin_number="2",
                        pin_name="EN",
                        net_name="N_1",
                        spice_node="N_1",
                        position=(0, 0),
                        connected=False,
                        no_connect=True,
                    ),
                    PinConnection(
                        pin_number="3",
                        pin_name="OUT",
                        net_name="N_2",
                        spice_node="N_2",
                        position=(0, 10),
                        connected=False,
                        no_connect=False,
                    ),
                ],
            )
        ],
        nets={},
        issues=[
            StaticIssue(severity="warning", code="FLOATING_PIN", message="nc", component="U1", pin="2", net="N_1"),
            StaticIssue(severity="warning", code="FLOATING_PIN", message="real", component="U1", pin="3", net="N_2"),
        ],
    )
    findings = _check_fatal_wiring(schematic)
    fp = [f for f in findings if f.code == "FLOATING_PIN"]
    assert len(fp) == 1
    assert "N_2" in fp[0].affected_nets
    assert fp[0].severity == "fatal"
    assert fp[0].safe_to_auto_fix is False


def test_case4_fault_tolerance_still_flags_real_floating_pin() -> None:
    """Regression: benchmark case4 unmarked floating pin must remain fatal."""
    model = parse_eprj3_project(Path("benchmarks/case4_fault_tolerance/case4_fault_tolerance.eprj3"))
    findings = _check_fatal_wiring(model)
    assert any(f.code == "FLOATING_PIN" and not f.safe_to_auto_fix for f in findings)
