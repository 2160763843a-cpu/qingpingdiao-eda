"""Real schematic-level topology write-back engine for EasyEDA Pro / JLCEDA Pro .esch2 files."""
from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
from qingpingdiao.eda.detector import detect_eda_cli
from qingpingdiao.eda.eprj3_parser import (
    Esch2Document,
    Esch2Record,
    is_ground_net,
    parse_esch2_lines,
    parse_esch2_sheet,
    resolve_project_sheets,
    split_documents,
    transform_pin_point,
)
from qingpingdiao.eda.eprj3_writer import (
    _ensure_backup,
    _extract_line_ending,
    _resolve_target_sheets,
    _write_text_atomic,
)

# Default EasyEDA Pro A4 sheet usable bounds (yAxisDirection == "up", width=1170, height=825)
_A4_MIN_X = 80
_A4_MAX_X = 1110
_A4_MIN_Y = 60
_A4_MAX_Y = 770
# Bottom-right A4 title block obstacle box
_TITLE_BLOCK_BOX = (450, 0, 1170, 200)
_GRID_STEP = 10
_SLOT_MARGIN = 20

# Canonical fallback UUIDs (matching standard EasyEDA Pro RES / CAP / GND library docs)
_DEFAULT_RES_SYM_UUID = "dd106a1f05582744"
_DEFAULT_RES_DEV_UUID = "6f23933e24c33d48"
_DEFAULT_RES_FP_UUID = "6fc3a9e2015d7e9d"

_DEFAULT_CAP_SYM_UUID = "84d5bcea93c1d8f2"
_DEFAULT_CAP_DEV_UUID = "e7cfe1c99febe3c5"
_DEFAULT_CAP_FP_UUID = "f11fd053052c204d"

_DEFAULT_GND_SYM_UUID = "431f5894a45d5ee4"
_DEFAULT_GND_DEV_UUID = "c632c452d4f71c99"

_DEFAULT_PART_ID = "pid8a0e77bacb214e"


class TopologyPatchAction(BaseModel):
    """Single schematic-level topology addition to apply to an .esch2 sheet."""

    kind: Literal["decoupling_cap", "rc_snubber", "bias_divider", "series_damping"]
    target_net: str
    return_net: str = "GND"
    values: dict[str, str] = Field(default_factory=dict)
    designator_prefix: str = ""
    reason: str = ""


class TopologyWriteResult(BaseModel):
    """Structured result of applying schematic-level topology patches."""

    ok: bool
    channel: Literal["offline_esch2", "online_cli"] = "offline_esch2"
    added_designators: list[str] = Field(default_factory=list)
    added_nets: list[str] = Field(default_factory=list)
    file_modified: str = ""
    backup_path: str | None = None
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)


@dataclass
class _LibRef:
    """Resolved embedded SYMBOL / DEVICE / FOOTPRINT references for a standard part."""

    symbol_uuid: str
    device_uuid: str
    footprint_uuid: str
    device_name: str
    pin1_local: tuple[float, float] = (-20.0, 0.0)
    pin2_local: tuple[float, float] = (20.0, 0.0)


def _new_hex_id(used_ids: set[str]) -> str:
    """Generate a unique 16-hex-character record ID."""
    while True:
        cand = secrets.token_hex(8)
        if cand not in used_ids:
            used_ids.add(cand)
            return cand


def _fmt_rec(head: dict[str, Any], body: Any | None = None) -> str:
    """Serialize a single .esch2 record in exact EasyEDA Pro grammar."""
    head_s = json.dumps(head, ensure_ascii=False, separators=(",", ":"))
    if body is None:
        return f"{head_s}|||"
    body_s = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return f"{head_s}||{body_s}|"


def _snap_grid(value: float, step: int = _GRID_STEP) -> int:
    return int(round(value / step) * step)


