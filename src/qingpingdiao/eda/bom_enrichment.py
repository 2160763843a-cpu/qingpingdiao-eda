"""Offline BOM CSV/TSV enrichment for EasyEDA Pro / JLCEDA Pro schematics."""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from pydantic import BaseModel, Field

from qingpingdiao.eda.eprj3_parser import (
    _PLACEHOLDER_VALUES,
    _RCL_DESIGNATOR_RE,
    decode_smd_mpn_value,
    extract_plaintext_passive_value,
    format_spice_value,
    parse_engineering_value,
)
from qingpingdiao.eda.models import SchematicComponent, SchematicModel

_DESIGNATOR_SPLIT_RE = re.compile(r"[,，;；\s]+")
_LEADING_ZERO_PKG_RE = re.compile(r"^0\d{3}$")

_COLUMN_ALIASES: dict[str, frozenset[str]] = {
    "designator": frozenset(
        {"designator", "designators", "ref", "reference", "位号", "元件位号"}
    ),
    "value": frozenset({"value", "参数", "值"}),
    "comment": frozenset({"comment", "name", "名称", "元件名称"}),
    "mfr_part": frozenset(
        {
            "manufacturer part",
            "manufacturer part #",
            "mpn",
            "制造商编号",
            "制造商型号",
            "厂家型号",
            "厂商型号",
        }
    ),
    "lcsc_part": frozenset(
        {
            "lcsc part #",
            "lcsc part",
            "lcsc",
            "supplier part",
            "supplier part #",
            "立创商城编号",
            "商城编号",
            "供应商编号",
        }
    ),
    "footprint": frozenset({"footprint", "package", "封装", "元件封装"}),
    "description": frozenset({"description", "描述", "规格描述", "参数描述"}),
}


class BomEnrichmentReport(BaseModel):
    """Summary report of offline BOM CSV/TSV enrichment applied to a schematic."""

    bom_path: str
    matched_designators: int = 0
    enriched_values: list[str] = Field(default_factory=list)
    enriched_lcsc_parts: int = 0
    unresolved_rows: int = 0


