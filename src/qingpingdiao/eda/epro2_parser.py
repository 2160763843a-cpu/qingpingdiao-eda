"""Native JLCEDA Pro V3 (.epro2 / .epru) unified project parser.

JLCEDA Pro 4.1+ exports local projects as `.epro2` (ZIP archive containing a single
`.epru` unified JSONL text stream + `project2.json`). Each `.epru` concatenates
multiple sub-documents delimited by ``DOCHEAD`` records (`DEVICE`, `SYMBOL`, `FOOTPRINT`,
`BOARD`, `SCH`, `SCH_PAGE`, `PCB`, etc.).

This module parses `.epro2` / `.epru` directly into QingPingDiao's ``SchematicModel``
and ``PcbParasiticModel``:
1. Resolves every component's real part value/MPN from embedded ``DEVICE`` metadata.
2. Merges multi-unit IC symbols (e.g., dual op-amp ``NE5532DR.1`` + ``NE5532DR.2`` -> ``U6``)
   by designator.
3. Reconstructs 100% accurate cross-sheet pin-to-net connectivity from the project's
   ``PCB`` ``COMPONENT`` + ``PAD_NET`` records (which JLCEDA Pro already resolved across
   all schematic pages, power flags, and hidden supply pins).
"""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qingpingdiao.eda.epcb2_parser import PcbParasiticModel, parse_epcb2
from qingpingdiao.eda.eprj3_parser import (
    _parse_single_sheet,
    decode_smd_mpn_value,
    extract_plaintext_passive_value,
    format_spice_value,
    is_ground_net,
    parse_engineering_value,
    resolve_dynamic_attr_template,
    sanitize_spice_node,
)
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)


@dataclass
class _DocBlock:
    doc_type: str
    uuid: str
    title: str
    parent: str
    start: int
    end: int


def _read_epru_text(path: Path) -> tuple[str, str]:
    """Return ``(project_title, epru_text)`` from a ``.epro2`` archive or ``.epru`` file."""
    if path.suffix.lower() == ".epro2" or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            epru_names = [n for n in zf.namelist() if n.lower().endswith(".epru")]
            if not epru_names:
                raise ValueError(f"No .epru stream found inside archive: {path}")
            epru_text = zf.read(epru_names[0]).decode("utf-8", errors="replace")
            title = path.stem
            if "project2.json" in zf.namelist():
                try:
                    meta = json.loads(zf.read("project2.json").decode("utf-8", errors="replace"))
                    if isinstance(meta.get("title"), str) and meta["title"].strip():
                        title = meta["title"].strip()
                except json.JSONDecodeError:
                    pass
            return title, epru_text
    return path.stem, path.read_text(encoding="utf-8", errors="replace")


def _split_doc_blocks(lines: list[str]) -> list[_DocBlock]:
    blocks: list[_DocBlock] = []
    cur: _DocBlock | None = None
    for i, line in enumerate(lines):
        if "||" not in line:
            continue
        h_s, b_s = line.split("||", 1)
        if '"DOCHEAD"' not in h_s and '"META"' not in h_s:
            continue
        try:
            h = json.loads(h_s)
        except json.JSONDecodeError:
            continue
        t = h.get("type")
        if t == "DOCHEAD":
            if cur is not None:
                cur.end = i
                blocks.append(cur)
            try:
                b = json.loads(b_s.rstrip("|").strip())
            except json.JSONDecodeError:
                b = {}
            cur = _DocBlock(
                doc_type=str(b.get("docType", "")),
                uuid=str(b.get("uuid", "")),
                title="",
                parent="",
                start=i,
                end=len(lines),
            )
        elif t == "META" and cur is not None:
            try:
                b = json.loads(b_s.rstrip("|").strip())
            except json.JSONDecodeError:
                continue
            if not cur.title:
                cur.title = str(b.get("title") or b.get("name") or "").strip()
            if not cur.parent and b.get("parent"):
                cur.parent = str(b.get("parent"))
    if cur is not None:
        blocks.append(cur)
    return blocks


