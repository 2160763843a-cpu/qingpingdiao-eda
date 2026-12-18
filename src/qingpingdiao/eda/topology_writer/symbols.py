"""Embedded RES / CAP / GND SYMBOL and DEVICE library builders and resolver."""
from __future__ import annotations

import json
import time
from typing import Any

from qingpingdiao.eda.eprj3_parser import Esch2Document
from qingpingdiao.eda.topology_writer.layout import _fmt_rec
from qingpingdiao.eda.topology_writer.schemas import (
    _DEFAULT_CAP_DEV_UUID,
    _DEFAULT_CAP_FP_UUID,
    _DEFAULT_CAP_SYM_UUID,
    _DEFAULT_GND_DEV_UUID,
    _DEFAULT_GND_SYM_UUID,
    _DEFAULT_PART_ID,
    _DEFAULT_RES_DEV_UUID,
    _DEFAULT_RES_FP_UUID,
    _DEFAULT_RES_SYM_UUID,
    _LibRef,
)

_LIB_CLIENT_ID = "950b76090186fdb1"


def _dochead_rec(doc_type: str, uuid: str, ts_ms: int, edit_version: str) -> str:
    return _fmt_rec(
        {"type": "DOCHEAD", "ticket": 1},
        {
            "docType": doc_type,
            "client": _LIB_CLIENT_ID,
            "uuid": uuid,
            "updateTime": ts_ms,
            "version": str(ts_ms),
            "editVersion": edit_version,
            "user": {},
        },
    )


def _sym_poly_rec(
    ticket: int,
    rec_id: str,
    part_id: str,
    z_index: int,
    points: list[dict[str, int]],
    *,
    closed: bool = False,
    y_axis_up: bool = False,
    stroke_width: int | None = None,
) -> str:
    body: dict[str, Any] = {"partId": part_id, "groupId": "", "locked": False}
    if y_axis_up:
        body["yAxisDirection"] = "up"
    body.update(
        {
            "zIndex": z_index,
            "points": points,
            "closed": closed,
            "strokeColor": None,
            "strokeStyle": None,
            "fillColor": None,
            "strokeWidth": stroke_width,
            "fillStyle": None,
        }
    )
    return _fmt_rec({"type": "POLY", "ticket": ticket, "id": rec_id}, body)


def _sym_pin_rec(
    ticket: int,
    rec_id: str,
    part_id: str,
    z_index: int,
    x: int,
    y: int,
    rotation: int,
    *,
    y_axis_up: bool = False,
) -> str:
    body: dict[str, Any] = {"partId": part_id, "groupId": "", "locked": False}
    if y_axis_up:
        body["yAxisDirection"] = "up"
    body.update(
        {
            "zIndex": z_index,
            "display": True,
            "x": x,
            "y": y,
            "length": 10,
            "rotation": rotation,
            "color": None,
            "pinShape": "NONE",
        }
    )
    return _fmt_rec({"type": "PIN", "ticket": ticket, "id": rec_id}, body)


def _sym_pin_attr_rec(
    ticket: int,
    rec_id: str,
    part_id: str,
    z_index: int,
    parent_id: str,
    key: str,
    value: str,
    *,
    align: str | None = None,
    y_axis_up: bool = False,
) -> str:
    body: dict[str, Any] = {"partId": part_id, "groupId": "", "locked": False}
    if y_axis_up:
        body["yAxisDirection"] = "up"
    body.update(
        {
            "zIndex": z_index,
            "parentId": parent_id,
            "key": key,
            "value": value,
            "keyVisible": False,
            "valueVisible": False,
        }
    )
    if align is not None:
        body.update({"x": None, "y": None, "rotation": 0, "align": align, "version": "2.0"})
    return _fmt_rec({"type": "ATTR", "ticket": ticket, "id": rec_id}, body)


def _passive_device_meta_rec(
    title: str,
    designator_tpl: str,
    fp_name: str,
    sym_uuid: str,
    fp_uuid: str,
) -> str:
    return _fmt_rec(
        {"type": "META", "ticket": 1, "id": "META"},
        {
            "title": title,
            "tags": [],
            "source": "",
            "images": [],
            "attributes": {
                "Symbol": sym_uuid,
                "Designator": designator_tpl,
                "Name": title,
                "Description": "",
                "Footprint": fp_uuid,
                "FootprintName": json.dumps(
                    {"name": fp_name, "uuid": fp_uuid, "source": ""},
                    separators=(",", ":"),
                ),
                "SymbolName": json.dumps(
                    {"name": title, "uuid": sym_uuid, "source": ""},
                    separators=(",", ":"),
                ),
            },
        },
    )


