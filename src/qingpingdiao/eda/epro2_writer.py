"""Native atomic parameter write-back for JLCEDA Pro V3 (.epro2 / .epru) archives.

Surgically updates component value attributes in the embedded ``.epru`` JSONL
stream while preserving all non-``.epru`` archive entries (``project2.json``,
images, etc.), unrelated JSONL lines, PCB geometry/connectivity, and UUIDs
byte-for-byte.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from pydantic import Field

from qingpingdiao.eda.epro2_parser import (
    _extract_device_catalog,
    _select_pcb_block,
    _select_sch_pages,
    _split_doc_blocks,
    parse_epro2_project,
)
from qingpingdiao.eda.models import EcoChange, EcoReport

_VALUE_ATTR_KEYS: tuple[str, ...] = (
    "Value",
    "Resistance",
    "Capacitance",
    "Inductance",
)
_EID_RE = re.compile(r"^e(\d+)$")


class Epro2WritebackResult(EcoReport):
    """Structured result for ``.epro2`` / ``.epru`` atomic parameter write-back.

    Subclasses ``EcoReport`` so callers of ``apply_parameter_updates`` receive a
    fully compatible report object while also exposing ``.epro2``-specific fields.
    """

    backup_path: str | None = None
    output_path: str = ""
    updated_components: dict[str, str] = Field(default_factory=dict)
    verified: bool = False
    component_count: int = 0
    net_count: int = 0


def _extract_line_ending(line_with_end: str) -> tuple[str, str]:
    if line_with_end.endswith("\r\n"):
        return line_with_end[:-2], "\r\n"
    if line_with_end.endswith("\n"):
        return line_with_end[:-1], "\n"
    if line_with_end.endswith("\r"):
        return line_with_end[:-1], "\r"
    return line_with_end, ""


def _rewrite_attr_line(raw_line_with_end: str, new_value: str) -> tuple[str, str]:
    """Surgically update the ``value`` field of an ``.epru`` ATTR line."""
    raw_line, line_ending = _extract_line_ending(raw_line_with_end)
    sep = raw_line.find("||")
    if sep < 0:
        raise ValueError(f"Malformed .epru line (missing '||'): {raw_line[:80]!r}")

    head_str = raw_line[:sep]
    rest = raw_line[sep + 2 :]
    has_trailing_pipe = rest.endswith("|")
    body_str = rest[:-1] if has_trailing_pipe else rest
    if not body_str:
        raise ValueError(f"Cannot update empty ATTR body on line: {raw_line[:80]!r}")

    body = json.loads(body_str)
    if not isinstance(body, dict):
        raise TypeError(f"Expected JSON object in ATTR body, got {type(body).__name__}")

    old_val_raw = body.get("value")
    old_value = "" if old_val_raw is None else str(old_val_raw)
    body["value"] = new_value

    new_body_str = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    pipe = "|" if has_trailing_pipe else ""
    return f"{head_str}||{new_body_str}{pipe}{line_ending}", old_value


def _build_value_attr_line(
    *,
    ticket: int,
    attr_id: str,
    z_index: int,
    parent_id: str,
    new_value: str,
    line_ending: str,
) -> str:
    """Build a valid JLCEDA Pro V3 ``ATTR`` JSONL line for ``key='Value'``."""
    head = {"type": "ATTR", "ticket": ticket, "id": attr_id}
    body = {
        "groupId": "",
        "locked": False,
        "zIndex": z_index,
        "parentId": parent_id,
        "key": "Value",
        "value": new_value,
        "keyVisible": None,
        "valueVisible": None,
        "x": None,
        "y": None,
        "rotation": None,
        "color": None,
        "fillColor": None,
        "fontFamily": None,
        "fontSize": None,
        "strikeout": None,
        "underline": None,
        "italic": None,
        "fontWeight": None,
        "align": None,
        "version": "2.0",
    }
    head_s = json.dumps(head, ensure_ascii=False, separators=(",", ":"))
    body_s = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return f"{head_s}||{body_s}|{line_ending}"


def _replace_with_retry(tmp_path: Path, target: Path) -> None:
    for attempt in range(4):
        try:
            os.replace(tmp_path, target)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.05 * (attempt + 1))


def _ensure_backup(path: Path) -> Path:
    """Create a first-time sibling ``<name>.bak`` backup atomically if absent."""
    bak_path = path.with_name(f"{path.name}.bak")
    if not bak_path.exists():
        raw_bytes = path.read_bytes()
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{bak_path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_with_retry(tmp_path, bak_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
    return bak_path


def _write_epro2_temp(
    src_path: Path,
    epru_entry_name: str,
    new_epru_bytes: bytes,
    dest_dir: Path,
    dest_name: str,
) -> Path:
    """Write a complete ``.epro2`` ZIP archive to a temp file in ``dest_dir``.

    All non-``.epru`` entries are copied byte-for-byte preserving entry order,
    timestamps, compression type, comments, and external attributes.
    """
    with zipfile.ZipFile(src_path, "r") as zin:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{dest_name}.",
            suffix=".tmp",
            dir=str(dest_dir),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as raw_fh:
                with zipfile.ZipFile(raw_fh, "w") as zout:
                    for info in zin.infolist():
                        out_info = zipfile.ZipInfo(
                            filename=info.filename,
                            date_time=info.date_time,
                        )
                        out_info.compress_type = info.compress_type
                        out_info.comment = info.comment
                        out_info.extra = info.extra
                        out_info.create_system = info.create_system
                        out_info.external_attr = info.external_attr

                        if info.filename == epru_entry_name:
                            zout.writestr(
                                out_info,
                                new_epru_bytes,
                                compress_type=info.compress_type,
                            )
                        elif info.is_dir():
                            zout.writestr(out_info, b"", compress_type=info.compress_type)
                        else:
                            zout.writestr(
                                out_info,
                                zin.read(info.filename),
                                compress_type=info.compress_type,
                            )
                raw_fh.flush()
                os.fsync(raw_fh.fileno())
            return tmp_path
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise


def _write_epru_temp(
    new_epru_bytes: bytes,
    dest_dir: Path,
    dest_name: str,
) -> Path:
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest_name}.",
        suffix=".tmp",
        dir=str(dest_dir),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(new_epru_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        return tmp_path
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _scan_block_components(
    raw_lines: list[str],
    start: int,
    end: int,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, list[tuple[int, str]]]], int, int, int]:
    """Scan a SCH_PAGE or PCB doc block for components, ATTR lines, and max counters."""
    comp_ids: dict[str, dict[str, Any]] = {}
    attrs_by_parent: dict[str, dict[str, list[tuple[int, str]]]] = {}
    max_ticket = 0
    max_eid = 0
    max_zindex = 0

    for idx in range(start, end):
        line = raw_lines[idx]
        if "||" not in line:
            continue
        h_s, b_s = line.split("||", 1)
        try:
            h = json.loads(h_s)
        except json.JSONDecodeError:
            continue

        ticket = h.get("ticket")
        if isinstance(ticket, int) and ticket > max_ticket:
            max_ticket = ticket

        raw_id = h.get("id")
        if isinstance(raw_id, str):
            m = _EID_RE.match(raw_id)
            if m:
                eid_num = int(m.group(1))
                max_eid = max(max_eid, eid_num)

        t = h.get("type")
        if t not in ("COMPONENT", "ATTR"):
            continue
        try:
            b = json.loads(b_s.rstrip("|").strip())
        except json.JSONDecodeError:
            continue

        z_idx = b.get("zIndex")
        if isinstance(z_idx, int) and z_idx > max_zindex:
            max_zindex = z_idx

        if t == "COMPONENT":
            cid = str(h.get("id", ""))
            if cid:
                comp_ids[cid] = b
        elif t == "ATTR":
            pid = str(b.get("parentId") or "")
            k = str(b.get("key") or "").strip()
            v = b.get("value")
            val_str = "" if v is None else str(v).strip()
            if pid and k:
                attrs_by_parent.setdefault(pid, {}).setdefault(k, []).append((idx, val_str))

    return comp_ids, attrs_by_parent, max_ticket, max_eid, max_zindex


def _resolve_current_value(
    attr_map: dict[str, list[tuple[int, str]]],
    devices: dict[str, dict[str, str]],
) -> str:
    def _first(key: str) -> str:
        for _, v in attr_map.get(key, []):
            if v:
                return v
        return ""

    dev_uuid = _first("Device")
    dev = devices.get(dev_uuid, {})
    return (
        _first("Value")
        or _first("Resistance")
        or _first("Capacitance")
        or _first("Inductance")
        or _first("Manufacturer Part")
        or dev.get("Value", "")
        or dev.get("Manufacturer Part", "")
        or dev.get("title", "")
        or _first("Name")
    )


def apply_epro2_parameter_updates(
    epro2_path: str | Path,
    updates: dict[str, str],
    *,
    out_path: str | Path | None = None,
    create_backup: bool = True,
    verify_roundtrip: bool = True,
    atomic: bool = True,
    strict: bool = False,
    board_name: str | None = None,
) -> Epro2WritebackResult:
    """Atomically update component parameter values in a JLCEDA Pro ``.epro2``/``.epru``.

    Args:
        epro2_path: Path to the source ``.epro2`` archive (or standalone ``.epru`` file).
        updates: Mapping of component designator -> new value (e.g. ``{"R12": "2.2k"}``).
        out_path: Optional destination path. When omitted, writes in-place to ``epro2_path``.
        create_backup: When writing in-place, create a first-time ``<name>.bak`` backup.
        verify_roundtrip: Re-parse the written archive with ``parse_epro2_project`` and
            verify every updated value took effect and component/net counts match.
        atomic: Write via temporary file + ``flush`` + ``os.fsync`` + ``os.replace``.
        strict: If True, raise ``KeyError`` when any designator in ``updates`` is absent
            before modifying any files on disk.
        board_name: Optional board selector for multi-board ``.epro2`` projects.

    Returns:
        ``Epro2WritebackResult`` (subclass of ``EcoReport``).
    """
    src_path = Path(epro2_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Project archive not found: {src_path}")

    dest_path = Path(out_path) if out_path is not None else src_path
    in_place = dest_path.resolve() == src_path.resolve()

    if not updates:
        return Epro2WritebackResult(
            target_path=str(src_path),
            output_path=str(dest_path),
            success=True,
            verified=False,
        )

    is_zip = src_path.suffix.lower() == ".epro2" or zipfile.is_zipfile(src_path)
    epru_entry_name = src_path.name
    if is_zip:
        with zipfile.ZipFile(src_path, "r") as zf:
            epru_names = [n for n in zf.namelist() if n.lower().endswith(".epru")]
            if not epru_names:
                raise ValueError(f"No .epru stream found inside archive: {src_path}")
            epru_entry_name = epru_names[0]
            epru_text = zf.read(epru_entry_name).decode("utf-8")
    else:
        epru_text = src_path.read_bytes().decode("utf-8")

    lines = epru_text.splitlines(keepends=True)
    default_eol = _extract_line_ending(lines[0])[1] if lines else "\n"
    if not default_eol:
        default_eol = "\n"

    raw_lines = [line.rstrip("\r\n") for line in lines]
    blocks = _split_doc_blocks(raw_lines)
    devices = _extract_device_catalog(raw_lines, blocks)
    sch_pages = _select_sch_pages(blocks, board_name=board_name)
    pcb_blk = _select_pcb_block(blocks, board_name=board_name)

    orig_comp_count = 0
    orig_net_count = 0
    if verify_roundtrip:
        orig_sch, _ = parse_epro2_project(src_path, board_name=board_name)
        orig_comp_count = len(orig_sch.components)
        orig_net_count = len(orig_sch.nets)

    # Plan in-place line replacements: list of (line_idx, designator, attr_key, new_val)
    planned_replacements: list[tuple[int, str, str, str]] = []
    # Plan block-end insertions: insert_idx -> list of (designator, old_val, new_val, line_str)
    planned_insertions: dict[int, list[tuple[str, str, str, str]]] = {}
    found_in_sch: set[str] = set()
    found_designators: set[str] = set()

    # 1. Plan edits across all selected SCH_PAGE blocks (handles multi-unit ICs too)
    for sp in sch_pages:
        comp_ids, attrs_by_parent, max_ticket, max_eid, max_zindex = _scan_block_components(
            raw_lines, sp.start, sp.end
        )
        next_ticket = max_ticket
        next_eid = max_eid
        next_zindex = max_zindex

        for cid in comp_ids:
            attr_map = attrs_by_parent.get(cid, {})
            des_entries = attr_map.get("Designator", [])
            des = next((v for _, v in des_entries if v), "")
            if not des or des not in updates:
                continue

            found_in_sch.add(des)
            found_designators.add(des)
            new_val = str(updates[des])

            matched_keys = [k for k in _VALUE_ATTR_KEYS if k in attr_map]
            if matched_keys:
                for key in matched_keys:
                    for line_idx, _ in attr_map[key]:
                        planned_replacements.append((line_idx, des, key, new_val))
            else:
                # Component inherits its value from a shared DEVICE record; insert an
                # explicit per-component Value ATTR so sibling components stay untouched.
                old_val = _resolve_current_value(attr_map, devices)
                next_ticket += 1
                next_eid += 1
                next_zindex += 1
                new_line = _build_value_attr_line(
                    ticket=next_ticket,
                    attr_id=f"e{next_eid}",
                    z_index=next_zindex,
                    parent_id=cid,
                    new_value=new_val,
                    line_ending=default_eol,
                )
                planned_insertions.setdefault(sp.end, []).append(
                    (des, old_val, new_val, new_line)
                )

    # 2. Plan edits in PCB block (sync explicit Value attrs or handle PCB-only components)
    if pcb_blk is not None:
        pcb_comp_ids, pcb_attrs_by_parent, max_ticket, max_eid, max_zindex = (
            _scan_block_components(raw_lines, pcb_blk.start, pcb_blk.end)
        )
        next_ticket = max_ticket
        next_eid = max_eid
        next_zindex = max_zindex

        for pid, attr_map in pcb_attrs_by_parent.items():
            des_entries = attr_map.get("Designator", [])
            des = next((v for _, v in des_entries if v), "")
            if not des or des not in updates:
                continue

            new_val = str(updates[des])
            matched_keys = [k for k in _VALUE_ATTR_KEYS if k in attr_map]
            if matched_keys:
                found_designators.add(des)
                for key in matched_keys:
                    for line_idx, _ in attr_map[key]:
                        planned_replacements.append((line_idx, des, key, new_val))
            elif des not in found_in_sch and (pid in pcb_comp_ids or des_entries):
                found_designators.add(des)
                old_val = _resolve_current_value(attr_map, devices)
                next_ticket += 1
                next_eid += 1
                next_zindex += 1
                new_line = _build_value_attr_line(
                    ticket=next_ticket,
                    attr_id=f"e{next_eid}",
                    z_index=next_zindex,
                    parent_id=pid,
                    new_value=new_val,
                    line_ending=default_eol,
                )
                planned_insertions.setdefault(pcb_blk.end, []).append(
                    (des, old_val, new_val, new_line)
                )

    not_found = [des for des in updates if des not in found_designators]
    if strict and not_found:
        raise KeyError(f"Component designator(s) not found: {', '.join(not_found)}")

    if not planned_replacements and not planned_insertions:
        return Epro2WritebackResult(
            target_path=str(src_path),
            output_path=str(dest_path),
            not_found=not_found,
            success=False,
            verified=False,
            component_count=orig_comp_count,
            net_count=orig_net_count,
        )

    changes: list[EcoChange] = []
    updated_components: dict[str, str] = {}

    # Apply in-place ATTR line replacements
    for line_idx, des, attr_key, new_val in planned_replacements:
        new_line, old_val = _rewrite_attr_line(lines[line_idx], new_val)
        lines[line_idx] = new_line
        updated_components[des] = new_val
        changes.append(
            EcoChange(
                designator=des,
                attribute_key=attr_key,
                old_value=old_val,
                new_value=new_val,
                file_path=f"{dest_path}::{epru_entry_name}" if is_zip else str(dest_path),
                line_index=line_idx,
            )
        )

    # Apply block-end insertions in descending index order so earlier indices stay valid
    for insert_idx in sorted(planned_insertions.keys(), reverse=True):
        entries = planned_insertions[insert_idx]
        # Ensure preceding line ends with a newline before appending
        if insert_idx > 0 and not lines[insert_idx - 1].endswith(("\n", "\r")):
            lines[insert_idx - 1] = lines[insert_idx - 1] + default_eol
        new_block_lines = [entry[3] for entry in entries]
        lines[insert_idx:insert_idx] = new_block_lines
        for offset, (des, old_val, new_val, _) in enumerate(entries):
            updated_components[des] = new_val
            changes.append(
                EcoChange(
                    designator=des,
                    attribute_key="Value",
                    old_value=old_val,
                    new_value=new_val,
                    file_path=f"{dest_path}::{epru_entry_name}" if is_zip else str(dest_path),
                    line_index=insert_idx + offset,
                )
            )

    new_epru_bytes = "".join(lines).encode("utf-8")
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    # Write candidate output to temp file first so round-trip verification runs BEFORE replace
    if is_zip:
        tmp_path = _write_epro2_temp(
            src_path=src_path,
            epru_entry_name=epru_entry_name,
            new_epru_bytes=new_epru_bytes,
            dest_dir=dest_path.parent,
            dest_name=dest_path.name,
        )
    else:
        tmp_path = _write_epru_temp(
            new_epru_bytes=new_epru_bytes,
            dest_dir=dest_path.parent,
            dest_name=dest_path.name,
        )

    verified = False
    final_comp_count = orig_comp_count
    final_net_count = orig_net_count
    try:
        if verify_roundtrip:
            new_sch, _ = parse_epro2_project(tmp_path, board_name=board_name)
            final_comp_count = len(new_sch.components)
            final_net_count = len(new_sch.nets)
            if final_comp_count != orig_comp_count:
                raise RuntimeError(
                    f"Round-trip verification failed: component count changed "
                    f"({orig_comp_count} -> {final_comp_count})"
                )
            if final_net_count != orig_net_count:
                raise RuntimeError(
                    f"Round-trip verification failed: net count changed "
                    f"({orig_net_count} -> {final_net_count})"
                )
            for des, expected_val in updated_components.items():
                comp = new_sch.get_component(des)
                if comp is None:
                    raise RuntimeError(
                        f"Round-trip verification failed: component {des!r} missing after write"
                    )
                if comp.value != expected_val:
                    raise RuntimeError(
                        f"Round-trip verification failed for {des}: "
                        f"expected {expected_val!r}, got {comp.value!r}"
                    )
            verified = True

        backup_path_str: str | None = None
        backup_paths: list[str] = []
        if in_place and create_backup:
            bak_path = _ensure_backup(src_path)
            backup_path_str = str(bak_path)
            backup_paths.append(backup_path_str)

        if atomic:
            _replace_with_retry(tmp_path, dest_path)
        else:
            dest_path.write_bytes(tmp_path.read_bytes())
            tmp_path.unlink(missing_ok=True)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return Epro2WritebackResult(
        target_path=str(src_path),
        output_path=str(dest_path),
        backup_path=backup_path_str,
        changes=changes,
        not_found=not_found,
        backup_paths=backup_paths,
        files_modified=[str(dest_path)],
        updated_components=updated_components,
        verified=verified,
        component_count=final_comp_count,
        net_count=final_net_count,
        success=len(not_found) == 0,
    )