def _extract_device_catalog(lines: list[str], blocks: list[_DocBlock]) -> dict[str, dict[str, str]]:
    """Map device UUID -> ``{title, value, mpn, lcsc, footprint, tags}``."""
    devices: dict[str, dict[str, str]] = {}
    for blk in blocks:
        if blk.doc_type != "DEVICE" or not blk.uuid:
            continue
        info: dict[str, str] = {"title": blk.title}
        for line in lines[blk.start:blk.end]:
            if "||" not in line:
                continue
            h_s, b_s = line.split("||", 1)
            try:
                h = json.loads(h_s)
                b = json.loads(b_s.rstrip("|").strip())
            except json.JSONDecodeError:
                continue
            t = h.get("type")
            if t == "META":
                if isinstance(b.get("title"), str) and b["title"].strip():
                    info["title"] = b["title"].strip()
                if isinstance(b.get("tags"), list):
                    info["tags"] = ",".join(str(x) for x in b["tags"])
            elif t == "ATTR":
                k = str(b.get("key") or "").strip()
                v = b.get("value")
                if k and v is not None and str(v).strip():
                    info[k] = str(v).strip()
        devices[blk.uuid] = info
    return devices


def _select_pcb_block(blocks: list[_DocBlock], board_name: str | None = None) -> _DocBlock | None:
    pcbs = [b for b in blocks if b.doc_type == "PCB"]
    if not pcbs:
        return None
    if board_name:
        matched = [b for b in pcbs if board_name.lower() in b.title.lower()]
        if matched:
            pcbs = matched
    pcbs.sort(key=lambda b: b.end - b.start, reverse=True)
    return pcbs[0]


def _select_sch_pages(blocks: list[_DocBlock], board_name: str | None = None) -> list[_DocBlock]:
    sch_docs = [b for b in blocks if b.doc_type == "SCH"]
    sch_pages = [b for b in blocks if b.doc_type == "SCH_PAGE"]
    if len(sch_docs) <= 1:
        return sch_pages
    selected_sch = sch_docs[-1]
    if board_name:
        for d in sch_docs:
            if board_name.lower() in d.title.lower():
                selected_sch = d
                break
    matched = [p for p in sch_pages if p.parent == selected_sch.uuid]
    return matched if matched else (sch_pages[-1:] if sch_pages else [])