def _build_res_symbol_and_device_lines(
    sym_uuid: str,
    dev_uuid: str,
    fp_uuid: str,
    ts_ms: int,
) -> list[str]:
    """Build standard embedded RES SYMBOL (with RECT graphics + 2 pins) and DEVICE docs."""
    part = "RES.1"
    return [
        _dochead_rec("SYMBOL", sym_uuid, ts_ms, "4.1.35"),
        _fmt_rec(
            {"type": "META", "ticket": 15, "id": "META"},
            {"title": "RES", "description": "", "tags": [], "docType": 2, "source": ""},
        ),
        _fmt_rec({"type": "CANVAS", "ticket": 1, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
        _fmt_rec({"type": "PART", "ticket": 2, "id": part}, {"BBOX": [-10, 4, 10, -4], "title": part}),
        _sym_poly_rec(
            3,
            "e16",
            part,
            1,
            [{"x": -10, "y": -4}, {"x": 10, "y": -4}, {"x": 10, "y": 4}, {"x": -10, "y": 4}],
            closed=True,
        ),
        _sym_pin_rec(4, "e17", part, 2, 20, 0, 180),
        _sym_pin_attr_rec(5, "e18", part, 3, "e17", "Pin Name", "2", align="RIGHT_BOTTOM"),
        _sym_pin_attr_rec(6, "e21", part, 4, "e17", "Pin Number", "2", align="LEFT_BOTTOM"),
        _sym_pin_attr_rec(7, "e26", part, 5, "e17", "Pin Type", "IN", align="LEFT_BOTTOM"),
        _sym_pin_rec(8, "e29", part, 6, -20, 0, 0),
        _sym_pin_attr_rec(9, "e30", part, 7, "e29", "Pin Name", "1", align="LEFT_BOTTOM"),
        _sym_pin_attr_rec(10, "e33", part, 8, "e29", "Pin Number", "1", align="RIGHT_BOTTOM"),
        _sym_pin_attr_rec(11, "e38", part, 9, "e29", "Pin Type", "IN", align="LEFT_BOTTOM"),
        _dochead_rec("DEVICE", dev_uuid, ts_ms, "2.3.0"),
        _passive_device_meta_rec("RES", "R?", "R0603", sym_uuid, fp_uuid),
    ]


def _build_cap_symbol_and_device_lines(
    sym_uuid: str,
    dev_uuid: str,
    fp_uuid: str,
    ts_ms: int,
) -> list[str]:
    """Build standard embedded CAP SYMBOL (with POLY plates + 2 pins) and DEVICE docs."""
    part = "CapAcitance.1"
    return [
        _dochead_rec("SYMBOL", sym_uuid, ts_ms, "4.1.35"),
        _fmt_rec(
            {"type": "META", "ticket": 18, "id": "META"},
            {"title": "CAP", "description": "", "tags": [], "docType": 2, "source": ""},
        ),
        _fmt_rec({"type": "CANVAS", "ticket": 1, "id": "CANVAS"}, {"originX": 0, "originY": 0}),
        _fmt_rec({"type": "PART", "ticket": 2, "id": part}, {"BBOX": [-10, 8, 10, -8], "title": part}),
        _sym_pin_rec(3, "e17", part, 1, -20, 0, 0),
        _sym_pin_attr_rec(4, "e18", part, 2, "e17", "Pin Name", "1", align="LEFT_BOTTOM"),
        _sym_pin_attr_rec(5, "e21", part, 3, "e17", "Pin Number", "1", align="RIGHT_BOTTOM"),
        _sym_pin_attr_rec(6, "e26", part, 4, "e17", "Pin Type", "IN", align="LEFT_BOTTOM"),
        _sym_pin_rec(7, "e29", part, 5, 20, 0, 180),
        _sym_pin_attr_rec(8, "e30", part, 6, "e29", "Pin Name", "2", align="RIGHT_BOTTOM"),
        _sym_pin_attr_rec(9, "e33", part, 7, "e29", "Pin Number", "2", align="LEFT_BOTTOM"),
        _sym_pin_attr_rec(10, "e38", part, 8, "e29", "Pin Type", "IN", align="LEFT_BOTTOM"),
        _sym_poly_rec(11, "e41", part, 9, [{"x": -2, "y": 8}, {"x": -2, "y": -8}]),
        _sym_poly_rec(12, "e42", part, 10, [{"x": 10, "y": 0}, {"x": 2, "y": 0}]),
        _sym_poly_rec(13, "e43", part, 11, [{"x": 2, "y": -8}, {"x": 2, "y": 8}]),
        _sym_poly_rec(14, "e44", part, 12, [{"x": -2, "y": 0}, {"x": -10, "y": 0}]),
        _dochead_rec("DEVICE", dev_uuid, ts_ms, "2.3.0"),
        _passive_device_meta_rec("CAP", "C?", "C0603", sym_uuid, fp_uuid),
    ]


def _build_gnd_symbol_and_device_lines(
    sym_uuid: str,
    dev_uuid: str,
    ts_ms: int,
) -> list[str]:
    """Build standard embedded GND power-flag SYMBOL (docType=18 + POLY bars) and DEVICE docs."""
    part = _DEFAULT_PART_ID
    return [
        _dochead_rec("SYMBOL", sym_uuid, ts_ms, "2.3.0"),
        _fmt_rec(
            {"type": "META", "ticket": 1, "id": "META"},
            {"title": "GND", "description": "", "tags": [], "docType": 18, "source": ""},
        ),
        _fmt_rec(
            {"type": "CANVAS", "ticket": 2, "id": "CANVAS"},
            {"originX": 0, "originY": 0, "yAxisDirection": "up"},
        ),
        _fmt_rec({"type": "PART", "ticket": 3, "id": part}, {"BBOX": [-10, 0, 10, -19], "title": ""}),
        _sym_pin_rec(4, "e0", part, 4, 0, 0, 270, y_axis_up=True),
        _sym_pin_attr_rec(5, "e55e1c978b6cef64", part, 5, "e0", "Pin Name", "Pin1", y_axis_up=True),
        _sym_pin_attr_rec(6, "f374ddfb9be6f92a", part, 6, "e0", "Pin Number", "1", y_axis_up=True),
        _sym_pin_attr_rec(7, "a9f9699b5d0d4446", part, 7, "e0", "Pin Type", "IN", y_axis_up=True),
        _sym_poly_rec(8, "e1", part, 8, [{"x": -10, "y": -10}, {"x": 10, "y": -10}], y_axis_up=True, stroke_width=1),
        _sym_poly_rec(9, "e2", part, 9, [{"x": -7, "y": -13}, {"x": 7, "y": -13}], y_axis_up=True, stroke_width=1),
        _sym_poly_rec(10, "e3", part, 10, [{"x": -4, "y": -16}, {"x": 4, "y": -16}], y_axis_up=True, stroke_width=1),
        _sym_poly_rec(11, "e4", part, 11, [{"x": -1, "y": -19}, {"x": 1, "y": -19}], y_axis_up=True, stroke_width=1),
        _dochead_rec("DEVICE", dev_uuid, ts_ms, "2.3.0"),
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
    sym_by_kind: dict[str, tuple[str, dict[str, tuple[float, float]]]] = {}
    dev_by_sym: dict[str, tuple[str, str, str]] = {}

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
            lib_refs["RES"] = _LibRef(
                symbol_uuid=s_uuid,
                device_uuid=d_uuid,
                footprint_uuid=fp_uuid,
                device_name=d_title or "RES",
                pin1_local=pins.get("1", (-20.0, 0.0)),
                pin2_local=pins.get("2", (20.0, 0.0)),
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
            lib_refs["CAP"] = _LibRef(
                symbol_uuid=s_uuid,
                device_uuid=d_uuid,
                footprint_uuid=fp_uuid,
                device_name=d_title or "CAP",
                pin1_local=pins.get("1", (-20.0, 0.0)),
                pin2_local=pins.get("2", (20.0, 0.0)),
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
