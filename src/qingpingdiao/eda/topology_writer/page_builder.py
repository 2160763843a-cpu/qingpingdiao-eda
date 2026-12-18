"""Stateful SCH_PAGE record builder, designator allocation, and counter scanning."""
from __future__ import annotations

import json
import re
from typing import Any

from qingpingdiao.eda.eprj3_parser import (
    Esch2Document,
    Esch2Record,
    transform_pin_point,
)
from qingpingdiao.eda.topology_writer.layout import _fmt_rec, _new_hex_id
from qingpingdiao.eda.topology_writer.schemas import _DEFAULT_PART_ID, _LibRef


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
        for key, val, z_idx in (("Device", lib.device_uuid, 18), ("Relevance", "[]", 0)):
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
