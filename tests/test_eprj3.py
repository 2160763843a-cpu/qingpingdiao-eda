"""Unit and round-trip tests for the offline .eprj3/.esch2 schematic engine."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from qingpingdiao.eda.eprj3_parser import (
    format_spice_value,
    parse_engineering_value,
    parse_eprj3_project,
    parse_esch2_sheet,
    transform_pin_point,
)
from qingpingdiao.eda.eprj3_writer import apply_parameter_updates

SAMPLE_PROJECT_DIR = Path(__file__).resolve().parents[1] / "samples" / "rc_filter_demo"


def _rec(head: dict, body: dict | None = None) -> str:
    head_s = json.dumps(head, ensure_ascii=False, separators=(",", ":"))
    if body is None:
        return f"{head_s}|||"
    body_s = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return f"{head_s}||{body_s}|"


def _build_synthetic_esch2(
    *,
    sheet_title: str = "P1",
    components_lines: list[str],
    wires_lines: list[str] | None = None,
) -> str:
    """Build a minimal valid .esch2 file with a 2-pin RES symbol, power flag, and net port."""
    lines = [
        # Embedded 2-pin resistor symbol (pins at x=-20, y=0 and x=20, y=0)
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_res"}),
        _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": "RES", "docType": 2}),
        _rec({"type": "PIN", "ticket": 2, "id": "p1"}, {"x": -20, "y": 0, "rotation": 0}),
        _rec(
            {"type": "ATTR", "ticket": 3, "id": "a1"},
            {"parentId": "p1", "key": "Pin Number", "value": "1"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 4, "id": "a2"},
            {"parentId": "p1", "key": "Pin Name", "value": "1"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 5, "id": "a3"},
            {"parentId": "p1", "key": "Pin Type", "value": "PASSIVE"},
        ),
        _rec({"type": "PIN", "ticket": 6, "id": "p2"}, {"x": 20, "y": 0, "rotation": 180}),
        _rec(
            {"type": "ATTR", "ticket": 7, "id": "a4"},
            {"parentId": "p2", "key": "Pin Number", "value": "2"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 8, "id": "a5"},
            {"parentId": "p2", "key": "Pin Name", "value": "2"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 9, "id": "a6"},
            {"parentId": "p2", "key": "Pin Type", "value": "PASSIVE"},
        ),
        # Embedded power flag symbol (docType 18)
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_pwr"}),
        _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": "PWR", "docType": 18}),
        _rec({"type": "PIN", "ticket": 2, "id": "pp1"}, {"x": 0, "y": 0, "rotation": 0}),
        # Embedded net port symbol (docType 19)
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SYMBOL", "uuid": "sym_port"}),
        _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": "PORT", "docType": 19}),
        _rec({"type": "PIN", "ticket": 2, "id": "np1"}, {"x": 0, "y": 0, "rotation": 0}),
        # Embedded footprint
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "FOOTPRINT", "uuid": "fp_0603"}),
        _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": "R0603"}),
        # Main SCH_PAGE
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "page_1"}),
        _rec({"type": "META", "ticket": 1, "id": "META"}, {"title": sheet_title}),
    ]
    lines.extend(components_lines)
    if wires_lines:
        lines.extend(wires_lines)
    return "\n".join(lines) + "\n"


class TestEngineeringValues:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("10k", 10_000.0),
            ("1.6k", 1_600.0),
            ("100nF", 100e-9),
            ("4.7uF", 4.7e-6),
            ("4.7µF", 4.7e-6),
            ("10pF", 10e-12),
            ("2.2M", 2.2e6),
            ("2.2Meg", 2.2e6),
            ("100Ω", 100.0),
            ("47ohm", 47.0),
            ("4k7", 4_700.0),
            ("1R5", 1.5),
            ("0R", 0.0),
            ("2M2", 2.2e6),
            ("4u7", 4.7e-6),
            ("10uH", 10e-6),
            ("100nF 50V", 100e-9),
            ("10k 1%", 10_000.0),
            ("1e3", 1_000.0),
        ],
    )
    def test_parse_engineering_value(self, text: str, expected: float) -> None:
        assert parse_engineering_value(text) == pytest.approx(expected, rel=1e-9)

    @pytest.mark.parametrize("bad", ["", "   ", "RES", "CAP", "?", "abc", "-10k"])
    def test_parse_engineering_value_invalid(self, bad: str) -> None:
        with pytest.raises(ValueError):
            parse_engineering_value(bad)

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("1.6k", "1.6k"),
            ("100nF", "100n"),
            ("2.2M", "2.2Meg"),
            ("10m", "10m"),
            ("4.7uF", "4.7u"),
            ("10pF", "10p"),
            ("0R", "0"),
            ("100Ω", "100"),
        ],
    )
    def test_format_spice_value(self, text: str, expected: str) -> None:
        assert format_spice_value(text) == expected


class TestRealSampleRoundTrip:
    def test_parse_rc_filter_demo(self, tmp_path: Path) -> None:
        proj_copy = tmp_path / "rc_filter_demo"
        shutil.copytree(SAMPLE_PROJECT_DIR, proj_copy)

        model = parse_eprj3_project(proj_copy / "rc_filter_demo.eprj3")
        assert model.project_name == "rc_filter_demo"
        assert model.sheets == ["P1"]
        assert len(model.components) == 2
        assert model.issues == []

        r1 = model.get_component("R1")
        c1 = model.get_component("C1")
        assert r1 is not None
        assert c1 is not None

        assert r1.footprint == "R0603"
        assert c1.footprint == "C0603"
        assert c1.value == "100nF"
        assert c1.numeric_value == pytest.approx(100e-9)
        assert c1.spice_value == "100n"

        r1_pins = {p.pin_number: p for p in r1.pins}
        assert r1_pins["1"].net_name == "VIN"
        assert r1_pins["1"].spice_node == "VIN"
        assert r1_pins["2"].net_name == "VOUT"
        assert r1_pins["2"].spice_node == "VOUT"

        c1_pins = {p.pin_number: p for p in c1.pins}
        assert c1_pins["1"].net_name == "VOUT"
        assert c1_pins["2"].net_name == "GND"
        assert c1_pins["2"].spice_node == "0"

        assert set(model.nets.keys()) == {"VIN", "VOUT", "GND"}
        assert model.nets["VOUT"].members == ["C1.1", "R1.2"]
        assert model.nets["VIN"].members == ["R1.1"]
        assert model.nets["VIN"].is_global is True
        assert model.nets["GND"].is_ground is True
        assert model.nets["GND"].normalized_ground_domain == "GND"
        assert model.nets["GND"].spice_node == "0"

    def test_surgical_update_and_reparse(self, tmp_path: Path) -> None:
        proj_copy = tmp_path / "rc_filter_demo"
        shutil.copytree(SAMPLE_PROJECT_DIR, proj_copy)
        esch2_path = proj_copy / "sch" / "Schematic1" / "P1.esch2"

        # Step 1: set R1 to 10k first so the subsequent 1.6k update is guaranteed to change the value
        report1 = apply_parameter_updates(esch2_path, {"R1": "10k"})
        assert report1.success is True
        assert len(report1.changes) == 1
        assert report1.changes[0].new_value == "10k"

        lines_before = esch2_path.read_bytes().decode("utf-8").splitlines(keepends=True)

        # Step 2: update R1 to 1.6k with backup=True via the .eprj3 project path
        report2 = apply_parameter_updates(
            proj_copy / "rc_filter_demo.eprj3",
            {"R1": "1.6k"},
            backup=True,
        )
        assert report2.success is True
        assert report2.not_found == []
        assert len(report2.changes) == 1
        chg = report2.changes[0]
        assert chg.designator == "R1"
        assert chg.attribute_key == "Name"
        assert chg.old_value == "10k"
        assert chg.new_value == "1.6k"
        assert len(report2.backup_paths) == 1
        assert Path(report2.backup_paths[0]).is_file()

        # Verify ONLY the single Name ATTR line of R1 changed; every other line is untouched verbatim
        lines_after = esch2_path.read_bytes().decode("utf-8").splitlines(keepends=True)
        assert len(lines_after) == len(lines_before)
        diff_indices = [
            i for i, (a, b) in enumerate(zip(lines_before, lines_after, strict=True)) if a != b
        ]
        assert diff_indices == [chg.line_index]

        # Re-parse and verify updated model
        reparsed = parse_eprj3_project(proj_copy)
        r1 = reparsed.get_component("R1")
        assert r1 is not None
        assert r1.value == "1.6k"
        assert r1.numeric_value == pytest.approx(1600.0)
        assert r1.spice_value == "1.6k"

    def test_missing_designator_strict_and_non_strict(self, tmp_path: Path) -> None:
        proj_copy = tmp_path / "rc_filter_demo"
        shutil.copytree(SAMPLE_PROJECT_DIR, proj_copy)
        esch2_path = proj_copy / "sch" / "Schematic1" / "P1.esch2"
        original_bytes = esch2_path.read_bytes()

        with pytest.raises(KeyError, match="R99"):
            apply_parameter_updates(esch2_path, {"R1": "2.2k", "R99": "1k"}, strict=True)
        # Strict failure must not modify disk
        assert esch2_path.read_bytes() == original_bytes

        report = apply_parameter_updates(esch2_path, {"R99": "1k"}, strict=False)
        assert report.success is False
        assert report.not_found == ["R99"]
        assert report.changes == []


class TestSyntheticEdgeCases:
    def test_transform_pin_rotation_and_mirror(self) -> None:
        assert transform_pin_point(20, 0, 100, 100, rotation=0, is_mirror=False) == (120, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=90, is_mirror=False) == (100, 120)
        assert transform_pin_point(20, 0, 100, 100, rotation=180, is_mirror=False) == (80, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=270, is_mirror=False) == (100, 80)
        assert transform_pin_point(20, 0, 100, 100, rotation=0, is_mirror=True) == (80, 100)
        assert transform_pin_point(20, 0, 100, 100, rotation=90, is_mirror=True) == (100, 80)

    def test_floating_pin_and_missing_value_detection(self, tmp_path: Path) -> None:
        esch2 = tmp_path / "floating.esch2"
        content = _build_synthetic_esch2(
            components_lines=[
                # R1 at (100, 100): pin1=(80, 100) wired to AGND, pin2=(120, 100) floating!
                _rec(
                    {"type": "COMPONENT", "ticket": 10, "id": "c_r1"},
                    {"x": 100, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 11, "id": "a_s"},
                    {"parentId": "c_r1", "key": "Symbol", "value": "sym_res"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 12, "id": "a_d"},
                    {"parentId": "c_r1", "key": "Designator", "value": "R1"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 13, "id": "a_n"},
                    {"parentId": "c_r1", "key": "Name", "value": "RES"},
                ),
                # Note attribute containing '||' to verify first-'||' splitting
                _rec(
                    {"type": "ATTR", "ticket": 14, "id": "a_note"},
                    {"parentId": "c_r1", "key": "Description", "value": "foo||bar||baz"},
                ),
                # AGND power flag at (80, 100)
                _rec(
                    {"type": "COMPONENT", "ticket": 15, "id": "c_agnd"},
                    {"x": 80, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 16, "id": "a_gs"},
                    {"parentId": "c_agnd", "key": "Symbol", "value": "sym_pwr"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 17, "id": "a_gn"},
                    {"parentId": "c_agnd", "key": "Global Net Name", "value": "AGND"},
                ),
            ]
        )
        esch2.write_text(content, encoding="utf-8")

        model = parse_esch2_sheet(esch2)
        r1 = model.get_component("R1")
        assert r1 is not None
        assert r1.attributes["Description"] == "foo||bar||baz"

        # AGND preserves raw name while normalizing to GND / spice_node "0"
        assert "AGND" in model.nets
        assert model.nets["AGND"].is_ground is True
        assert model.nets["AGND"].normalized_ground_domain == "GND"
        assert model.nets["AGND"].spice_node == "0"

        issue_codes = {i.code for i in model.issues}
        assert "FLOATING_PIN" in issue_codes
        assert "MISSING_VALUE" in issue_codes
        floating = [i for i in model.issues if i.code == "FLOATING_PIN"]
        assert len(floating) == 1
        assert floating[0].component == "R1"
        assert floating[0].pin == "2"

    def test_power_to_gnd_short_detection(self, tmp_path: Path) -> None:
        esch2 = tmp_path / "short.esch2"
        content = _build_synthetic_esch2(
            components_lines=[
                # VCC power flag at (100, 100)
                _rec(
                    {"type": "COMPONENT", "ticket": 10, "id": "c_vcc"},
                    {"x": 100, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 11, "id": "a_vs"},
                    {"parentId": "c_vcc", "key": "Symbol", "value": "sym_pwr"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 12, "id": "a_vn"},
                    {"parentId": "c_vcc", "key": "Global Net Name", "value": "3V3"},
                ),
                # DGND power flag at (200, 100)
                _rec(
                    {"type": "COMPONENT", "ticket": 13, "id": "c_gnd"},
                    {"x": 200, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 14, "id": "a_gs"},
                    {"parentId": "c_gnd", "key": "Symbol", "value": "sym_pwr"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 15, "id": "a_gn"},
                    {"parentId": "c_gnd", "key": "Global Net Name", "value": "DGND"},
                ),
            ],
            wires_lines=[
                _rec({"type": "WIRE", "ticket": 20, "id": "w1"}, {"zIndex": 1}),
                _rec(
                    {"type": "LINE", "ticket": 21, "id": "l1"},
                    {"startX": 100, "startY": 100, "endX": 200, "endY": 100, "lineGroup": "w1"},
                ),
            ],
        )
        esch2.write_text(content, encoding="utf-8")

        model = parse_esch2_sheet(esch2)
        shorts = [i for i in model.issues if i.code == "POWER_GND_SHORT"]
        assert len(shorts) == 1
        assert shorts[0].severity == "error"
        assert "3V3" in shorts[0].message
        assert "DGND" in shorts[0].message

    def test_multi_sheet_eprj3_project(self, tmp_path: Path) -> None:
        proj_dir = tmp_path / "multi_proj"
        sch_dir = proj_dir / "sch" / "MainSch"
        sch_dir.mkdir(parents=True)

        eprj3_data = {
            "name": "multi_proj",
            "profile": {
                "schematics": {"s1": {"uuid": "s1", "name": "MainSch"}},
                "sheets": {
                    "sh1": {"uuid": "sh1", "title": "P1", "schematic_uuid": "s1", "zIndex": 1},
                    "sh2": {"uuid": "sh2", "title": "P2", "schematic_uuid": "s1", "zIndex": 2},
                },
            },
        }
        eprj3_path = proj_dir / "multi_proj.eprj3"
        eprj3_path.write_text(json.dumps(eprj3_data), encoding="utf-8")

        # Sheet 1: R1 (1k) between VIN and SIG_BUS
        p1_content = _build_synthetic_esch2(
            sheet_title="P1",
            components_lines=[
                _rec(
                    {"type": "COMPONENT", "ticket": 10, "id": "c_r1"},
                    {"x": 100, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 11, "id": "a1"},
                    {"parentId": "c_r1", "key": "Symbol", "value": "sym_res"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 12, "id": "a2"},
                    {"parentId": "c_r1", "key": "Designator", "value": "R1"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 13, "id": "a3"},
                    {"parentId": "c_r1", "key": "Name", "value": "1k"},
                ),
                _rec(
                    {"type": "COMPONENT", "ticket": 14, "id": "p_in"},
                    {"x": 80, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 15, "id": "a4"},
                    {"parentId": "p_in", "key": "Symbol", "value": "sym_pwr"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 16, "id": "a5"},
                    {"parentId": "p_in", "key": "Global Net Name", "value": "VIN"},
                ),
                _rec(
                    {"type": "COMPONENT", "ticket": 17, "id": "p_bus1"},
                    {"x": 120, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 18, "id": "a6"},
                    {"parentId": "p_bus1", "key": "Symbol", "value": "sym_port"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 19, "id": "a7"},
                    {"parentId": "p_bus1", "key": "Global Net Name", "value": "SIG_BUS"},
                ),
            ],
        )
        (sch_dir / "P1.esch2").write_text(p1_content, encoding="utf-8")

        # Sheet 2: R2 (2k) between SIG_BUS and GND
        p2_content = _build_synthetic_esch2(
            sheet_title="P2",
            components_lines=[
                _rec(
                    {"type": "COMPONENT", "ticket": 10, "id": "c_r2"},
                    {"x": 100, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 11, "id": "a1"},
                    {"parentId": "c_r2", "key": "Symbol", "value": "sym_res"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 12, "id": "a2"},
                    {"parentId": "c_r2", "key": "Designator", "value": "R2"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 13, "id": "a3"},
                    {"parentId": "c_r2", "key": "Value", "value": "2k"},
                ),
                _rec(
                    {"type": "COMPONENT", "ticket": 14, "id": "p_bus2"},
                    {"x": 80, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 15, "id": "a4"},
                    {"parentId": "p_bus2", "key": "Symbol", "value": "sym_port"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 16, "id": "a5"},
                    {"parentId": "p_bus2", "key": "Global Net Name", "value": "SIG_BUS"},
                ),
                _rec(
                    {"type": "COMPONENT", "ticket": 17, "id": "p_gnd"},
                    {"x": 120, "y": 100, "rotation": 0, "isMirror": False},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 18, "id": "a6"},
                    {"parentId": "p_gnd", "key": "Symbol", "value": "sym_pwr"},
                ),
                _rec(
                    {"type": "ATTR", "ticket": 19, "id": "a7"},
                    {"parentId": "p_gnd", "key": "Global Net Name", "value": "GND"},
                ),
            ],
        )
        (sch_dir / "P2.esch2").write_text(p2_content, encoding="utf-8")

        model = parse_eprj3_project(eprj3_path)
        assert model.sheets == ["P1", "P2"]
        assert len(model.components) == 2
        assert model.nets["SIG_BUS"].members == ["R1.2", "R2.1"]
        assert model.nets["SIG_BUS"].sheets == ["P1", "P2"]
        assert model.issues == []

        # Update R2 (which uses Value ATTR on sheet P2) via project path
        report = apply_parameter_updates(eprj3_path, {"R2": "4.7k"})
        assert report.success is True
        assert len(report.changes) == 1
        assert report.changes[0].attribute_key == "Value"
        assert report.changes[0].old_value == "2k"
        assert report.changes[0].new_value == "4.7k"

        reparsed = parse_eprj3_project(eprj3_path)
        r2 = reparsed.get_component("R2")
        assert r2 is not None
        assert r2.value == "4.7k"
        assert r2.numeric_value == pytest.approx(4700.0)
