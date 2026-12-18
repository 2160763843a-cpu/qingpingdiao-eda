"""Regression tests for .epro2 / .esch2 coordinate transforms and yAxisDirection handling."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from qingpingdiao.eda.eprj3_parser import (
    parse_eprj3_project,
    parse_esch2_sheet,
    transform_pin_point,
)
from qingpingdiao.eda.epro2_parser import parse_epro2_project

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS_DIR = REPO_ROOT / "benchmarks"


def _rec(head: dict, body: dict | None = None) -> str:
    head_s = json.dumps(head, ensure_ascii=False, separators=(",", ":"))
    if body is None:
        return f"{head_s}|||"
    body_s = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return f"{head_s}||{body_s}|"


def _export_esch2_to_ydown_epro2(esch2_path: Path, out_epro2: Path, title: str) -> None:
    """Simulate real JLCEDA Pro 4.1.126 Y-UP .esch2 -> Y-DOWN .epro2 conversion.

    Real JLCEDA Pro negates Y coordinates and strips ``yAxisDirection`` on geometry
    records (``CANVAS``, ``PIN``, ``COMPONENT``, ``LINE``, ``ATTR``, ``POLY``, etc.),
    while leaving stale ``"yAxisDirection": "up"`` on coordinate-less ``WIRE`` wrappers.
    """
    epru_lines: list[str] = []
    for raw in esch2_path.read_text(encoding="utf-8").splitlines():
        if "||" not in raw:
            continue
        sep = raw.find("||")
        hs = raw[:sep]
        head = json.loads(hs)
        rest = raw[sep + 2 :]
        has_pipe = rest.endswith("|")
        bs = rest[:-1] if has_pipe else rest
        body = json.loads(bs) if bs else None
        if (
            head.get("type") != "WIRE"
            and isinstance(body, dict)
            and body.get("yAxisDirection") == "up"
        ):
            converted = dict(body)
            converted.pop("yAxisDirection", None)
            for yk in ("y", "startY", "endY", "dotY1", "dotY2"):
                if isinstance(converted.get(yk), (int, float)):
                    converted[yk] = -converted[yk]
            if isinstance(converted.get("points"), list):
                converted["points"] = [
                    {**pt, "y": -pt["y"]}
                    if isinstance(pt, dict) and isinstance(pt.get("y"), (int, float))
                    else pt
                    for pt in converted["points"]
                ]
            epru_lines.append(
                f"{hs}||{json.dumps(converted, ensure_ascii=False, separators=(',', ':'))}"
                f"{'|' if has_pipe else ''}"
            )
        else:
            epru_lines.append(raw)

    with zipfile.ZipFile(out_epro2, "w") as zf:
        zf.writestr("project2.json", json.dumps({"title": title}))
        zf.writestr(f"{title}.epru", "\n".join(epru_lines) + "\n")


class TestTransformPinPoint:
    def test_yup_rotation_and_mirror(self) -> None:
        assert transform_pin_point(20, 0, 100, 100, rotation=0, is_mirror=False) == (120, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=90, is_mirror=False) == (100, 120)
        assert transform_pin_point(20, 0, 100, 100, rotation=180, is_mirror=False) == (80, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=270, is_mirror=False) == (100, 80)
        assert transform_pin_point(20, 0, 100, 100, rotation=0, is_mirror=True) == (80, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=90, is_mirror=True) == (100, 80)
        assert transform_pin_point(-30, 10, 500, 400, rotation=0, is_mirror=False) == (470, 410)

    def test_ydown_clockwise_rotation_and_mirror(self) -> None:
        # Unmirrored Y-DOWN uses clockwise rotation (-rotation)
        assert transform_pin_point(20, 0, 100, 100, rotation=0, page_y_up=False) == (120, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=90, page_y_up=False) == (100, 80)
        assert transform_pin_point(20, 0, 100, 100, rotation=180, page_y_up=False) == (80, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=270, page_y_up=False) == (100, 120)

        # Matches case1/case2 vertical 270-deg passive (pin1=(-20,0) top -> smaller Y in Y-DOWN)
        assert transform_pin_point(-20, 0, 400, -350, rotation=270, page_y_up=False) == (400, -370)
        assert transform_pin_point(20, 0, 400, -350, rotation=270, page_y_up=False) == (400, -330)

        # Mirrored Y-DOWN applies world-X mirror after -rotation (verified against XM_POWER_KIT U18)
        assert transform_pin_point(0, 20, 230, -865, rotation=90, is_mirror=True, page_y_up=False) == (210, -865)
        assert transform_pin_point(10, 20, 230, -865, rotation=90, is_mirror=True, page_y_up=False) == (210, -875)
        assert transform_pin_point(-30, 0, 230, -865, rotation=90, is_mirror=True, page_y_up=False) == (230, -835)
        assert transform_pin_point(0, -20, 230, -865, rotation=90, is_mirror=True, page_y_up=False) == (250, -865)

        # Mirrored 270-deg asymmetric pin (verified against FOC Q3)
        assert transform_pin_point(-25, 0, 230, -1430, rotation=270, is_mirror=True, page_y_up=False) == (230, -1455)

    def test_mixed_axis_flips_pin_y(self) -> None:
        # Y-UP symbol (IN+ at (-30, +10), VCC at (0, +30)) on Y-DOWN page at (500, -400)
        assert transform_pin_point(-30, 10, 500, -400, page_y_up=False, sym_y_up=True) == (470, -410)
        assert transform_pin_point(-30, -10, 500, -400, page_y_up=False, sym_y_up=True) == (470, -390)
        assert transform_pin_point(0, 30, 500, -400, page_y_up=False, sym_y_up=True) == (500, -430)
        assert transform_pin_point(0, -30, 500, -400, page_y_up=False, sym_y_up=True) == (500, -370)

        # Y-DOWN symbol (IN+ at (-30, -10), VCC at (0, -30)) on Y-UP page at (500, +400)
        assert transform_pin_point(-30, -10, 500, 400, page_y_up=True, sym_y_up=False) == (470, 410)
        assert transform_pin_point(0, -30, 500, 400, page_y_up=True, sym_y_up=False) == (500, 430)


class TestSheetAndEpro2AxisParsing:
    def test_ydown_epro2_rotated_and_mirrored_pins_connect_accurately(self, tmp_path: Path) -> None:
        """Schematic-only Y-DOWN .epro2 (even without SCH_PAGE CANVAS) uses -rotation and world-X mirror."""
        epru_lines = [
            # 2-pin passive symbol (Y-DOWN CANVAS, no yAxisDirection)
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_c"}),
            _rec({"type": "META", "ticket": 2}, {"title": "CAP", "docType": 2}),
            _rec({"type": "CANVAS", "ticket": 3, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
            _rec({"type": "PIN", "ticket": 4, "id": "p1"}, {"x": -20, "y": 0, "rotation": 0}),
            _rec({"type": "ATTR", "ticket": 5, "id": "a1"}, {"parentId": "p1", "key": "Pin Number", "value": "1"}),
            _rec({"type": "PIN", "ticket": 6, "id": "p2"}, {"x": 20, "y": 0, "rotation": 180}),
            _rec({"type": "ATTR", "ticket": 7, "id": "a2"}, {"parentId": "p2", "key": "Pin Number", "value": "2"}),
            # Asymmetric 3-pin MOSFET symbol (Y-DOWN: D=(0,-20), G=(-30,0), S=(0,+20))
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_q"}),
            _rec({"type": "META", "ticket": 2}, {"title": "NMOS", "docType": 2}),
            _rec({"type": "CANVAS", "ticket": 3, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
            _rec({"type": "PIN", "ticket": 4, "id": "qg"}, {"x": -30, "y": 0, "rotation": 0}),
            _rec({"type": "ATTR", "ticket": 5, "id": "qa1"}, {"parentId": "qg", "key": "Pin Number", "value": "1"}),
            _rec({"type": "ATTR", "ticket": 6, "id": "qa2"}, {"parentId": "qg", "key": "Pin Name", "value": "G"}),
            _rec({"type": "PIN", "ticket": 7, "id": "qd"}, {"x": 0, "y": -20, "rotation": 90}),
            _rec({"type": "ATTR", "ticket": 8, "id": "qa3"}, {"parentId": "qd", "key": "Pin Number", "value": "2"}),
            _rec({"type": "ATTR", "ticket": 9, "id": "qa4"}, {"parentId": "qd", "key": "Pin Name", "value": "D"}),
            _rec({"type": "PIN", "ticket": 10, "id": "qs"}, {"x": 0, "y": 20, "rotation": 270}),
            _rec({"type": "ATTR", "ticket": 11, "id": "qa5"}, {"parentId": "qs", "key": "Pin Number", "value": "3"}),
            _rec({"type": "ATTR", "ticket": 12, "id": "qa6"}, {"parentId": "qs", "key": "Pin Name", "value": "S"}),
            # SCH_PAGE omits CANVAS (like TinyBot32 & JLCEDA Pro snapshots -> default Y-DOWN)
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
            _rec({"type": "META", "ticket": 2}, {"title": "P1"}),
            # C1 at (400, -350), rot=270: pin1 -> (400, -370) = SIG_TOP, pin2 -> (400, -330) = GND
            _rec({"type": "COMPONENT", "ticket": 10, "id": "c_c1"}, {"x": 400, "y": -350, "rotation": 270, "isMirror": False}),
            _rec({"type": "ATTR", "ticket": 11, "id": "ca1"}, {"parentId": "c_c1", "key": "Symbol", "value": "sym_c"}),
            _rec({"type": "ATTR", "ticket": 12, "id": "ca2"}, {"parentId": "c_c1", "key": "Designator", "value": "C1"}),
            _rec({"type": "ATTR", "ticket": 13, "id": "ca3"}, {"parentId": "c_c1", "key": "Name", "value": "10nF"}),
            _rec({"type": "LINE", "ticket": 14, "id": "l1"}, {"lineGroup": "w1", "startX": 400, "startY": -370, "endX": 360, "endY": -370}),
            _rec({"type": "ATTR", "ticket": 15, "id": "wa1"}, {"parentId": "w1", "key": "NET", "value": "SIG_TOP"}),
            _rec({"type": "LINE", "ticket": 16, "id": "l2"}, {"lineGroup": "w2", "startX": 400, "startY": -330, "endX": 400, "endY": -300}),
            _rec({"type": "ATTR", "ticket": 17, "id": "wa2"}, {"parentId": "w2", "key": "NET", "value": "GND"}),
            # Q1 at (230, -865), rot=90, isMirror=True:
            #   G=(-30,0)->(230,-835)=GATE, D=(0,-20)->(250,-865)=VBUS, S=(0,+20)->(210,-865)=SRC_NET
            _rec({"type": "COMPONENT", "ticket": 20, "id": "c_q1"}, {"x": 230, "y": -865, "rotation": 90, "isMirror": True}),
            _rec({"type": "ATTR", "ticket": 21, "id": "qa10"}, {"parentId": "c_q1", "key": "Symbol", "value": "sym_q"}),
            _rec({"type": "ATTR", "ticket": 22, "id": "qa11"}, {"parentId": "c_q1", "key": "Designator", "value": "Q1"}),
            _rec({"type": "ATTR", "ticket": 23, "id": "qa12"}, {"parentId": "c_q1", "key": "Name", "value": "2N7002"}),
            _rec({"type": "LINE", "ticket": 24, "id": "l3"}, {"lineGroup": "w3", "startX": 230, "startY": -835, "endX": 230, "endY": -800}),
            _rec({"type": "ATTR", "ticket": 25, "id": "wa3"}, {"parentId": "w3", "key": "NET", "value": "GATE"}),
            _rec({"type": "LINE", "ticket": 26, "id": "l4"}, {"lineGroup": "w4", "startX": 250, "startY": -865, "endX": 280, "endY": -865}),
            _rec({"type": "ATTR", "ticket": 27, "id": "wa4"}, {"parentId": "w4", "key": "NET", "value": "VBUS"}),
            _rec({"type": "LINE", "ticket": 28, "id": "l5"}, {"lineGroup": "w5", "startX": 210, "startY": -865, "endX": 180, "endY": -865}),
            _rec({"type": "ATTR", "ticket": 29, "id": "wa5"}, {"parentId": "w5", "key": "NET", "value": "SRC_NET"}),
        ]
        epro2_path = tmp_path / "ydown_rot_mirror.epro2"
        with zipfile.ZipFile(epro2_path, "w") as zf:
            zf.writestr("project2.json", json.dumps({"title": "YDownRotMirror"}))
            zf.writestr("YDownRotMirror.epru", "\n".join(epru_lines) + "\n")

        sch, pcb = parse_epro2_project(epro2_path)
        assert pcb is None
        assert sch.issues == []

        c1 = sch.get_component("C1")
        assert c1 is not None
        c1_map = {p.pin_number: p.net_name for p in c1.pins}
        assert c1_map == {"1": "SIG_TOP", "2": "GND"}

        q1 = sch.get_component("Q1")
        assert q1 is not None
        q1_map = {p.pin_name: p.net_name for p in q1.pins}
        assert q1_map == {"G": "GATE", "D": "VBUS", "S": "SRC_NET"}

    def test_mixed_yup_symbol_on_ydown_page_and_wire_up_override(self, tmp_path: Path) -> None:
        """Mixed Y-UP symbol on Y-DOWN page flips pin Y; WIRE yAxisDirection='up' enables Y-UP page."""
        # Part A: Y-UP symbol (IN+ at (-30, +10), IN- at (-30, -10)) on Y-DOWN SCH_PAGE
        mixed_lines = [
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_op"}),
            _rec({"type": "META", "ticket": 2}, {"title": "OPAMP", "docType": 2}),
            _rec({"type": "CANVAS", "ticket": 3, "id": "CANVAS"}, {"originX": 0, "originY": 0, "yAxisDirection": "up"}),
            _rec({"type": "PIN", "ticket": 4, "id": "p_in_p"}, {"x": -30, "y": 10, "rotation": 0, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 5, "id": "a1"}, {"parentId": "p_in_p", "key": "Pin Number", "value": "3"}),
            _rec({"type": "ATTR", "ticket": 6, "id": "a2"}, {"parentId": "p_in_p", "key": "Pin Name", "value": "IN+"}),
            _rec({"type": "PIN", "ticket": 7, "id": "p_in_m"}, {"x": -30, "y": -10, "rotation": 0, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 8, "id": "a3"}, {"parentId": "p_in_m", "key": "Pin Number", "value": "2"}),
            _rec({"type": "ATTR", "ticket": 9, "id": "a4"}, {"parentId": "p_in_m", "key": "Pin Name", "value": "IN-"}),
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
            _rec({"type": "META", "ticket": 2}, {"title": "P1"}),
            _rec({"type": "CANVAS", "ticket": 3, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
            _rec({"type": "COMPONENT", "ticket": 10, "id": "c_u1"}, {"x": 500, "y": -400, "rotation": 0, "isMirror": False}),
            _rec({"type": "ATTR", "ticket": 11, "id": "ua1"}, {"parentId": "c_u1", "key": "Symbol", "value": "sym_op"}),
            _rec({"type": "ATTR", "ticket": 12, "id": "ua2"}, {"parentId": "c_u1", "key": "Designator", "value": "U1"}),
            _rec({"type": "ATTR", "ticket": 13, "id": "ua3"}, {"parentId": "c_u1", "key": "Name", "value": "LM358"}),
            # In Y-DOWN, Y-UP IN+ (+10) flips to -10 -> (470, -410); IN- (-10) flips to +10 -> (470, -390)
            _rec({"type": "LINE", "ticket": 14, "id": "l1"}, {"lineGroup": "w1", "startX": 470, "startY": -410, "endX": 440, "endY": -410}),
            _rec({"type": "ATTR", "ticket": 15, "id": "wa1"}, {"parentId": "w1", "key": "NET", "value": "NFILT"}),
            _rec({"type": "LINE", "ticket": 16, "id": "l2"}, {"lineGroup": "w2", "startX": 470, "startY": -390, "endX": 440, "endY": -390}),
            _rec({"type": "ATTR", "ticket": 17, "id": "wa2"}, {"parentId": "w2", "key": "NET", "value": "VOUT"}),
        ]
        mixed_epro2 = tmp_path / "mixed_axis.epro2"
        with zipfile.ZipFile(mixed_epro2, "w") as zf:
            zf.writestr("project2.json", json.dumps({"title": "MixedAxis"}))
            zf.writestr("MixedAxis.epru", "\n".join(mixed_lines) + "\n")

        sch, _ = parse_epro2_project(mixed_epro2)
        u1 = sch.get_component("U1")
        assert u1 is not None
        assert {p.pin_name: p.net_name for p in u1.pins} == {"IN+": "NFILT", "IN-": "VOUT"}

        # Part B: Y-DOWN .epro2 with stale WIRE yAxisDirection='up' MUST stay Y-DOWN
        # (real JLCEDA Pro 4.1.126 leaves yAxisDirection='up' on coordinate-less WIRE wrappers),
        # while a sheet whose geometry records (COMPONENT/LINE) carry yAxisDirection='up' stays Y-UP.
        stale_wire_ydown_lines = [
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_op_d"}),
            _rec({"type": "META", "ticket": 2}, {"title": "LM358", "docType": 2}),
            _rec({"type": "CANVAS", "ticket": 3, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
            _rec({"type": "PIN", "ticket": 4, "id": "p_in_p"}, {"x": -30, "y": -10, "rotation": 0}),
            _rec({"type": "ATTR", "ticket": 5, "id": "a1"}, {"parentId": "p_in_p", "key": "Pin Number", "value": "3"}),
            _rec({"type": "ATTR", "ticket": 6, "id": "a2"}, {"parentId": "p_in_p", "key": "Pin Name", "value": "IN+"}),
            _rec({"type": "PIN", "ticket": 7, "id": "p_in_m"}, {"x": -30, "y": 10, "rotation": 0}),
            _rec({"type": "ATTR", "ticket": 8, "id": "a3"}, {"parentId": "p_in_m", "key": "Pin Number", "value": "2"}),
            _rec({"type": "ATTR", "ticket": 9, "id": "a4"}, {"parentId": "p_in_m", "key": "Pin Name", "value": "IN-"}),
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg_yd"}),
            _rec({"type": "META", "ticket": 2}, {"title": "P1"}),
            _rec({"type": "COMPONENT", "ticket": 10, "id": "c_u1"}, {"x": 500, "y": -400, "rotation": 0, "isMirror": False}),
            _rec({"type": "ATTR", "ticket": 11, "id": "ua1"}, {"parentId": "c_u1", "key": "Symbol", "value": "sym_op_d"}),
            _rec({"type": "ATTR", "ticket": 12, "id": "ua2"}, {"parentId": "c_u1", "key": "Designator", "value": "U1"}),
            _rec({"type": "ATTR", "ticket": 13, "id": "ua3"}, {"parentId": "c_u1", "key": "Name", "value": "LM358"}),
            _rec({"type": "WIRE", "ticket": 14, "id": "w1"}, {"zIndex": 1, "yAxisDirection": "up"}),
            _rec({"type": "LINE", "ticket": 15, "id": "l1"}, {"lineGroup": "w1", "startX": 470, "startY": -410, "endX": 440, "endY": -410}),
            _rec({"type": "ATTR", "ticket": 16, "id": "wa1"}, {"parentId": "w1", "key": "NET", "value": "NFILT"}),
            _rec({"type": "WIRE", "ticket": 17, "id": "w2"}, {"zIndex": 2, "yAxisDirection": "up"}),
            _rec({"type": "LINE", "ticket": 18, "id": "l2"}, {"lineGroup": "w2", "startX": 470, "startY": -390, "endX": 440, "endY": -390}),
            _rec({"type": "ATTR", "ticket": 19, "id": "wa2"}, {"parentId": "w2", "key": "NET", "value": "VOUT"}),
        ]
        stale_epro2 = tmp_path / "stale_wire_ydown.epro2"
        with zipfile.ZipFile(stale_epro2, "w") as zf:
            zf.writestr("project2.json", json.dumps({"title": "StaleWireYDown"}))
            zf.writestr("StaleWireYDown.epru", "\n".join(stale_wire_ydown_lines) + "\n")

        sch_stale, _ = parse_epro2_project(stale_epro2)
        u1_stale = sch_stale.get_component("U1")
        assert u1_stale is not None
        assert {p.pin_name: p.net_name for p in u1_stale.pins} == {"IN+": "NFILT", "IN-": "VOUT"}

        # Geometry-bearing COMPONENT/LINE with yAxisDirection='up' still enables Y-UP page
        geom_up_lines = [
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_r"}),
            _rec({"type": "META", "ticket": 2}, {"title": "RES", "docType": 2}),
            _rec({"type": "CANVAS", "ticket": 3, "id": "CANVAS"}, {"originX": 0, "originY": 0, "yAxisDirection": "up"}),
            _rec({"type": "PIN", "ticket": 4, "id": "p1"}, {"x": -20, "y": 0, "rotation": 0, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 5, "id": "a1"}, {"parentId": "p1", "key": "Pin Number", "value": "1"}),
            _rec({"type": "PIN", "ticket": 6, "id": "p2"}, {"x": 20, "y": 0, "rotation": 180, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 7, "id": "a2"}, {"parentId": "p2", "key": "Pin Number", "value": "2"}),
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg_up"}),
            _rec({"type": "META", "ticket": 2}, {"title": "P1"}),
            _rec({"type": "COMPONENT", "ticket": 10, "id": "c_r1"}, {"x": 100, "y": 100, "rotation": 270, "isMirror": False, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 11, "id": "ra1"}, {"parentId": "c_r1", "key": "Symbol", "value": "sym_r"}),
            _rec({"type": "ATTR", "ticket": 12, "id": "ra2"}, {"parentId": "c_r1", "key": "Designator", "value": "R1"}),
            _rec({"type": "ATTR", "ticket": 13, "id": "ra3"}, {"parentId": "c_r1", "key": "Name", "value": "10k"}),
            _rec({"type": "LINE", "ticket": 15, "id": "l1"}, {"lineGroup": "w_top", "startX": 100, "startY": 120, "endX": 140, "endY": 120, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 16, "id": "wa1"}, {"parentId": "w_top", "key": "NET", "value": "TOP_UP"}),
            _rec({"type": "LINE", "ticket": 18, "id": "l2"}, {"lineGroup": "w_bot", "startX": 100, "startY": 80, "endX": 140, "endY": 80, "yAxisDirection": "up"}),
            _rec({"type": "ATTR", "ticket": 19, "id": "wa2"}, {"parentId": "w_bot", "key": "NET", "value": "GND"}),
        ]
        esch2_path = tmp_path / "geom_up.esch2"
        esch2_path.write_text("\n".join(geom_up_lines) + "\n", encoding="utf-8")
        epro2_geom_up = tmp_path / "geom_up.epro2"
        with zipfile.ZipFile(epro2_geom_up, "w") as zf:
            zf.writestr("project2.json", json.dumps({"title": "GeomUp"}))
            zf.writestr("GeomUp.epru", "\n".join(geom_up_lines) + "\n")

        for model in (parse_esch2_sheet(esch2_path), parse_epro2_project(epro2_geom_up)[0]):
            r1 = model.get_component("R1")
            assert r1 is not None
            assert {p.pin_number: p.net_name for p in r1.pins} == {"1": "TOP_UP", "2": "GND"}


class TestBenchmarkSymbolAxisAndCase2Equivalence:
    def test_all_benchmark_esch2_symbols_declare_yup(self) -> None:
        esch2_files = sorted(BENCHMARKS_DIR.glob("case*/sch/**/*.esch2"))
        assert len(esch2_files) >= 9

        for esch2 in esch2_files:
            cur_doc: str | None = None
            cur_title = ""
            for raw in esch2.read_text(encoding="utf-8").splitlines():
                if "||" not in raw:
                    continue
                hs, rest = raw.split("||", 1)
                head = json.loads(hs)
                bs = rest.removesuffix("|")
                body = json.loads(bs) if bs else None
                rtype = head.get("type")
                if rtype == "DOCHEAD" and isinstance(body, dict):
                    cur_doc = body.get("docType")
                    cur_title = ""
                elif cur_doc == "SYMBOL":
                    if rtype == "META" and isinstance(body, dict):
                        cur_title = str(body.get("title") or "")
                    elif rtype in {"CANVAS", "PIN"} and isinstance(body, dict):
                        assert body.get("yAxisDirection") == "up", (
                            f"{esch2.relative_to(BENCHMARKS_DIR)} SYMBOL {cur_title!r} "
                            f"{rtype} missing yAxisDirection='up'"
                        )

    @pytest.mark.parametrize(
        "case_name",
        [
            "case1_power_regulator",
            "case2_opamp_filter",
            "case3_mcu_pwm_adc",
        ],
    )
    def test_eprj3_and_ydown_epro2_pin_net_equivalence(self, case_name: str, tmp_path: Path) -> None:
        case_dir = BENCHMARKS_DIR / case_name
        esch2_path = case_dir / "sch" / "Schematic1" / "P1.esch2"
        epro2_path = tmp_path / f"{case_name}.epro2"
        _export_esch2_to_ydown_epro2(esch2_path, epro2_path, case_name)

        sch_eprj3 = parse_eprj3_project(case_dir)
        sch_epro2, pcb = parse_epro2_project(epro2_path)
        assert pcb is None
        assert sch_eprj3.issues == []
        assert sch_epro2.issues == []

        def _pin_map(model) -> dict[tuple[str, str, str], str]:
            return {
                (c.designator, p.pin_number, p.pin_name): p.net_name
                for c in model.components
                for p in c.pins
            }

        assert _pin_map(sch_epro2) == _pin_map(sch_eprj3)

        if case_name == "case2_opamp_filter":
            u1 = sch_epro2.get_component("U1")
            assert u1 is not None
            assert {p.pin_name: p.net_name for p in u1.pins} == {
                "OUT": "VOUT",
                "IN-": "VOUT",
                "IN+": "NFILT",
                "VCC": "VCC",
                "VEE": "GND",
            }
            c2 = sch_epro2.get_component("C2")
            assert c2 is not None
            assert {p.pin_number: p.net_name for p in c2.pins} == {"1": "NFILT", "2": "GND"}
            r_load = sch_epro2.get_component("R_LOAD")
            assert r_load is not None
            assert {p.pin_number: p.net_name for p in r_load.pins} == {"1": "VOUT", "2": "GND"}