def _parse_sch_attrs_by_designator(
    lines: list[str],
    sch_pages: list[_DocBlock],
    devices: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    """Collect component metadata (value, mpn, footprint, device_title) indexed by Designator."""
    by_des: dict[str, dict[str, str]] = {}
    for sp in sch_pages:
        comp_ids: dict[str, dict[str, Any]] = {}
        attrs_by_parent: dict[str, dict[str, str]] = {}
        for line in lines[sp.start:sp.end]:
            if "||" not in line:
                continue
            h_s, b_s = line.split("||", 1)
            if '"COMPONENT"' not in h_s and '"ATTR"' not in h_s:
                continue
            try:
                h = json.loads(h_s)
                b = json.loads(b_s.rstrip("|").strip())
            except json.JSONDecodeError:
                continue
            t = h.get("type")
            if t == "COMPONENT":
                cid = str(h.get("id", ""))
                if cid:
                    comp_ids[cid] = b
            elif t == "ATTR":
                pid = str(b.get("parentId") or "")
                k = str(b.get("key") or "").strip()
                v = b.get("value")
                if pid and k and v is not None and str(v).strip():
                    attrs_by_parent.setdefault(pid, {})[k] = str(v).strip()

        for cid, cbody in comp_ids.items():
            attrs = attrs_by_parent.get(cid, {})
            des = attrs.get("Designator", "").strip()
            if not des or des.startswith("?") or des.startswith("H") and "HOLE" in str(cbody.get("partId", "")).upper():
                continue
            dev_uuid = attrs.get("Device", "")
            dev = devices.get(dev_uuid, {})
            part_id = str(cbody.get("partId") or "").split(".")[0].strip()

            # Prefer explicit schematic Value > Manufacturer Part > Device title > Name > partId
            raw_val = (
                attrs.get("Value")
                or attrs.get("Resistance")
                or attrs.get("Capacitance")
                or attrs.get("Inductance")
                or attrs.get("Manufacturer Part")
                or dev.get("Value")
                or dev.get("Manufacturer Part")
                or dev.get("title")
                or attrs.get("Name")
                or part_id
            )
            entry = by_des.setdefault(des, {})
            if raw_val and (not entry.get("value") or len(raw_val) > len(entry.get("value", ""))):
                entry["value"] = raw_val
            for k in ("Footprint", "Manufacturer Part", "Supplier Part", "Name"):
                val = attrs.get(k) or dev.get(k)
                if val and not entry.get(k):
                    entry[k] = val
            if dev.get("title") and not entry.get("device_title"):
                entry["device_title"] = dev["title"]
            if dev.get("tags") and not entry.get("tags"):
                entry["tags"] = dev["tags"]
    return by_des


def _extract_footprint_titles(lines: list[str], blocks: list[_DocBlock]) -> dict[str, str]:
    """Map footprint UUID -> human-readable footprint name (e.g. 'R0603')."""
    return {b.uuid: b.title for b in blocks if b.doc_type == "FOOTPRINT" and b.uuid and b.title}


def _parse_epro2_from_sch_pages(
    path: Path,
    proj_title: str,
    lines: list[str],
    blocks: list[_DocBlock],
    sch_pages: list[_DocBlock],
) -> SchematicModel:
    """Fallback parser for schematic-only .epro2/.epru archives without a PCB block."""
    import tempfile

    lib_lines: list[str] = []
    for blk in blocks:
        if blk.doc_type in {"SYMBOL", "FOOTPRINT", "DEVICE"}:
            lib_lines.extend(lines[blk.start:blk.end])

    all_components: list[SchematicComponent] = []
    merged_nets: dict[str, SchematicNet] = {}
    all_issues = []
    sheet_names: list[str] = []
    multi_sheet = len(sch_pages) > 1

    for idx, page in enumerate(sch_pages, start=1):
        sname = page.title or f"Sheet{idx}"
        sheet_names.append(sname)
        sheet_lines = [*lib_lines, *lines[page.start:page.end]]
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".esch2", encoding="utf-8", delete=False
        ) as tf:
            tf.write("\n".join(sheet_lines) + "\n")
            tmp_sheet = Path(tf.name)
        try:
            sub_model, _ = _parse_single_sheet(
                tmp_sheet,
                sheet_name_override=sname,
                scope_unnamed_nets=multi_sheet,
                default_page_y_up=False,
            )
        finally:
            tmp_sheet.unlink(missing_ok=True)

        for comp in sub_model.components:
            comp.sheet_path = str(path)
            all_components.append(comp)
        for net_name, net_obj in sub_model.nets.items():
            if net_name not in merged_nets:
                merged_nets[net_name] = net_obj
            else:
                existing = merged_nets[net_name]
                existing.is_ground = existing.is_ground or net_obj.is_ground
                existing.is_power = existing.is_power or net_obj.is_power
                existing.is_global = existing.is_global or net_obj.is_global
                for mem in net_obj.members:
                    if mem not in existing.members:
                        existing.members.append(mem)
                for sh in net_obj.sheets:
                    if sh not in existing.sheets:
                        existing.sheets.append(sh)
        all_issues.extend(sub_model.issues)

    for net in merged_nets.values():
        net.members.sort()

    return SchematicModel(
        project_name=proj_title,
        project_path=str(path),
        sheets=sheet_names,
        components=all_components,
        nets=merged_nets,
        issues=all_issues,
    )


