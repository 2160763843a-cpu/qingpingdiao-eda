"""ngspice netlist builder and simulation runner with convergence self-healing."""
from __future__ import annotations

import math
import random
import re
import subprocess
import tempfile
from pathlib import Path

from qingpingdiao.eda.eprj3_parser import format_spice_value, parse_engineering_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.cache import (
    SimulationCache,
    build_cache_key,
    extract_include_file_hashes,
)
from qingpingdiao.spice.convergence import (
    CONVERGENCE_STRATEGIES,
    detect_convergence_failure,
    inject_convergence_options,
)
from qingpingdiao.spice.parasitics import ParasiticConfig, emit_passive_with_parasitics
from qingpingdiao.spice.provisioner import find_ngspice
from qingpingdiao.spice.schemas import (
    BranchStress,
    ConvergenceAttempt,
    ModelResolutionReport,
    ResolvedModel,
    SimulationRequest,
    SimulationResult,
    SimulationType,
    StimulusSpec,
)

_GROUND_ALIASES = frozenset({"0", "gnd", "agnd", "dgnd", "pgnd", "vss", "gnd_earth", "earth"})
_WRDATA_FILE_RE = re.compile(r"^\s*wrdata\s+(\S+)", re.IGNORECASE | re.MULTILINE)
_CONTROL_BLOCK_RE = re.compile(r"^\s*\.control\b", re.IGNORECASE | re.MULTILINE)
_DC_CARD_RE = re.compile(
    r"^\s*\.dc\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)",
    re.IGNORECASE | re.MULTILINE,
)
_VSOURCE_LINE_RE = re.compile(
    r"^\s*(V[A-Za-z0-9_]*)\s+\S+\s+\S+(?:\s+DC)?\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?[a-zA-Z]*)",
    re.IGNORECASE | re.MULTILINE,
)
_END_LINE_RE = re.compile(r"^\s*\.end\b", re.IGNORECASE)
_AC_FREQ_TOKEN_RE = re.compile(
    r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)([A-Za-z]+)$"
)
_SPICE_FREQ_PARSE_RE = re.compile(
    r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)([A-Za-z]*)$"
)
_AC_DOT_LINE_RE = re.compile(
    r"^(\s*)(\.ac)\s+(dec|oct|lin)\s+(\S+)\s+(\S+)\s+(\S+)(.*)$",
    re.IGNORECASE,
)
_AC_CTRL_LINE_RE = re.compile(
    r"^(\s*)(\.?ac)\s+(dec|oct|lin)\s+(\S+)\s+(\S+)\s+(\S+)(.*)$",
    re.IGNORECASE,
)
_DEFAULT_RAIL_VOLTAGES: dict[str, float] = {
    "VCC": 5.0,
    "+5V": 5.0,
    "5V": 5.0,
    "5V0": 5.0,
    "VBUS": 5.0,
    "AVCC": 5.0,
    "VDD": 3.3,
    "+3V3": 3.3,
    "3V3": 3.3,
    "AVDD": 3.3,
    "VCC_3V3": 3.3,
    "+12V": 12.0,
    "12V": 12.0,
    "+24V": 24.0,
    "24V": 24.0,
    "VEE": -5.0,
    "-5V": -5.0,
    "-12V": -12.0,
    "-15V": -15.0,
}
_OP_PRINT_LINE_RE = re.compile(
    r"^\s*([a-zA-Z0-9_@#().\[\]\-]+)\s*=\s*([+-]?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)\s*$"
)
_PASSIVE_PREFIXES = frozenset({"R", "C", "L"})
_NON_PASSIVE_PREFIXES = frozenset({"CN", "CON", "CONN", "LED", "LD", "RL", "RY", "RT", "RN"})
_CONNECTOR_PREFIXES = frozenset({"CN", "CON", "CONN"})
_DESIGNATOR_ALPHA_RE = re.compile(r"^([A-Za-z]+)")
_LED_PART_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:NCD\d{4}[A-Z0-9]*|WS281\d[A-Z0-9]*|SK6812[A-Z0-9]*|APA102[A-Z0-9]*|[A-Z0-9]*LED[A-Z0-9]*)",
    re.IGNORECASE,
)
_OPAMP_ROLE_ALIASES: dict[str, frozenset[str]] = {
    "inp": frozenset({"IN+", "INP", "+IN", "VP", "+"}),
    "inn": frozenset({"IN-", "INN", "-IN", "VN", "-"}),
    "vcc": frozenset({"VCC", "VDD", "V+", "VCC+", "VS+", "VPOS"}),
    "vee": frozenset({"VEE", "VSS", "V-", "VCC-", "VS-", "VNEG", "GND"}),
    "out": frozenset({"OUT", "VOUT", "VO"}),
}
_DUAL_OPAMP_8PIN_CHANNELS: tuple[tuple[str, str, str, str], ...] = (
    ("A", "1", "2", "3"),
    ("B", "7", "6", "5"),
)
_DUAL_OPAMP_8PIN_RAILS: tuple[str, str] = ("8", "4")
_QUAD_OPAMP_14PIN_CHANNELS: tuple[tuple[str, str, str, str], ...] = (
    ("A", "1", "2", "3"),
    ("B", "7", "6", "5"),
    ("C", "8", "9", "10"),
    ("D", "14", "13", "12"),
)
_QUAD_OPAMP_14PIN_RAILS: tuple[str, str] = ("4", "11")
_SINGLE_OPAMP_8PIN_MAP: dict[str, str] = {
    "out": "6",
    "inn": "2",
    "inp": "3",
    "vee": "4",
    "vcc": "7",
}
_SINGLE_8PIN_OPAMP_PREFIXES: tuple[str, ...] = (
    "OP07",
    "OP27",
    "OP37",
    "LM741",
    "UA741",
    "TL071",
    "TL081",
    "NE5534",
    "OPA134",
    "AD797",
    "LF356",
    "LF411",
    "LM318",
)
_DUAL_8PIN_OPAMP_HINTS: tuple[str, ...] = (
    "LM358",
    "LM258",
    "LMV358",
    "TL072",
    "TL082",
    "NE5532",
    "OPA2134",
    "OPA2376",
    "OPA2",
    "MCP6002",
    "TLV2372",
    "RS622",
    "SGM8552",
    "TP5552",
    "AD822",
    "DUAL",
)
_SOT23_5_STD_MAP: dict[str, str] = {
    "out": "1",
    "vee": "2",
    "inp": "3",
    "inn": "4",
    "vcc": "5",
}
_SOT23_5_LMV321_MAP: dict[str, str] = {
    "inp": "1",
    "vee": "2",
    "inn": "3",
    "out": "4",
    "vcc": "5",
}
_SOT23_5_LMV321_PREFIXES: tuple[str, ...] = ("LMV321", "LM321")
_SOT23_5_STD_PREFIXES: tuple[str, ...] = (
    "OPA197",
    "OPA333",
    "OPA376",
    "TLV9001",
    "MCP6001",
    "SGM8551",
    "RS8551",
    "TP5551",
    "AD8605",
    "TSV911",
)
_DEFAULT_WRDATA_FILE = "qpd_sim_out.txt"
_ADAPTIVE_OPTIONS_LINE = (
    ".options gmin=1e-10 abstol=1e-10 reltol=0.005 gminsteps=20 srcsteps=20"
)
_SINGULAR_MATRIX_RE = re.compile(
    r"singular\s+matrix|matrix\s+is\s+nearly\s+singular|check\s+nodes?|no\s+dc\s+path|floating",
    re.IGNORECASE,
)


def _extract_top_level_nodes(netlist: str) -> list[str]:
    """Extract unique non-ground top-level circuit node names from a SPICE netlist."""
    nodes: list[str] = []
    seen: set[str] = set()
    in_control = False
    in_subckt = False

    for line in netlist.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        low = stripped.lower()
        if low.startswith(".control"):
            in_control = True
            continue
        if low.startswith(".endc"):
            in_control = False
            continue
        if low.startswith(".subckt"):
            in_subckt = True
            continue
        if low.startswith(".ends"):
            in_subckt = False
            continue
        if in_control or in_subckt or stripped.startswith((".", "+")):
            continue

        # Strip inline SPICE comment
        code_part = re.split(r"[;$]", stripped, maxsplit=1)[0].strip()
        tokens = code_part.split()
        if len(tokens) < 3:
            continue
        prefix = tokens[0][0].upper()
        cand_nodes: list[str] = []
        if prefix in ("R", "C", "L", "D", "V", "I", "B"):
            cand_nodes = tokens[1:3]
        elif prefix in ("Q", "J"):
            cand_nodes = tokens[1:4]
        elif prefix in ("M", "E", "G"):
            cand_nodes = tokens[1:5]
        elif prefix == "X":
            # Exclude trailing subckt name and key=val parameter tokens
            raw_args = [tok for tok in tokens[1:] if "=" not in tok]
            if len(raw_args) >= 2:
                cand_nodes = raw_args[:-1]

        for node in cand_nodes:
            norm = node.strip()
            if not norm or norm == "0" or "=" in norm:
                continue
            key = norm.lower()
            if key not in seen:
                seen.add(key)
                nodes.append(norm)

    return nodes


def _inject_adaptive_convergence(
    netlist: str,
    *,
    add_dc_shunt: bool = False,
    shunt_resistance: str = "1G",
) -> str:
    """Inject adaptive convergence `.options` and optional 1G DC node-to-ground shunts."""
    lines = netlist.splitlines()
    insert_idx: int | None = None
    for idx, line in enumerate(lines):
        if _CONTROL_BLOCK_RE.match(line):
            insert_idx = idx
            break
    if insert_idx is None:
        for idx, line in enumerate(lines):
            if _END_LINE_RE.match(line):
                insert_idx = idx
                break

    injected: list[str] = [
        "* [QingPingDiao adaptive convergence retry]",
        _ADAPTIVE_OPTIONS_LINE,
    ]
    if add_dc_shunt:
        top_nodes = _extract_top_level_nodes(netlist)
        if top_nodes:
            injected.append(f"* [QingPingDiao DC {shunt_resistance} node-to-ground shunt fallback]")
            for idx_n, node in enumerate(top_nodes, 1):
                injected.append(f"R_QPD_SHUNT_{idx_n} {node} 0 {shunt_resistance}")

    if insert_idx is not None:
        lines = lines[:insert_idx] + injected + lines[insert_idx:]
    else:
        lines.extend(injected)

    trailing_newline = "\n" if netlist.endswith("\n") else ""
    return "\n".join(lines) + trailing_newline


def _sanitize_node(node: str) -> str:
    """Normalize a net/node name into a valid ngspice node identifier without collapsing +/- rails."""
    cleaned = node.strip()
    if not cleaned or cleaned.lower() in _GROUND_ALIASES:
        return "0"
    cleaned = cleaned.replace("+", "_P").replace("-", "_N")
    sanitized = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    sanitized = re.sub(r"_+", "_", sanitized).strip("_")
    return sanitized or "0"


from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES as _DNP_VALUES

_SKIPPED_UNPARSED_RE = re.compile(r"^\*\s*SKIPPED UNPARSED passive\s+(.+)$", re.MULTILINE)


def _is_dnp_value(raw: str) -> bool:
    return raw.strip().upper() in _DNP_VALUES


