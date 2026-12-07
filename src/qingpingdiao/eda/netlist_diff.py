"""Netlist consistency diff between official JLCEDA Pro Ngspice exports and offline .esch2 parsing."""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from qingpingdiao.eda.eprj3_parser import (
    format_spice_value,
    is_ground_net,
    parse_engineering_value,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.eda.models import PinConnection, SchematicModel
from qingpingdiao.spice.builtin_models import lookup_builtin_model

_SYMMETRIC_TWO_PIN_PREFIXES: frozenset[str] = frozenset({"R", "C", "L"})
_SOURCE_PREFIXES: frozenset[str] = frozenset({"V", "I"})
_SUPPORTED_PREFIXES: frozenset[str] = frozenset({"R", "C", "L", "D", "Q", "M", "J", "X", "V", "I"})
_PARAM_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDUNDANT_PREFIX_RE = re.compile(r"^([A-Z])_\1([A-Z0-9_]*)$")
_X_SUBCKT_UNDERSCORE_RE = re.compile(r"^X_([A-Z][A-Z0-9_]*)$")
_XU_PREFIX_RE = re.compile(r"^X(U\d+[A-Z0-9_]*|IC\d+[A-Z0-9_]*|Q\d+[A-Z0-9_]*|M\d+[A-Z0-9_]*|D\d+[A-Z0-9_]*)$")
_ELEMENT_NAME_RE = re.compile(r"^[RCLDQMJXVI][A-Za-z0-9_.\-$]+$", re.IGNORECASE)
_PARASITIC_ELEMENT_RE = re.compile(r"^(?:R_ESR_|R_DCR_|R_PCB_|L_PCB_|C_PCB_)", re.IGNORECASE)
_PARASITIC_NODE_SUFFIXES: tuple[str, ...] = ("_ESR", "_DCR", "_PCB")


class NetlistComponent(BaseModel):
    """Normalized component entry extracted from a SPICE netlist or offline SchematicModel."""

    designator: str
    raw_designator: str
    prefix: str
    nodes: list[str] = Field(default_factory=list)
    raw_value: str = ""
    normalized_value: str = ""
    numeric_value: float | None = None


class ComponentDiffItem(BaseModel):
    """Per-component comparison outcome between official and offline netlists."""

    designator: str
    status: Literal[
        "match",
        "value_mismatch",
        "connectivity_mismatch",
        "both_mismatch",
        "only_in_official",
        "only_in_offline",
    ]
    official_value: str | None = None
    offline_value: str | None = None
    official_nodes: list[str] = Field(default_factory=list)
    offline_nodes: list[str] = Field(default_factory=list)
    notes: str = ""


class NetlistDiffReport(BaseModel):
    """Structured consistency diff report between an official Ngspice netlist and offline .esch2."""

    official_label: str = "Official Ngspice Netlist"
    offline_label: str = "Offline .esch2 Netlist"
    official_component_count: int
    offline_component_count: int
    matched_designators: list[str] = Field(default_factory=list)
    only_in_official: list[str] = Field(default_factory=list)
    only_in_offline: list[str] = Field(default_factory=list)
    exact_matches: int = 0
    value_mismatches: list[str] = Field(default_factory=list)
    connectivity_mismatches: list[str] = Field(default_factory=list)
    component_diffs: list[ComponentDiffItem] = Field(default_factory=list)
    is_consistent: bool = False
    consistency_pct: float = 0.0
    parasitics_collapsed: bool = False
    injected_parasitic_elements: list[str] = Field(default_factory=list)

    def to_markdown_table(self) -> str:
        """Render the structured diff as a Markdown summary and component comparison table."""
        status_badges = {
            "match": "PASS",
            "value_mismatch": "VALUE_DIFF",
            "connectivity_mismatch": "NET_DIFF",
            "both_mismatch": "VALUE+NET_DIFF",
            "only_in_official": "ONLY_OFFICIAL",
            "only_in_offline": "ONLY_OFFLINE",
        }
        lines = [
            f"### Netlist Consistency Diff: {self.official_label} vs {self.offline_label}",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| {self.official_label} Components | {self.official_component_count} |",
            f"| {self.offline_label} Components | {self.offline_component_count} |",
            f"| Matched Designators | {len(self.matched_designators)} |",
            f"| Exact Matches (Value + Connectivity) | {self.exact_matches} |",
            f"| Value Mismatches | {len(self.value_mismatches)} |",
            f"| Connectivity Mismatches | {len(self.connectivity_mismatches)} |",
            f"| Consistency | {self.consistency_pct:.1f}% ({'CONSISTENT' if self.is_consistent else 'DIFF'}) |",
        ]
        if self.parasitics_collapsed:
            inj_text = (
                f"{len(self.injected_parasitic_elements)} ({', '.join(self.injected_parasitic_elements)})"
                if self.injected_parasitic_elements
                else "0"
            )
            lines.append(f"| Injected Parasitics Collapsed | {inj_text} |")
        lines.extend(
            [
                "",
                "| Designator | Official Value | Offline Value | Official Nodes | Offline Nodes | Status | Notes |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in self.component_diffs:
            off_val = item.official_value if item.official_value is not None else "—"
            loc_val = item.offline_value if item.offline_value is not None else "—"
            off_nodes = ", ".join(item.official_nodes) if item.official_nodes else "—"
            loc_nodes = ", ".join(item.offline_nodes) if item.offline_nodes else "—"
            badge = status_badges.get(item.status, item.status)
            notes = item.notes or "—"
            lines.append(
                f"| `{item.designator}` | `{off_val}` | `{loc_val}` "
                f"| `{off_nodes}` | `{loc_nodes}` | **{badge}** | {notes} |"
            )
        return "\n".join(lines)


def normalize_spice_node(node: str) -> str:
    """Normalize a SPICE net/node identifier (ground aliases -> '0', uppercase otherwise)."""
    cleaned = node.strip()
    if not cleaned or is_ground_net(cleaned) or cleaned.upper() in {"EARTH", "GND_EARTH"}:
        return "0"
    return re.sub(r"[^A-Za-z0-9_]", "_", cleaned).upper()


def normalize_designator(raw_name: str) -> str:
    """Normalize a SPICE element name into a canonical schematic designator.

    Preserves meaningful designators like ``R_LOAD`` or ``C_OUT`` while stripping
    netlister-added wrappers such as ``X_U1`` -> ``U1``, ``XU1`` -> ``U1``,
    and ``D_D1`` -> ``D1``.
    """
    cleaned = raw_name.strip().upper()
    m_x = _X_SUBCKT_UNDERSCORE_RE.fullmatch(cleaned)
    if m_x:
        return m_x.group(1)
    m_dup = _REDUNDANT_PREFIX_RE.fullmatch(cleaned)
    if m_dup:
        return f"{m_dup.group(1)}{m_dup.group(2)}"
    m_xu = _XU_PREFIX_RE.fullmatch(cleaned)
    if m_xu:
        return m_xu.group(1)
    return cleaned


def normalize_component_value(raw_value: str) -> tuple[str, float | None]:
    """Normalize a component value or model token into ``(canonical_str, numeric_si_or_None)``."""
    stripped = raw_value.strip()
    if not stripped:
        return "", None
    try:
        numeric = parse_engineering_value(stripped)
        return format_spice_value(numeric), numeric
    except (ValueError, TypeError):
        return stripped.upper(), None


def _strip_inline_comment(line: str) -> str:
    """Remove trailing SPICE inline comments (``;`` or ``$ ``)."""
    if ";" in line:
        line = line.split(";", 1)[0]
    if " $" in line:
        line = line.split(" $", 1)[0]
    return line.strip()


def _join_continuation_lines(netlist_text: str) -> list[str]:
    """Join SPICE ``+`` continuation lines onto their preceding logical card."""
    logical: list[str] = []
    for raw_line in netlist_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("+") and logical:
            logical[-1] = f"{logical[-1]} {stripped[1:].strip()}"
        else:
            logical.append(stripped)
    return logical


def _parse_spice_card(tokens: list[str], *, include_sources: bool) -> NetlistComponent | None:
    """Parse a tokenized SPICE element card into a :class:`NetlistComponent`."""
    if len(tokens) < 3:
        return None
    raw_name = tokens[0]
    if not _ELEMENT_NAME_RE.fullmatch(raw_name):
        return None
    prefix = raw_name[0].upper()
    if prefix not in _SUPPORTED_PREFIXES:
        return None
    if prefix in _SOURCE_PREFIXES and not include_sources:
        return None

    # Strip trailing key=val parameter assignments (e.g. tc1=0, m=1, params:)
    core_tokens: list[str] = [raw_name]
    for tok in tokens[1:]:
        if tok.lower() == "params:":
            break
        if _PARAM_TOKEN_RE.match(tok):
            continue
        core_tokens.append(tok)

    if prefix in _SYMMETRIC_TWO_PIN_PREFIXES or prefix == "D":
        if len(core_tokens) < 4:
            return None
        nodes = [normalize_spice_node(core_tokens[1]), normalize_spice_node(core_tokens[2])]
        raw_val = core_tokens[3]
    elif prefix == "J":
        if len(core_tokens) < 5:
            return None
        nodes = [normalize_spice_node(t) for t in core_tokens[1:4]]
        raw_val = core_tokens[4]
    elif prefix == "Q":
        if len(core_tokens) < 5:
            return None
        # BJT may have 3 pins (C B E) or 4 pins (C B E S)
        if len(core_tokens) >= 6:
            nodes = [normalize_spice_node(t) for t in core_tokens[1:5]]
            raw_val = core_tokens[5]
        else:
            nodes = [normalize_spice_node(t) for t in core_tokens[1:4]]
            raw_val = core_tokens[4]
    elif prefix == "M":
        if len(core_tokens) < 6:
            return None
        nodes = [normalize_spice_node(t) for t in core_tokens[1:5]]
        raw_val = core_tokens[5]
    elif prefix == "X":
        if len(core_tokens) < 4:
            return None
        nodes = [normalize_spice_node(t) for t in core_tokens[1:-1]]
        raw_val = core_tokens[-1]
    elif prefix in _SOURCE_PREFIXES:
        if len(core_tokens) < 4:
            return None
        nodes = [normalize_spice_node(core_tokens[1]), normalize_spice_node(core_tokens[2])]
        raw_val = " ".join(core_tokens[3:])
    else:
        return None

    norm_val, num_val = normalize_component_value(raw_val)
    return NetlistComponent(
        designator=normalize_designator(raw_name),
        raw_designator=raw_name,
        prefix=prefix,
        nodes=nodes,
        raw_value=raw_val,
        normalized_value=norm_val,
        numeric_value=num_val,
    )


def parse_spice_netlist_components(
    netlist_text: str,
    *,
    include_sources: bool = False,
) -> list[NetlistComponent]:
    """Parse top-level SPICE element cards from an Ngspice netlist string."""
    components: list[NetlistComponent] = []
    in_control = False
    subckt_depth = 0

    for line in _join_continuation_lines(netlist_text):
        cleaned = _strip_inline_comment(line)
        if not cleaned or cleaned.startswith("*"):
            continue
        low = cleaned.lower()
        if low.startswith(".control"):
            in_control = True
            continue
        if low.startswith(".endc"):
            in_control = False
            continue
        if low.startswith(".subckt"):
            subckt_depth += 1
            continue
        if low.startswith(".ends"):
            subckt_depth = max(0, subckt_depth - 1)
            continue
        if in_control or subckt_depth > 0 or cleaned.startswith("."):
            continue

        tokens = cleaned.split()
        comp = _parse_spice_card(tokens, include_sources=include_sources)
        if comp is not None:
            components.append(comp)

    return components


def _order_schematic_pins(comp_pins: list[PinConnection], pin_order: tuple[str, ...] | None) -> list[str]:
    """Order schematic component pins into canonical SPICE pin order when known."""
    pins = list(comp_pins)
    if not pins:
        return []
    if pin_order:
        ordered_nodes: list[str] = []
        used_indices: set[int] = set()
        for target in pin_order:
            target_l = target.strip().lower()
            matched_idx: int | None = None
            for idx, pin in enumerate(pins):
                if idx in used_indices:
                    continue
                if (
                    str(pin.pin_name).strip().lower() == target_l
                    or str(pin.pin_number).strip().lower() == target_l
                ):
                    matched_idx = idx
                    break
            if matched_idx is not None:
                used_indices.add(matched_idx)
                ordered_nodes.append(normalize_spice_node(pins[matched_idx].spice_node))
        for idx, pin in enumerate(pins):
            if idx not in used_indices:
                ordered_nodes.append(normalize_spice_node(pin.spice_node))
        return ordered_nodes

    sorted_pins = sorted(
        pins,
        key=lambda p: (0, int(p.pin_number)) if str(p.pin_number).isdigit() else (1, str(p.pin_number)),
    )
    return [normalize_spice_node(p.spice_node) for p in sorted_pins]


def components_from_schematic_model(schematic: SchematicModel) -> list[NetlistComponent]:
    """Extract normalized :class:`NetlistComponent` entries from an offline :class:`SchematicModel`."""
    items: list[NetlistComponent] = []
    for comp in schematic.components:
        raw_val = comp.spice_value or comp.value or comp.manufacturer_part or ""
        builtin = lookup_builtin_model(raw_val) if raw_val else None
        nodes = _order_schematic_pins(comp.pins, builtin.pin_order if builtin else None)
        norm_val, num_val = normalize_component_value(raw_val)
        if num_val is None and comp.numeric_value is not None:
            num_val = float(comp.numeric_value)
            norm_val = format_spice_value(num_val)
        des_norm = normalize_designator(comp.designator)
        prefix = des_norm[0] if des_norm and des_norm[0].isalpha() else "X"
        items.append(
            NetlistComponent(
                designator=des_norm,
                raw_designator=comp.designator,
                prefix=prefix,
                nodes=nodes,
                raw_value=raw_val,
                normalized_value=norm_val,
                numeric_value=num_val,
            )
        )
    return items


def _canonicalize_model_token(token: str) -> str:
    """Normalize a SPICE model/subckt name for semantic equivalence."""
    s = re.sub(r"^[XDQMJ]_", "", token.strip().upper())
    # Normalize voltage shorthand like 3V3 -> 3.3, 1V8 -> 1.8 before stripping punctuation
    s = re.sub(r"(\d)V(\d)", r"\1\2", s)
    return re.sub(r"[^A-Z0-9]", "", s)


def _values_match(
    official: NetlistComponent,
    offline: NetlistComponent,
    *,
    rtol: float = 1e-4,
) -> bool:
    """Return True if two component values match numerically or by normalized token."""
    if official.numeric_value is not None and offline.numeric_value is not None:
        return math.isclose(official.numeric_value, offline.numeric_value, rel_tol=rtol, abs_tol=1e-18)
    off_s = official.normalized_value.strip().upper()
    loc_s = offline.normalized_value.strip().upper()
    if not off_s and not loc_s:
        return True
    if off_s == loc_s:
        return True
    off_c = _canonicalize_model_token(off_s)
    loc_c = _canonicalize_model_token(loc_s)
    if not off_c or not loc_c:
        return False
    if off_c == loc_c:
        return True
    # Allow alphabetic package/grade suffixes (e.g. LM358 vs LM358DR, 1N4148 vs 1N4148WS),
    # while rejecting numeric extensions (e.g. OP07 vs OP070) and short arbitrary substrings.
    shorter, longer = (off_c, loc_c) if len(off_c) <= len(loc_c) else (loc_c, off_c)
    if len(shorter) >= 4 and longer.startswith(shorter):
        suffix = longer[len(shorter) :]
        return bool(suffix) and suffix[0].isalpha()
    return False


def _nodes_match(official: NetlistComponent, offline: NetlistComponent) -> tuple[bool, str]:
    """Compare pin connectivity between official and offline components."""
    if official.nodes == offline.nodes:
        return True, ""
    if (
        official.prefix in _SYMMETRIC_TWO_PIN_PREFIXES
        and offline.prefix in _SYMMETRIC_TWO_PIN_PREFIXES
        and len(official.nodes) == 2
        and len(offline.nodes) == 2
        and Counter(official.nodes) == Counter(offline.nodes)
    ):
        return True, "symmetric 2-pin order swapped"
    if Counter(official.nodes) == Counter(offline.nodes):
        return False, "polarized/multi-pin order mismatch"
    return False, "node connectivity differs"


def _load_offline_components(
    offline_source: SchematicModel | str | Path,
    *,
    include_sources: bool = False,
) -> list[NetlistComponent]:
    """Load normalized offline components from a SchematicModel, project/sheet Path, or SPICE string."""
    if isinstance(offline_source, SchematicModel):
        return components_from_schematic_model(offline_source)
    if isinstance(offline_source, Path):
        if offline_source.suffix.lower() == ".esch2":
            return components_from_schematic_model(parse_esch2_sheet(offline_source))
        if offline_source.suffix.lower() == ".eprj3" or offline_source.is_dir():
            return components_from_schematic_model(parse_eprj3_project(offline_source))
        return parse_spice_netlist_components(
            offline_source.read_text(encoding="utf-8"),
            include_sources=include_sources,
        )
    return parse_spice_netlist_components(offline_source, include_sources=include_sources)


def _is_parasitic_node(node: str, upper_suffixes: tuple[str, ...]) -> bool:
    """Return True if ``node`` is an injected parasitic intermediate node (e.g. *_ESR, *_DCR, *_PCB*)."""
    up = node.upper()
    for sfx in upper_suffixes:
        if up.endswith(sfx):
            return True
        idx = up.find(sfx)
        if idx > 0:
            tail = up[idx + len(sfx) :]
            if tail and (tail[0] == "_" or tail[0].isdigit()) and re.fullmatch(r"_?[0-9A-Z_]+", tail):
                return True
    return False


def _collapse_injected_parasitics(
    comps: list[NetlistComponent],
    suffixes: tuple[str, ...] = _PARASITIC_NODE_SUFFIXES,
) -> tuple[list[NetlistComponent], list[str]]:
    """Collapse series parasitic elements (R_ESR_*, R_DCR_*, R_PCB_*, L_PCB_*) back to schematic nodes.

    Uses Union-Find so arbitrarily chained series parasitics collapse cleanly to their
    non-parasitic schematic node, and only removes parasitic elements that touch at least
    one parasitic intermediate node (never dropping normal schematic components).
    """
    upper_suffixes = tuple(s.upper() for s in suffixes)
    parent: dict[str, str] = {}
    injected: list[str] = []
    kept: list[NetlistComponent] = []

    def _find(node: str) -> str:
        root = node
        while parent.get(root, root) != root:
            root = parent[root]
        cur = node
        while parent.get(cur, cur) != root:
            nxt = parent[cur]
            parent[cur] = root
            cur = nxt
        return root

    def _union(n0: str, n1: str) -> None:
        r0 = _find(n0)
        r1 = _find(n1)
        if r0 == r1:
            return
        r0_p = _is_parasitic_node(r0, upper_suffixes)
        r1_p = _is_parasitic_node(r1, upper_suffixes)
        if r0_p and not r1_p:
            parent[r0] = r1
        elif (r1_p and not r0_p) or r0 <= r1:
            parent[r1] = r0
        else:
            parent[r0] = r1

    for c in comps:
        if (
            _PARASITIC_ELEMENT_RE.match(c.designator)
            and len(c.nodes) == 2
            and any(_is_parasitic_node(n, upper_suffixes) for n in c.nodes)
        ):
            injected.append(c.designator)
            # Series parasitics (R/L) merge their two terminals; shunt parasitic caps (C_PCB_*)
            # are removed without shorting the signal net to ground/return.
            if c.prefix in {"R", "L"}:
                _union(c.nodes[0], c.nodes[1])
            continue
        kept.append(c)

    if not parent:
        return kept, sorted(injected)

    collapsed = [
        c.model_copy(update={"nodes": [_find(n) for n in c.nodes]})
        for c in kept
    ]
    return collapsed, sorted(injected)


def compare_netlists(
    official_netlist: str,
    offline_source: SchematicModel | str | Path,
    *,
    official_label: str = "Official Ngspice Netlist",
    offline_label: str = "Offline .esch2 Netlist",
    value_rtol: float = 1e-4,
    include_sources: bool = False,
    collapse_parasitics: bool = True,
    ignore_parasitic_suffixes: tuple[str, ...] | list[str] = _PARASITIC_NODE_SUFFIXES,
) -> NetlistDiffReport:
    """Compare an Ngspice netlist against QingPingDiao's offline .esch2 netlist.

    When ``collapse_parasitics=True`` (default), series parasitic elements actively injected
    by QingPingDiao (e.g. ``R_ESR_*``, ``R_DCR_*``, ``R_PCB_*``) and their intermediate nodes
    (``*_esr``, ``*_dcr``, ``*_pcb``) are folded back to the schematic topology so topological
    equivalence is verified transparently while listing every collapsed parasitic element.
    """
    official_comps = parse_spice_netlist_components(
        official_netlist,
        include_sources=include_sources,
    )
    injected_parasitics: list[str] = []
    if collapse_parasitics:
        official_comps, injected_parasitics = _collapse_injected_parasitics(
            official_comps,
            suffixes=tuple(ignore_parasitic_suffixes),
        )
    offline_comps = _load_offline_components(
        offline_source,
        include_sources=include_sources,
    )

    off_map = {c.designator: c for c in official_comps}
    loc_map = {c.designator: c for c in offline_comps}
    all_designators = sorted(set(off_map) | set(loc_map))

    matched_designators: list[str] = []
    only_in_official: list[str] = []
    only_in_offline: list[str] = []
    value_mismatches: list[str] = []
    connectivity_mismatches: list[str] = []
    exact_matches = 0
    diffs: list[ComponentDiffItem] = []

    for des in all_designators:
        off_c = off_map.get(des)
        loc_c = loc_map.get(des)
        if off_c is not None and loc_c is None:
            only_in_official.append(des)
            diffs.append(
                ComponentDiffItem(
                    designator=des,
                    status="only_in_official",
                    official_value=off_c.normalized_value or off_c.raw_value,
                    official_nodes=off_c.nodes,
                    notes="missing in offline netlist",
                )
            )
            continue
        if loc_c is not None and off_c is None:
            only_in_offline.append(des)
            diffs.append(
                ComponentDiffItem(
                    designator=des,
                    status="only_in_offline",
                    offline_value=loc_c.normalized_value or loc_c.raw_value,
                    offline_nodes=loc_c.nodes,
                    notes="missing in official netlist",
                )
            )
            continue

        assert off_c is not None and loc_c is not None
        matched_designators.append(des)
        val_ok = _values_match(off_c, loc_c, rtol=value_rtol)
        net_ok, net_note = _nodes_match(off_c, loc_c)

        if val_ok and net_ok:
            exact_matches += 1
            status: Literal[
                "match",
                "value_mismatch",
                "connectivity_mismatch",
                "both_mismatch",
            ] = "match"
            note = net_note
        elif not val_ok and net_ok:
            value_mismatches.append(des)
            status = "value_mismatch"
            note = f"value differs ({off_c.normalized_value} vs {loc_c.normalized_value})"
        elif val_ok and not net_ok:
            connectivity_mismatches.append(des)
            status = "connectivity_mismatch"
            note = net_note
        else:
            value_mismatches.append(des)
            connectivity_mismatches.append(des)
            status = "both_mismatch"
            note = f"value & connectivity differ ({off_c.normalized_value} vs {loc_c.normalized_value})"

        diffs.append(
            ComponentDiffItem(
                designator=des,
                status=status,
                official_value=off_c.normalized_value or off_c.raw_value,
                offline_value=loc_c.normalized_value or loc_c.raw_value,
                official_nodes=off_c.nodes,
                offline_nodes=loc_c.nodes,
                notes=note,
            )
        )

    total = len(all_designators)
    consistency_pct = (100.0 * exact_matches / total) if total > 0 else 100.0
    is_consistent = (
        not only_in_official
        and not only_in_offline
        and not value_mismatches
        and not connectivity_mismatches
    )

    return NetlistDiffReport(
        official_label=official_label,
        offline_label=offline_label,
        official_component_count=len(official_comps),
        offline_component_count=len(offline_comps),
        matched_designators=matched_designators,
        only_in_official=only_in_official,
        only_in_offline=only_in_offline,
        exact_matches=exact_matches,
        value_mismatches=value_mismatches,
        connectivity_mismatches=connectivity_mismatches,
        component_diffs=diffs,
        is_consistent=is_consistent,
        consistency_pct=consistency_pct,
        parasitics_collapsed=collapse_parasitics,
        injected_parasitic_elements=injected_parasitics,
    )