def parse_epro2_project(
    epro2_path: str | Path,
    *,
    board_name: str | None = None,
) -> tuple[SchematicModel, PcbParasiticModel | None]:
    """Parse a JLCEDA Pro V3 ``.epro2`` or ``.epru`` file into ``(SchematicModel, PcbParasiticModel)``."""
    path = Path(epro2_path)
    if not path.is_file():
        raise FileNotFoundError(f"Project archive not found: {path}")

    proj_title, epru_text = _read_epru_text(path)
    lines = epru_text.splitlines()
    blocks = _split_doc_blocks(lines)
    devices = _extract_device_catalog(lines, blocks)
    footprints = _extract_footprint_titles(lines, blocks)
    sch_pages = _select_sch_pages(blocks, board_name=board_name)
    pcb_blk = _select_pcb_block(blocks, board_name=board_name)

    sch_meta = _parse_sch_attrs_by_designator(lines, sch_pages, devices)

    # Extract exact pin-to-net connectivity from the PCB's COMPONENT + ATTR + PAD_NET records
    pcb_comp_des: dict[str, str] = {}
    pcb_comp_attrs: dict[str, dict[str, str]] = {}
    pcb_comp_pos: dict[str, tuple[float, float]] = {}
    pad_nets: dict[str, dict[str, str]] = {}  # comp_id -> {pin_num: net_name}
    pcb_model: PcbParasiticModel | None = None

    if pcb_blk is not None:
        pcb_lines = lines[pcb_blk.start:pcb_blk.end]
        for line in pcb_lines:
            if "||" not in line:
                continue
            h_s, b_s = line.split("||", 1)
            if '"COMPONENT"' not in h_s and '"ATTR"' not in h_s and '"PAD_NET"' not in h_s:
                continue
            try:
                h = json.loads(h_s)
                b = json.loads(b_s.rstrip("|").strip())
            except json.JSONDecodeError:
                continue
            t = h.get("type")
            if t == "COMPONENT":
                cid = str(h.get("id", ""))
                if cid:
                    pcb_comp_pos[cid] = (float(b.get("x", 0.0)), float(b.get("y", 0.0)))
            elif t == "ATTR":
                pid = str(b.get("parentId") or "")
                k = str(b.get("key") or "").strip()
                v = b.get("value")
                if pid and k and v is not None and str(v).strip():
                    pcb_comp_attrs.setdefault(pid, {})[k] = str(v).strip()
                    if k == "Designator":
                        pcb_comp_des[pid] = str(v).strip()
            elif t == "PAD_NET":
                raw_id = h.get("id")
                try:
                    id_parts = json.loads(raw_id) if isinstance(raw_id, str) else raw_id
                except json.JSONDecodeError:
                    continue
                if isinstance(id_parts, list) and len(id_parts) >= 3:
                    cid = str(id_parts[1])
                    pin_num = str(id_parts[2]).strip()
                    net_name = str(b.get("padNet") or "").strip()
                    if cid and pin_num and net_name:
                        pad_nets.setdefault(cid, {})[pin_num] = net_name

        # Parse PCB RLC parasitics directly by writing to a sibling temp cache or in-memory
        import tempfile

        with tempfile.NamedTemporaryFile(mode="w", suffix=".epcb2", encoding="utf-8", delete=False) as tf:
            tf.write("\n".join(pcb_lines) + "\n")
            tmp_pcb = Path(tf.name)
        try:
            pcb_model = parse_epcb2(tmp_pcb)
            pcb_model.pcb_path = str(path)
            pcb_model.pcb_name = pcb_blk.title or proj_title
        finally:
            tmp_pcb.unlink(missing_ok=True)

    # Fallback: schematic-only .epro2/.epru archive without a PCB block (e.g. pre-layout)
    if (pcb_blk is None or not pcb_comp_des) and sch_pages:
        sch_only = _parse_epro2_from_sch_pages(path, proj_title, lines, blocks, sch_pages)
        return sch_only, pcb_model

    # Build unified components & nets
    components: list[SchematicComponent] = []
    nets_map: dict[str, SchematicNet] = {}
    seen_designators: set[str] = set()

    def _register_net(raw_net: str, des: str, pin_num: str) -> tuple[str, str]:
        norm = raw_net.strip()
        is_gnd = is_ground_net(norm)
        spice_node = "0" if is_gnd else sanitize_spice_node(norm)
        net_obj = nets_map.get(norm)
        if net_obj is None:
            net_obj = SchematicNet(name=norm, spice_node=spice_node, is_ground=is_gnd)
            nets_map[norm] = net_obj
        ref = f"{des}.{pin_num}"
        if ref not in net_obj.members:
            net_obj.members.append(ref)
        return norm, spice_node

    # 1. Emit all PCB-backed components (with exact pin-to-net connectivity)
    for cid, des in sorted(pcb_comp_des.items(), key=lambda kv: kv[1]):
        if not des or des in seen_designators:
            continue
        p_attrs = pcb_comp_attrs.get(cid, {})
        s_attrs = sch_meta.get(des, {})
        dev_uuid = p_attrs.get("Device", "")
        dev = devices.get(dev_uuid, {})

        # Resolve cleanest value/MPN
        raw_value = (
            s_attrs.get("value")
            or p_attrs.get("Value")
            or p_attrs.get("Manufacturer Part")
            or dev.get("title")
            or p_attrs.get("Name")
            or ""
        )
        # Skip pure mechanical fiducials / mounting holes with 0 pins
        comp_pads = pad_nets.get(cid, {})
        if not comp_pads and des.upper().startswith(("H", "M", "FID", "TP", "LOGO")):
            continue

        seen_designators.add(des)
        raw_fp = (
            s_attrs.get("Footprint")
            or p_attrs.get("Footprint")
            or dev.get("Footprint")
            or ""
        )
        footprint = footprints.get(raw_fp, raw_fp)
        if len(footprint) == 32 and all(ch in "0123456789abcdefABCDEF" for ch in footprint):
            footprint = "R0603" if des.upper().startswith("R") else ("C0603" if des.upper().startswith("C") else "SMD")
        merged_attrs = {**p_attrs, **s_attrs}
        mpn = (
            s_attrs.get("Manufacturer Part")
            or p_attrs.get("Manufacturer Part")
            or s_attrs.get("device_title")
            or dev.get("title")
            or ""
        )
        raw_value = resolve_dynamic_attr_template(
            raw_value,
            merged_attrs,
            {"Manufacturer Part": mpn, "Device": dev.get("title", "")},
        )
        for ak in list(merged_attrs.keys()):
            if merged_attrs[ak].startswith("={"):
                merged_attrs[ak] = resolve_dynamic_attr_template(
                    merged_attrs[ak],
                    merged_attrs,
                    {"Manufacturer Part": mpn, "Device": dev.get("title", "")},
                )

        # Sort pin numbers numerically when possible
        def _pin_sort_key(pn: str) -> tuple[int, int, str]:
            return (0, int(pn), pn) if pn.isdigit() else (1, 0, pn)

        pins: list[PinConnection] = []
        for pn in sorted(comp_pads.keys(), key=_pin_sort_key):
            net_norm, spice_node = _register_net(comp_pads[pn], des, pn)
            pins.append(
                PinConnection(
                    pin_number=pn,
                    pin_name=pn,
                    net_name=net_norm,
                    spice_node=spice_node,
                    position=(0, 0),
                )
            )

        try:
            num_val = parse_engineering_value(raw_value) if raw_value else None
        except ValueError:
            num_val = None
        # 1) Prefer official plaintext parameters from DEVICE Value / LCSC Part Name
        if num_val is None:
            for pt_cand in (
                s_attrs.get("Value", ""),
                s_attrs.get("LCSC Part Name", ""),
                dev.get("Value", ""),
                dev.get("LCSC Part Name", ""),
                dev.get("Resistance", ""),
                dev.get("Capacitance", ""),
                dev.get("Inductance", ""),
                dev.get("Description", ""),
                raw_value,
            ):
                if not pt_cand:
                    continue
                try:
                    num_val = parse_engineering_value(pt_cand)
                except ValueError:
                    num_val = extract_plaintext_passive_value(pt_cand, des)
                if num_val is not None:
                    break
        # 2) Fallback to SMD MPN decoder
        if num_val is None:
            for cand in (raw_value, mpn, dev.get("title", "")):
                decoded = decode_smd_mpn_value(cand, des)
                if decoded is not None:
                    num_val = decoded
                    break
        spice_val = format_spice_value(num_val) if num_val is not None else None
        components.append(
            SchematicComponent(
                id=cid,
                designator=des,
                value=raw_value,
                numeric_value=num_val,
                spice_value=spice_val,
                footprint=footprint,
                manufacturer_part=mpn,
                pins=pins,
                position=pcb_comp_pos.get(cid, (0.0, 0.0)),
                attributes=merged_attrs,
            )
        )

    sheet_names = [
        (page.title.strip() or f"Sheet{idx}")
        for idx, page in enumerate(sch_pages, start=1)
    ]
    schematic = SchematicModel(
        project_name=proj_title,
        project_path=str(path),
        sheets=sheet_names,
        components=components,
        nets=nets_map,
    )
    return schematic, pcb_model