def _normalize_override_value(raw: str) -> str:
    """Convert an engineering value string like '100nF' or '1.6k' to a SPICE token."""
    stripped = raw.strip()
    if not stripped or _is_dnp_value(stripped):
        return ""
    try:
        parsed = parse_engineering_value(stripped)
        if parsed is not None:
            return format_spice_value(parsed)
    except ValueError:
        pass
    # Handle potentiometer taper codes like B50K, A10K, B100K
    m_pot = re.search(r"\b[AB](\d+(?:\.\d+)?[kKmM]?)\b", stripped)
    if m_pot:
        try:
            return format_spice_value(parse_engineering_value(m_pot.group(1)))
        except ValueError:
            pass
    return ""


def _designator_alpha_prefix(designator: str) -> str:
    """Return the uppercase leading alphabetic prefix of a component designator."""
    match = _DESIGNATOR_ALPHA_RE.match(designator.strip())
    return match.group(1).upper() if match else ""


def _infer_prefix(designator: str, resolved: ResolvedModel | None) -> str:
    """Determine the SPICE instance prefix letter for a component."""
    if resolved and resolved.spice_prefix:
        return resolved.spice_prefix.strip().upper()[0]
    for ch in designator.strip():
        if ch.isalpha():
            return ch.upper()
    return "X"


def _order_component_pins(
    comp: SchematicComponent,
    resolved: ResolvedModel | None,
) -> list[str]:
    """Return ordered SPICE node names for a component's pins."""
    pins = list(comp.pins)
    if not pins:
        return []

    if resolved and resolved.pin_order:
        ordered_nodes: list[str] = []
        used_indices: set[int] = set()
        for target in resolved.pin_order:
            target_l = target.strip().lower()
            matched_idx: int | None = None
            for idx, pin in enumerate(pins):
                if idx in used_indices:
                    continue
                if pin.pin_name.strip().lower() == target_l or pin.pin_number.strip().lower() == target_l:
                    matched_idx = idx
                    break
            if matched_idx is not None:
                used_indices.add(matched_idx)
                ordered_nodes.append(_sanitize_node(pins[matched_idx].spice_node))
        # Append any remaining pins not explicitly listed
        for idx, pin in enumerate(pins):
            if idx not in used_indices:
                ordered_nodes.append(_sanitize_node(pin.spice_node))
        return ordered_nodes

    def _pin_sort_key(pin_obj: object) -> tuple[int, int | str]:
        num = getattr(pin_obj, "pin_number", "")
        if str(num).isdigit():
            return (0, int(num))
        return (1, str(num))

    pins.sort(key=_pin_sort_key)
    return [_sanitize_node(p.spice_node) for p in pins]


def _merge_parallel_dc_ac_stimuli(stimuli: list[StimulusSpec]) -> list[StimulusSpec]:
    """Merge parallel DC + AC voltage sources on the same (pos, neg) nodes.

    LLMs frequently emit two separate stimuli on ``VIN`` (one DC bias source and one
    AC excitation source); in SPICE two parallel ideal voltage sources short out the AC
    signal. Merging them into one ``DC <v> AC <mag>`` source prevents that trap.
    """
    merged: list[StimulusSpec] = []
    by_nodes: dict[tuple[str, str], int] = {}
    for spec in stimuli:
        if spec.kind not in ("dc", "ac"):
            merged.append(spec)
            continue
        key = (_sanitize_node(spec.node_pos), _sanitize_node(spec.node_neg))
        if key not in by_nodes:
            by_nodes[key] = len(merged)
            merged.append(spec)
            continue
        existing = merged[by_nodes[key]]
        if {existing.kind, spec.kind} == {"dc", "ac"}:
            dc_spec = existing if existing.kind == "dc" else spec
            ac_spec = spec if spec.kind == "ac" else existing
            dc_p = {k.lower(): v for k, v in dc_spec.params.items()}
            ac_p = dict(ac_spec.params)
            if "dc" not in {k.lower() for k in ac_p}:
                dc_val = dc_p.get(
                    "dc",
                    dc_p.get("value", dc_p.get("v", dc_p.get("voltage", dc_p.get("v_dc", 0.0)))),
                )
                ac_p["dc"] = dc_val
            merged[by_nodes[key]] = ac_spec.model_copy(update={"params": ac_p})
        else:
            merged.append(spec)
    return merged


def _is_non_inductor_led(comp: SchematicComponent) -> bool:
    """Return True if a component labeled ``L*`` is clearly an LED indicator, not an inductor."""
    candidates = (
        comp.value,
        comp.manufacturer_part,
        comp.footprint,
        comp.attributes.get("Manufacturer Part", ""),
        comp.attributes.get("device_title", ""),
        comp.attributes.get("Name", ""),
    )
    for text in candidates:
        if text and _LED_PART_RE.search(text):
            return True
    tags = comp.attributes.get("tags", "")
    return bool(tags and ("发光二极管" in tags or "LED" in tags.upper()))


def _opamp_canonical_role(label: str) -> str | None:
    """Map a semantic op-amp pin label (e.g. ``IN+``, ``V-``, ``OUT``) to its canonical role."""
    norm = label.strip().upper()
    if not norm:
        return None
    for role, aliases in _OPAMP_ROLE_ALIASES.items():
        if norm in aliases:
            return role
    return None


def _expand_opamp_subckt_instances(
    comp: SchematicComponent,
    rm: ResolvedModel,
    inst_name: str,
    des_clean: str,
) -> list[str] | None:
    """Map 5-pin semantic op-amp subcircuits onto 5/8/14-pin numeric/multi-channel packages.

    Returns emitted SPICE lines (including any needed 1G NC shunts) when the component's
    op-amp macro is a 5-pin single-channel semantic subcircuit (``IN+``, ``IN-``, ``VCC``,
    ``VEE``, ``OUT``), or ``None`` to fall back to standard port ordering (e.g. native
    8-pin ``X_NE5532_DUAL``, 14-pin ``X_QUAD_OPAMP14``, or numeric 5-pin SOT-23-5 macros).
    """
    if rm.part_type != "opamp" or ".subckt" not in rm.subckt_or_model_card.lower():
        return None
    if len(rm.pin_order) != 5:
        return None

    role_order: list[str] = []
    for port in rm.pin_order:
        role = _opamp_canonical_role(port)
        if role is None or role in role_order:
            return None
        role_order.append(role)
    if set(role_order) != {"inp", "inn", "vcc", "vee", "out"}:
        return None

    # 1. If the component's own pin names explicitly denote a single-channel semantic op-amp
    # (e.g., IN+/IN-/VCC/VEE/OUT or +/-/V+/GND/OUT on <=5 pins), map directly by semantic name.
    named_roles: dict[str, str] = {}
    for pin in comp.pins:
        role = _opamp_canonical_role(pin.pin_name)
        if role is not None and role not in named_roles:
            named_roles[role] = _sanitize_node(pin.spice_node or pin.net_name)

    emitted_nc: set[str] = set()
    nc_lines: list[str] = []

    def _nc_node(tag: str) -> str:
        nc_n = f"NC_{des_clean}_{tag}"
        if nc_n not in emitted_nc:
            emitted_nc.add(nc_n)
            nc_lines.append(f"R_NC_{nc_n} {nc_n} 0 1G")
        return nc_n

    if len(comp.pins) <= 5 and len(named_roles) >= 3:
        ordered = [named_roles.get(role) or _nc_node(role.upper()) for role in role_order]
        return [*nc_lines, f"{inst_name} {' '.join(ordered)} {rm.model_name}"]

    # 2. Numeric / multi-channel pin mapping (typical of .epro2 PCB-mode or multi-unit symbols)
    pin_map: dict[str, str] = {}
    raw_net_by_pin: dict[str, str] = {}
    for pin in comp.pins:
        pnum = pin.pin_number.strip()
        if pnum and pnum not in pin_map:
            pin_map[pnum] = _sanitize_node(pin.spice_node or pin.net_name)
            raw_net_by_pin[pnum] = (pin.net_name or pin.spice_node or "").strip()

    int_pins = [int(k) for k in pin_map if k.isdigit()]
    if not int_pins:
        return None

    max_pin = max(int_pins)
    part_text = f"{comp.value} {comp.manufacturer_part} {comp.footprint}".upper()

    def _emit_channels(
        channels: tuple[tuple[str, str, str, str], ...],
        vcc_pin: str,
        vee_pin: str,
    ) -> list[str]:
        vcc_node = pin_map.get(vcc_pin) or _nc_node("VCC")
        vee_node = pin_map.get(vee_pin) or _nc_node("VEE")
        inst_lines: list[str] = []

        for ch_suffix, out_p, inn_p, inp_p in channels:
            if out_p not in pin_map or (inp_p not in pin_map and inn_p not in pin_map):
                continue
            ch_map = {
                "out": pin_map[out_p],
                "inn": pin_map.get(inn_p) or _nc_node(f"{ch_suffix}_INN"),
                "inp": pin_map.get(inp_p) or _nc_node(f"{ch_suffix}_INP"),
                "vcc": vcc_node,
                "vee": vee_node,
            }
            ordered_ch = [ch_map[role] for role in role_order]
            inst_lines.append(f"{inst_name}_{ch_suffix} {' '.join(ordered_ch)} {rm.model_name}")

        if not inst_lines:
            ch_suffix, out_p, inn_p, inp_p = channels[0]
            ch_map = {
                "out": pin_map.get(out_p) or _nc_node(f"{ch_suffix}_OUT"),
                "inn": pin_map.get(inn_p) or _nc_node(f"{ch_suffix}_INN"),
                "inp": pin_map.get(inp_p) or _nc_node(f"{ch_suffix}_INP"),
                "vcc": vcc_node,
                "vee": vee_node,
            }
            ordered_ch = [ch_map[role] for role in role_order]
            inst_lines.append(f"{inst_name}_{ch_suffix} {' '.join(ordered_ch)} {rm.model_name}")

        return [*nc_lines, *inst_lines]

    # 2A. 14-pin quad op-amp (e.g. LM324, TL074, LMV324, RS624, TLV2374)
    if 10 <= max_pin <= 14 or any(p in pin_map for p in ("11", "12", "13", "14")):
        vcc_p, vee_p = _QUAD_OPAMP_14PIN_RAILS
        return _emit_channels(_QUAD_OPAMP_14PIN_CHANNELS, vcc_p, vee_p)

    # 2B. 8-pin op-amp (distinguish standard 8-pin single vs standard 8-pin dual)
    if 6 <= max_pin <= 9:
        has_single_prefix = any(tok in part_text for tok in _SINGLE_8PIN_OPAMP_PREFIXES)
        has_dual_hint = any(tok in part_text for tok in _DUAL_8PIN_OPAMP_HINTS)
        looks_single_wired = (
            not has_dual_hint
            and "8" not in pin_map
            and "7" in pin_map
            and "6" in pin_map
            and "1" not in pin_map
        )
        if has_single_prefix or looks_single_wired:
            ch_map = {
                role: pin_map.get(pnum) or _nc_node(role.upper())
                for role, pnum in _SINGLE_OPAMP_8PIN_MAP.items()
            }
            ordered_single = [ch_map[role] for role in role_order]
            return [*nc_lines, f"{inst_name} {' '.join(ordered_single)} {rm.model_name}"]

        vcc_p, vee_p = _DUAL_OPAMP_8PIN_RAILS
        return _emit_channels(_DUAL_OPAMP_8PIN_CHANNELS, vcc_p, vee_p)

    # 2C. 5-pin SOT-23-5 single op-amp (only when SOT-23-5 package/part/rail evidence exists,
    # preserving synthetic SPICE-order 1..5 test schematics such as 1=IN+,2=IN-,3=VCC,4=VEE,5=OUT)
    if max_pin == 5 and set(pin_map.keys()).issubset({"1", "2", "3", "4", "5"}) and len(pin_map) >= 4:
        is_lmv321 = any(tok in part_text for tok in _SOT23_5_LMV321_PREFIXES)
        is_std_sot23_5 = any(tok in part_text for tok in _SOT23_5_STD_PREFIXES)
        has_sot23_5_fp = any(
            tok in comp.footprint.upper()
            for tok in ("SOT-23-5", "SOT23-5", "SC-70-5", "SC70-5", "SOT-353", "DBV", "DCK")
        )
        raw2 = raw_net_by_pin.get("2", "").upper()
        raw5 = raw_net_by_pin.get("5", "").upper()
        pin2_is_vee = pin_map.get("2") == "0" or any(k in raw2 for k in ("GND", "VEE", "VSS", "V-", "-"))
        pin5_is_vcc = pin_map.get("5", "0") != "0" and any(
            k in raw5 for k in ("VCC", "VDD", "V+", "3V3", "5V", "12V", "AVCC", "DVCC", "PWR")
        )
        pin4_is_gnd = pin_map.get("4") == "0"

        selected_map: dict[str, str] | None = None
        if is_lmv321:
            selected_map = _SOT23_5_LMV321_MAP
        elif is_std_sot23_5 or has_sot23_5_fp or (pin2_is_vee and pin5_is_vcc and not pin4_is_gnd):
            selected_map = _SOT23_5_STD_MAP

        if selected_map is not None:
            ch_map = {
                role: pin_map.get(pnum) or _nc_node(role.upper())
                for role, pnum in selected_map.items()
            }
            ordered_sot = [ch_map[role] for role in role_order]
            return [*nc_lines, f"{inst_name} {' '.join(ordered_sot)} {rm.model_name}"]

    return None


