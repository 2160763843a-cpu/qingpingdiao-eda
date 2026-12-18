"""Dual-channel (online CLI / offline .esch2) schematic topology patch writer."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
from qingpingdiao.eda.detector import detect_eda_cli
from qingpingdiao.eda.eprj3_parser import (
    is_ground_net,
    parse_esch2_lines,
    parse_esch2_sheet,
    resolve_project_sheets,
    split_documents,
)
from qingpingdiao.eda.eprj3_writer import (
    _ensure_backup,
    _extract_line_ending,
    _resolve_target_sheets,
    _write_text_atomic,
)
from qingpingdiao.eda.topology_writer.layout import (
    _collect_sheet_obstacles,
    _find_free_slot_from_obstacles,
)
from qingpingdiao.eda.topology_writer.page_builder import (
    _allocate_designator,
    _allocate_pair_index,
    _normalize_designator_stem,
    _normalize_single_prefix,
    _PageRecordBuilder,
    _scan_page_counters,
)
from qingpingdiao.eda.topology_writer.schemas import (
    TopologyPatchAction,
    TopologyWriteResult,
)
from qingpingdiao.eda.topology_writer.symbols import _resolve_or_prepare_libraries

_ORIG_DETECT_EDA_CLI = detect_eda_cli
_ORIG_EDA_CLI_CLIENT = EdaCliClient
_UNSET = object()


def _resolve_online_cli_hooks() -> tuple[Any, Any]:
    """Honor monkeypatches applied either on this module or on the legacy shim module."""
    detect_fn: Any = detect_eda_cli
    client_cls: Any = EdaCliClient
    shim = sys.modules.get("qingpingdiao.eda.eprj3_topology_writer")
    if shim is not None:
        shim_detect = getattr(shim, "detect_eda_cli", _UNSET)
        if shim_detect is not _UNSET and shim_detect is not _ORIG_DETECT_EDA_CLI:
            detect_fn = shim_detect
        shim_client = getattr(shim, "EdaCliClient", _UNSET)
        if shim_client is not _UNSET and shim_client is not _ORIG_EDA_CLI_CLIENT:
            client_cls = shim_client
    return detect_fn, client_cls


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
    detect_fn, client_cls = _resolve_online_cli_hooks()
    install = detect_fn()
    if install is None or install.executable is None:
        return None, "Online lceda-pro CLI not detected; falling back to offline_esch2."

    try:
        client = client_cls(executable=install.executable)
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
            in_stub = (rp1[0] - 20, rp1[1])
            builder.add_wire(segments=[(in_stub, rp1)], net_name=target_net)
            corner = (cp1[0], rp2[1])
            builder.add_wire(segments=[(rp2, corner), (corner, cp1)], net_name=snub_net)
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
            sup_end = (tp1[0], tp1[1] + 10)
            builder.add_wire(segments=[(tp1, sup_end)], net_name=supply_net)
            tap_end = (bp1[0] + 40, bp1[1])
            builder.add_wire(segments=[(tp2, bp1), (bp1, tap_end)], net_name=target_net)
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