def _boxes_overlap(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
    margin: int = _SLOT_MARGIN,
) -> bool:
    """Return True if axis-aligned boxes a and b overlap (with clearance margin)."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    return not (
        ax2 + margin <= bx1
        or bx2 + margin <= ax1
        or ay2 + margin <= by1
        or by2 + margin <= ay1
    )


def _collect_sheet_obstacles(
    esch2_path: Path,
) -> tuple[list[tuple[int, int, int, int]], tuple[int, int, int, int]]:
    """Compute bounding boxes of all existing components & wires in SCH_PAGE.

    Returns (obstacles, sheet_bounds).
    """
    records = parse_esch2_lines(esch2_path)
    docs = split_documents(records)
    sch_pages = [d for d in docs if d.head.get("docType") == "SCH_PAGE"]
    if not sch_pages:
        raise ValueError(f"No SCH_PAGE document found in {esch2_path}")
    sch_page = sch_pages[-1]

    # Index ATTRs by parentId to distinguish real components/power flags from drawing frames
    attrs_by_parent: dict[str, dict[str, dict[str, Any]]] = {}
    sheet_w = 1170
    sheet_h = 825

    for rec in sch_page.records:
        if rec.head.get("type") == "ATTR" and isinstance(rec.body, dict):
            pid = str(rec.body.get("parentId") or "")
            key = rec.body.get("key")
            if pid and isinstance(key, str) and key:
                attrs_by_parent.setdefault(pid, {})[key] = rec.body

    obstacles: list[tuple[int, int, int, int]] = [_TITLE_BLOCK_BOX]

    for rec in sch_page.records:
        rtype = rec.head.get("type")
        body = rec.body
        if not isinstance(body, dict):
            continue

        if rtype == "COMPONENT":
            cid = str(rec.head.get("id") or "")
            cattrs = attrs_by_parent.get(cid, {})
            # Drawing frames have Width/Height attrs and no Designator / Global Net Name
            if "Designator" not in cattrs and "Global Net Name" not in cattrs:
                w_attr = cattrs.get("Width", {}).get("value")
                h_attr = cattrs.get("Height", {}).get("value")
                try:
                    if w_attr:
                        sheet_w = max(400, int(float(str(w_attr))))
                    if h_attr:
                        sheet_h = max(300, int(float(str(h_attr))))
                except ValueError:
                    pass
                continue

            cx = round(float(body.get("x", 0.0)))
            cy = round(float(body.get("y", 0.0)))
            pad = 40 if "Designator" in cattrs else 20
            obstacles.append((cx - pad, cy - pad, cx + pad, cy + pad))

        elif rtype == "LINE" and body.get("lineGroup"):
            x1 = round(float(body.get("startX", 0.0)))
            y1 = round(float(body.get("startY", 0.0)))
            x2 = round(float(body.get("endX", 0.0)))
            y2 = round(float(body.get("endY", 0.0)))
            obstacles.append(
                (min(x1, x2) - 10, min(y1, y2) - 10, max(x1, x2) + 10, max(y1, y2) + 10)
            )

    bounds = (_A4_MIN_X, _A4_MIN_Y, max(_A4_MAX_X, sheet_w - 60), max(_A4_MAX_Y, sheet_h - 55))
    return obstacles, bounds


def _find_free_slot_from_obstacles(
    obstacles: list[tuple[int, int, int, int]],
    bounds: tuple[int, int, int, int],
    width: int = 160,
    height: int = 120,
) -> tuple[int, int]:
    """Scan grid-aligned (multiples of 10) candidate slots inside bounds avoiding obstacles."""
    min_x, min_y, max_x, max_y = bounds
    start_x = _snap_grid(min_x)
    end_x = _snap_grid(max_x - width)
    start_y = _snap_grid(min_y)
    end_y = _snap_grid(max_y - height)

    # Prefer placing neatly to the right of existing circuitry in the upper/mid A4 area first
    scan_step = 20
    for y in range(end_y, start_y - 1, -scan_step):
        for x in range(start_x, end_x + 1, scan_step):
            cand = (x, y, x + width, y + height)
            if not any(_boxes_overlap(cand, obs) for obs in obstacles):
                return (_snap_grid(x), _snap_grid(y))

    # Finer 10-grid fallback pass inside sheet bounds
    for y in range(end_y, start_y - 1, -_GRID_STEP):
        for x in range(start_x, end_x + 1, _GRID_STEP):
            cand = (x, y, x + width, y + height)
            if not any(_boxes_overlap(cand, obs, margin=10) for obs in obstacles):
                return (_snap_grid(x), _snap_grid(y))

    # Last-resort fallback: place to the right of all existing obstacles
    rightmost = max((obs[2] for obs in obstacles), default=min_x)
    return (_snap_grid(rightmost + 40), _snap_grid(max(min_y + 160, 240)))


def find_free_schematic_slot(
    esch2_path: Path | str,
    width: int = 160,
    height: int = 120,
) -> tuple[int, int]:
    """Find a collision-free, 10-grid-aligned (x, y) slot inside the A4 schematic sheet.

    Computes bounding boxes of all existing components and wires in `SCH_PAGE`
    (plus the A4 title block) and returns the bottom-left `(x, y)` coordinate
    of an unoccupied `width x height` region.
    """
    path = Path(esch2_path)
    if not path.is_file():
        raise FileNotFoundError(f"Schematic sheet not found: {path}")
    obstacles, bounds = _collect_sheet_obstacles(path)
    return _find_free_slot_from_obstacles(obstacles, bounds, width=width, height=height)


def _build_res_symbol_and_device_lines(
    sym_uuid: str,
    dev_uuid: str,
    fp_uuid: str,
    ts_ms: int,
) -> list[str]:
    """Build standard embedded RES SYMBOL (with RECT graphics + 2 pins) and DEVICE docs."""
    return [
        _fmt_rec(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "SYMBOL",
                "client": "950b76090186fdb1",
                "uuid": sym_uuid,
                "updateTime": ts_ms,
                "version": str(ts_ms),
                "editVersion": "4.1.35",
                "user": {},
            },
        ),
        _fmt_rec(
            {"type": "META", "ticket": 15, "id": "META"},
            {"title": "RES", "description": "", "tags": [], "docType": 2, "source": ""},
        ),
        _fmt_rec({"type": "CANVAS", "ticket": 1, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
        _fmt_rec(
            {"type": "PART", "ticket": 2, "id": "RES.1"},
            {"BBOX": [-10, 4, 10, -4], "title": "RES.1"},
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 3, "id": "e16"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 1,
                "points": [
                    {"x": -10, "y": -4},
                    {"x": 10, "y": -4},
                    {"x": 10, "y": 4},
                    {"x": -10, "y": 4},
                ],
                "closed": True,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": None,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "PIN", "ticket": 4, "id": "e17"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 2,
                "display": True,
                "x": 20,
                "y": 0,
                "length": 10,
                "rotation": 180,
                "color": None,
                "pinShape": "NONE",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 5, "id": "e18"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 3,
                "parentId": "e17",
                "key": "Pin Name",
                "value": "2",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "RIGHT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 6, "id": "e21"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 4,
                "parentId": "e17",
                "key": "Pin Number",
                "value": "2",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 7, "id": "e26"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 5,
                "parentId": "e17",
                "key": "Pin Type",
                "value": "IN",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "PIN", "ticket": 8, "id": "e29"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 6,
                "display": True,
                "x": -20,
                "y": 0,
                "length": 10,
                "rotation": 0,
                "color": None,
                "pinShape": "NONE",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 9, "id": "e30"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 7,
                "parentId": "e29",
                "key": "Pin Name",
                "value": "1",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 10, "id": "e33"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 8,
                "parentId": "e29",
                "key": "Pin Number",
                "value": "1",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "RIGHT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 11, "id": "e38"},
            {
                "partId": "RES.1",
                "groupId": "",
                "locked": False,
                "zIndex": 9,
                "parentId": "e29",
                "key": "Pin Type",
                "value": "IN",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "DEVICE",
                "client": "950b76090186fdb1",
                "uuid": dev_uuid,
                "updateTime": ts_ms,
                "version": str(ts_ms),
                "editVersion": "2.3.0",
                "user": {},
            },
        ),
        _fmt_rec(
            {"type": "META", "ticket": 1, "id": "META"},
            {
                "title": "RES",
                "tags": [],
                "source": "",
                "images": [],
                "attributes": {
                    "Symbol": sym_uuid,
                    "Designator": "R?",
                    "Name": "RES",
                    "Description": "",
                    "Footprint": fp_uuid,
                    "FootprintName": json.dumps(
                        {"name": "R0603", "uuid": fp_uuid, "source": ""},
                        separators=(",", ":"),
                    ),
                    "SymbolName": json.dumps(
                        {"name": "RES", "uuid": sym_uuid, "source": ""},
                        separators=(",", ":"),
                    ),
                },
            },
        ),
    ]


def _build_cap_symbol_and_device_lines(
    sym_uuid: str,
    dev_uuid: str,
    fp_uuid: str,
    ts_ms: int,
) -> list[str]:
    """Build standard embedded CAP SYMBOL (with POLY plates + 2 pins) and DEVICE docs."""
    return [
        _fmt_rec(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "SYMBOL",
                "client": "950b76090186fdb1",
                "uuid": sym_uuid,
                "updateTime": ts_ms,
                "version": str(ts_ms),
                "editVersion": "4.1.35",
                "user": {},
            },
        ),
        _fmt_rec(
            {"type": "META", "ticket": 18, "id": "META"},
            {"title": "CAP", "description": "", "tags": [], "docType": 2, "source": ""},
        ),
        _fmt_rec({"type": "CANVAS", "ticket": 1, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
        _fmt_rec(
            {"type": "PART", "ticket": 2, "id": "CapAcitance.1"},
            {"BBOX": [-10, 8, 10, -8], "title": "CapAcitance.1"},
        ),
        _fmt_rec(
            {"type": "PIN", "ticket": 3, "id": "e17"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 1,
                "display": True,
                "x": -20,
                "y": 0,
                "length": 10,
                "rotation": 0,
                "color": None,
                "pinShape": "NONE",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 4, "id": "e18"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 2,
                "parentId": "e17",
                "key": "Pin Name",
                "value": "1",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 5, "id": "e21"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 3,
                "parentId": "e17",
                "key": "Pin Number",
                "value": "1",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "RIGHT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 6, "id": "e26"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 4,
                "parentId": "e17",
                "key": "Pin Type",
                "value": "IN",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "PIN", "ticket": 7, "id": "e29"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 5,
                "display": True,
                "x": 20,
                "y": 0,
                "length": 10,
                "rotation": 180,
                "color": None,
                "pinShape": "NONE",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 8, "id": "e30"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 6,
                "parentId": "e29",
                "key": "Pin Name",
                "value": "2",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "RIGHT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 9, "id": "e33"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 7,
                "parentId": "e29",
                "key": "Pin Number",
                "value": "2",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 10, "id": "e38"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 8,
                "parentId": "e29",
                "key": "Pin Type",
                "value": "IN",
                "keyVisible": False,
                "valueVisible": False,
                "x": None,
                "y": None,
                "rotation": 0,
                "align": "LEFT_BOTTOM",
                "version": "2.0",
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 11, "id": "e41"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 9,
                "points": [{"x": -2, "y": 8}, {"x": -2, "y": -8}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": None,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 12, "id": "e42"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 10,
                "points": [{"x": 10, "y": 0}, {"x": 2, "y": 0}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": None,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 13, "id": "e43"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 11,
                "points": [{"x": 2, "y": -8}, {"x": 2, "y": 8}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": None,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 14, "id": "e44"},
            {
                "partId": "CapAcitance.1",
                "groupId": "",
                "locked": False,
                "zIndex": 12,
                "points": [{"x": -2, "y": 0}, {"x": -10, "y": 0}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": None,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "DEVICE",
                "client": "950b76090186fdb1",
                "uuid": dev_uuid,
                "updateTime": ts_ms,
                "version": str(ts_ms),
                "editVersion": "2.3.0",
                "user": {},
            },
        ),
        _fmt_rec(
            {"type": "META", "ticket": 1, "id": "META"},
            {
                "title": "CAP",
                "tags": [],
                "source": "",
                "images": [],
                "attributes": {
                    "Symbol": sym_uuid,
                    "Designator": "C?",
                    "Name": "CAP",
                    "Description": "",
                    "Footprint": fp_uuid,
                    "FootprintName": json.dumps(
                        {"name": "C0603", "uuid": fp_uuid, "source": ""},
                        separators=(",", ":"),
                    ),
                    "SymbolName": json.dumps(
                        {"name": "CAP", "uuid": sym_uuid, "source": ""},
                        separators=(",", ":"),
                    ),
                },
            },
        ),
    ]


def _build_gnd_symbol_and_device_lines(
    sym_uuid: str,
    dev_uuid: str,
    ts_ms: int,
) -> list[str]:
    """Build standard embedded GND power-flag SYMBOL (docType=18 + POLY bars) and DEVICE docs."""
    return [
        _fmt_rec(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "SYMBOL",
                "client": "950b76090186fdb1",
                "uuid": sym_uuid,
                "updateTime": ts_ms,
                "version": str(ts_ms),
                "editVersion": "2.3.0",
                "user": {},
            },
        ),
        _fmt_rec(
            {"type": "META", "ticket": 1, "id": "META"},
            {"title": "GND", "description": "", "tags": [], "docType": 18, "source": ""},
        ),
        _fmt_rec(
            {"type": "CANVAS", "ticket": 2, "id": "CANVAS"},
            {"originX": 0, "originY": 0, "yAxisDirection": "up"},
        ),
        _fmt_rec(
            {"type": "PART", "ticket": 3, "id": _DEFAULT_PART_ID},
            {"BBOX": [-10, 0, 10, -19], "title": ""},
        ),
        _fmt_rec(
            {"type": "PIN", "ticket": 4, "id": "e0"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 4,
                "display": True,
                "x": 0,
                "y": 0,
                "length": 10,
                "rotation": 270,
                "color": None,
                "pinShape": "NONE",
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 5, "id": "e55e1c978b6cef64"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 5,
                "parentId": "e0",
                "key": "Pin Name",
                "value": "Pin1",
                "keyVisible": False,
                "valueVisible": False,
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 6, "id": "f374ddfb9be6f92a"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 6,
                "parentId": "e0",
                "key": "Pin Number",
                "value": "1",
                "keyVisible": False,
                "valueVisible": False,
            },
        ),
        _fmt_rec(
            {"type": "ATTR", "ticket": 7, "id": "a9f9699b5d0d4446"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 7,
                "parentId": "e0",
                "key": "Pin Type",
                "value": "IN",
                "keyVisible": False,
                "valueVisible": False,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 8, "id": "e1"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 8,
                "points": [{"x": -10, "y": -10}, {"x": 10, "y": -10}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": 1,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 9, "id": "e2"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 9,
                "points": [{"x": -7, "y": -13}, {"x": 7, "y": -13}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": 1,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 10, "id": "e3"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 10,
                "points": [{"x": -4, "y": -16}, {"x": 4, "y": -16}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": 1,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "POLY", "ticket": 11, "id": "e4"},
            {
                "partId": _DEFAULT_PART_ID,
                "groupId": "",
                "locked": False,
                "yAxisDirection": "up",
                "zIndex": 11,
                "points": [{"x": -1, "y": -19}, {"x": 1, "y": -19}],
                "closed": False,
                "strokeColor": None,
                "strokeStyle": None,
                "fillColor": None,
                "strokeWidth": 1,
                "fillStyle": None,
            },
        ),
        _fmt_rec(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "DEVICE",
                "client": "950b76090186fdb1",
                "uuid": dev_uuid,
                "updateTime": ts_ms,
                "version": str(ts_ms),
                "editVersion": "2.3.0",
                "user": {},
            },
        ),
        _fmt_rec(
            {"type": "META", "ticket": 1, "id": "META"},
            {
                "title": "GND",
                "tags": ["特殊器件", "网络标识"],
                "source": "",
                "images": [],
                "attributes": {
                    "Symbol": sym_uuid,
                    "Name": "GND",
                    "Description": "",
                    "Global Net Name": "GND",
                    "SymbolName": json.dumps(
                        {"name": "GND", "uuid": sym_uuid, "source": ""},
                        separators=(",", ":"),
                    ),
                },
            },
        ),
    ]


def _resolve_or_prepare_libraries(
    docs: list[Esch2Document],
    needed: set[str],
) -> tuple[dict[str, _LibRef], list[str]]:
    """Reuse existing RES/CAP/GND SYMBOL+DEVICE docs if present, else synthesize them."""
    # Map symbol title -> (uuid, doc_type, pins_by_num)
    sym_by_kind: dict[str, tuple[str, dict[str, tuple[float, float]]]] = {}
    dev_by_sym: dict[str, tuple[str, str, str]] = {}  # sym_uuid -> (dev_uuid, fp_uuid, title)

    for doc in docs:
        dtype = doc.head.get("docType")
        uuid = str(doc.head.get("uuid") or "")
        if not uuid:
            continue

        if dtype == "SYMBOL":
            title = ""
            meta_dt: int | None = None
            raw_pins: dict[str, tuple[float, float]] = {}
            pin_nums: dict[str, str] = {}
            for rec in doc.records:
                rt = rec.head.get("type")
                body = rec.body
                if rt == "META" and isinstance(body, dict):
                    title = str(body.get("title") or "").strip()
                    if isinstance(body.get("docType"), int):
                        meta_dt = body["docType"]
                elif rt == "PIN" and isinstance(body, dict):
                    pid = str(rec.head.get("id") or "")
                    raw_pins[pid] = (float(body.get("x", 0.0)), float(body.get("y", 0.0)))
                elif (
                    rt == "ATTR"
                    and isinstance(body, dict)
                    and body.get("key") == "Pin Number"
                    and body.get("parentId")
                ):
                    pin_nums[str(body["parentId"])] = str(body.get("value") or "")

            pins_by_num: dict[str, tuple[float, float]] = {}
            for idx, (pid, coord) in enumerate(raw_pins.items(), start=1):
                pnum = pin_nums.get(pid, str(idx))
                pins_by_num[pnum] = coord

            title_u = title.upper()
            if meta_dt == 2 and title_u in ("RES", "RESISTOR") and len(pins_by_num) == 2:
                sym_by_kind.setdefault("RES", (uuid, pins_by_num))
            elif meta_dt == 2 and title_u in ("CAP", "CAPACITOR") and len(pins_by_num) == 2:
                sym_by_kind.setdefault("CAP", (uuid, pins_by_num))
            elif meta_dt == 18 and title_u == "GND":
                sym_by_kind.setdefault("GND", (uuid, pins_by_num))

        elif dtype == "DEVICE":
            for rec in doc.records:
                if rec.head.get("type") == "META" and isinstance(rec.body, dict):
                    attrs = rec.body.get("attributes")
                    if isinstance(attrs, dict):
                        s_uuid = str(attrs.get("Symbol") or "")
                        fp_uuid = str(attrs.get("Footprint") or "")
                        d_title = str(rec.body.get("title") or "")
                        if s_uuid:
                            dev_by_sym.setdefault(s_uuid, (uuid, fp_uuid, d_title))
                    break

    ts_ms = int(time.time() * 1000)
    lib_refs: dict[str, _LibRef] = {}
    extra_lib_lines: list[str] = []

    if "RES" in needed:
        if "RES" in sym_by_kind:
            s_uuid, pins = sym_by_kind["RES"]
            d_uuid, fp_uuid, d_title = dev_by_sym.get(
                s_uuid, (_DEFAULT_RES_DEV_UUID, _DEFAULT_RES_FP_UUID, "RES")
            )
            p1 = pins.get("1", (-20.0, 0.0))
            p2 = pins.get("2", (20.0, 0.0))
            lib_refs["RES"] = _LibRef(
                symbol_uuid=s_uuid,
                device_uuid=d_uuid,
                footprint_uuid=fp_uuid,
                device_name=d_title or "RES",
                pin1_local=p1,
                pin2_local=p2,
            )
        else:
            extra_lib_lines.extend(
                _build_res_symbol_and_device_lines(
                    _DEFAULT_RES_SYM_UUID, _DEFAULT_RES_DEV_UUID, _DEFAULT_RES_FP_UUID, ts_ms
                )
            )
            lib_refs["RES"] = _LibRef(
                symbol_uuid=_DEFAULT_RES_SYM_UUID,
                device_uuid=_DEFAULT_RES_DEV_UUID,
                footprint_uuid=_DEFAULT_RES_FP_UUID,
                device_name="RES",
                pin1_local=(-20.0, 0.0),
                pin2_local=(20.0, 0.0),
            )

    if "CAP" in needed:
        if "CAP" in sym_by_kind:
            s_uuid, pins = sym_by_kind["CAP"]
            d_uuid, fp_uuid, d_title = dev_by_sym.get(
                s_uuid, (_DEFAULT_CAP_DEV_UUID, _DEFAULT_CAP_FP_UUID, "CAP")
            )
            p1 = pins.get("1", (-20.0, 0.0))
            p2 = pins.get("2", (20.0, 0.0))
            lib_refs["CAP"] = _LibRef(
                symbol_uuid=s_uuid,
                device_uuid=d_uuid,
                footprint_uuid=fp_uuid,
                device_name=d_title or "CAP",
                pin1_local=p1,
                pin2_local=p2,
            )
        else:
            extra_lib_lines.extend(
                _build_cap_symbol_and_device_lines(
                    _DEFAULT_CAP_SYM_UUID, _DEFAULT_CAP_DEV_UUID, _DEFAULT_CAP_FP_UUID, ts_ms
                )
            )
            lib_refs["CAP"] = _LibRef(
                symbol_uuid=_DEFAULT_CAP_SYM_UUID,
                device_uuid=_DEFAULT_CAP_DEV_UUID,
                footprint_uuid=_DEFAULT_CAP_FP_UUID,
                device_name="CAP",
                pin1_local=(-20.0, 0.0),
                pin2_local=(20.0, 0.0),
            )

    if "GND" in needed:
        if "GND" in sym_by_kind:
            s_uuid, pins = sym_by_kind["GND"]
            d_uuid, _, d_title = dev_by_sym.get(s_uuid, (_DEFAULT_GND_DEV_UUID, "", "GND"))
            p1 = pins.get("1", (0.0, 0.0))
            lib_refs["GND"] = _LibRef(
                symbol_uuid=s_uuid,
                device_uuid=d_uuid,
                footprint_uuid="",
                device_name=d_title or "GND",
                pin1_local=p1,
                pin2_local=p1,
            )
        else:
            extra_lib_lines.extend(
                _build_gnd_symbol_and_device_lines(
                    _DEFAULT_GND_SYM_UUID, _DEFAULT_GND_DEV_UUID, ts_ms
                )
            )
            lib_refs["GND"] = _LibRef(
                symbol_uuid=_DEFAULT_GND_SYM_UUID,
                device_uuid=_DEFAULT_GND_DEV_UUID,
                footprint_uuid="",
                device_name="GND",
                pin1_local=(0.0, 0.0),
                pin2_local=(0.0, 0.0),
            )

    return lib_refs, extra_lib_lines


class _PageRecordBuilder:
    """Stateful builder emitting strictly-increasing ticket records for SCH_PAGE."""

    def __init__(
        self,
        *,
        start_ticket: int,
        start_z: int,
        start_gge: int,
        used_ids: set[str],
        part_id: str = _DEFAULT_PART_ID,
    ) -> None:
        self.ticket = start_ticket
        self.z_index = start_z
        self.gge_counter = start_gge
        self.used_ids = used_ids
        self.part_id = part_id
        self.lines: list[str] = []

    def _next_ticket(self) -> int:
        self.ticket += 1
        return self.ticket

    def _next_z(self) -> int:
        self.z_index += 1
        return self.z_index

    def _next_gge(self) -> str:
        self.gge_counter += 1
        return f"gge{self.gge_counter}"

    def _emit(self, rtype: str, body: dict[str, Any] | None) -> str:
        rec_id = _new_hex_id(self.used_ids)
        self.lines.append(
            _fmt_rec({"type": rtype, "ticket": self._next_ticket(), "id": rec_id}, body)
        )
        return rec_id

    def add_passive(
        self,
        *,
        lib: _LibRef,
        designator: str,
        value: str,
        x: int,
        y: int,
        rotation: int,
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        """Emit a passive 2-pin COMPONENT + ATTRs and return (pin1_world, pin2_world)."""
        dev_name_json = json.dumps(
            {"uuid": lib.device_uuid, "name": lib.device_name, "source": ""},
            separators=(",", ":"),
        )
        comp_id = self._emit(
            "COMPONENT",
            {
                "partId": self.part_id,
                "x": x,
                "y": y,
                "rotation": rotation,
                "isMirror": False,
                "attrs": {
                    "Footprints": "[]",
                    "Devices": "[]",
                    "DeviceName": dev_name_json,
                    "FootprintName": None,
                    "pinClass": {},
                    "differentialPairClass": {},
                    "Symbols": "[]",
                },
                "zIndex": self._next_z(),
                "yAxisDirection": "up",
            },
        )
        # Standard non-visual structural ATTRs
        for key, val, z_idx in (
            ("Symbol", lib.symbol_uuid, 12),
            ("Device", lib.device_uuid, -2),
            ("Unique ID", self._next_gge(), -5),
            ("Footprint", lib.footprint_uuid, -1),
            ("Relevance", "[]", 2),
        ):
            self._emit(
                "ATTR",
                {
                    "x": None,
                    "y": None,
                    "rotation": None,
                    "color": None,
                    "fontFamily": None,
                    "fontSize": None,
                    "fontWeight": None,
                    "italic": None,
                    "underline": None,
                    "align": None,
                    "value": val,
                    "keyVisible": None,
                    "valueVisible": None,
                    "key": key,
                    "fillColor": None,
                    "parentId": comp_id,
                    "zIndex": z_idx,
                    "yAxisDirection": "up",
                },
            )

        # Visible Name (value) and Designator ATTRs positioned cleanly near the body
        if rotation in (90, 270):
            name_x, name_y = x + 16, y - 10
            des_x, des_y = x + 16, y + 10
        else:
            name_x, name_y = x - 10, y - 16
            des_x, des_y = x - 10, y + 12

        self._emit(
            "ATTR",
            {
                "x": name_x,
                "y": name_y,
                "rotation": 0,
                "color": None,
                "fontFamily": None,
                "fontSize": 6.75,
                "fontWeight": False,
                "italic": False,
                "underline": False,
                "align": "LEFT_BOTTOM",
                "value": value,
                "keyVisible": None,
                "valueVisible": True,
                "key": "Name",
                "fillColor": None,
                "parentId": comp_id,
                "zIndex": 10,
                "locked": False,
                "yAxisDirection": "up",
            },
        )
        self._emit(
            "ATTR",
            {
                "x": des_x,
                "y": des_y,
                "rotation": 0,
                "color": None,
                "fontFamily": None,
                "fontSize": 6.75,
                "fontWeight": False,
                "italic": False,
                "underline": False,
                "align": "LEFT_BOTTOM",
                "value": designator,
                "keyVisible": None,
                "valueVisible": True,
                "key": "Designator",
                "fillColor": None,
                "parentId": comp_id,
                "zIndex": 11,
                "locked": False,
                "yAxisDirection": "up",
            },
        )

        p1 = transform_pin_point(lib.pin1_local[0], lib.pin1_local[1], x, y, rotation, False)
        p2 = transform_pin_point(lib.pin2_local[0], lib.pin2_local[1], x, y, rotation, False)
        return p1, p2

    def add_gnd_flag(self, *, lib: _LibRef, x: int, y: int, net_name: str = "GND") -> None:
        """Emit a GND power flag component at (x, y)."""
        comp_id = self._emit(
            "COMPONENT",
            {
                "partId": self.part_id,
                "x": x,
                "y": y,
                "rotation": 0,
                "isMirror": False,
                "attrs": {
                    "Footprints": "[]",
                    "Devices": "[]",
                    "DeviceName": None,
                    "FootprintName": None,
                },
                "zIndex": self._next_z(),
                "yAxisDirection": "up",
            },
        )
        self._emit(
            "ATTR",
            {
                "x": x,
                "y": y - 30,
                "rotation": 0,
                "color": None,
                "fontFamily": None,
                "fontSize": 10,
                "fontWeight": None,
                "italic": None,
                "underline": None,
                "align": None,
                "value": lib.symbol_uuid,
                "keyVisible": None,
                "valueVisible": None,
                "key": "Symbol",
                "fillColor": None,
                "parentId": comp_id,
                "zIndex": 1,
                "locked": False,
                "yAxisDirection": "up",
            },
        )
        self._emit(
            "ATTR",
            {
                "x": None,
                "y": None,
                "rotation": None,
                "color": None,
                "fontFamily": None,
                "fontSize": None,
                "fontWeight": None,
                "italic": None,
                "underline": None,
                "align": None,
                "value": lib.device_uuid,
                "keyVisible": None,
                "valueVisible": None,
                "key": "Device",
                "fillColor": None,
                "parentId": comp_id,
                "zIndex": 18,
                "yAxisDirection": "up",
            },
        )
        self._emit(
            "ATTR",
            {
                "x": None,
                "y": None,
                "rotation": None,
                "color": None,
                "fontFamily": None,
                "fontSize": None,
                "fontWeight": None,
                "italic": None,
                "underline": None,
                "align": None,
                "value": "[]",
                "keyVisible": None,
                "valueVisible": None,
                "key": "Relevance",
                "fillColor": None,
                "parentId": comp_id,
                "zIndex": 0,
                "yAxisDirection": "up",
            },
        )
        for key, z_idx in (("Name", 3), ("Global Net Name", 17)):
            self._emit(
                "ATTR",
                {
                    "x": x,
                    "y": y - 19,
                    "rotation": None,
                    "color": None,
                    "fontFamily": None,
                    "fontSize": None,
                    "fontWeight": None,
                    "italic": None,
                    "underline": None,
                    "align": "CENTER_TOP",
                    "value": net_name,
                    "keyVisible": None,
                    "valueVisible": None,
                    "key": key,
                    "fillColor": None,
                    "parentId": comp_id,
                    "zIndex": z_idx,
                    "yAxisDirection": "up",
                },
            )

    def add_wire(
        self,
        *,
        segments: list[tuple[tuple[int, int], tuple[int, int]]],
        net_name: str,
    ) -> None:
        """Emit a WIRE + LINE segment(s) + NET ATTR."""
        wire_id = self._emit(
            "WIRE",
            {"zIndex": self._next_z(), "yAxisDirection": "up"},
        )
        for (x1, y1), (x2, y2) in segments:
            self._emit(
                "LINE",
                {
                    "fillColor": None,
                    "fillStyle": None,
                    "strokeColor": None,
                    "strokeStyle": None,
                    "strokeWidth": None,
                    "startX": x1,
                    "startY": y1,
                    "endX": x2,
                    "endY": y2,
                    "lineGroup": wire_id,
                    "yAxisDirection": "up",
                },
            )
        self._emit(
            "ATTR",
            {
                "x": None,
                "y": None,
                "rotation": None,
                "color": None,
                "fontFamily": None,
                "fontSize": None,
                "fontWeight": None,
                "italic": None,
                "underline": None,
                "align": None,
                "value": "[]",
                "keyVisible": None,
                "valueVisible": None,
                "key": "Relevance",
                "fillColor": None,
                "parentId": wire_id,
                "zIndex": 6,
                "yAxisDirection": "up",
            },
        )
        lx, ly = segments[0][0]
        self._emit(
            "ATTR",
            {
                "x": lx + 5,
                "y": ly,
                "rotation": 0,
                "color": None,
                "fontFamily": None,
                "fontSize": None,
                "fontWeight": None,
                "italic": None,
                "underline": None,
                "align": "LEFT_MIDDLE",
                "value": net_name,
                "keyVisible": False,
                "valueVisible": True,
                "key": "NET",
                "fillColor": None,
                "parentId": wire_id,
                "zIndex": 7,
                "yAxisDirection": "up",
            },
        )


def _normalize_designator_stem(
    raw_prefix: str,
    default_stem: str,
    *,
    strip_top_bot: bool = False,
) -> str:
    """Normalize a caller-supplied designator prefix into a clean base stem.

    Strips whitespace, redundant leading ``R_`` / ``C_`` prefixes, trailing
    digits and underscores (and optional ``_TOP``/``_BOT`` suffixes for bias
    dividers), so inputs like ``R_SNUB1``, ``C_SNUB1``, ``R_R_SNUB11``,
    ``SNUB1``, or ``SNUB`` all normalize cleanly to ``SNUB``.
    """
    s = raw_prefix.strip()
    if not s:
        return default_stem
    s = re.sub(r"[\d_]+$", "", s)
    s = re.sub(r"^(?:[RrCc]_)+", "", s)
    if strip_top_bot:
        s = re.sub(r"_(?:TOP|BOT)$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"[\d_]+$", "", s)
    return s or default_stem


def _normalize_single_prefix(raw_prefix: str, lead: str, default_stem: str) -> str:
    """Normalize a single-component designator prefix (e.g. ``C_DEC`` or ``R_DAMP``)."""
    stripped = re.sub(r"[\d_]+$", "", raw_prefix.strip())
    if not stripped:
        return f"{lead}_{default_stem}"
    if stripped.upper() == lead.upper():
        return lead.upper()
    stem = _normalize_designator_stem(raw_prefix, default_stem)
    return f"{lead}_{stem}"


def _allocate_designator(prefix: str, used_designators: set[str]) -> str:
    """Allocate `<prefix><n>` (starting at 1) avoiding any existing designator."""
    idx = 1
    while f"{prefix}{idx}" in used_designators:
        idx += 1
    des = f"{prefix}{idx}"
    used_designators.add(des)
    return des


def _allocate_pair_index(
    prefix_a: str,
    prefix_b: str,
    used_designators: set[str],
    used_nets: set[str] | None = None,
    net_prefix: str | None = None,
) -> int:
    """Allocate a shared index `<n>` so both designators (and optional internal net) are free."""
    idx = 1
    while True:
        cand_a = f"{prefix_a}{idx}"
        cand_b = f"{prefix_b}{idx}"
        net_clash = (
            net_prefix is not None
            and used_nets is not None
            and f"{net_prefix}{idx}" in used_nets
        )
        if cand_a not in used_designators and cand_b not in used_designators and not net_clash:
            used_designators.add(cand_a)
            used_designators.add(cand_b)
            if net_prefix is not None and used_nets is not None:
                used_nets.add(f"{net_prefix}{idx}")
            return idx
        idx += 1


def _scan_page_counters(
    records: list[Esch2Record],
    sch_page: Esch2Document,
) -> tuple[int, int, int, set[str], str]:
    """Extract (max_ticket, max_z, max_gge, used_ids, part_id) from the SCH_PAGE."""
    used_ids: set[str] = set()
    for rec in records:
        rid = rec.head.get("id")
        if isinstance(rid, str) and rid:
            used_ids.add(rid)

    max_ticket = 1
    max_z = 100
    max_gge = 0
    part_id = _DEFAULT_PART_ID

    for rec in sch_page.records:
        t = rec.head.get("ticket")
        if isinstance(t, int) and t > max_ticket:
            max_ticket = t
        body = rec.body
        if isinstance(body, dict):
            z = body.get("zIndex")
            if isinstance(z, int) and z > max_z:
                max_z = z
            if rec.head.get("type") == "COMPONENT" and isinstance(body.get("partId"), str):
                part_id = body["partId"]
            if rec.head.get("type") == "ATTR" and body.get("key") == "Unique ID":
                val = str(body.get("value") or "")
                if val.startswith("gge") and val[3:].isdigit():
                    max_gge = max(max_gge, int(val[3:]))

    return max_ticket, max_z, max_gge, used_ids, part_id


def _build_online_cli_payloads(
    sheet_path: Path,
    actions: list[TopologyPatchAction],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[str]]:
    """Build Source API component & wire dicts for online CLI topology write-back."""
    existing_model = parse_esch2_sheet(sheet_path)
    used_designators = {c.designator for c in existing_model.components}
    existing_nets = set(existing_model.nets.keys())
    all_nets_seen = set(existing_nets)
    obstacles, bounds = _collect_sheet_obstacles(sheet_path)

    comp_payloads: list[dict[str, Any]] = []
    wire_payloads: list[dict[str, Any]] = []
    added_designators: list[str] = []
    touched_nets: list[str] = []

    def _rec_net(name: str) -> None:
        if name and name not in touched_nets:
            touched_nets.append(name)

    for act in actions:
        slot_w, slot_h = 160, 120
        sx, sy = _find_free_slot_from_obstacles(obstacles, bounds, width=slot_w, height=slot_h)
        obstacles.append((sx, sy, sx + slot_w, sy + slot_h))

        target_net = act.target_net.strip()
        return_net = act.return_net.strip() or "GND"

        if act.kind == "decoupling_cap":
            prefix = _normalize_single_prefix(act.designator_prefix, "C", "DEC")
            cap_des = _allocate_designator(prefix, used_designators)
            cap_val = act.values.get("C", "100nF")
            cx, cy = sx + 60, sy + 60
            comp_payloads.append(
                {"type": "CAP", "designator": cap_des, "value": cap_val, "x": cx, "y": cy, "rotation": 270}
            )
            wire_payloads.append({"net": target_net, "points": [[cx, cy + 20], [cx, cy + 40]]})
            wire_payloads.append({"net": return_net, "points": [[cx, cy - 20], [cx, cy - 40]]})
            added_designators.append(cap_des)
            _rec_net(target_net)
            _rec_net(return_net)

        elif act.kind == "rc_snubber":
            stem = _normalize_designator_stem(act.designator_prefix, "SNUB")
            r_prefix = f"R_{stem}"
            c_prefix = f"C_{stem}"
            idx = _allocate_pair_index(
                r_prefix, c_prefix, used_designators, used_nets=all_nets_seen, net_prefix="SNUB_"
            )
            r_des, c_des, snub_net = f"{r_prefix}{idx}", f"{c_prefix}{idx}", f"SNUB_{idx}"
            rx, ry = sx + 50, sy + 90
            cx, cy = sx + 100, sy + 50
            comp_payloads.append(
                {"type": "RES", "designator": r_des, "value": act.values.get("R", "22"), "x": rx, "y": ry, "rotation": 0}
            )
            comp_payloads.append(
                {"type": "CAP", "designator": c_des, "value": act.values.get("C", "1nF"), "x": cx, "y": cy, "rotation": 270}
            )
            wire_payloads.append({"net": target_net, "points": [[rx - 40, ry], [rx - 20, ry]]})
            wire_payloads.append({"net": snub_net, "points": [[rx + 20, ry], [cx, ry], [cx, cy + 20]]})
            wire_payloads.append({"net": return_net, "points": [[cx, cy - 20], [cx, cy - 40]]})
            added_designators.extend([r_des, c_des])
            _rec_net(target_net)
            _rec_net(snub_net)
            _rec_net(return_net)

        elif act.kind == "bias_divider":
            stem = _normalize_designator_stem(act.designator_prefix, "BIAS", strip_top_bot=True)
            top_prefix = f"R_{stem}_TOP"
            bot_prefix = f"R_{stem}_BOT"
            idx = _allocate_pair_index(top_prefix, bot_prefix, used_designators)
            r_top_des, r_bot_des = f"{top_prefix}{idx}", f"{bot_prefix}{idx}"
            supply_net = act.values.get("supply_net", "VCC").strip() or "VCC"
            col_x = sx + 60
            comp_payloads.append(
                {"type": "RES", "designator": r_top_des, "value": act.values.get("R_top", "10k"), "x": col_x, "y": sy + 90, "rotation": 270}
            )
            comp_payloads.append(
                {"type": "RES", "designator": r_bot_des, "value": act.values.get("R_bot", "10k"), "x": col_x, "y": sy + 40, "rotation": 270}
            )
            wire_payloads.append({"net": supply_net, "points": [[col_x, sy + 110], [col_x, sy + 120]]})
            wire_payloads.append({"net": target_net, "points": [[col_x, sy + 70], [col_x, sy + 60], [col_x + 40, sy + 60]]})
            wire_payloads.append({"net": return_net, "points": [[col_x, sy + 20], [col_x, sy + 10]]})
            added_designators.extend([r_top_des, r_bot_des])
            _rec_net(supply_net)
            _rec_net(target_net)
            _rec_net(return_net)

        elif act.kind == "series_damping":
            prefix = _normalize_single_prefix(act.designator_prefix, "R", "DAMP")
            r_des = _allocate_designator(prefix, used_designators)
            out_net = act.values.get("out_net", f"{target_net}_DAMP").strip() or f"{target_net}_DAMP"
            rx, ry = sx + 80, sy + 60
            comp_payloads.append(
                {"type": "RES", "designator": r_des, "value": act.values.get("R", "10"), "x": rx, "y": ry, "rotation": 0}
            )
            wire_payloads.append({"net": target_net, "points": [[rx - 60, ry], [rx - 20, ry]]})
            wire_payloads.append({"net": out_net, "points": [[rx + 20, ry], [rx + 60, ry]]})
            added_designators.append(r_des)
            _rec_net(target_net)
            _rec_net(out_net)

    added_nets = [n for n in touched_nets if n not in existing_nets]
    return comp_payloads, wire_payloads, added_designators, added_nets


def _try_online_cli_writeback(
    target: Path,
    sheet_path: Path,
    actions: list[TopologyPatchAction],
) -> tuple[TopologyWriteResult | None, str | None]:
    """Attempt online topology write-back via local JLCEDA Pro CLI; return (result, warning)."""
    install = detect_eda_cli()
    if install is None or install.executable is None:
        return None, "Online lceda-pro CLI not detected; falling back to offline_esch2."

    try:
        client = EdaCliClient(executable=install.executable)
        doctor_info = client.doctor()
        is_connected = bool(
            isinstance(doctor_info, dict)
            and (
                doctor_info.get("connected") is True
                or doctor_info.get("ok") is True
                or doctor_info.get("ready") is True
            )
        )
        if not is_connected:
            return None, "Online lceda-pro CLI bridge not connected; falling back to offline_esch2."

        project_target = target
        project_id = target.stem
        if not (target.is_file() and target.suffix.lower() == ".esch2"):
            try:
                proj_name, eprj_file, _ = resolve_project_sheets(target)
                project_target = eprj_file
                project_id = proj_name
            except (OSError, ValueError):
                pass

        schematic_name = sheet_path.parent.name or "Schematic1"
        page_name = sheet_path.stem or "P1"
        comp_payloads, wire_payloads, added_designators, added_nets = _build_online_cli_payloads(
            sheet_path, actions
        )

        with client.session_context(project_path=project_target, headless=True) as session_id:
            resp = client.add_schematic_component_and_wires(
                session_id=session_id,
                project_id=project_id,
                schematic_name=schematic_name,
                page_name=page_name,
                components=comp_payloads,
                wires=wire_payloads,
            )

        if isinstance(resp, dict) and resp.get("ok") is False:
            return None, f"Online CLI returned failure ({resp.get('error')}); falling back to offline_esch2."

        summary = (
            f"Applied {len(actions)} topology patch(es) via online JLCEDA Pro CLI to {sheet_path.name}: "
            f"added {', '.join(added_designators)}"
            + (f" and new net(s) {', '.join(added_nets)}" if added_nets else "")
            + "."
        )
        return (
            TopologyWriteResult(
                ok=True,
                channel="online_cli",
                added_designators=added_designators,
                added_nets=added_nets,
                file_modified=str(sheet_path),
                backup_path=None,
                summary=summary,
                warnings=[],
            ),
            None,
        )
    except (EdaCliError, OSError, RuntimeError) as exc:
        return None, f"Online lceda-pro CLI failed ({exc}); falling back to offline_esch2."


def apply_topology_patch_to_esch2(
    project_or_esch2_path: Path | str,
    actions: list[TopologyPatchAction],
    backup: bool = True,
    *,
    prefer_online_cli: bool = False,
) -> TopologyWriteResult:
    """Apply real schematic-level topology patches to an .esch2 sheet (or project's first sheet).

    When ``prefer_online_cli=True``, probes ``EdaCliClient`` (``doctor`` connected) and invokes
    ``add_schematic_component_and_wires(...)`` (``channel="online_cli"``), cleanly falling back
    to ``"offline_esch2"`` if the CLI is unavailable or returns a failure.

    In offline mode, inserts embedded ``SYMBOL``/``DEVICE`` docs if absent, allocates
    collision-free A4 sheet slots, appends ``COMPONENT`` + ``ATTR`` + ``WIRE`` + ``LINE`` +
    ``NET`` records (and ``GND`` power flags) with strictly increasing ticket numbers and unique
    16-hex IDs, and writes atomically.
    """
    target = Path(project_or_esch2_path)
    sheet_paths = _resolve_target_sheets(target)
    sheet_path = sheet_paths[0]

    if not actions:
        return TopologyWriteResult(
            ok=True,
            channel="offline_esch2",
            file_modified=str(sheet_path),
            summary="No topology actions requested.",
        )

    fallback_warnings: list[str] = []
    if prefer_online_cli:
        online_res, warn = _try_online_cli_writeback(target, sheet_path, actions)
        if online_res is not None:
            return online_res
        if warn:
            fallback_warnings.append(warn)

    raw_text = sheet_path.read_bytes().decode("utf-8")
    raw_lines = raw_text.splitlines(keepends=True)
    line_ending = "\r\n" if raw_lines and raw_lines[0].endswith("\r\n") else "\n"

    records = parse_esch2_lines(sheet_path)
    docs = split_documents(records)
    sch_pages = [d for d in docs if d.head.get("docType") == "SCH_PAGE"]
    if not sch_pages:
        raise ValueError(f"No SCH_PAGE document found in {sheet_path}")
    sch_page = sch_pages[-1]

    # Locate the line index of the final SCH_PAGE DOCHEAD for inserting any missing lib docs
    sch_page_dochead_idx: int | None = None
    for rec in records:
        if (
            rec.head.get("type") == "DOCHEAD"
            and isinstance(rec.body, dict)
            and rec.body.get("docType") == "SCH_PAGE"
        ):
            sch_page_dochead_idx = rec.line_index
    if sch_page_dochead_idx is None:
        raise ValueError(f"Could not locate SCH_PAGE DOCHEAD in {sheet_path}")

    existing_model = parse_esch2_sheet(sheet_path)
    used_designators = {c.designator for c in existing_model.components}
    existing_nets = set(existing_model.nets.keys())
    all_nets_seen = set(existing_nets)

    # Determine which standard library parts are needed across all actions
    needed_libs: set[str] = set()
    for act in actions:
        if act.kind == "decoupling_cap":
            needed_libs.add("CAP")
        elif act.kind == "rc_snubber":
            needed_libs.update({"RES", "CAP"})
        elif act.kind in ("bias_divider", "series_damping"):
            needed_libs.add("RES")
        if act.kind != "series_damping" and is_ground_net(act.return_net):
            needed_libs.add("GND")

    lib_refs, extra_lib_lines = _resolve_or_prepare_libraries(docs, needed_libs)
    max_ticket, max_z, max_gge, used_ids, part_id = _scan_page_counters(records, sch_page)
    obstacles, bounds = _collect_sheet_obstacles(sheet_path)

    builder = _PageRecordBuilder(
        start_ticket=max_ticket,
        start_z=max_z,
        start_gge=max_gge,
        used_ids=used_ids,
        part_id=part_id,
    )

    added_designators: list[str] = []
    touched_nets: list[str] = []
    warnings: list[str] = list(fallback_warnings)

    def _record_net(name: str) -> None:
        if name and name not in touched_nets:
            touched_nets.append(name)

    for act in actions:
        slot_w, slot_h = 160, 120
        sx, sy = _find_free_slot_from_obstacles(obstacles, bounds, width=slot_w, height=slot_h)
        obstacles.append((sx, sy, sx + slot_w, sy + slot_h))

        target_net = act.target_net.strip()
        return_net = act.return_net.strip() or "GND"

        if act.kind == "decoupling_cap":
            prefix = _normalize_single_prefix(act.designator_prefix, "C", "DEC")
            cap_des = _allocate_designator(prefix, used_designators)
            cap_val = act.values.get("C", "100nF")

            cx, cy = sx + 60, sy + 60
            p1, p2 = builder.add_passive(
                lib=lib_refs["CAP"],
                designator=cap_des,
                value=cap_val,
                x=cx,
                y=cy,
                rotation=270,
            )
            # p1 is top (cx, cy+20), p2 is bottom (cx, cy-20)
            top_end = (p1[0], p1[1] + 20)
            bot_end = (p2[0], p2[1] - 20)
            builder.add_wire(segments=[(p1, top_end)], net_name=target_net)
            builder.add_wire(segments=[(p2, bot_end)], net_name=return_net)
            if is_ground_net(return_net):
                builder.add_gnd_flag(
                    lib=lib_refs["GND"], x=bot_end[0], y=bot_end[1], net_name=return_net
                )

            added_designators.append(cap_des)
            _record_net(target_net)
            _record_net(return_net)

        elif act.kind == "rc_snubber":
            stem = _normalize_designator_stem(act.designator_prefix, "SNUB")
            r_prefix = f"R_{stem}"
            c_prefix = f"C_{stem}"
            idx = _allocate_pair_index(
                r_prefix, c_prefix, used_designators, used_nets=all_nets_seen, net_prefix="SNUB_"
            )
            r_des = f"{r_prefix}{idx}"
            c_des = f"{c_prefix}{idx}"
            snub_net = f"SNUB_{idx}"
            r_val = act.values.get("R", "22")
            c_val = act.values.get("C", "1nF")

            # Horizontal R_SNUB at top-left, vertical C_SNUB at bottom-right of slot
            rx, ry = sx + 50, sy + 90
            cx, cy = sx + 100, sy + 50
            rp1, rp2 = builder.add_passive(
                lib=lib_refs["RES"],
                designator=r_des,
                value=r_val,
                x=rx,
                y=ry,
                rotation=0,
            )
            cp1, cp2 = builder.add_passive(
                lib=lib_refs["CAP"],
                designator=c_des,
                value=c_val,
                x=cx,
                y=cy,
                rotation=270,
            )
            # Wire target_net -> R pin 1
            in_stub = (rp1[0] - 20, rp1[1])
            builder.add_wire(segments=[(in_stub, rp1)], net_name=target_net)
            # Wire R pin 2 -> corner -> C pin 1 (internal SNUB_<n> net)
            corner = (cp1[0], rp2[1])
            builder.add_wire(segments=[(rp2, corner), (corner, cp1)], net_name=snub_net)
            # Wire C pin 2 -> return_net (+ GND power flag)
            bot_end = (cp2[0], cp2[1] - 20)
            builder.add_wire(segments=[(cp2, bot_end)], net_name=return_net)
            if is_ground_net(return_net):
                builder.add_gnd_flag(
                    lib=lib_refs["GND"], x=bot_end[0], y=bot_end[1], net_name=return_net
                )

            added_designators.extend([r_des, c_des])
            _record_net(target_net)
            _record_net(snub_net)
            _record_net(return_net)

        elif act.kind == "bias_divider":
            stem = _normalize_designator_stem(act.designator_prefix, "BIAS", strip_top_bot=True)
            top_prefix = f"R_{stem}_TOP"
            bot_prefix = f"R_{stem}_BOT"
            idx = _allocate_pair_index(top_prefix, bot_prefix, used_designators)
            r_top_des = f"{top_prefix}{idx}"
            r_bot_des = f"{bot_prefix}{idx}"
            r_top_val = act.values.get("R_top", "10k")
            r_bot_val = act.values.get("R_bot", "10k")
            supply_net = act.values.get("supply_net", "VCC").strip() or "VCC"

            col_x = sx + 60
            tp1, tp2 = builder.add_passive(
                lib=lib_refs["RES"],
                designator=r_top_des,
                value=r_top_val,
                x=col_x,
                y=sy + 90,
                rotation=270,
            )
            bp1, bp2 = builder.add_passive(
                lib=lib_refs["RES"],
                designator=r_bot_des,
                value=r_bot_val,
                x=col_x,
                y=sy + 40,
                rotation=270,
            )
            # Supply wire at top
            sup_end = (tp1[0], tp1[1] + 10)
            builder.add_wire(segments=[(tp1, sup_end)], net_name=supply_net)
            # Midpoint tap wire connecting tp2 -> bp1 and extending right for target_net label
            tap_end = (bp1[0] + 40, bp1[1])
            builder.add_wire(segments=[(tp2, bp1), (bp1, tap_end)], net_name=target_net)
            # Return wire at bottom (+ GND flag)
            bot_end = (bp2[0], bp2[1] - 10)
            builder.add_wire(segments=[(bp2, bot_end)], net_name=return_net)
            if is_ground_net(return_net):
                builder.add_gnd_flag(
                    lib=lib_refs["GND"], x=bot_end[0], y=bot_end[1], net_name=return_net
                )

            added_designators.extend([r_top_des, r_bot_des])
            _record_net(supply_net)
            _record_net(target_net)
            _record_net(return_net)

        elif act.kind == "series_damping":
            prefix = _normalize_single_prefix(act.designator_prefix, "R", "DAMP")
            r_des = _allocate_designator(prefix, used_designators)
            r_val = act.values.get("R", "10")
            out_net = act.values.get("out_net", f"{target_net}_DAMP").strip() or f"{target_net}_DAMP"

            rx, ry = sx + 80, sy + 60
            rp1, rp2 = builder.add_passive(
                lib=lib_refs["RES"],
                designator=r_des,
                value=r_val,
                x=rx,
                y=ry,
                rotation=0,
            )
            left_end = (rp1[0] - 40, rp1[1])
            right_end = (rp2[0] + 40, rp2[1])
            builder.add_wire(segments=[(left_end, rp1)], net_name=target_net)
            builder.add_wire(segments=[(rp2, right_end)], net_name=out_net)

            added_designators.append(r_des)
            _record_net(target_net)
            _record_net(out_net)

    # Assemble updated .esch2 content preserving existing lines verbatim
    out_lines: list[str] = []
    if extra_lib_lines:
        out_lines.extend(raw_lines[:sch_page_dochead_idx])
        for lib_line in extra_lib_lines:
            out_lines.append(f"{lib_line}{line_ending}")
        out_lines.extend(raw_lines[sch_page_dochead_idx:])
    else:
        out_lines.extend(raw_lines)

    # Ensure last existing line ends with a newline before appending SCH_PAGE records
    if out_lines:
        body_part, existing_end = _extract_line_ending(out_lines[-1])
        if not existing_end:
            out_lines[-1] = f"{body_part}{line_ending}"

    for new_line in builder.lines:
        out_lines.append(f"{new_line}{line_ending}")

    backup_path: str | None = None
    if backup:
        bak = _ensure_backup(sheet_path)
        backup_path = str(bak)

    _write_text_atomic(sheet_path, "".join(out_lines), atomic=True)

    added_nets = [n for n in touched_nets if n not in existing_nets]
    summary = (
        f"Applied {len(actions)} topology patch(es) to {sheet_path.name}: "
        f"added {', '.join(added_designators)}"
        + (f" and new net(s) {', '.join(added_nets)}" if added_nets else "")
        + "."
    )
    return TopologyWriteResult(
        ok=True,
        channel="offline_esch2",
        added_designators=added_designators,
        added_nets=added_nets,
        file_modified=str(sheet_path),
        backup_path=backup_path,
        summary=summary,
        warnings=warnings,
    )


# Convenience alias supporting dual-channel (online_cli / offline_esch2) invocation
apply_topology_patch = apply_topology_patch_to_esch2