def _sanitize_stimulus_name(raw_name: str, *, is_current: bool = False) -> str:
    """Normalize a stimulus name into a valid ngspice V/I instance name preserving +/- polarity."""
    cleaned = raw_name.strip().replace("+", "_P").replace("-", "_N")
    sanitized = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    sanitized = re.sub(r"_+", "_", sanitized).strip("_")
    if not sanitized:
        return "ILOAD" if is_current else "VIN"
    prefix = "I" if is_current else "V"
    if sanitized[0].upper() == prefix:
        return sanitized
    return f"{prefix}_{sanitized}"


def _extract_stimulus_dc_value(spec: StimulusSpec) -> float | None:
    """Return numeric DC voltage for a pure-DC voltage stimulus, or None if not pure DC."""
    if spec.kind != "dc":
        return None
    params = {k.lower(): v for k, v in spec.params.items()}
    if any(k in params for k in ("ac", "mag", "ac_mag")):
        return None
    dc_raw = params.get(
        "dc",
        params.get(
            "value",
            params.get(
                "v",
                params.get(
                    "voltage",
                    params.get("v_dc", params.get("dc_voltage", params.get("amplitude"))),
                ),
            ),
        ),
    )
    if dc_raw is None:
        numeric_vals = [
            v
            for k, v in params.items()
            if k not in ("ac", "mag", "ac_mag", "phase") and isinstance(v, (int, float))
        ]
        dc_raw = numeric_vals[0] if len(numeric_vals) == 1 else 0.0
    return _parse_float_param(dc_raw)


def _prepare_stimulus_cards(
    stimuli: list[StimulusSpec],
) -> tuple[list[str], list[tuple[StimulusSpec, str]]]:
    """Emit deduplicated SPICE stimulus cards and return ``(lines, emitted_specs_with_names)``."""
    lines: list[str] = []
    emitted: list[tuple[StimulusSpec, str]] = []
    used_v_names: set[str] = set()
    seen_dc_by_nodes: dict[tuple[str, str], float] = {}

    for spec in stimuli:
        pos = _sanitize_node(spec.node_pos)
        neg = _sanitize_node(spec.node_neg)
        dc_val = _extract_stimulus_dc_value(spec)
        if dc_val is not None:
            node_key = (pos.lower(), neg.lower())
            prev_dc = seen_dc_by_nodes.get(node_key)
            if prev_dc is not None and abs(prev_dc - dc_val) <= 1e-9:
                lines.append(
                    f"* SKIPPED duplicate DC stimulus {spec.name} on ({pos}, {neg}) = {dc_val:g}V"
                )
                continue
            seen_dc_by_nodes[node_key] = dc_val

        is_current = spec.kind == "load_step"
        base_inst = _sanitize_stimulus_name(spec.name, is_current=is_current)
        inst = base_inst
        suffix = 2
        while inst.upper() in used_v_names:
            inst = f"{base_inst}_{suffix}"
            suffix += 1
        used_v_names.add(inst.upper())

        lines.append(_format_stimulus_line(spec, inst_name=inst))
        emitted.append((spec, inst))

    return lines, emitted


def _format_stimulus_line(spec: StimulusSpec, *, inst_name: str | None = None) -> str:
    """Format a :class:`StimulusSpec` into a SPICE independent source card."""
    pos = _sanitize_node(spec.node_pos)
    neg = _sanitize_node(spec.node_neg)
    params = {k.lower(): v for k, v in spec.params.items()}

    is_current = spec.kind == "load_step"
    inst = inst_name or _sanitize_stimulus_name(spec.name, is_current=is_current)

    if spec.kind == "dc":
        dc_val = params.get(
            "dc",
            params.get(
                "value",
                params.get(
                    "v",
                    params.get(
                        "voltage",
                        params.get("v_dc", params.get("dc_voltage", params.get("amplitude"))),
                    ),
                ),
            ),
        )
        if dc_val is None:
            numeric_vals = [v for k, v in params.items() if k not in ("ac", "mag", "ac_mag", "phase") and isinstance(v, (int, float))]
            dc_val = numeric_vals[0] if len(numeric_vals) == 1 else 0.0
        line = f"{inst} {pos} {neg} DC {dc_val}"
        ac_extra = params.get("ac", params.get("mag", params.get("ac_mag")))
        if ac_extra is not None:
            line += f" AC {ac_extra}"
        return line

    if spec.kind == "ac":
        dc_val = params.get(
            "dc",
            params.get(
                "v_dc",
                params.get(
                    "vdc",
                    params.get(
                        "dc_value",
                        params.get("dc_voltage", params.get("dc_offset", params.get("offset", params.get("bias", 0.0)))),
                    ),
                ),
            ),
        )
        ac_mag = params.get(
            "mag",
            params.get(
                "ac",
                params.get(
                    "ac_mag",
                    params.get("amplitude", params.get("amp", params.get("v_ac", params.get("value", 1.0)))),
                ),
            ),
        )
        ac_phase = params.get("phase", 0.0)
        return f"{inst} {pos} {neg} DC {dc_val} AC {ac_mag} {ac_phase}"

    if spec.kind == "pulse":
        v1 = params.get("v1", params.get("v_low", params.get("low", 0.0)))
        v2 = params.get("v2", params.get("v_high", params.get("high", params.get("amplitude", 3.3))))
        td = params.get("td", params.get("delay", 0))
        tr = params.get("tr", params.get("rise", "1n"))
        tf = params.get("tf", params.get("fall", "1n"))
        per = params.get("per", params.get("period"))
        pw = params.get("pw", params.get("width", params.get("pulse_width")))

        if per is None and "freq" in params:
            freq_val = parse_engineering_value(str(params["freq"]))
            if freq_val and freq_val > 0:
                per = format_spice_value(1.0 / freq_val)
        if pw is None and per is not None and "duty" in params:
            per_val = parse_engineering_value(str(per))
            duty_val = float(params["duty"])
            if per_val and per_val > 0:
                pw = format_spice_value(per_val * duty_val)

        if pw is None:
            pw = "1m"
        if per is None:
            per = "2m"
        r_out_raw = params.get("r_out_ohm", params.get("r_out", 0.0))
        r_out_val = _parse_float_param(r_out_raw) or 0.0
        if r_out_val > 0.0:
            int_node = f"{inst}_INT"
            r_val_str = format_spice_value(r_out_val)
            return (
                f"{inst} {int_node} {neg} PULSE({v1} {v2} {td} {tr} {tf} {pw} {per})\n"
                f"R_OUT_{inst} {int_node} {pos} {r_val_str}"
            )
        return f"{inst} {pos} {neg} PULSE({v1} {v2} {td} {tr} {tf} {pw} {per})"

    if spec.kind == "pwl":
        if "points" in params:
            pts = str(params["points"]).strip()
            return f"{inst} {pos} {neg} PWL({pts})"
        # Collect ordered t0/v0, t1/v1 pairs if provided
        pairs: list[str] = []
        idx = 0
        while f"t{idx}" in params and f"v{idx}" in params:
            pairs.append(f"{params[f't{idx}']} {params[f'v{idx}']}")
            idx += 1
        pts_str = " ".join(pairs) if pairs else "0 0 1m 3.3"
        return f"{inst} {pos} {neg} PWL({pts_str})"

    if spec.kind == "sine":
        vo = params.get("vo", params.get("offset", 0.0))
        va = params.get("va", params.get("amplitude", 1.0))
        freq = params.get("freq", "1k")
        td = params.get("td", params.get("delay", 0))
        theta = params.get("theta", params.get("damping", 0))
        return f"{inst} {pos} {neg} SIN({vo} {va} {freq} {td} {theta})"

    if spec.kind == "load_step":
        i1 = params.get("i1", params.get("i_low", params.get("i_init", 0.0)))
        i2 = params.get("i2", params.get("i_high", params.get("i_step", 0.5)))
        td = params.get("td", params.get("delay", "1m"))
        tr = params.get("tr", params.get("rise", "1u"))
        tf = params.get("tf", params.get("fall", "1u"))
        pw = params.get("pw", params.get("width", "10m"))
        per = params.get("per", params.get("period", "20m"))
        return f"{inst} {pos} {neg} PULSE({i1} {i2} {td} {tr} {tf} {pw} {per})"

    raise ValueError(f"Unsupported stimulus kind: {spec.kind}")


def _infer_base_sim_type(request: SimulationRequest) -> SimulationType:
    """Determine the underlying SPICE analysis for temp_sweep / monte_carlo runs."""
    if request.sim_type not in ("temp_sweep", "monte_carlo"):
        return request.sim_type
    kinds = {s.kind for s in request.stimuli}
    if "ac" in kinds:
        return "ac"
    if kinds & {"pulse", "pwl", "sine", "load_step"}:
        return "tran"
    return "op"


