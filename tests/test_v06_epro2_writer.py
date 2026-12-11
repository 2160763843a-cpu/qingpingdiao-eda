"""Tests for native atomic parameter write-back on JLCEDA Pro V3 .epro2/.epru archives."""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from qingpingdiao.eda.eprj3_writer import apply_parameter_updates
from qingpingdiao.eda.epro2_parser import parse_epro2_project
from qingpingdiao.eda.epro2_writer import Epro2WritebackResult, apply_epro2_parameter_updates
from qingpingdiao.eda.models import EcoReport


def _line(head: dict, body: dict) -> str:
    h = json.dumps(head, ensure_ascii=False, separators=(",", ":"))
    b = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return f"{h}||{b}|\n"


def _build_synthetic_epro2(target: Path) -> tuple[bytes, bytes]:
    """Create a realistic minimal .epro2 archive with SCH_PAGE, DEVICE, PCB, and extra entries."""
    dev_shared_uuid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    sch_uuid = "11111111111111111111111111111111"
    sch_page_uuid = "22222222222222222222222222222222"
    pcb_uuid = "33333333333333333333333333333333"

    epru_lines = [
        # Shared DEVICE (used by R2 and R3)
        _line({"type": "DOCHEAD", "ticket": 1}, {"docType": "DEVICE", "uuid": dev_shared_uuid}),
        _line({"type": "META", "ticket": 2}, {"title": "10k_0603"}),
        _line({"type": "ATTR", "ticket": 3}, {"key": "Value", "value": "10k"}),
        # SCH root
        _line({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH", "uuid": sch_uuid}),
        _line({"type": "META", "ticket": 2}, {"title": "MainSch"}),
        # SCH_PAGE
        _line({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": sch_page_uuid}),
        _line({"type": "META", "ticket": 2}, {"title": "Sheet1", "parent": sch_uuid}),
        # C1: has explicit Value ATTR
        _line({"type": "COMPONENT", "ticket": 10, "id": "e10"}, {"partId": "C.1", "x": 100, "y": 100}),
        _line({"type": "ATTR", "ticket": 11, "id": "e11"}, {"parentId": "e10", "key": "Designator", "value": "C1"}),
        _line({"type": "ATTR", "ticket": 12, "id": "e12"}, {"parentId": "e10", "key": "Value", "value": "100nF"}),
        # R1: has explicit Resistance ATTR (no Value ATTR)
        _line({"type": "COMPONENT", "ticket": 20, "id": "e20"}, {"partId": "R.1", "x": 200, "y": 100}),
        _line({"type": "ATTR", "ticket": 21, "id": "e21"}, {"parentId": "e20", "key": "Designator", "value": "R1"}),
        _line({"type": "ATTR", "ticket": 22, "id": "e22"}, {"parentId": "e20", "key": "Resistance", "value": "4.7k"}),
        # R2 & R3: inherit value from shared DEVICE (no explicit Value ATTR)
        _line({"type": "COMPONENT", "ticket": 30, "id": "e30"}, {"partId": "R.1", "x": 300, "y": 100}),
        _line({"type": "ATTR", "ticket": 31, "id": "e31"}, {"parentId": "e30", "key": "Designator", "value": "R2"}),
        _line({"type": "ATTR", "ticket": 32, "id": "e32"}, {"parentId": "e30", "key": "Device", "value": dev_shared_uuid}),
        _line({"type": "COMPONENT", "ticket": 40, "id": "e40"}, {"partId": "R.1", "x": 400, "y": 100}),
        _line({"type": "ATTR", "ticket": 41, "id": "e41"}, {"parentId": "e40", "key": "Designator", "value": "R3"}),
        _line({"type": "ATTR", "ticket": 42, "id": "e42"}, {"parentId": "e40", "key": "Device", "value": dev_shared_uuid}),
        # U1: multi-unit component (2 units with same Designator)
        _line({"type": "COMPONENT", "ticket": 50, "id": "e50"}, {"partId": "OPAMP.1", "x": 500, "y": 100}),
        _line({"type": "ATTR", "ticket": 51, "id": "e51"}, {"parentId": "e50", "key": "Designator", "value": "U1"}),
        _line({"type": "ATTR", "ticket": 52, "id": "e52"}, {"parentId": "e50", "key": "Value", "value": "NE5532DR"}),
        _line({"type": "COMPONENT", "ticket": 60, "id": "e60"}, {"partId": "OPAMP.2", "x": 600, "y": 100}),
        _line({"type": "ATTR", "ticket": 61, "id": "e61"}, {"parentId": "e60", "key": "Designator", "value": "U1"}),
        _line({"type": "ATTR", "ticket": 62, "id": "e62"}, {"parentId": "e60", "key": "Value", "value": "NE5532DR"}),
        # PCB block with exact PAD_NET connectivity
        _line({"type": "DOCHEAD", "ticket": 1}, {"docType": "PCB", "uuid": pcb_uuid}),
        _line({"type": "META", "ticket": 2}, {"title": "MainPCB"}),
        _line({"type": "COMPONENT", "ticket": 10, "id": "p1"}, {"x": 10.0, "y": 10.0}),
        _line({"type": "ATTR", "ticket": 11, "id": "p1a"}, {"parentId": "p1", "key": "Designator", "value": "C1"}),
        _line({"type": "PAD_NET", "ticket": 12, "id": '["PAD_NET","p1","1"]'}, {"padNet": "VCC"}),
        _line({"type": "PAD_NET", "ticket": 13, "id": '["PAD_NET","p1","2"]'}, {"padNet": "GND"}),
        _line({"type": "COMPONENT", "ticket": 20, "id": "p2"}, {"x": 20.0, "y": 10.0}),
        _line({"type": "ATTR", "ticket": 21, "id": "p2a"}, {"parentId": "p2", "key": "Designator", "value": "R1"}),
        _line({"type": "PAD_NET", "ticket": 22, "id": '["PAD_NET","p2","1"]'}, {"padNet": "VCC"}),
        _line({"type": "PAD_NET", "ticket": 23, "id": '["PAD_NET","p2","2"]'}, {"padNet": "OUT"}),
        _line({"type": "COMPONENT", "ticket": 30, "id": "p3"}, {"x": 30.0, "y": 10.0}),
        _line({"type": "ATTR", "ticket": 31, "id": "p3a"}, {"parentId": "p3", "key": "Designator", "value": "R2"}),
        _line({"type": "ATTR", "ticket": 32, "id": "p3b"}, {"parentId": "p3", "key": "Device", "value": dev_shared_uuid}),
        _line({"type": "PAD_NET", "ticket": 33, "id": '["PAD_NET","p3","1"]'}, {"padNet": "OUT"}),
        _line({"type": "PAD_NET", "ticket": 34, "id": '["PAD_NET","p3","2"]'}, {"padNet": "GND"}),
        _line({"type": "COMPONENT", "ticket": 40, "id": "p4"}, {"x": 40.0, "y": 10.0}),
        _line({"type": "ATTR", "ticket": 41, "id": "p4a"}, {"parentId": "p4", "key": "Designator", "value": "R3"}),
        _line({"type": "ATTR", "ticket": 42, "id": "p4b"}, {"parentId": "p4", "key": "Device", "value": dev_shared_uuid}),
        _line({"type": "PAD_NET", "ticket": 43, "id": '["PAD_NET","p4","1"]'}, {"padNet": "OUT"}),
        _line({"type": "PAD_NET", "ticket": 44, "id": '["PAD_NET","p4","2"]'}, {"padNet": "GND"}),
        _line({"type": "COMPONENT", "ticket": 50, "id": "p5"}, {"x": 50.0, "y": 10.0}),
        _line({"type": "ATTR", "ticket": 51, "id": "p5a"}, {"parentId": "p5", "key": "Designator", "value": "U1"}),
        _line({"type": "PAD_NET", "ticket": 52, "id": '["PAD_NET","p5","1"]'}, {"padNet": "OUT"}),
        _line({"type": "PAD_NET", "ticket": 53, "id": '["PAD_NET","p5","4"]'}, {"padNet": "GND"}),
        _line({"type": "PAD_NET", "ticket": 54, "id": '["PAD_NET","p5","8"]'}, {"padNet": "VCC"}),
    ]

    project2_bytes = json.dumps({"title": "SyntheticBoard", "version": "3.0"}, indent=2).encode("utf-8")
    image_bytes = b"\x89PNG\r\n\x1a\nFAKE_PREVIEW_PAYLOAD_1234567890"

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project2.json", project2_bytes)
        zf.writestr("IMAGE/preview.png", image_bytes)
        zf.writestr("SyntheticBoard.epru", "".join(epru_lines).encode("utf-8"))

    return project2_bytes, image_bytes


def test_synthetic_epro2_updates_preserves_archive_and_siblings(tmp_path: Path) -> None:
    src = tmp_path / "board.epro2"
    proj_bytes, img_bytes = _build_synthetic_epro2(src)
    orig_bytes = src.read_bytes()

    out = tmp_path / "board_updated.epro2"
    res = apply_epro2_parameter_updates(
        src,
        {"C1": "220nF", "R1": "2.2k", "R2": "1k", "U1": "OPA2134"},
        out_path=out,
        create_backup=True,
        verify_roundtrip=True,
    )

    assert isinstance(res, Epro2WritebackResult)
    assert isinstance(res, EcoReport)
    assert res.success is True
    assert res.verified is True
    assert res.backup_path is None  # out_path is separate from src
    assert res.output_path == str(out)
    assert res.updated_components == {"C1": "220nF", "R1": "2.2k", "R2": "1k", "U1": "OPA2134"}
    assert res.component_count == 5
    assert res.net_count == 3

    # Source file untouched byte-for-byte, no .bak created
    assert src.read_bytes() == orig_bytes
    assert not src.with_name("board.epro2.bak").exists()

    # Non-.epru entries preserved byte-for-byte
    with zipfile.ZipFile(out, "r") as zf:
        assert zf.read("project2.json") == proj_bytes
        assert zf.read("IMAGE/preview.png") == img_bytes

    # Re-parse verifies all updated values AND sibling R3 untouched
    sch, _ = parse_epro2_project(out)
    assert sch.get_component("C1").value == "220nF"
    assert sch.get_component("R1").value == "2.2k"
    assert sch.get_component("R2").value == "1k"
    assert sch.get_component("R3").value == "10k"  # Shared DEVICE sibling untouched
    assert sch.get_component("U1").value == "OPA2134"  # Multi-unit shorter value applied


def test_inplace_write_creates_first_time_backup_only(tmp_path: Path) -> None:
    src = tmp_path / "inplace.epro2"
    _build_synthetic_epro2(src)
    orig_bytes = src.read_bytes()

    # First in-place write creates .bak
    res1 = apply_epro2_parameter_updates(src, {"C1": "470nF"}, create_backup=True)
    bak = src.with_name("inplace.epro2.bak")
    assert res1.success is True
    assert res1.verified is True
    assert res1.backup_path == str(bak)
    assert bak.exists()
    assert bak.read_bytes() == orig_bytes

    # Second in-place write must preserve the original .bak snapshot
    res2 = apply_epro2_parameter_updates(src, {"C1": "1uF"}, create_backup=True)
    assert res2.success is True
    assert res2.verified is True
    assert bak.read_bytes() == orig_bytes

    sch, _ = parse_epro2_project(src)
    assert sch.get_component("C1").value == "1uF"


def test_strict_and_missing_designator_handling(tmp_path: Path) -> None:
    src = tmp_path / "strict.epro2"
    _build_synthetic_epro2(src)
    orig_bytes = src.read_bytes()

    with pytest.raises(KeyError, match="R999"):
        apply_epro2_parameter_updates(src, {"C1": "1uF", "R999": "10k"}, strict=True)

    # Disk must remain untouched on strict failure
    assert src.read_bytes() == orig_bytes
    assert not src.with_name("strict.epro2.bak").exists()

    # Non-strict with only missing designators does not modify file
    res = apply_epro2_parameter_updates(src, {"R999": "10k"}, strict=False)
    assert res.success is False
    assert res.not_found == ["R999"]
    assert src.read_bytes() == orig_bytes


def test_apply_parameter_updates_dispatches_epro2(tmp_path: Path) -> None:
    src = tmp_path / "dispatch.epro2"
    _build_synthetic_epro2(src)
    out = tmp_path / "dispatch_out.epro2"

    report = apply_parameter_updates(
        src,
        {"R1": "3.3k", "R2": "470"},
        out_path=out,
        backup=True,
        verify_roundtrip=True,
    )
    assert isinstance(report, Epro2WritebackResult)
    assert report.success is True
    assert report.verified is True
    assert report.updated_components == {"R1": "3.3k", "R2": "470"}

    sch, _ = parse_epro2_project(out)
    assert sch.get_component("R1").value == "3.3k"
    assert sch.get_component("R2").value == "470"
    assert sch.get_component("R3").value == "10k"


def test_real_oshwhub_epro2_roundtrip(tmp_path: Path) -> None:
    real_dir = Path("runs/oshwhub_pro")
    candidates = sorted(real_dir.glob("*.epro2")) if real_dir.is_dir() else []
    if not candidates:
        pytest.skip("No real .epro2 fixtures present under runs/oshwhub_pro/")

    # Prefer the smallest real .epro2 archive for fast CI execution
    real_src = min(candidates, key=lambda p: p.stat().st_size)
    work_copy = tmp_path / real_src.name
    shutil.copy2(real_src, work_copy)

    orig_sch, _ = parse_epro2_project(work_copy)
    assert len(orig_sch.components) > 0

    # Pick two passive components (prefer one resistor and one capacitor with numeric values)
    resistors = [c for c in orig_sch.components if c.designator.startswith("R") and c.numeric_value]
    caps = [c for c in orig_sch.components if c.designator.startswith("C") and c.numeric_value]
    assert resistors and caps
    target_r = resistors[0].designator
    target_c = caps[0].designator

    with zipfile.ZipFile(work_copy, "r") as zf:
        orig_non_epru = {
            name: zf.read(name)
            for name in zf.namelist()
            if not name.lower().endswith(".epru") and not name.endswith("/")
        }

    res = apply_epro2_parameter_updates(
        work_copy,
        {target_r: "4.99k", target_c: "22uF"},
        create_backup=True,
        verify_roundtrip=True,
    )

    assert res.success is True
    assert res.verified is True
    assert res.backup_path is not None and Path(res.backup_path).is_file()
    assert res.component_count == len(orig_sch.components)
    assert res.net_count == len(orig_sch.nets)

    # All non-.epru entries (project2.json, images, etc.) preserved byte-for-byte
    with zipfile.ZipFile(work_copy, "r") as zf:
        for name, expected_bytes in orig_non_epru.items():
            assert zf.read(name) == expected_bytes

    reloaded_sch, _ = parse_epro2_project(work_copy)
    assert len(reloaded_sch.components) == len(orig_sch.components)
    assert len(reloaded_sch.nets) == len(orig_sch.nets)
    assert reloaded_sch.get_component(target_r).value == "4.99k"
    assert reloaded_sch.get_component(target_c).value == "22uF"
