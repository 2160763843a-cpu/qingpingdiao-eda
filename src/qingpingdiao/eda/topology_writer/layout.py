"""Grid layout, obstacle scanning, and .esch2 record formatting utilities."""
from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from qingpingdiao.eda.eprj3_parser import parse_esch2_lines, split_documents
from qingpingdiao.eda.topology_writer.schemas import (
    _A4_MAX_X,
    _A4_MAX_Y,
    _A4_MIN_X,
    _A4_MIN_Y,
    _GRID_STEP,
    _SLOT_MARGIN,
    _TITLE_BLOCK_BOX,
)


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