def _parse_wrdata_file(
    path: Path,
    *,
    is_ac: bool,
) -> tuple[str, list[float], dict[str, list[float]]]:
    """Parse an ngspice ``wrdata`` ASCII table (with ``wr_vecnames`` & ``wr_singlescale``)."""
    if not path.is_file():
        return "", [], {}

    raw_lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if len(raw_lines) < 2:
        return "", [], {}

    headers = raw_lines[0].split()
    num_cols = len(headers)
    columns: list[list[float]] = [[] for _ in range(num_cols)]

    for line in raw_lines[1:]:
        parts = line.split()
        if len(parts) < num_cols:
            continue
        try:
            row_vals = [float(parts[i]) for i in range(num_cols)]
        except ValueError:
            continue
        for i, val in enumerate(row_vals):
            columns[i].append(val)

    if not columns or not columns[0]:
        return "", [], {}

    x_name = headers[0].lower()
    x_values = columns[0]
    waveforms: dict[str, list[float]] = {}

    idx = 1
    while idx < num_cols:
        raw_name = headers[idx]
        name = raw_name.lower()
        # Skip duplicate scale vector emitted by `wrdata <file> all`
        if name == x_name and idx + 1 <= num_cols and not is_ac:
            idx += 1
            continue

        # In AC analysis ngspice writes (real, imag) as two consecutive columns with the same header
        if is_ac and idx + 1 < num_cols and headers[idx + 1].lower() == name:
            re_col = columns[idx]
            im_col = columns[idx + 1]
            mag_db: list[float] = []
            phase_deg: list[float] = []
            for re_v, im_v in zip(re_col, im_col):
                mag = math.hypot(re_v, im_v)
                mag_db.append(20.0 * math.log10(max(mag, 1e-30)))
                phase_deg.append(math.degrees(math.atan2(im_v, re_v)))
            waveforms[f"{name}_mag_db"] = mag_db
            waveforms[f"{name}_phase_deg"] = phase_deg
            idx += 2
            continue

        waveforms[name] = columns[idx]
        idx += 1

    return x_name, x_values, waveforms


def _parse_op_output(stdout: str) -> tuple[dict[str, float], dict[str, float]]:
    """Parse ``print all`` output from ngspice ``.op`` into node voltages and branch currents."""
    op_voltages: dict[str, float] = {}
    branch_currents: dict[str, float] = {}

    for line in stdout.splitlines():
        match = _OP_PRINT_LINE_RE.match(line)
        if not match:
            continue
        key = match.group(1).strip().lower()
        val = float(match.group(2))
        if key.endswith("#branch"):
            branch_currents[key[:-7]] = val
        elif key.startswith("@"):
            continue
        else:
            # Strip optional v(...) wrapper
            if key.startswith("v(") and key.endswith(")"):
                key = key[2:-1]
            op_voltages[key] = val

    return op_voltages, branch_currents


def _extract_resistors_and_sources(netlist: str) -> tuple[list[tuple[str, str, str, float]], list[tuple[str, str, str]]]:
    """Extract passive resistors ``(des, n1, n2, ohms)`` and voltage sources ``(des, n1, n2)``."""
    resistors: list[tuple[str, str, str, float]] = []
    vsources: list[tuple[str, str, str]] = []
    in_control = False

    for line in netlist.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        low = stripped.lower()
        if low.startswith(".control"):
            in_control = True
            continue
        if low.startswith(".endc"):
            in_control = False
            continue
        if in_control or stripped.startswith("."):
            continue

        tokens = stripped.split()
        if len(tokens) >= 4 and tokens[0][0].upper() == "R":
            if tokens[0].upper().startswith("R_QPD_SHUNT_"):
                continue
            ohms = parse_engineering_value(tokens[3])
            if ohms is not None and ohms > 0:
                resistors.append((tokens[0], tokens[1].lower(), tokens[2].lower(), ohms))
        elif len(tokens) >= 3 and tokens[0][0].upper() == "V":
            vsources.append((tokens[0], tokens[1].lower(), tokens[2].lower()))

    return resistors, vsources


def _lookup_node_series(
    node: str,
    waveforms: dict[str, list[float]],
    op_voltages: dict[str, float],
    n_points: int,
) -> list[float] | None:
    """Resolve a node's voltage series from waveforms or op_voltages."""
    if node == "0":
        return [0.0] * max(n_points, 1)

    low_map = {k.lower(): v for k, v in waveforms.items()}
    for key in (f"v({node})", node):
        series = low_map.get(key)
        if series:
            return series

    if node in op_voltages:
        return [op_voltages[node]]
    return None


def _compute_branch_stresses(
    netlist: str,
    waveforms: dict[str, list[float]],
    op_voltages: dict[str, float],
    op_branch_currents: dict[str, float],
) -> list[BranchStress]:
    """Compute electrical stress metrics for resistors and voltage sources."""
    resistors, vsources = _extract_resistors_and_sources(netlist)
    stresses: list[BranchStress] = []
    n_pts = max((len(v) for v in waveforms.values()), default=0)

    for des, n1, n2, ohms in resistors:
        v1 = _lookup_node_series(n1, waveforms, op_voltages, n_pts)
        v2 = _lookup_node_series(n2, waveforms, op_voltages, n_pts)
        if v1 is None or v2 is None:
            continue
        count = min(len(v1), len(v2))
        if count == 0:
            continue
        v_diffs = [v1[i] - v2[i] for i in range(count)]
        peak_v = max(abs(v) for v in v_diffs)
        i_series = [v / ohms for v in v_diffs]
        rms_i = math.sqrt(sum(cur * cur for cur in i_series) / count)
        avg_p = sum((v * v) / ohms for v in v_diffs) / count
        stresses.append(
            BranchStress(
                designator=des,
                peak_voltage_v=round(peak_v, 9),
                rms_current_a=round(rms_i, 9),
                power_w=round(avg_p, 9),
            )
        )

    low_wave = {k.lower(): v for k, v in waveforms.items()}
    for des, n1, n2 in vsources:
        des_low = des.lower()
        cur_series: list[float] | None = None
        branch_key = f"{des_low}#branch"
        if low_wave.get(branch_key):
            cur_series = low_wave[branch_key]
        elif des_low in op_branch_currents:
            cur_series = [op_branch_currents[des_low]]

        if cur_series is None:
            continue

        v1 = _lookup_node_series(n1, waveforms, op_voltages, len(cur_series))
        v2 = _lookup_node_series(n2, waveforms, op_voltages, len(cur_series))
        peak_v: float | None = None
        power_w: float | None = None
        rms_i = math.sqrt(sum(c * c for c in cur_series) / len(cur_series))

        if v1 is not None and v2 is not None:
            count = min(len(v1), len(v2), len(cur_series))
            if count > 0:
                v_diffs = [v1[i] - v2[i] for i in range(count)]
                peak_v = round(max(abs(v) for v in v_diffs), 9)
                # Source delivered power = |mean(V * I)|
                power_w = round(abs(sum(v_diffs[i] * cur_series[i] for i in range(count)) / count), 9)

        stresses.append(
            BranchStress(
                designator=des,
                peak_voltage_v=peak_v,
                rms_current_a=round(rms_i, 9),
                power_w=power_w,
            )
        )

    return stresses