def _decode_bom_bytes(raw: bytes) -> str:
    """Decode BOM file bytes, supporting UTF-16 BOM, UTF-8-SIG, UTF-8, and GB18030."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace")


def _normalize_header(cell: str) -> str:
    cleaned = cell.replace("\ufeff", "").strip().lower()
    return re.sub(r"\s+", " ", cleaned)


def _match_header_row(row: list[str]) -> dict[str, list[int]]:
    col_map: dict[str, list[int]] = {role: [] for role in _COLUMN_ALIASES}
    for idx, cell in enumerate(row):
        norm = _normalize_header(cell)
        if not norm:
            continue
        for role, aliases in _COLUMN_ALIASES.items():
            if norm in aliases:
                col_map[role].append(idx)
                break
    return col_map


def _parse_bom_table(
    text: str, *, suffix: str = ""
) -> tuple[dict[str, list[int]], list[list[str]]]:
    """Auto-detect comma/tab delimiter and locate the BOM header row."""
    prefer_tab = suffix.lower() == ".tsv"
    delimiters = ("\t", ",") if prefer_tab else (",", "\t")

    best_score: tuple[int, int, int] = (-1, -1, -1)
    best_result: tuple[dict[str, list[int]], list[list[str]]] | None = None

    for delim_rank, delim in enumerate(delimiters):
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        checked = 0
        for row_idx, row in enumerate(rows):
            if not any(cell.strip() for cell in row):
                continue
            col_map = _match_header_row(row)
            has_des = 1 if col_map["designator"] else 0
            matched_roles = sum(1 for idxs in col_map.values() if idxs)
            score = (has_des, matched_roles, 1 if delim_rank == 0 else 0)
            if score > best_score and matched_roles > 0:
                best_score = score
                best_result = (col_map, rows[row_idx + 1 :])
            checked += 1
            if checked >= 10:
                break

    if best_result is None or not best_result[0]["designator"]:
        raise ValueError(
            "Could not locate a BOM header row with a Designator / 位号 column"
        )
    return best_result


def _split_designators(cell: str) -> list[str]:
    """Split grouped designator cells such as 'R1, R2, R5' or 'C1,C2' cleanly."""
    tokens: list[str] = []
    seen: set[str] = set()
    for raw_tok in _DESIGNATOR_SPLIT_RE.split(cell.strip()):
        tok = raw_tok.strip().strip("\"'")
        if not tok:
            continue
        key = tok.upper()
        if key not in seen:
            seen.add(key)
            tokens.append(tok)
    return tokens


def _collect_cells(row: list[str], indices: list[int]) -> list[str]:
    values: list[str] = []
    for idx in indices:
        if 0 <= idx < len(row):
            val = row[idx].replace("\ufeff", "").strip()
            if val:
                values.append(val)
    return values


def _is_valid_passive_numeric(val: float, kind: str) -> bool:
    if kind == "R":
        return 0.0 < val <= 1e9
    if kind == "C":
        return 1e-13 <= val <= 1.0
    if kind == "L":
        return 1e-12 <= val <= 10.0
    return False


def _has_valid_existing_value(comp: SchematicComponent) -> bool:
    m_des = _RCL_DESIGNATOR_RE.match(comp.designator.strip())
    if m_des:
        if comp.numeric_value is not None:
            return True
        raw = comp.value.strip()
        if not raw or raw.upper() in _PLACEHOLDER_VALUES:
            return False
        first_tok = raw.split()[0]
        if _LEADING_ZERO_PKG_RE.fullmatch(first_tok):
            return False
        try:
            val = parse_engineering_value(raw)
        except ValueError:
            return False
        return _is_valid_passive_numeric(val, m_des.group(1).upper())
    raw = comp.value.strip()
    return bool(raw and raw.upper() not in _PLACEHOLDER_VALUES)


def _try_extract_plaintext(
    text: str, designator: str, *, allow_bare_engineering: bool
) -> float | None:
    raw = text.strip()
    if not raw or raw.upper() in _PLACEHOLDER_VALUES:
        return None
    m_des = _RCL_DESIGNATOR_RE.match(designator.strip())
    if not m_des:
        return None
    kind = m_des.group(1).upper()

    extracted = extract_plaintext_passive_value(raw, designator)
    if extracted is not None:
        return extracted

    if allow_bare_engineering:
        first_tok = raw.split()[0]
        if not _LEADING_ZERO_PKG_RE.fullmatch(first_tok):
            try:
                val = parse_engineering_value(raw)
            except ValueError:
                val = None
            if val is not None and _is_valid_passive_numeric(val, kind):
                return val
    return None


def _extract_passive_value_from_row(
    designator: str,
    value_texts: list[str],
    comment_texts: list[str],
    desc_texts: list[str],
    mfr_texts: list[str],
) -> float | None:
    # 1) Plaintext passive value from Value / Comment / Description first
    for cand in value_texts:
        val = _try_extract_plaintext(cand, designator, allow_bare_engineering=True)
        if val is not None:
            return val
    for cand in comment_texts:
        val = _try_extract_plaintext(cand, designator, allow_bare_engineering=True)
        if val is not None:
            return val
    for cand in desc_texts:
        val = _try_extract_plaintext(cand, designator, allow_bare_engineering=False)
        if val is not None:
            return val

    # 2) Fallback to SMD MPN decoder on Manufacturer Part / Comment / Value
    for cand in (*mfr_texts, *comment_texts, *value_texts):
        decoded = decode_smd_mpn_value(cand, designator)
        if decoded is not None:
            return decoded

    return None


def enrich_schematic_from_bom_csv(
    schematic: SchematicModel,
    bom_csv_path: str | Path,
    *,
    overwrite_existing: bool = False,
) -> tuple[SchematicModel, BomEnrichmentReport]:
    """Enrich a SchematicModel from an offline JLCEDA Pro BOM CSV/TSV file.

    Returns a deep-copied enriched SchematicModel (without mutating ``schematic``)
    along with a structured ``BomEnrichmentReport``.
    """
    path = Path(bom_csv_path)
    if not path.is_file():
        raise FileNotFoundError(f"BOM file not found: {path}")

    text = _decode_bom_bytes(path.read_bytes())
    col_map, data_rows = _parse_bom_table(text, suffix=path.suffix)

    enriched = schematic.model_copy(deep=True)
    comp_by_des: dict[str, list[SchematicComponent]] = {}
    for comp in enriched.components:
        comp_by_des.setdefault(comp.designator.strip().upper(), []).append(comp)

    matched_des_set: set[str] = set()
    enriched_values: list[str] = []
    enriched_value_set: set[str] = set()
    enriched_lcsc_set: set[str] = set()
    unresolved_rows = 0

    for row in data_rows:
        if not any(cell.strip() for cell in row):
            continue

        des_cells = _collect_cells(row, col_map["designator"])
        designators: list[str] = []
        seen_row_des: set[str] = set()
        for cell in des_cells:
            for tok in _split_designators(cell):
                key = tok.upper()
                if key not in seen_row_des:
                    seen_row_des.add(key)
                    designators.append(tok)

        if not designators:
            unresolved_rows += 1
            continue

        value_texts = _collect_cells(row, col_map["value"])
        comment_texts = _collect_cells(row, col_map["comment"])
        desc_texts = _collect_cells(row, col_map["description"])
        mfr_texts = _collect_cells(row, col_map["mfr_part"])
        lcsc_texts = _collect_cells(row, col_map["lcsc_part"])
        fp_texts = _collect_cells(row, col_map["footprint"])

        lcsc_val = lcsc_texts[0] if lcsc_texts else ""
        mfr_val = mfr_texts[0] if mfr_texts else ""
        fp_val = fp_texts[0] if fp_texts else ""

        row_matched_any = False
        row_unresolved_value = False

        for raw_des in designators:
            comps = comp_by_des.get(raw_des.upper())
            if not comps:
                continue
            row_matched_any = True

            for comp in comps:
                canonical_des = comp.designator
                matched_des_set.add(canonical_des)

                # Non-destructive metadata backfill
                if lcsc_val and not comp.supplier_part.strip():
                    comp.supplier_part = lcsc_val
                    enriched_lcsc_set.add(canonical_des)
                    if not comp.attributes.get("Supplier Part", "").strip():
                        comp.attributes["Supplier Part"] = lcsc_val
                    if not comp.attributes.get("LCSC Part #", "").strip():
                        comp.attributes["LCSC Part #"] = lcsc_val
                    if not comp.attributes.get("lcsc_part", "").strip():
                        comp.attributes["lcsc_part"] = lcsc_val

                if mfr_val and not comp.manufacturer_part.strip():
                    comp.manufacturer_part = mfr_val
                    if not comp.attributes.get("Manufacturer Part", "").strip():
                        comp.attributes["Manufacturer Part"] = mfr_val

                if fp_val and not comp.footprint.strip():
                    comp.footprint = fp_val
                    if not comp.attributes.get("Footprint", "").strip():
                        comp.attributes["Footprint"] = fp_val

                # Value enrichment
                needs_value = overwrite_existing or not _has_valid_existing_value(comp)
                if not needs_value:
                    continue

                is_passive = bool(_RCL_DESIGNATOR_RE.match(canonical_des.strip()))
                if is_passive:
                    num_val = _extract_passive_value_from_row(
                        canonical_des,
                        value_texts,
                        comment_texts,
                        desc_texts,
                        mfr_texts,
                    )
                    if num_val is not None:
                        spice_val = format_spice_value(num_val)
                        comp.numeric_value = num_val
                        comp.spice_value = spice_val
                        comp.value = spice_val
                        if canonical_des not in enriched_value_set:
                            enriched_value_set.add(canonical_des)
                            enriched_values.append(canonical_des)
                    else:
                        row_unresolved_value = True
                else:
                    non_passive_val = next(
                        (
                            cand
                            for cand in (*value_texts, *comment_texts, *mfr_texts)
                            if cand.strip() and cand.strip().upper() not in _PLACEHOLDER_VALUES
                        ),
                        "",
                    )
                    if non_passive_val:
                        comp.value = non_passive_val
                        if canonical_des not in enriched_value_set:
                            enriched_value_set.add(canonical_des)
                            enriched_values.append(canonical_des)

        if not row_matched_any or row_unresolved_value:
            unresolved_rows += 1

    # Remove stale MISSING_VALUE issues for components that now have parsed values
    if enriched_value_set and enriched.issues:
        resolved_passives = {
            c.designator
            for c in enriched.components
            if c.designator in enriched_value_set and c.numeric_value is not None
        }
        if resolved_passives:
            enriched.issues = [
                iss
                for iss in enriched.issues
                if not (iss.code == "MISSING_VALUE" and iss.component in resolved_passives)
            ]

    report = BomEnrichmentReport(
        bom_path=str(path),
        matched_designators=len(matched_des_set),
        enriched_values=enriched_values,
        enriched_lcsc_parts=len(enriched_lcsc_set),
        unresolved_rows=unresolved_rows,
    )
    return enriched, report
