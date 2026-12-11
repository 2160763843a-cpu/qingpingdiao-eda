"""Surgical offline ECO writer for EasyEDA Pro / JLCEDA Pro .eprj3/.esch2 schematics."""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from qingpingdiao.eda.eprj3_parser import parse_esch2_sheet, resolve_project_sheets
from qingpingdiao.eda.models import EcoChange, EcoReport


def _extract_line_ending(line_with_end: str) -> tuple[str, str]:
    if line_with_end.endswith("\r\n"):
        return line_with_end[:-2], "\r\n"
    if line_with_end.endswith("\n"):
        return line_with_end[:-1], "\n"
    if line_with_end.endswith("\r"):
        return line_with_end[:-1], "\r"
    return line_with_end, ""


def _write_text_atomic(target: Path, content: str, *, atomic: bool = True) -> None:
    encoded = content.encode("utf-8")
    if not atomic:
        target.write_bytes(encoded)
        return

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(4):
            try:
                os.replace(tmp_path, target)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _ensure_backup(sheet_path: Path) -> Path:
    """Create a sibling ``<name>.bak`` backup before mutating ``sheet_path`` if absent.

    Preserves an existing ``.bak`` file so multi-step offline writes (e.g. topology
    patch followed by parameter ECO) never clobber the original pre-mutation snapshot,
    and writes the backup atomically via temp file + ``os.replace``.
    """
    bak_path = sheet_path.with_name(f"{sheet_path.name}.bak")
    if not bak_path.exists():
        raw_bytes = sheet_path.read_bytes()
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{bak_path.name}.",
            suffix=".tmp",
            dir=str(sheet_path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, bak_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
    return bak_path


def _resolve_target_sheets(project_or_esch2_path: str | Path) -> list[Path]:
    target = Path(project_or_esch2_path)
    if target.is_file() and target.suffix.lower() == ".esch2":
        return [target]
    _, _, sheet_entries = resolve_project_sheets(target)
    return [sheet_path for _, sheet_path in sheet_entries]


def _rewrite_attr_line(raw_line_with_end: str, new_value: str) -> tuple[str, str]:
    """Surgically update the 'value' field of an .esch2 ATTR line, preserving all else."""
    raw_line, line_ending = _extract_line_ending(raw_line_with_end)
    sep = raw_line.find("||")
    if sep < 0:
        raise ValueError(f"Malformed .esch2 line (missing '||'): {raw_line[:80]!r}")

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


def apply_parameter_updates(
    project_or_esch2_path: str | Path,
    updates: dict[str, str],
    *,
    backup: bool = True,
    atomic: bool = True,
    strict: bool = False,
    out_path: str | Path | None = None,
    verify_roundtrip: bool = True,
) -> EcoReport:
    """Surgically update component Name/Value ATTR lines in .esch2 or .epro2/.epru files.

    Preserves all other lines, ticket ordering, line endings, and formatting verbatim.
    When given a JLCEDA Pro V3 ``.epro2`` archive (or ``.epru`` stream), dispatches to
    :func:`qingpingdiao.eda.epro2_writer.apply_epro2_parameter_updates`.

    Args:
        project_or_esch2_path: Path to an `.esch2` sheet, `.eprj3` project file,
            `.epro2`/`.epru` archive, or project folder.
        updates: Mapping of component designator -> new parameter value (e.g. `{"R1": "1.6k"}`).
        backup: If True, create a `.bak` copy of each modified file before writing in-place.
        atomic: If True, write via temporary file + `os.replace` to prevent partial writes.
        strict: If True, raise `KeyError` when any designator in `updates` is not found
            (before modifying any files on disk).
        out_path: Optional output path (used for `.epro2`/`.epru` non-destructive write-back).
        verify_roundtrip: Re-parse `.epro2`/`.epru` after writing to verify changes took effect.

    Returns:
        Structured `EcoReport` describing all applied changes and modified files.
    """
    target_path = Path(project_or_esch2_path)
    if target_path.suffix.lower() in {".epro2", ".epru"}:
        from qingpingdiao.eda.epro2_writer import apply_epro2_parameter_updates

        return apply_epro2_parameter_updates(
            target_path,
            updates,
            out_path=out_path,
            create_backup=backup,
            verify_roundtrip=verify_roundtrip,
            atomic=atomic,
            strict=strict,
        )

    sheet_paths = _resolve_target_sheets(target_path)

    if not updates:
        return EcoReport(target_path=str(target_path), success=True)

    # Plan all edits across sheets before touching disk
    # sheet_path -> list of (designator, attr_key, line_index, new_value)
    planned_edits: dict[Path, list[tuple[str, str, int, str]]] = {}
    found_designators: set[str] = set()

    for sheet_path in sheet_paths:
        model = parse_esch2_sheet(sheet_path)
        for comp in model.components:
            if comp.designator not in updates:
                continue
            if comp.value_attr_line_index is None:
                raise ValueError(
                    f"Component {comp.designator} in {sheet_path} has no editable Name/Value ATTR"
                )
            found_designators.add(comp.designator)
            planned_edits.setdefault(sheet_path, []).append(
                (
                    comp.designator,
                    comp.value_attr_key,
                    comp.value_attr_line_index,
                    str(updates[comp.designator]),
                )
            )

    not_found = [des for des in updates if des not in found_designators]
    if strict and not_found:
        raise KeyError(f"Component designator(s) not found: {', '.join(not_found)}")

    changes: list[EcoChange] = []
    backup_paths: list[str] = []
    files_modified: list[str] = []

    for sheet_path, edits in planned_edits.items():
        # Read raw bytes + UTF-8 decode to preserve exact \r\n vs \n line endings
        raw_text = sheet_path.read_bytes().decode("utf-8")
        lines = raw_text.splitlines(keepends=True)

        sheet_changes: list[EcoChange] = []
        for designator, attr_key, line_idx, new_val in edits:
            if line_idx < 0 or line_idx >= len(lines):
                raise IndexError(
                    f"ATTR line index {line_idx} out of range for {sheet_path} ({len(lines)} lines)"
                )
            new_line, old_val = _rewrite_attr_line(lines[line_idx], new_val)
            lines[line_idx] = new_line
            sheet_changes.append(
                EcoChange(
                    designator=designator,
                    attribute_key=attr_key,
                    old_value=old_val,
                    new_value=new_val,
                    file_path=str(sheet_path),
                    line_index=line_idx,
                )
            )

        if backup:
            bak_path = _ensure_backup(sheet_path)
            backup_paths.append(str(bak_path))

        _write_text_atomic(sheet_path, "".join(lines), atomic=atomic)
        files_modified.append(str(sheet_path))
        changes.extend(sheet_changes)

    return EcoReport(
        target_path=str(target_path),
        changes=changes,
        not_found=not_found,
        backup_paths=backup_paths,
        files_modified=files_modified,
        success=len(not_found) == 0,
    )