def _parse_float_param(val: object) -> float | None:
    """Parse a float or engineering-notation string into a float, or return None."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    parsed = parse_engineering_value(str(val).strip())
    if parsed is not None:
        return float(parsed)
    try:
        return float(str(val).strip())
    except ValueError:
        return None


def _resolve_dc_sweep_params(
    request: SimulationRequest,
    netlist: str | None = None,
) -> tuple[str, float, float, float] | None:
    """Resolve ``(source_name, start, stop, step)`` for a ``.dc`` sweep, or None if unavailable."""
    # 1. Honor explicit .dc card in raw netlist if present
    if netlist:
        dc_match = _DC_CARD_RE.search(netlist)
        if dc_match:
            src = dc_match.group(1)
            start = _parse_float_param(dc_match.group(2))
            stop = _parse_float_param(dc_match.group(3))
            step = _parse_float_param(dc_match.group(4))
            if start is not None and stop is not None and step is not None and step != 0.0:
                return src, start, stop, step

    # 2. Check explicit attributes on request (if set dynamically)
    req_src = getattr(request, "dc_source", None)
    req_start = _parse_float_param(getattr(request, "dc_start", None))
    req_stop = _parse_float_param(getattr(request, "dc_stop", None))
    req_step = _parse_float_param(getattr(request, "dc_step", None))
    if req_src and req_start is not None and req_stop is not None and req_step:
        return str(req_src), req_start, req_stop, req_step

    # 3. Inspect stimuli (prefer kind == "dc", fallback to any voltage source)
    v_stimuli = [s for s in request.stimuli if s.kind == "dc"] or [
        s for s in request.stimuli if s.kind != "load_step"
    ]
    if v_stimuli:
        spec = v_stimuli[0]
        params = {k.lower(): v for k, v in spec.params.items()}
        default_inst = _sanitize_stimulus_name(spec.name, is_current=False)
        raw_src = params.get("dc_source") or params.get("source")
        if raw_src:
            raw_src_str = str(raw_src).strip()
            src = (
                _sanitize_stimulus_name(raw_src_str, is_current=False)
                if re.search(r"[^A-Za-z0-9_]", raw_src_str)
                else raw_src_str
            )
        else:
            src = default_inst

        start = _parse_float_param(params.get("dc_start", params.get("start")))
        stop = _parse_float_param(params.get("dc_stop", params.get("stop")))
        step = _parse_float_param(params.get("dc_step", params.get("step")))
        if start is not None and stop is not None:
            if step is None or step == 0.0:
                span = abs(stop - start)
                step = (span / 20.0) if span > 1e-12 else 0.1
            return src, start, stop, step

        # Auto-sweep fallback: 0 to nominal in 20 steps
        v_nom = _parse_float_param(params.get("dc", params.get("value", params.get("v"))))
        if v_nom is None or abs(v_nom) < 1e-12:
            return src, 0.0, 5.0, 0.25
        if v_nom > 0.0:
            return src, 0.0, v_nom, v_nom / 20.0
        return src, v_nom, 0.0, abs(v_nom) / 20.0

    # 4. Fallback: scan raw netlist for primary voltage source card
    if netlist:
        vmatch = _VSOURCE_LINE_RE.search(netlist)
        if vmatch:
            src = vmatch.group(1)
            v_nom = _parse_float_param(vmatch.group(2))
            if v_nom is None or abs(v_nom) < 1e-12:
                return src, 0.0, 5.0, 0.25
            if v_nom > 0.0:
                return src, 0.0, v_nom, v_nom / 20.0
            return src, v_nom, 0.0, abs(v_nom) / 20.0

    return None


def _spice_freq_to_hz(token: str) -> float | None:
    """Parse a SPICE frequency token into Hz using strict SPICE scale rules."""
    cleaned = token.strip()
    m = _SPICE_FREQ_PARSE_RE.fullmatch(cleaned)
    if not m:
        return None
    try:
        base = float(m.group(1))
    except ValueError:
        return None
    suf = m.group(2).lower()
    if not suf or suf == "hz":
        return base
    if suf.startswith("meg"):
        return base * 1e6
    if suf.startswith("mil"):
        return base * 25.4e-6
    scale_map = {
        "t": 1e12,
        "g": 1e9,
        "k": 1e3,
        "m": 1e-3,
        "u": 1e-6,
        "n": 1e-9,
        "p": 1e-12,
        "f": 1e-15,
    }
    mult = scale_map.get(suf[0])
    return (base * mult) if mult is not None else base


def normalize_ac_frequency_token(token: str) -> str:
    """Normalize a SPICE `.ac` frequency token to avoid the classic `1M` vs `1Meg` trap.

    In SPICE3/ngspice, scale suffixes are case-insensitive and `M`/`m` means milli (`1e-3`),
    whereas Mega (`1e6`) MUST be written `Meg`. Engineers frequently write `1M`, `10M`,
    `1MHz`, or `100mHz` intending MHz, which SPICE silently parses as milli-Hz!

    Deterministic normalization rules:
    - Case-insensitive `MHz` (e.g. `1MHz`, `10mhz`, `100mHz`) -> `<num>Meg`
    - Case-insensitive `MegHz` (e.g. `1MegHz`) -> `<num>Meg`
    - Exact uppercase `M` with numeric value >= 1 (e.g. `1M`, `10M`, `2.5M`) -> `<num>Meg`
    - Lowercase `m` without `Hz` (e.g. `10m`) is preserved as genuine sub-Hz milli-Hz.
    - All other valid tokens (`1Meg`, `10k`, `100`, `1e6`, `1G`, etc.) are preserved unchanged.
    """
    raw = token.strip()
    if not raw:
        return token
    m = _AC_FREQ_TOKEN_RE.fullmatch(raw)
    if not m:
        return raw
    num_str, suffix = m.group(1), m.group(2)
    suf_low = suffix.lower()
    if suf_low in ("mhz", "meghz"):
        return f"{num_str}Meg"
    if suffix == "M":
        try:
            if float(num_str) >= 1.0:
                return f"{num_str}Meg"
        except ValueError:
            return raw
    return raw


def normalize_netlist_ac_units(netlist: str) -> tuple[str, list[str]]:
    """Detect and fix `1M` / `MHz` unit traps in `.ac` (and `.control` `ac`) sweep lines.

    In addition to token-level normalization via :func:`normalize_ac_frequency_token`, this
    line-level guard compares ``fstart`` and ``fstop`` in Hz:
    - If ``fstop`` uses lowercase ``m`` (e.g. ``.ac dec 100 10 10m``) such that milli-Hz would
      be <= ``fstart`` while ``Meg`` is > ``fstart``, ``fstop`` is repaired to ``<num>Meg``.
    - If ``fstart`` uses lowercase ``mHz`` (e.g. ``.ac dec 20 100mHz 100``) where ``Meg``
      would exceed ``fstop``, ``fstart`` is kept sub-Hz as ``<num>m`` instead of inverting
      the sweep range.
    - Genuine sub-Hz start frequencies like ``.ac dec 100 10m 100k`` are preserved unchanged.

    Returns ``(normalized_netlist, warnings)``.
    """
    lines = netlist.splitlines()
    out_lines: list[str] = []
    warnings: list[str] = []
    in_control = False

    for line_no, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("*", ";")):
            out_lines.append(line)
            continue

        low = stripped.lower()
        if low.startswith(".control"):
            in_control = True
            out_lines.append(line)
            continue
        if low.startswith(".endc"):
            in_control = False
            out_lines.append(line)
            continue

        pattern = _AC_CTRL_LINE_RE if in_control else _AC_DOT_LINE_RE
        match = pattern.match(line)
        if not match:
            out_lines.append(line)
            continue

        indent, cmd, sweep_type, pts, orig_start, orig_stop, tail = match.groups()

        # Normalize fstop first so fstart can be range-checked against resolved fstop
        new_stop = normalize_ac_frequency_token(orig_stop)
        if new_stop != orig_stop:
            warnings.append(
                f"Line {line_no}: normalized AC fstop '{orig_stop}' -> '{new_stop}' "
                "(SPICE treats 'M'/'MHz' as milli 1e-3 Hz, not Mega 1e6 Hz)"
            )
        else:
            # Catch lowercase 'm' fstop inverted below fstart (e.g. `.ac dec 100 10 10m`)
            m_stop = _AC_FREQ_TOKEN_RE.fullmatch(orig_stop)
            if m_stop and m_stop.group(2) == "m":
                start_hz_est = _spice_freq_to_hz(normalize_ac_frequency_token(orig_start))
                stop_milli_hz = _spice_freq_to_hz(orig_stop)
                stop_meg_hz = _spice_freq_to_hz(f"{m_stop.group(1)}Meg")
                if (
                    start_hz_est is not None
                    and stop_milli_hz is not None
                    and stop_meg_hz is not None
                    and stop_milli_hz <= start_hz_est < stop_meg_hz
                ):
                    new_stop = f"{m_stop.group(1)}Meg"
                    warnings.append(
                        f"Line {line_no}: normalized AC fstop '{orig_stop}' -> '{new_stop}' "
                        "(lowercase 'm' would place fstop <= fstart in SPICE)"
                    )

        fstop_hz = _spice_freq_to_hz(new_stop)
        cand_start = normalize_ac_frequency_token(orig_start)
        new_start = cand_start

        # Guard sub-Hz lowercase `mHz` start frequency (e.g. `.ac dec 20 100mHz 100`)
        m_start = _AC_FREQ_TOKEN_RE.fullmatch(orig_start)
        if (
            m_start
            and m_start.group(2).startswith("m")
            and m_start.group(2).lower() == "mhz"
            and fstop_hz is not None
        ):
            cand_hz = _spice_freq_to_hz(cand_start)
            milli_hz = _spice_freq_to_hz(f"{m_start.group(1)}m")
            if (
                cand_hz is not None
                and milli_hz is not None
                and cand_hz > fstop_hz
                and milli_hz <= fstop_hz
            ):
                new_start = f"{m_start.group(1)}m"
                warnings.append(
                    f"Line {line_no}: normalized sub-Hz AC fstart '{orig_start}' -> '{new_start}' "
                    f"(kept milli-Hz to stay <= fstop '{new_stop}')"
                )
        if new_start != orig_start and new_start == cand_start:
            warnings.append(
                f"Line {line_no}: normalized AC fstart '{orig_start}' -> '{new_start}' "
                "(SPICE treats 'M'/'MHz' as milli 1e-3 Hz, not Mega 1e6 Hz)"
            )

        out_lines.append(f"{indent}{cmd} {sweep_type} {pts} {new_start} {new_stop}{tail}")

    trailing_newline = "\n" if netlist.endswith("\n") else ""
    return "\n".join(out_lines) + trailing_newline, warnings


def _ensure_control_block(netlist: str, request: SimulationRequest) -> tuple[str, str | None]:
    """Ensure a netlist has a ``.control`` block so ngspice writes parseable output.

    Returns ``(prepared_netlist, expected_wrdata_filename_or_None)``.
    """
    netlist, _ = normalize_netlist_ac_units(netlist)
    if _CONTROL_BLOCK_RE.search(netlist):
        wr_match = _WRDATA_FILE_RE.search(netlist)
        return netlist, (wr_match.group(1) if wr_match else None)

    base_type = _infer_base_sim_type(request)
    probes = [f"v({_sanitize_node(n)})" for n in request.probe_nodes if _sanitize_node(n) != "0"]
    probe_expr = " ".join(probes) if probes else "all"

    ctrl_lines: list[str] = [".control"]
    wr_file: str | None = None

    if base_type == "op":
        ctrl_lines.extend(["op", "print all", "quit"])
    elif base_type == "tran":
        wr_file = _DEFAULT_WRDATA_FILE
        ctrl_lines.extend(
            [
                "set wr_vecnames",
                "set wr_singlescale",
                "option numdgt=7",
                f"tran {request.tran_step} {request.tran_stop}",
                f"wrdata {wr_file} {probe_expr}",
                "quit",
            ]
        )
    elif base_type == "ac":
        wr_file = _DEFAULT_WRDATA_FILE
        ctrl_lines.extend(
            [
                "set wr_vecnames",
                "set wr_singlescale",
                "option numdgt=7",
                f"ac dec {request.ac_points_per_dec} {request.ac_fstart:g} {request.ac_fstop:g}",
                f"wrdata {wr_file} {probe_expr}",
                "quit",
            ]
        )
    elif base_type == "dc":
        dc_params = _resolve_dc_sweep_params(request, netlist=netlist)
        if dc_params is not None:
            dc_src, dc_start, dc_stop, dc_step = dc_params
            wr_file = _DEFAULT_WRDATA_FILE
            ctrl_lines.extend(
                [
                    "set wr_vecnames",
                    "set wr_singlescale",
                    "option numdgt=7",
                    f"dc {dc_src} {dc_start:g} {dc_stop:g} {dc_step:g}",
                    f"wrdata {wr_file} {probe_expr}",
                    "quit",
                ]
            )
        else:
            ctrl_lines.extend(["op", "print all", "quit"])
    else:
        ctrl_lines.extend(["op", "print all", "quit"])

    ctrl_lines.append(".endc")

    # Comment out standalone .op/.tran/.ac/.dc dot-cards when wrapping in .control to avoid double run
    cleaned_lines: list[str] = []
    inserted = False
    for line in netlist.splitlines():
        low = line.strip().lower()
        if low.startswith((".op", ".tran", ".ac", ".dc")) and not low.startswith(".options"):
            cleaned_lines.append(f"* [moved to .control] {line}")
            continue
        if _END_LINE_RE.match(line) and not inserted:
            cleaned_lines.extend(ctrl_lines)
            inserted = True
        cleaned_lines.append(line)

    if not inserted:
        cleaned_lines.extend(ctrl_lines)
        cleaned_lines.append(".end")

    return "\n".join(cleaned_lines) + "\n", wr_file


class NgspiceRunner:
    """Build SPICE netlists and execute simulations via ``ngspice`` with self-healing."""

    def __init__(
        self,
        executable: Path | None = None,
        cache: SimulationCache | None = None,
    ) -> None:
        info = find_ngspice(executable)
        self._info = info
        self.executable: Path | None = info.executable if info.ready else executable
        self.cache: SimulationCache = cache if cache is not None else SimulationCache()

    @property
    def ready(self) -> bool:
        return self._info.ready and self.executable is not None

    @property
    def ngspice_version(self) -> str:
        return self._info.version or ""

    def _require_executable(self) -> Path:
        if self.executable is None or not self.executable.is_file():
            info = find_ngspice(self.executable)
            if info.ready and info.executable is not None:
                self._info = info
                self.executable = info.executable
                return self.executable
            raise RuntimeError(
                "ngspice executable not found or not ready. "
                "Set NGSPICE_PATH or run provision_ngspice()."
            )
        return self.executable

    def build_netlist(
        self,
        schematic: SchematicModel,
        resolved: ModelResolutionReport,
        request: SimulationRequest,
        param_overrides: dict[str, str] | None = None,
        *,
        temperature_c: float | None = None,
    ) -> str:
        """Assemble a complete ngspice netlist from a schematic, resolved models, and request."""
        overrides = {k.upper(): v for k, v in (param_overrides or {}).items()}
        resolved_map = {m.designator.upper(): m for m in resolved.models}

        title = schematic.project_name or "QingPingDiao_Circuit"
        lines: list[str] = [f"* QingPingDiao SPICE netlist - {title}"]

        active_temp = temperature_c
        if active_temp is None and request.temperatures:
            active_temp = request.temperatures[0]
        if active_temp is not None:
            lines.append(f".temp {active_temp:g}")

        lines.append("* --- Components ---")
        model_cards: list[str] = []
        seen_cards: set[str] = set()

        for comp in schematic.components:
            rm = resolved_map.get(comp.designator.upper())
            if rm is not None and rm.confidence == "tier3_missing":
                lines.append(f"* SKIPPED unresolved component {comp.designator} ({comp.value})")
                continue
            if rm is not None and rm.part_type == "connector":
                lines.append(f"* INTERFACE connector {comp.designator} ({comp.value or comp.footprint})")
                continue

            des_alpha = _designator_alpha_prefix(comp.designator)
            is_non_passive_prefix = des_alpha in _NON_PASSIVE_PREFIXES
            if des_alpha in _CONNECTOR_PREFIXES and (
                rm is None or (rm.confidence == "passive_native" and not rm.subckt_or_model_card.strip())
            ):
                lines.append(f"* INTERFACE connector {comp.designator} ({comp.value or comp.footprint})")
                continue

            nodes = _order_component_pins(comp, rm)
            if not nodes:
                continue

            prefix = _infer_prefix(comp.designator, rm)
            des_clean = re.sub(r"[^A-Za-z0-9_]", "_", comp.designator.strip())
            inst_name = des_clean if des_clean.upper().startswith(prefix) else f"{prefix}_{des_clean}"

            if rm is not None and rm.subckt_or_model_card.strip():
                card_text = rm.subckt_or_model_card.strip()
                if card_text not in seen_cards:
                    seen_cards.add(card_text)
                    model_cards.append(card_text)

            is_passive = not is_non_passive_prefix and (
                (rm is not None and rm.confidence == "passive_native")
                or (rm is None and prefix in _PASSIVE_PREFIXES)
            )

            if is_passive:
                if _is_dnp_value(comp.value) and overrides.get(comp.designator.upper()) is None:
                    lines.append(f"* SKIPPED DNP/NC component {comp.designator} ({comp.value})")
                    continue
                if rm is not None and rm.part_type == "switch" and len(nodes) > 2:
                    nodes = nodes[:2]
                override_raw = overrides.get(comp.designator.upper())
                if override_raw is not None:
                    val_str = _normalize_override_value(override_raw)
                elif comp.spice_value:
                    val_str = comp.spice_value
                elif comp.numeric_value is not None:
                    val_str = format_spice_value(comp.numeric_value)
                elif rm is not None and rm.model_name:
                    val_str = _normalize_override_value(rm.model_name) or rm.model_name
                else:
                    val_str = _normalize_override_value(comp.value)
                if not val_str:
                    if prefix == "L" and _is_non_inductor_led(comp):
                        raw_lbl = comp.value or comp.manufacturer_part or comp.footprint or "LED"
                        lines.append(f"* EXCLUDED non-inductor LED {comp.designator} ({raw_lbl})")
                    elif prefix in _PASSIVE_PREFIXES:
                        raw_lbl = comp.value or comp.manufacturer_part or "empty"
                        lines.append(f"* SKIPPED UNPARSED passive {comp.designator} ({raw_lbl})")
                    continue
                if prefix == "R":
                    try:
                        parsed_ohms = parse_engineering_value(val_str)
                    except ValueError:
                        parsed_ohms = None
                    if parsed_ohms is not None and parsed_ohms == 0.0:
                        val_str = "1m"
                        lines.append(f"* 0R jumper (1m ohm) - {comp.designator}")
                if len(nodes) == 2 and prefix in _PASSIVE_PREFIXES:
                    p_cfg = ParasiticConfig(enabled=request.include_parasitics)
                    fp = comp.footprint or comp.attributes.get("Footprint", "")
                    lines.extend(
                        emit_passive_with_parasitics(
                            inst_name,
                            nodes[0],
                            nodes[1],
                            val_str,
                            footprint=fp,
                            cfg=p_cfg,
                        )
                    )
                elif len(nodes) == 3 and prefix == "R":
                    # 3-pin potentiometer modeled at 50% wiper midpoint
                    try:
                        half_v = format_spice_value(max(parse_engineering_value(val_str) * 0.5, 1.0))
                    except ValueError:
                        half_v = "5k"
                    lines.append(f"{inst_name}_A {nodes[0]} {nodes[1]} {half_v}")
                    lines.append(f"{inst_name}_B {nodes[1]} {nodes[2]} {half_v}")
                elif len(nodes) >= 2 and prefix in _PASSIVE_PREFIXES:
                    lines.append(f"{inst_name} {nodes[0]} {nodes[1]} {val_str}")
                else:
                    lines.append(f"* SKIPPED 1-pin passive {comp.designator} ({comp.value})")
            elif rm is not None and rm.model_name and rm.confidence != "passive_native":
                if ".subckt" in rm.subckt_or_model_card.lower():
                    if not inst_name.upper().startswith("X"):
                        inst_name = f"X_{des_clean}"
                    opamp_lines = _expand_opamp_subckt_instances(comp, rm, inst_name, des_clean)
                    if opamp_lines is not None:
                        lines.extend(opamp_lines)
                        continue
                    # Align node count with .subckt port count when unused pins are left unconnected
                    expected_ports = len(rm.pin_order) if rm.pin_order else 0
                    if expected_ports > 0 and len(nodes) != expected_ports:
                        if len(nodes) < expected_ports:
                            pin_map = {p.pin_number: _sanitize_node(p.spice_node or p.net_name) for p in comp.pins}
                            padded: list[str] = []
                            nc_nodes: list[str] = []
                            for idx_p, pname in enumerate(rm.pin_order, 1):
                                if pname in pin_map:
                                    padded.append(pin_map[pname])
                                elif str(idx_p) in pin_map:
                                    padded.append(pin_map[str(idx_p)])
                                else:
                                    nc_n = f"NC_{des_clean}_{idx_p}"
                                    padded.append(nc_n)
                                    nc_nodes.append(nc_n)
                            nodes = padded
                            for nc_n in nc_nodes:
                                lines.append(f"R_NC_{nc_n} {nc_n} 0 1G")
                        else:
                            nodes = nodes[:expected_ports]
                lines.append(f"{inst_name} {' '.join(nodes)} {rm.model_name}")
            else:
                lines.append(f"* SKIPPED unsupported component {comp.designator} ({comp.value})")

        effective_stimuli = _merge_parallel_dc_ac_stimuli(request.stimuli)
        emitted_stimuli: list[tuple[StimulusSpec, str]] = []
        if effective_stimuli:
            lines.append("* --- Stimuli ---")
            stim_lines, emitted_stimuli = _prepare_stimulus_cards(effective_stimuli)
            lines.extend(stim_lines)

        if model_cards:
            lines.append("* --- Models & Subcircuits ---")
            lines.extend(model_cards)

        # Determine probed nodes
        probe_nodes: list[str] = []
        if request.probe_nodes:
            for node in request.probe_nodes:
                norm = _sanitize_node(node)
                if norm != "0" and norm not in probe_nodes:
                    probe_nodes.append(norm)
        else:
            for net in schematic.nets.values():
                if not net.is_ground:
                    norm = _sanitize_node(net.spice_node)
                    if norm != "0" and norm not in probe_nodes:
                        probe_nodes.append(norm)

        base_type = _infer_base_sim_type(request)
        probe_vectors = [f"v({n})" for n in probe_nodes]
        # Also save voltage source branch currents in tran for BranchStress
        vsource_branches: list[str] = []
        for spec, inst in emitted_stimuli:
            if spec.kind != "load_step":
                vsource_branches.append(f"{inst.lower()}#branch")

        lines.append(".control")
        if base_type == "op":
            lines.extend(["op", "print all", "quit"])
        elif base_type == "tran":
            wr_targets = probe_vectors + vsource_branches
            target_str = " ".join(wr_targets) if wr_targets else "all"
            lines.extend(
                [
                    "set wr_vecnames",
                    "set wr_singlescale",
                    "option numdgt=7",
                    f"tran {request.tran_step} {request.tran_stop}",
                    f"wrdata {_DEFAULT_WRDATA_FILE} {target_str}",
                    "quit",
                ]
            )
        elif base_type == "ac":
            target_str = " ".join(probe_vectors) if probe_vectors else "all"
            lines.extend(
                [
                    "set wr_vecnames",
                    "set wr_singlescale",
                    "option numdgt=7",
                    f"ac dec {request.ac_points_per_dec} {request.ac_fstart:g} {request.ac_fstop:g}",
                    f"wrdata {_DEFAULT_WRDATA_FILE} {target_str}",
                    "quit",
                ]
            )
        elif base_type == "dc":
            dc_params = _resolve_dc_sweep_params(request)
            if dc_params is not None:
                dc_src, dc_start, dc_stop, dc_step = dc_params
                target_str = " ".join(probe_vectors) if probe_vectors else "all"
                lines.extend(
                    [
                        "set wr_vecnames",
                        "set wr_singlescale",
                        "option numdgt=7",
                        f"dc {dc_src} {dc_start:g} {dc_stop:g} {dc_step:g}",
                        f"wrdata {_DEFAULT_WRDATA_FILE} {target_str}",
                        "quit",
                    ]
                )
            else:
                lines.extend(["op", "print all", "quit"])
        else:
            lines.extend(["op", "print all", "quit"])
        lines.append(".endc")
        lines.append(".end")

        return "\n".join(lines) + "\n"

    def run_netlist(self, netlist: str, request: SimulationRequest) -> SimulationResult:
        """Execute a SPICE netlist in ngspice with automatic 4-stage convergence healing."""
        exe = self._require_executable()
        base_type = _infer_base_sim_type(request)
        is_ac = base_type == "ac"

        prepared_netlist, wr_file = _ensure_control_block(netlist, request)
        cache_allowed = (
            request.use_cache
            and request.sim_type != "monte_carlo"
            and self.cache.enabled
        )
        cache_key: str | None = None
        if cache_allowed:
            include_hashes = extract_include_file_hashes(prepared_netlist)
            cache_key = build_cache_key(
                prepared_netlist,
                request,
                self.ngspice_version,
                include_hashes,
            )
            cached_res = self.cache.get(cache_key)
            if cached_res is not None:
                return cached_res

        def _store_if_ok(res: SimulationResult) -> SimulationResult:
            if cache_allowed and cache_key is not None and res.ok:
                self.cache.put(cache_key, res)
            return res

        attempts: list[ConvergenceAttempt] = []
        last_stdout = ""
        last_error = ""
        final_netlist = prepared_netlist
        saw_singular = False
        aborted_non_convergence = False

        def _execute_attempt(
            stage_num: int,
            strategy_name: str,
            stage_netlist: str,
            opts_list: list[str],
        ) -> tuple[SimulationResult | None, bool, bool]:
            """Run one ngspice attempt.

            Returns ``(result_or_none, singular_detected, hard_syntax_failure)``.
            """
            nonlocal last_stdout, last_error, final_netlist
            final_netlist = stage_netlist

            with tempfile.TemporaryDirectory(prefix="qpd_sim_") as tmp_dir:
                tmp_path = Path(tmp_dir)
                cir_path = tmp_path / "circuit.cir"
                cir_path.write_text(stage_netlist, encoding="utf-8")

                try:
                    proc = subprocess.run(
                        [str(exe), "-b", str(cir_path)],
                        cwd=tmp_dir,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=request.timeout_s,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    err_msg = f"ngspice timed out after {request.timeout_s}s"
                    attempts.append(
                        ConvergenceAttempt(
                            stage=stage_num,
                            strategy=strategy_name,
                            options=opts_list,
                            succeeded=False,
                            error_summary=err_msg,
                        )
                    )
                    last_error = err_msg
                    return None, False, False

                stdout_text = proc.stdout or ""
                stderr_text = proc.stderr or ""
                last_stdout = stdout_text
                combined_out = f"{stdout_text}\n{stderr_text}"
                singular_hit = bool(_SINGULAR_MATRIX_RE.search(combined_out))
                conv_err = detect_convergence_failure(stdout_text, stderr_text, proc.returncode)

                if conv_err is not None:
                    attempts.append(
                        ConvergenceAttempt(
                            stage=stage_num,
                            strategy=strategy_name,
                            options=opts_list,
                            succeeded=False,
                            error_summary=conv_err,
                        )
                    )
                    last_error = conv_err
                    return None, singular_hit, False

                # Parse outputs
                x_name = ""
                x_values: list[float] = []
                waveforms: dict[str, list[float]] = {}
                op_voltages: dict[str, float] = {}
                op_branch_currents: dict[str, float] = {}

                is_op_run = base_type == "op" or (base_type == "dc" and wr_file is None)
                if is_op_run:
                    op_voltages, op_branch_currents = _parse_op_output(stdout_text)
                if wr_file is not None:
                    x_name, x_values, waveforms = _parse_wrdata_file(tmp_path / wr_file, is_ac=is_ac)

                # Verify that expected data was actually produced
                missing_data = (
                    (is_op_run and not op_voltages and proc.returncode != 0)
                    or (wr_file is not None and not x_values)
                )
                if missing_data or proc.returncode != 0:
                    err_detail = (proc.stderr or proc.stdout).strip()
                    err_summary = (
                        err_detail.splitlines()[-1]
                        if err_detail
                        else f"ngspice exited with code {proc.returncode}"
                    )
                    attempts.append(
                        ConvergenceAttempt(
                            stage=stage_num,
                            strategy=strategy_name,
                            options=opts_list,
                            succeeded=False,
                            error_summary=err_summary,
                        )
                    )
                    last_error = err_summary
                    hard_syntax = proc.returncode != 0 and conv_err is None and not singular_hit
                    return None, singular_hit, hard_syntax

                attempts.append(
                    ConvergenceAttempt(
                        stage=stage_num,
                        strategy=strategy_name,
                        options=opts_list,
                        succeeded=True,
                        error_summary="",
                    )
                )

                stresses = _compute_branch_stresses(
                    stage_netlist,
                    waveforms,
                    op_voltages,
                    op_branch_currents,
                )

                return (
                    SimulationResult(
                        ok=True,
                        sim_type=request.sim_type,
                        netlist=stage_netlist,
                        x_name=x_name,
                        x_values=x_values,
                        waveforms=waveforms,
                        op_voltages=op_voltages,
                        branch_stresses=stresses,
                        convergence_attempts=attempts,
                        skipped_unparsed=_SKIPPED_UNPARSED_RE.findall(stage_netlist),
                        raw_stdout=proc.stdout,
                        error=None,
                    ),
                    singular_hit,
                    False,
                )

        for strategy in CONVERGENCE_STRATEGIES:
            stage_netlist = inject_convergence_options(prepared_netlist, strategy.stage)
            opts_list = [strategy.options_line] if strategy.options_line else []
            if strategy.use_uic:
                opts_list.append("uic")

            sim_res, singular_hit, hard_syntax = _execute_attempt(
                strategy.stage,
                strategy.name,
                stage_netlist,
                opts_list,
            )
            if singular_hit:
                saw_singular = True
            if sim_res is not None:
                return _store_if_ok(sim_res)
            if hard_syntax:
                aborted_non_convergence = True
                break

        # Adaptive convergence fallback retry with relaxed options and 1G DC node-to-ground shunts
        if not aborted_non_convergence:
            next_stage = len(CONVERGENCE_STRATEGIES)
            if saw_singular:
                shunt_netlist = _inject_adaptive_convergence(prepared_netlist, add_dc_shunt=True)
                sim_res, _, _ = _execute_attempt(
                    next_stage,
                    "adaptive_convergence_shunt_1g",
                    shunt_netlist,
                    [_ADAPTIVE_OPTIONS_LINE, "dc_shunt=1G"],
                )
                if sim_res is not None:
                    return _store_if_ok(sim_res)
            else:
                adaptive_netlist = _inject_adaptive_convergence(prepared_netlist, add_dc_shunt=False)
                sim_res, singular_hit, _ = _execute_attempt(
                    next_stage,
                    "adaptive_convergence_retry",
                    adaptive_netlist,
                    [_ADAPTIVE_OPTIONS_LINE],
                )
                if sim_res is not None:
                    return _store_if_ok(sim_res)
                if singular_hit:
                    shunt_netlist = _inject_adaptive_convergence(prepared_netlist, add_dc_shunt=True)
                    sim_res, _, _ = _execute_attempt(
                        next_stage + 1,
                        "adaptive_convergence_shunt_1g",
                        shunt_netlist,
                        [_ADAPTIVE_OPTIONS_LINE, "dc_shunt=1G"],
                    )
                    if sim_res is not None:
                        return _store_if_ok(sim_res)

        return SimulationResult(
            ok=False,
            sim_type=request.sim_type,
            netlist=final_netlist,
            convergence_attempts=attempts,
            skipped_unparsed=_SKIPPED_UNPARSED_RE.findall(final_netlist),
            raw_stdout=last_stdout,
            error=last_error or "Simulation failed after all convergence stages",
        )

    def run_schematic(
        self,
        schematic: SchematicModel,
        resolved: ModelResolutionReport,
        request: SimulationRequest,
        param_overrides: dict[str, str] | None = None,
    ) -> SimulationResult:
        """Build a netlist from ``schematic`` and execute the requested simulation."""
        if request.sim_type == "temp_sweep":
            return self._run_temp_sweep(schematic, resolved, request, param_overrides)
        if request.sim_type == "monte_carlo":
            return self._run_monte_carlo(schematic, resolved, request, param_overrides)

        netlist = self.build_netlist(
            schematic,
            resolved,
            request,
            param_overrides=param_overrides,
        )
        return self.run_netlist(netlist, request)

    def _run_temp_sweep(
        self,
        schematic: SchematicModel,
        resolved: ModelResolutionReport,
        request: SimulationRequest,
        param_overrides: dict[str, str] | None = None,
    ) -> SimulationResult:
        temps = request.temperatures if request.temperatures else [25.0]
        corners: dict[str, dict[str, list[float]]] = {}
        nominal_result: SimulationResult | None = None
        all_attempts: list[ConvergenceAttempt] = []
        all_ok = True
        all_cache_hit = bool(temps)
        first_error: str | None = None

        for temp in temps:
            netlist = self.build_netlist(
                schematic,
                resolved,
                request,
                param_overrides=param_overrides,
                temperature_c=temp,
            )
            sub_res = self.run_netlist(netlist, request)
            all_cache_hit = all_cache_hit and sub_res.cache_hit
            all_attempts.extend(sub_res.convergence_attempts)
            corner_key = f"T={temp:g}C"
            if sub_res.ok:
                if sub_res.waveforms:
                    corners[corner_key] = dict(sub_res.waveforms)
                elif sub_res.op_voltages:
                    corners[corner_key] = {k: [v] for k, v in sub_res.op_voltages.items()}
                else:
                    corners[corner_key] = {}
                if nominal_result is None or abs(temp - 25.0) < 1e-6:
                    nominal_result = sub_res
            else:
                all_ok = False
                if first_error is None:
                    first_error = f"{corner_key}: {sub_res.error}"

        base = nominal_result
        return SimulationResult(
            ok=all_ok and base is not None,
            sim_type="temp_sweep",
            netlist=base.netlist if base else "",
            x_name=base.x_name if base else "",
            x_values=base.x_values if base else [],
            waveforms=base.waveforms if base else {},
            op_voltages=base.op_voltages if base else {},
            branch_stresses=base.branch_stresses if base else [],
            convergence_attempts=all_attempts,
            corners=corners,
            skipped_unparsed=list(base.skipped_unparsed) if base else [],
            raw_stdout=base.raw_stdout if base else "",
            error=first_error,
            cache_hit=all_cache_hit and all_ok and base is not None,
        )

    def _run_monte_carlo(
        self,
        schematic: SchematicModel,
        resolved: ModelResolutionReport,
        request: SimulationRequest,
        param_overrides: dict[str, str] | None = None,
    ) -> SimulationResult:
        rng = random.Random(request.mc_seed)
        sigma = request.mc_tolerance / 3.0 if request.mc_tolerance > 0 else 0.0
        base_overrides = dict(param_overrides or {})
        resolved_map = {m.designator.upper(): m for m in resolved.models}

        # Identify perturbable passive R/C/L components with known nominal values
        passive_nominals: list[tuple[str, float]] = []
        for comp in schematic.components:
            if _designator_alpha_prefix(comp.designator) in _NON_PASSIVE_PREFIXES:
                continue
            rm = resolved_map.get(comp.designator.upper())
            prefix = _infer_prefix(comp.designator, rm)
            if prefix not in _PASSIVE_PREFIXES:
                continue
            override_val = base_overrides.get(comp.designator)
            nominal = (
                parse_engineering_value(override_val)
                if override_val is not None
                else comp.numeric_value
            )
            if nominal is None and comp.value:
                nominal = parse_engineering_value(comp.value)
            if nominal is not None and nominal > 0:
                passive_nominals.append((comp.designator, nominal))

        # Run nominal first so top-level fields reflect the nominal circuit
        nominal_netlist = self.build_netlist(
            schematic,
            resolved,
            request,
            param_overrides=base_overrides,
        )
        nominal_res = self.run_netlist(nominal_netlist, request)
        all_attempts = list(nominal_res.convergence_attempts)

        corners: dict[str, dict[str, list[float]]] = {}
        all_ok = nominal_res.ok
        first_error = nominal_res.error

        for run_idx in range(request.mc_runs):
            run_overrides = dict(base_overrides)
            for des, nom in passive_nominals:
                factor = max(0.01, 1.0 + rng.gauss(0.0, sigma))
                run_overrides[des] = format_spice_value(nom * factor)

            netlist = self.build_netlist(
                schematic,
                resolved,
                request,
                param_overrides=run_overrides,
            )
            sub_res = self.run_netlist(netlist, request)
            all_attempts.extend(sub_res.convergence_attempts)
            corner_key = f"mc_{run_idx:03d}"
            if sub_res.ok:
                if sub_res.waveforms:
                    corners[corner_key] = dict(sub_res.waveforms)
                elif sub_res.op_voltages:
                    corners[corner_key] = {k: [v] for k, v in sub_res.op_voltages.items()}
                else:
                    corners[corner_key] = {}
            else:
                all_ok = False
                if first_error is None:
                    first_error = f"{corner_key}: {sub_res.error}"

        return SimulationResult(
            ok=all_ok,
            sim_type="monte_carlo",
            netlist=nominal_res.netlist,
            x_name=nominal_res.x_name,
            x_values=nominal_res.x_values,
            waveforms=nominal_res.waveforms,
            op_voltages=nominal_res.op_voltages,
            branch_stresses=nominal_res.branch_stresses,
            convergence_attempts=all_attempts,
            corners=corners,
            skipped_unparsed=list(nominal_res.skipped_unparsed),
            raw_stdout=nominal_res.raw_stdout,
            error=first_error,
        )


def _infer_export_stimuli(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    analysis_type: SimulationType,
    *,
    vin_node: str = "",
    target_nodes: list[str] | None = None,
    dc_bias: float | None = None,
) -> list[StimulusSpec]:
    """Infer clean standalone stimuli when none are provided to :func:`export_subcircuit_cir`."""
    target_set = {_sanitize_node(n).upper() for n in (target_nodes or []) if _sanitize_node(n) != "0"}

    in_node = _sanitize_node(vin_node) if vin_node.strip() else ""
    in_net_upper = vin_node.strip().upper()
    if in_node == "0":
        in_node = ""

    if not in_node:
        for net_name, net_obj in schematic.nets.items():
            if net_obj.is_ground:
                continue
            cand = _sanitize_node(net_obj.spice_node)
            if cand != "0" and cand.upper() not in target_set and net_name.strip().upper() in {
                "VIN",
                "IN",
                "V_IN",
                "SIG_IN",
                "AUDIO_IN",
            }:
                in_node = cand
                in_net_upper = net_name.strip().upper()
                break

    if not in_node:
        for net_name, net_obj in schematic.nets.items():
            if net_obj.is_ground:
                continue
            cand = _sanitize_node(net_obj.spice_node)
            up = net_name.strip().upper()
            if cand != "0" and cand.upper() not in target_set and up in _DEFAULT_RAIL_VOLTAGES:
                in_node = cand
                in_net_upper = up
                break

    if not in_node:
        for net_name, net_obj in schematic.nets.items():
            if net_obj.is_ground:
                continue
            cand = _sanitize_node(net_obj.spice_node)
            if cand != "0" and cand.upper() not in target_set:
                in_node = cand
                in_net_upper = net_name.strip().upper()
                break

    if not in_node:
        for net_name, net_obj in schematic.nets.items():
            if net_obj.is_ground:
                continue
            cand = _sanitize_node(net_obj.spice_node)
            if cand != "0":
                in_node = cand
                in_net_upper = net_name.strip().upper()
                break

    stimuli: list[StimulusSpec] = []
    if not in_node:
        return stimuli

    has_opamp = any(m.part_type == "opamp" for m in resolved.models)
    has_active_ic = any(
        m.part_type in {"opamp", "regulator", "ic", "bjt", "mosfet"} for m in resolved.models
    )

    if analysis_type == "ac":
        if dc_bias is not None:
            inferred_dc = float(dc_bias)
        elif has_opamp and in_net_upper not in {"VCC", "VDD", "VBUS", "AVCC", "AVDD"}:
            neg_rail_names = {"VEE", "VSS", "AVEE", "AVSS", "VN", "VNEG"}
            has_neg_rail = any(
                not net.is_ground
                and (name.strip().upper() in neg_rail_names or name.strip().startswith("-"))
                for name, net in schematic.nets.items()
            )
            inferred_dc = 0.0 if has_neg_rail else 1.5
        else:
            inferred_dc = 0.0
        ac_params: dict[str, float | str] = {"mag": 1.0}
        if inferred_dc != 0.0:
            ac_params["dc"] = inferred_dc
        stimuli.append(
            StimulusSpec(name="V1", node_pos=in_node, node_neg="0", kind="ac", params=ac_params)
        )
    elif analysis_type == "tran":
        stimuli.append(
            StimulusSpec(
                name="V1",
                node_pos=in_node,
                node_neg="0",
                kind="pulse",
                params={
                    "v1": 0,
                    "v2": 3.3,
                    "td": 0,
                    "tr": "1n",
                    "tf": "1n",
                    "pw": "5m",
                    "per": "10m",
                },
            )
        )
    else:
        dc_default = _DEFAULT_RAIL_VOLTAGES.get(in_net_upper, 3.3)
        stimuli.append(
            StimulusSpec(
                name="V1", node_pos=in_node, node_neg="0", kind="dc", params={"dc": dc_default}
            )
        )

    if has_active_ic:
        used_nodes = {in_node.upper()}
        rail_idx = 0
        for net_name, net_obj in schematic.nets.items():
            if net_obj.is_ground:
                continue
            upper = net_name.strip().upper()
            spice_node = _sanitize_node(net_obj.spice_node)
            if spice_node == "0" or spice_node.upper() in used_nodes:
                continue
            if upper in _DEFAULT_RAIL_VOLTAGES:
                rail_idx += 1
                used_nodes.add(spice_node.upper())
                stimuli.append(
                    StimulusSpec(
                        name=f"VSUP{rail_idx}",
                        node_pos=spice_node,
                        node_neg="0",
                        kind="dc",
                        params={"dc": _DEFAULT_RAIL_VOLTAGES[upper]},
                    )
                )

    return stimuli


def _format_ac_bound_token(val: float | str) -> str:
    """Format an AC start/stop frequency value as a SPICE-safe token (e.g. `1Meg`, `10`)."""
    if isinstance(val, str):
        return normalize_ac_frequency_token(val)
    return format_spice_value(float(val))


def _strip_runner_control_for_standalone(raw_netlist: str) -> list[str]:
    """Strip runner-internal `.control` / `wrdata` / `.end` lines from a built netlist."""
    body: list[str] = []
    in_control = False
    for idx, line in enumerate(raw_netlist.splitlines()):
        stripped = line.strip()
        low = stripped.lower()
        if idx == 0 and stripped.startswith("* QingPingDiao SPICE netlist"):
            continue
        if low.startswith(".control"):
            in_control = True
            continue
        if low.startswith(".endc"):
            in_control = False
            continue
        if in_control:
            continue
        if _END_LINE_RE.match(line) or _WRDATA_FILE_RE.match(line):
            continue
        body.append(line)
    return body


def export_subcircuit_cir(
    schematic: SchematicModel,
    analysis_type: SimulationType = "ac",
    *,
    resolved: ModelResolutionReport | None = None,
    stimuli: list[StimulusSpec] | None = None,
    target_nodes: list[str] | None = None,
    module_name: str | None = None,
    param_overrides: dict[str, str] | None = None,
    include_parasitics: bool = True,
    ac_points_per_dec: int = 100,
    ac_fstart: float | str = 10.0,
    ac_fstop: float | str = 1e6,
    tran_step: str = "1u",
    tran_stop: str = "5m",
    vin_node: str = "",
    dc_bias: float | None = None,
    runner: NgspiceRunner | None = None,
) -> str:
    """Export a clean, self-contained standard NGspice `.cir` netlist for a schematic/subcircuit.

    Reuses :meth:`NgspiceRunner.build_netlist` without duplicating netlist generation, strips
    runner-only `.control` / `wrdata` file-path directives, emits standard `.ac`/`.tran`/`.op`/`.dc`
    + `.save` cards, and applies :func:`normalize_netlist_ac_units` to prevent `1M` vs `1Meg` bugs.
    The resulting `.cir` can be imported directly into JLCEDA Pro's official ``NGspice 仿真`` plugin
    or executed in standalone ``ngspice``.
    """
    from qingpingdiao.spice.models import resolve_models

    norm_analysis = analysis_type.strip().lower()
    if norm_analysis not in ("ac", "tran", "op", "dc", "temp_sweep", "monte_carlo"):
        raise ValueError(
            f"Unsupported analysis_type: {analysis_type!r} (expected one of: ac, tran, op, dc)"
        )

    eff_resolved = resolved if resolved is not None else resolve_models(schematic)
    typed_analysis: SimulationType = norm_analysis  # type: ignore[assignment]

    clean_targets: list[str] = []
    if target_nodes:
        for node in target_nodes:
            san = _sanitize_node(node)
            if san != "0" and san not in clean_targets:
                clean_targets.append(san)

    eff_stimuli = (
        list(stimuli)
        if stimuli is not None
        else _infer_export_stimuli(
            schematic,
            eff_resolved,
            typed_analysis,
            vin_node=vin_node,
            target_nodes=clean_targets,
            dc_bias=dc_bias,
        )
    )

    fstart_float = float(ac_fstart) if isinstance(ac_fstart, (int, float)) else 10.0
    fstop_float = float(ac_fstop) if isinstance(ac_fstop, (int, float)) else 1e6
    req = SimulationRequest(
        sim_type=typed_analysis,
        stimuli=eff_stimuli,
        probe_nodes=clean_targets,
        tran_step=tran_step,
        tran_stop=tran_stop,
        ac_points_per_dec=ac_points_per_dec,
        ac_fstart=fstart_float,
        ac_fstop=fstop_float,
        include_parasitics=include_parasitics,
    )

    eff_runner = runner if runner is not None else NgspiceRunner()
    raw_netlist = eff_runner.build_netlist(
        schematic,
        eff_resolved,
        req,
        param_overrides=param_overrides,
    )
    body_lines = _strip_runner_control_for_standalone(raw_netlist)

    save_nodes = list(clean_targets)
    if not save_nodes:
        for net in schematic.nets.values():
            if not net.is_ground:
                san = _sanitize_node(net.spice_node)
                if san != "0" and san not in save_nodes:
                    save_nodes.append(san)

    base_type = _infer_base_sim_type(req)
    analysis_lines: list[str] = ["* --- Analysis & Probes ---"]
    if save_nodes:
        save_expr = " ".join(f"v({n})" for n in save_nodes)
        analysis_lines.append(f".save {save_expr}")

    if base_type == "ac":
        fstart_tok = _format_ac_bound_token(ac_fstart)
        fstop_tok = _format_ac_bound_token(ac_fstop)
        analysis_lines.append(f".ac dec {ac_points_per_dec} {fstart_tok} {fstop_tok}")
    elif base_type == "tran":
        analysis_lines.append(f".tran {tran_step} {tran_stop}")
    elif base_type == "dc":
        dc_params = _resolve_dc_sweep_params(req, netlist=raw_netlist)
        if dc_params is not None:
            dc_src, dc_start, dc_stop, dc_step = dc_params
            analysis_lines.append(f".dc {dc_src} {dc_start:g} {dc_stop:g} {dc_step:g}")
        else:
            analysis_lines.append(".op")
    else:
        analysis_lines.append(".op")

    label = module_name or schematic.project_name or "QingPingDiao_Subcircuit"
    header_lines = [
        f"* QingPingDiao Standalone Subcircuit Netlist - {label}",
        f"* Analysis: {base_type.upper()} | Components: {len(schematic.components)} | Nets: {len(schematic.nets)}",
        '* Usage: Import directly into JLCEDA Pro official "NGspice 仿真" plugin or standalone ngspice.',
        "* Note: SPICE AC frequency units normalized (1Meg = 1e6 Hz; avoids classic 1M = 1mHz trap).",
    ]

    assembled = "\n".join([*header_lines, *body_lines, *analysis_lines, ".end"]) + "\n"
    normalized, _ = normalize_netlist_ac_units(assembled)
    return normalized
