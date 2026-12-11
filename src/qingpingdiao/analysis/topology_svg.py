"""Pure-inline, zero-external-dependency interactive SVG Root-Cause Topology Diagram.

Generates a layered signal-flow schematic topology diagram directly from real parsed
``SchematicModel`` connectivity (``components`` & ``nets``) and overlays real analysis
results (root-cause sensitivity rankings, ECO before->after parameter updates, SOA
derating badges, and target/violating net highlights).
"""
from __future__ import annotations

import html
import re
import uuid
from collections import defaultdict, deque
from typing import Any

_GROUND_NET_NAMES = frozenset(
    {"0", "gnd", "agnd", "dgnd", "pgnd", "vss", "avss", "dvss", "earth", "com"}
)
_POWER_NET_PREFIXES = (
    "vcc",
    "vdd",
    "vin",
    "vbus",
    "vbat",
    "vsup",
    "v_in",
    "v_bus",
    "v_bat",
    "+3v",
    "+5v",
    "+12v",
    "+24v",
    "3v3",
    "5v",
    "12v",
    "24v",
    "avdd",
    "dvdd",
    "pvdd",
)
_INPUT_NET_TOKENS = ("vin", "v_in", "in", "input", "sig_in", "src", "clk", "vref")
_OUTPUT_NET_PREFIXES = (
    "vout",
    "v_out",
    "out",
    "output",
    "vreg",
    "vfilt",
    "vload",
    "fb",
    "vfb",
    "adc",
    "sw",
    "pwm",
    "sense",
)
_SOURCE_PREFIXES = ("V", "I", "J", "P", "CN", "CON", "CONN", "USB", "BT", "BAT")
_ACTIVE_PREFIXES = ("U", "IC", "Q", "M", "OP", "AMP", "REG", "VR")


def _esc(value: Any) -> str:
    """HTML/XML-escape any value safely for text and attribute contexts."""
    return html.escape(str(value), quote=True)


def _fmt_pct(value: float) -> str:
    """Format a signed sensitivity percentage."""
    return f"{value:+.2f}%"


def _fmt_power_w(value: float | None) -> str:
    """Format a power reading concisely in W or mW."""
    if value is None:
        return ""
    av = abs(value)
    if av < 1.0:
        return f"{value * 1e3:.1f}mW"
    return f"{value:.2f}W"


def _designator_prefix(designator: str) -> str:
    """Extract leading alphabetic prefix of a designator (e.g. 'R12' -> 'R')."""
    m = re.match(r"^([A-Za-z]+)", designator.strip())
    return m.group(1).upper() if m else ""


def _classify_glyph(comp: Any) -> str:
    """Classify a component into an SVG glyph type from its designator and value."""
    des = str(getattr(comp, "designator", "") or "").strip()
    val = str(getattr(comp, "value", "") or "").upper()
    pref = _designator_prefix(des)

    if pref in {"R", "RN", "RP", "RV", "RT"}:
        return "resistor"
    if pref in {"C", "CP", "CE"}:
        return "capacitor"
    if pref in {"L", "FB", "FL"}:
        return "inductor"
    if pref in {"D", "LED", "ZD", "TVS"}:
        return "led" if (pref == "LED" or "LED" in val) else "diode"
    if pref in {"Q", "M", "MOS", "FET"}:
        return "transistor"
    if pref in {"U", "IC", "OP", "AMP"}:
        if any(tok in val for tok in ("OPA", "LM358", "LM324", "TL07", "AD8", "OPAMP")):
            return "opamp"
        return "ic"
    if pref in {"V", "I"}:
        return "source"
    if pref in {"J", "P", "CN", "CON", "CONN", "USB", "H", "TP"}:
        return "connector"
    return "generic"


def _is_ground_net(name: str, net_obj: Any = None) -> bool:
    if net_obj is not None:
        if getattr(net_obj, "is_ground", False):
            return True
        if str(getattr(net_obj, "spice_node", "") or "").strip() == "0":
            return True
    low = name.strip().lower()
    return low in _GROUND_NET_NAMES or low.startswith(("gnd", "agnd", "dgnd", "pgnd"))


def _is_power_net(name: str, net_obj: Any = None) -> bool:
    if _is_ground_net(name, net_obj):
        return False
    if net_obj is not None and getattr(net_obj, "is_power", False):
        return True
    low = name.strip().lower()
    if low.startswith(_POWER_NET_PREFIXES):
        return True
    return bool(re.match(r"^[+-]?\d+(\.\d+)?v(\d+)?$", low))


def _is_input_net(name: str, net_obj: Any = None) -> bool:
    if _is_power_net(name, net_obj):
        return True
    low = name.strip().lower()
    return low in _INPUT_NET_TOKENS or low.startswith(("vin", "v_in", "in_", "sig_in"))


def _is_output_net(name: str, target_set_lower: set[str], net_obj: Any = None) -> bool:
    low = name.strip().lower()
    spice_low = (
        str(getattr(net_obj, "spice_node", "") or "").strip().lower()
        if net_obj is not None
        else ""
    )
    if low in target_set_lower or (spice_low and spice_low in target_set_lower):
        return True
    return low.startswith(_OUTPUT_NET_PREFIXES)


def _extract_sensitivities(root_cause: Any) -> dict[str, dict[str, Any]]:
    """Extract per-designator sensitivity info from RootCauseReport or list[SensitivityItem]."""
    if root_cause is None:
        return {}

    items: list[Any] = []
    if isinstance(root_cause, (list, tuple)):
        items = list(root_cause)
    elif hasattr(root_cause, "sensitivities"):
        raw = getattr(root_cause, "sensitivities", None)
        if isinstance(raw, (list, tuple)):
            items = list(raw)
    elif hasattr(root_cause, "sensitivity"):
        raw = getattr(root_cause, "sensitivity", None)
        if isinstance(raw, (list, tuple)):
            items = list(raw)
    elif isinstance(root_cause, dict):
        raw = root_cause.get("sensitivities") or root_cause.get("sensitivity") or []
        if isinstance(raw, (list, tuple)):
            items = list(raw)

    parsed: list[dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict):
            des = str(it.get("designator") or "").strip()
            pct = it.get("sensitivity_pct")
            metric = str(it.get("metric_name") or "")
            delta = it.get("impact_delta")
            nodes = list(it.get("net_nodes") or [])
        else:
            des = str(getattr(it, "designator", "") or "").strip()
            pct = getattr(it, "sensitivity_pct", None)
            metric = str(getattr(it, "metric_name", "") or "")
            delta = getattr(it, "impact_delta", None)
            nodes = list(getattr(it, "net_nodes", None) or [])
        if not des or pct is None:
            continue
        try:
            pct_f = float(pct)
        except (TypeError, ValueError):
            continue
        parsed.append(
            {
                "designator": des,
                "sensitivity_pct": pct_f,
                "metric_name": metric,
                "impact_delta": delta,
                "net_nodes": nodes,
            }
        )

    parsed.sort(key=lambda x: abs(x["sensitivity_pct"]), reverse=True)
    result: dict[str, dict[str, Any]] = {}
    for rank, entry in enumerate(parsed, start=1):
        des = entry["designator"]
        if des not in result:
            entry["rank"] = rank
            # Mark top 3 non-zero sensitivity contributors as root-cause highlights
            entry["is_root_cause"] = rank <= 3 and abs(entry["sensitivity_pct"]) > 0.0
            result[des] = entry
    return result


def _extract_soa_map(soa_items: Any) -> dict[str, dict[str, Any]]:
    """Extract per-designator SOA status & power metrics."""
    if not soa_items:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for item in soa_items:
        if isinstance(item, dict):
            des = str(item.get("designator") or "").strip()
            status = str(item.get("status") or "PASS").upper()
            mp = item.get("measured_power_w")
            dp = item.get("derated_power_w")
            rp = item.get("rated_power_w")
            mv = item.get("measured_voltage_v")
            dv = item.get("derated_voltage_v")
            rec = str(item.get("recommendation") or "")
        else:
            des = str(getattr(item, "designator", "") or "").strip()
            status = str(getattr(item, "status", "PASS") or "PASS").upper()
            mp = getattr(item, "measured_power_w", None)
            dp = getattr(item, "derated_power_w", None)
            rp = getattr(item, "rated_power_w", None)
            mv = getattr(item, "measured_voltage_v", None)
            dv = getattr(item, "derated_voltage_v", None)
            rec = str(getattr(item, "recommendation", "") or "")
        if not des:
            continue
        out[des] = {
            "status": status,
            "measured_power_w": mp,
            "derated_power_w": dp,
            "rated_power_w": rp,
            "measured_voltage_v": mv,
            "derated_voltage_v": dv,
            "recommendation": rec,
        }
    return out


def _extract_eco_map(
    eco_updates: dict[str, str] | None,
    comp_map: dict[str, Any],
) -> dict[str, tuple[str, str]]:
    """Build designator -> (old_value, new_value) map from eco_updates."""
    if not eco_updates:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for des, raw_new in eco_updates.items():
        des_s = str(des).strip()
        if not des_s:
            continue
        new_s = str(raw_new).strip()
        if "→" in new_s:
            left, right = new_s.split("→", 1)
            out[des_s] = (left.strip(), right.strip())
        elif "->" in new_s:
            left, right = new_s.split("->", 1)
            out[des_s] = (left.strip(), right.strip())
        else:
            comp = comp_map.get(des_s)
            old_s = str(getattr(comp, "value", "") or "").strip() if comp is not None else ""
            out[des_s] = (old_s or "?", new_s)
    return out


def _build_connectivity(
    schematic: Any,
) -> tuple[dict[str, Any], dict[str, set[str]], dict[str, set[str]], dict[str, Any]]:
    """Extract real component <-> net connectivity from SchematicModel."""
    comp_map: dict[str, Any] = {}
    comp_to_nets: dict[str, set[str]] = defaultdict(set)
    net_to_comps: dict[str, set[str]] = defaultdict(set)
    net_objs: dict[str, Any] = {}

    raw_nets = getattr(schematic, "nets", None) or {}
    if isinstance(raw_nets, dict):
        for k, n_obj in raw_nets.items():
            net_name = str(getattr(n_obj, "name", "") or k).strip()
            if net_name:
                net_objs[net_name] = n_obj

    for comp in getattr(schematic, "components", None) or []:
        des = str(getattr(comp, "designator", "") or "").strip()
        if not des:
            continue
        comp_map[des] = comp
        for pin in getattr(comp, "pins", None) or []:
            if getattr(pin, "connected", True) is False:
                continue
            net_name = str(
                getattr(pin, "net_name", "") or getattr(pin, "spice_node", "") or ""
            ).strip()
            if not net_name:
                continue
            comp_to_nets[des].add(net_name)
            net_to_comps[net_name].add(des)

    # Also incorporate SchematicNet.members (e.g. "R1.1" or "R1") in case pins were sparse
    for net_name, n_obj in net_objs.items():
        for member in getattr(n_obj, "members", None) or []:
            m_str = str(member).strip()
            if not m_str:
                continue
            des = m_str.split(".", 1)[0].strip()
            if des in comp_map:
                comp_to_nets[des].add(net_name)
                net_to_comps[net_name].add(des)

    return comp_map, comp_to_nets, net_to_comps, net_objs


def _select_components(
    comp_map: dict[str, Any],
    comp_to_nets: dict[str, set[str]],
    net_to_comps: dict[str, set[str]],
    net_objs: dict[str, Any],
    sens_map: dict[str, dict[str, Any]],
    eco_map: dict[str, tuple[str, str]],
    soa_map: dict[str, dict[str, Any]],
    target_set_lower: set[str],
    max_components: int,
) -> list[str]:
    """Select up to max_components prioritizing root-cause, ECO, SOA, and target-connected parts."""
    all_des = list(comp_map.keys())
    if len(all_des) <= max_components:
        return all_des

    priority: list[str] = []
    seen: set[str] = set()

    def _add(d: str) -> None:
        if d in comp_map and d not in seen:
            seen.add(d)
            priority.append(d)

    # 1. Root-cause, ECO, SOA WARN/FAIL components first
    for d in sens_map:
        _add(d)
    for d in eco_map:
        _add(d)
    for d, info in soa_map.items():
        if info.get("status") in {"WARN", "FAIL"}:
            _add(d)

    # 2. Components directly touching target nets
    for net_name, comps in net_to_comps.items():
        n_obj = net_objs.get(net_name)
        if _is_output_net(net_name, target_set_lower, n_obj):
            for d in sorted(comps):
                _add(d)

    # 3. BFS expansion along non-ground nets from priority seeds
    queue: deque[str] = deque(priority)
    while queue and len(priority) < max_components:
        cur = queue.popleft()
        for net_name in sorted(comp_to_nets.get(cur, set())):
            if _is_ground_net(net_name, net_objs.get(net_name)):
                continue
            for nxt in sorted(net_to_comps.get(net_name, set())):
                if nxt not in seen:
                    _add(nxt)
                    queue.append(nxt)
                    if len(priority) >= max_components:
                        break
            if len(priority) >= max_components:
                break

    # 4. Fill remaining slots with active ICs, then highest-degree components
    if len(priority) < max_components:
        remaining = [d for d in all_des if d not in seen]
        remaining.sort(
            key=lambda d: (
                0 if _designator_prefix(d) in _ACTIVE_PREFIXES else 1,
                -len(comp_to_nets.get(d, set())),
                d,
            )
        )
        for d in remaining:
            _add(d)
            if len(priority) >= max_components:
                break

    return priority[:max_components]


def _compute_signal_flow_layers(
    selected: list[str],
    comp_to_nets: dict[str, set[str]],
    net_to_comps: dict[str, set[str]],
    net_objs: dict[str, Any],
    target_set_lower: set[str],
) -> tuple[list[list[str]], dict[str, str], dict[str, int]]:
    """Assign components to Left->Middle->Right layers via BFS signal-flow distance."""
    sel_set = set(selected)

    # Classify active nets among selected components
    active_nets: dict[str, str] = {}  # net_name -> role: power_in | target_out | ground | signal
    for d in selected:
        for net_name in comp_to_nets.get(d, set()):
            if net_name in active_nets:
                continue
            n_obj = net_objs.get(net_name)
            if _is_ground_net(net_name, n_obj):
                active_nets[net_name] = "ground"
            elif _is_output_net(net_name, target_set_lower, n_obj):
                active_nets[net_name] = "target_out"
            elif _is_input_net(net_name, n_obj):
                active_nets[net_name] = "power_in"
            else:
                active_nets[net_name] = "signal"

    # Build non-ground component adjacency graph
    adj: dict[str, set[str]] = defaultdict(set)
    for net_name, role in active_nets.items():
        if role == "ground":
            continue
        members = [c for c in net_to_comps.get(net_name, set()) if c in sel_set]
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                adj[a].add(b)
                adj[b].add(a)

    # Left seeds: sources/connectors or components touching power_in nets
    left_seeds: set[str] = set()
    right_seeds: set[str] = set()
    for d in selected:
        pref = _designator_prefix(d)
        nets = comp_to_nets.get(d, set())
        if pref in _SOURCE_PREFIXES or any(active_nets.get(n) == "power_in" for n in nets):
            left_seeds.add(d)
        if any(active_nets.get(n) == "target_out" for n in nets):
            right_seeds.add(d)

    def _bfs(seeds: set[str]) -> dict[str, int]:
        dist: dict[str, int] = {}
        q: deque[str] = deque()
        for s in sorted(seeds):
            dist[s] = 0
            q.append(s)
        while q:
            u = q.popleft()
            for v in sorted(adj.get(u, set())):
                if v not in dist:
                    dist[v] = dist[u] + 1
                    q.append(v)
        return dist

    d_left = _bfs(left_seeds)
    d_right = _bfs(right_seeds)

    # Determine number of component columns (1..4 depending on component count)
    n_comp = len(selected)
    if n_comp <= 2:
        num_layers = max(1, n_comp)
    elif n_comp <= 6:
        num_layers = 2
    elif n_comp <= 18:
        num_layers = 3
    else:
        num_layers = 4

    comp_layer: dict[str, int] = {}
    for d in selected:
        pref = _designator_prefix(d)
        dl = d_left.get(d)
        dr = d_right.get(d)
        if pref in _SOURCE_PREFIXES and d not in right_seeds:
            layer = 0
        elif dl is not None and dr is not None:
            if dl == 0 and dr == 0:
                layer = num_layers // 2
            else:
                ratio = dl / float(dl + dr)
                layer = round(ratio * (num_layers - 1))
        elif dl is not None:
            layer = min(num_layers - 1, dl)
        elif dr is not None:
            layer = max(0, (num_layers - 1) - dr)
        else:
            layer = 1 if num_layers > 1 else 0
        comp_layer[d] = max(0, min(num_layers - 1, layer))

    layers: list[list[str]] = [[] for _ in range(num_layers)]
    for d in selected:
        layers[comp_layer[d]].append(d)

    # Remove empty layers while keeping relative order
    non_empty_layers = [lay for lay in layers if lay]
    comp_layer = {}
    for idx, lay in enumerate(non_empty_layers):
        lay.sort(key=lambda d: (0 if _designator_prefix(d) in _ACTIVE_PREFIXES else 1, d))
        for d in lay:
            comp_layer[d] = idx

    return non_empty_layers, active_nets, comp_layer


def _render_glyph_svg(kind: str, cx: float, cy: float, stroke: str) -> str:
    """Return crisp inline SVG schematic symbol primitives centered at (cx, cy)."""
    if kind == "resistor":
        # Classic IEEE/IEC zigzag resistor
        pts = [
            (cx - 26, cy),
            (cx - 17, cy),
            (cx - 14, cy - 7),
            (cx - 8, cy + 7),
            (cx - 2, cy - 7),
            (cx + 4, cy + 7),
            (cx + 10, cy - 7),
            (cx + 15, cy + 7),
            (cx + 18, cy),
            (cx + 26, cy),
        ]
        p_str = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        return (
            f'<polyline points="{p_str}" fill="none" stroke="{stroke}" '
            'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    if kind == "capacitor":
        return (
            f'<line x1="{cx-26:.1f}" y1="{cy:.1f}" x2="{cx-5:.1f}" y2="{cy:.1f}" '
            f'stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
            f'<line x1="{cx-5:.1f}" y1="{cy-11:.1f}" x2="{cx-5:.1f}" y2="{cy+11:.1f}" '
            f'stroke="{stroke}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<line x1="{cx+5:.1f}" y1="{cy-11:.1f}" x2="{cx+5:.1f}" y2="{cy+11:.1f}" '
            f'stroke="{stroke}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<line x1="{cx+5:.1f}" y1="{cy:.1f}" x2="{cx+26:.1f}" y2="{cy:.1f}" '
            f'stroke="{stroke}" stroke-width="2" stroke-linecap="round"/>'
        )
    if kind == "inductor":
        d = (
            f"M {cx-26:.1f},{cy:.1f} L {cx-18:.1f},{cy:.1f} "
            f"A 6,6 0 0 1 {cx-6:.1f},{cy:.1f} "
            f"A 6,6 0 0 1 {cx+6:.1f},{cy:.1f} "
            f"A 6,6 0 0 1 {cx+18:.1f},{cy:.1f} "
            f"L {cx+26:.1f},{cy:.1f}"
        )
        return (
            f'<path d="{d}" fill="none" stroke="{stroke}" '
            'stroke-width="2" stroke-linecap="round"/>'
        )
    if kind in {"diode", "led"}:
        tri = f"{cx-9:.1f},{cy-9:.1f} {cx-9:.1f},{cy+9:.1f} {cx+8:.1f},{cy:.1f}"
        extra = ""
        if kind == "led":
            extra = (
                f'<line x1="{cx+2:.1f}" y1="{cy-12:.1f}" x2="{cx+9:.1f}" y2="{cy-17:.1f}" '
                f'stroke="{stroke}" stroke-width="1.4" stroke-linecap="round"/>'
                f'<line x1="{cx+8:.1f}" y1="{cy-9:.1f}" x2="{cx+15:.1f}" y2="{cy-14:.1f}" '
                f'stroke="{stroke}" stroke-width="1.4" stroke-linecap="round"/>'
            )
        return (
            f'<line x1="{cx-26:.1f}" y1="{cy:.1f}" x2="{cx-9:.1f}" y2="{cy:.1f}" '
            f'stroke="{stroke}" stroke-width="2"/>'
            f'<polygon points="{tri}" fill="none" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="{cx+8:.1f}" y1="{cy-9:.1f}" x2="{cx+8:.1f}" y2="{cy+9:.1f}" '
            f'stroke="{stroke}" stroke-width="2.2"/>'
            f'<line x1="{cx+8:.1f}" y1="{cy:.1f}" x2="{cx+26:.1f}" y2="{cy:.1f}" '
            f'stroke="{stroke}" stroke-width="2"/>'
            f"{extra}"
        )
    if kind == "transistor":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="13" fill="none" stroke="{stroke}" stroke-width="1.6"/>'
            f'<line x1="{cx-24:.1f}" y1="{cy:.1f}" x2="{cx-6:.1f}" y2="{cy:.1f}" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="{cx-6:.1f}" y1="{cy-8:.1f}" x2="{cx-6:.1f}" y2="{cy+8:.1f}" stroke="{stroke}" stroke-width="2.4"/>'
            f'<line x1="{cx-6:.1f}" y1="{cy-4:.1f}" x2="{cx+8:.1f}" y2="{cy-12:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
            f'<line x1="{cx-6:.1f}" y1="{cy+4:.1f}" x2="{cx+8:.1f}" y2="{cy+12:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
            f'<line x1="{cx+8:.1f}" y1="{cy-12:.1f}" x2="{cx+22:.1f}" y2="{cy-12:.1f}" stroke="{stroke}" stroke-width="1.6"/>'
            f'<line x1="{cx+8:.1f}" y1="{cy+12:.1f}" x2="{cx+22:.1f}" y2="{cy+12:.1f}" stroke="{stroke}" stroke-width="1.6"/>'
        )
    if kind == "opamp":
        tri = f"{cx-14:.1f},{cy-14:.1f} {cx-14:.1f},{cy+14:.1f} {cx+16:.1f},{cy:.1f}"
        return (
            f'<polygon points="{tri}" fill="none" stroke="{stroke}" stroke-width="2" stroke-linejoin="round"/>'
            f'<line x1="{cx-25:.1f}" y1="{cy-6:.1f}" x2="{cx-14:.1f}" y2="{cy-6:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
            f'<line x1="{cx-25:.1f}" y1="{cy+6:.1f}" x2="{cx-14:.1f}" y2="{cy+6:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
            f'<line x1="{cx+16:.1f}" y1="{cy:.1f}" x2="{cx+26:.1f}" y2="{cy:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
            f'<text x="{cx-11:.1f}" y="{cy-3:.1f}" fill="{stroke}" font-size="9" font-weight="700">+</text>'
            f'<text x="{cx-11:.1f}" y="{cy+9:.1f}" fill="{stroke}" font-size="10" font-weight="700">-</text>'
        )
    if kind == "ic":
        pins = "".join(
            f'<line x1="{cx-24:.1f}" y1="{cy+dy:.1f}" x2="{cx-16:.1f}" y2="{cy+dy:.1f}" stroke="{stroke}" stroke-width="1.6"/>'
            f'<line x1="{cx+16:.1f}" y1="{cy+dy:.1f}" x2="{cx+24:.1f}" y2="{cy+dy:.1f}" stroke="{stroke}" stroke-width="1.6"/>'
            for dy in (-7, 0, 7)
        )
        return (
            f'<rect x="{cx-16:.1f}" y="{cy-12:.1f}" width="32" height="24" rx="3" '
            f'fill="none" stroke="{stroke}" stroke-width="2"/>'
            f'<circle cx="{cx-10:.1f}" cy="{cy-6:.1f}" r="2" fill="{stroke}"/>'
            f"{pins}"
        )
    if kind == "source":
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="12" fill="none" stroke="{stroke}" stroke-width="2"/>'
            f'<text x="{cx:.1f}" y="{cy-1:.1f}" text-anchor="middle" fill="{stroke}" font-size="10" font-weight="700">+</text>'
            f'<text x="{cx:.1f}" y="{cy+9:.1f}" text-anchor="middle" fill="{stroke}" font-size="10" font-weight="700">-</text>'
            f'<line x1="{cx+12:.1f}" y1="{cy:.1f}" x2="{cx+26:.1f}" y2="{cy:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
        )
    if kind == "connector":
        return (
            f'<rect x="{cx-14:.1f}" y="{cy-10:.1f}" width="28" height="20" rx="4" '
            f'fill="none" stroke="{stroke}" stroke-width="1.8"/>'
            f'<circle cx="{cx-5:.1f}" cy="{cy:.1f}" r="2.3" fill="{stroke}"/>'
            f'<circle cx="{cx+5:.1f}" cy="{cy:.1f}" r="2.3" fill="{stroke}"/>'
        )
    # Generic component box
    return (
        f'<rect x="{cx-16:.1f}" y="{cy-10:.1f}" width="32" height="20" rx="3" '
        f'fill="none" stroke="{stroke}" stroke-width="1.8"/>'
        f'<line x1="{cx-25:.1f}" y1="{cy:.1f}" x2="{cx-16:.1f}" y2="{cy:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
        f'<line x1="{cx+16:.1f}" y1="{cy:.1f}" x2="{cx+25:.1f}" y2="{cy:.1f}" stroke="{stroke}" stroke-width="1.8"/>'
    )


_TOPO_STYLE = """
.qpd-topo-wrap {
  position: relative;
  background: var(--code-bg, #080c18);
  border: 1px solid var(--border, #263455);
  border-radius: 12px;
  padding: 12px;
  color: var(--text, #e6edf7);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif;
}
.qpd-topo-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--muted, #93a4c3);
}
.qpd-topo-legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.qpd-topo-key {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.qpd-topo-dot {
  width: 10px;
  height: 10px;
  border-radius: 3px;
  display: inline-block;
}
.qpd-topo-stage {
  position: relative;
  width: 100%;
  overflow-x: auto;
}
.qpd-topo-svg {
  width: 100%;
  height: auto;
  display: block;
  min-width: 680px;
  user-select: none;
}
.qpd-topo-wire {
  fill: none;
  stroke: #475569;
  stroke-width: 1.6;
  opacity: 0.65;
  transition: stroke 0.15s, stroke-width 0.15s, opacity 0.15s;
}
.qpd-topo-wire.is-ground {
  stroke: #475569;
  stroke-dasharray: 4 3;
  opacity: 0.35;
}
.qpd-topo-wire.is-target {
  stroke: #f97316;
  stroke-width: 2.1;
  opacity: 0.85;
}
.qpd-topo-wire.is-active {
  stroke: #38bdf8;
  stroke-width: 2.8;
  opacity: 1;
}
.qpd-topo-wire.is-dim { opacity: 0.12; }
.qpd-topo-comp { cursor: pointer; transition: opacity 0.15s; }
.qpd-topo-comp.is-dim { opacity: 0.22; }
.qpd-topo-comp-bg {
  fill: var(--bg-elev, #121a2f);
  stroke: var(--border, #334155);
  stroke-width: 1.5;
  transition: stroke 0.15s, stroke-width 0.15s;
}
.qpd-topo-comp.is-root-cause .qpd-topo-comp-bg {
  stroke: #ef4444;
  stroke-width: 2.4;
  fill: rgba(239, 68, 68, 0.10);
}
.qpd-topo-comp.is-eco .qpd-topo-comp-bg {
  stroke: #22c55e;
  stroke-width: 2;
}
.qpd-topo-comp.is-root-cause.is-eco .qpd-topo-comp-bg {
  stroke: #ef4444;
  stroke-width: 2.4;
}
.qpd-topo-comp.is-soa-fail .qpd-topo-comp-bg {
  stroke: #ef4444;
  stroke-width: 2.2;
}
.qpd-topo-comp.is-soa-warn .qpd-topo-comp-bg {
  stroke: #f59e0b;
  stroke-width: 2;
}
.qpd-topo-comp:hover .qpd-topo-comp-bg,
.qpd-topo-comp.is-active .qpd-topo-comp-bg {
  stroke: #38bdf8;
  stroke-width: 2.5;
}
.qpd-topo-net { cursor: pointer; transition: opacity 0.15s; }
.qpd-topo-net.is-dim { opacity: 0.22; }
.qpd-topo-net-pill {
  fill: var(--bg-soft, #18233d);
  stroke: #475569;
  stroke-width: 1.3;
  transition: stroke 0.15s, fill 0.15s;
}
.qpd-topo-net.is-power .qpd-topo-net-pill {
  fill: rgba(56, 189, 248, 0.15);
  stroke: #38bdf8;
}
.qpd-topo-net.is-target .qpd-topo-net-pill {
  fill: rgba(249, 115, 22, 0.22);
  stroke: #f97316;
  stroke-width: 2;
}
.qpd-topo-net.is-ground .qpd-topo-net-pill {
  fill: rgba(100, 116, 139, 0.18);
  stroke: #64748b;
  stroke-dasharray: 3 2;
}
.qpd-topo-net.is-active .qpd-topo-net-pill {
  fill: rgba(56, 189, 248, 0.30);
  stroke: #38bdf8;
  stroke-width: 2.4;
}
.qpd-topo-tooltip {
  position: absolute;
  pointer-events: none;
  display: none;
  z-index: 20;
  min-width: 210px;
  max-width: 310px;
  background: var(--bg-elev, #121a2f);
  border: 1px solid var(--accent, #38bdf8);
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text, #e6edf7);
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.45);
}
.qpd-topo-tt-head {
  font-weight: 700;
  font-size: 13px;
  margin-bottom: 4px;
  display: flex;
  justify-content: space-between;
  gap: 8px;
}
.qpd-topo-tt-row {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  color: var(--muted, #93a4c3);
}
.qpd-topo-tt-row strong { color: var(--text, #e6edf7); font-weight: 600; }
.qpd-topo-status {
  font-family: ui-monospace, Consolas, monospace;
  color: var(--accent, #38bdf8);
}
"""


def _build_inline_js(wrap_id: str) -> str:
    """Return scoped zero-dependency interactive JS for hover tooltips & net highlighting."""
    return (
        "(function(){"
        f'var wrap=document.getElementById("{wrap_id}");'
        "if(!wrap)return;"
        'var svg=wrap.querySelector(".qpd-topo-svg");'
        'var tt=wrap.querySelector(".qpd-topo-tooltip");'
        'var st=wrap.querySelector(".qpd-topo-status");'
        'var comps=Array.prototype.slice.call(wrap.querySelectorAll(".qpd-topo-comp"));'
        'var nets=Array.prototype.slice.call(wrap.querySelectorAll(".qpd-topo-net"));'
        'var wires=Array.prototype.slice.call(wrap.querySelectorAll(".qpd-topo-wire"));'
        "var activeNet=null;"
        "function clearSel(){"
        "activeNet=null;"
        'comps.forEach(function(el){el.classList.remove("is-active","is-dim");});'
        'nets.forEach(function(el){el.classList.remove("is-active","is-dim");});'
        'wires.forEach(function(el){el.classList.remove("is-active","is-dim");});'
        'if(st)st.textContent="悬停器件查看详情 · 点击网络标签高亮连线";'
        "}"
        "function selectNet(netName){"
        "if(activeNet===netName){clearSel();return;}"
        "activeNet=netName;"
        "var hitComps=0;"
        "comps.forEach(function(el){"
        'var list=(el.getAttribute("data-nets")||"").split(",").filter(Boolean);'
        "var hit=list.indexOf(netName)!==-1;"
        'el.classList.toggle("is-active",hit);'
        'el.classList.toggle("is-dim",!hit);'
        "if(hit)hitComps++;"
        "});"
        "nets.forEach(function(el){"
        'var hit=el.getAttribute("data-net")===netName;'
        'el.classList.toggle("is-active",hit);'
        'el.classList.toggle("is-dim",!hit);'
        "});"
        "wires.forEach(function(el){"
        'var hit=el.getAttribute("data-net")===netName;'
        'el.classList.toggle("is-active",hit);'
        'el.classList.toggle("is-dim",!hit);'
        "});"
        'if(st)st.textContent="已高亮网络 "+netName+" ("+hitComps+" 个关联器件) · 再次点击清除";'
        "}"
        "nets.forEach(function(el){"
        'el.addEventListener("click",function(ev){'
        "ev.stopPropagation();"
        'var n=el.getAttribute("data-net");'
        "if(n)selectNet(n);"
        "});"
        "});"
        "if(svg){"
        'svg.addEventListener("click",function(){if(activeNet)clearSel();});'
        "}"
        "function addRow(parent,label,val){"
        "if(!val)return;"
        'var r=document.createElement("div");r.className="qpd-topo-tt-row";'
        'var k=document.createElement("span");k.textContent=label;'
        'var v=document.createElement("strong");v.textContent=val;'
        "r.appendChild(k);r.appendChild(v);parent.appendChild(r);"
        "}"
        "comps.forEach(function(el){"
        'el.addEventListener("mouseenter",function(ev){'
        "if(!tt)return;"
        'tt.textContent="";'
        'var hd=document.createElement("div");hd.className="qpd-topo-tt-head";'
        'var d=document.createElement("span");d.textContent=el.getAttribute("data-comp")||"";'
        'var val=document.createElement("span");val.textContent=el.getAttribute("data-eco")||el.getAttribute("data-value")||"";'
        "hd.appendChild(d);hd.appendChild(val);tt.appendChild(hd);"
        'addRow(tt,"封装 Footprint",el.getAttribute("data-footprint"));'
        'addRow(tt,"立创/型号 Part",el.getAttribute("data-lcsc"));'
        'addRow(tt,"根因灵敏度",el.getAttribute("data-sensitivity"));'
        'addRow(tt,"功耗 / SOA",el.getAttribute("data-soa"));'
        'addRow(tt,"连接网络 Nets",el.getAttribute("data-nets"));'
        'tt.style.display="block";'
        "if(!activeNet){"
        'var cId=el.getAttribute("data-comp");'
        "wires.forEach(function(w){"
        'var hit=w.getAttribute("data-comp")===cId;'
        'w.classList.toggle("is-active",hit);'
        "});"
        "}"
        "});"
        'el.addEventListener("mousemove",function(ev){'
        "if(!tt)return;"
        "var rect=wrap.getBoundingClientRect();"
        "var x=ev.clientX-rect.left+14;"
        "var y=ev.clientY-rect.top+14;"
        "if(x+tt.offsetWidth>rect.width-8)x=Math.max(8,ev.clientX-rect.left-tt.offsetWidth-14);"
        "if(y+tt.offsetHeight>rect.height-8)y=Math.max(8,ev.clientY-rect.top-tt.offsetHeight-14);"
        'tt.style.left=x+"px";tt.style.top=y+"px";'
        "});"
        'el.addEventListener("mouseleave",function(){'
        'if(tt)tt.style.display="none";'
        "if(!activeNet){"
        'wires.forEach(function(w){w.classList.remove("is-active");});'
        "}"
        "});"
        "});"
        "})();"
    )


def render_subcircuit_topology_svg(
    schematic: Any,
    *,
    root_cause: Any = None,
    eco_updates: dict[str, str] | None = None,
    soa_items: Any = None,
    target_nodes: list[str] | None = None,
    max_components: int = 48,
) -> str:
    """Render a self-contained interactive inline SVG Root-Cause Topology Diagram.

    Parameters
    ----------
    schematic:
        Parsed ``SchematicModel`` containing real ``components`` and ``nets``.
        Returns a graceful empty-state fallback if ``None`` or empty.
    root_cause:
        Optional ``RootCauseReport`` (with ``.sensitivities``) or ``list[SensitivityItem]``.
        Top sensitivity contributors receive a red border and signed ``%`` badge.
    eco_updates:
        Optional mapping of ``designator -> new_value`` (or ``"old -> new"``).
        Modified components render an ``old → new`` ECO tag.
    soa_items:
        Optional sequence of ``SoaCheckItem`` objects. ``WARN`` / ``FAIL`` items
        render an amber / red power badge.
    target_nodes:
        Optional list of target or violating net names to highlight on the right rail.
    max_components:
        Maximum number of components to lay out in the diagram (default 48).
    """
    if schematic is None or not getattr(schematic, "components", None):
        return (
            '<div class="empty-state qpd-topo-empty">'
            "暂无原理图连接数据，无法生成子电路拓扑图 (No schematic connectivity available)."
            "</div>"
        )

    comp_map, comp_to_nets, net_to_comps, net_objs = _build_connectivity(schematic)
    if not comp_map:
        return (
            '<div class="empty-state qpd-topo-empty">'
            "原理图中未解析到有效器件 (No valid components in schematic)."
            "</div>"
        )

    sens_map = _extract_sensitivities(root_cause)
    soa_map = _extract_soa_map(soa_items)
    eco_map = _extract_eco_map(eco_updates, comp_map)
    target_set_lower = {str(t).strip().lower() for t in (target_nodes or []) if str(t).strip()}

    total_count = len(comp_map)
    selected = _select_components(
        comp_map,
        comp_to_nets,
        net_to_comps,
        net_objs,
        sens_map,
        eco_map,
        soa_map,
        target_set_lower,
        max(1, int(max_components)),
    )
    sel_set = set(selected)

    layers, active_nets, comp_layer = _compute_signal_flow_layers(
        selected, comp_to_nets, net_to_comps, net_objs, target_set_lower
    )

    # Group nets into left rail (power_in), right rail (target_out), bottom rail (ground),
    # and intermediate columns between component layers.
    left_nets = sorted(n for n, r in active_nets.items() if r == "power_in")
    right_nets = sorted(n for n, r in active_nets.items() if r == "target_out")
    ground_nets = sorted(n for n, r in active_nets.items() if r == "ground")
    signal_nets = sorted(n for n, r in active_nets.items() if r == "signal")

    # Assign each signal net to an inter-layer slot based on average layer of connected comps
    num_comp_cols = len(layers)
    mid_net_buckets: dict[int, list[str]] = defaultdict(list)
    for net_name in signal_nets:
        connected = [c for c in net_to_comps.get(net_name, set()) if c in sel_set]
        if not connected:
            continue
        avg_layer = sum(comp_layer[c] for c in connected) / len(connected)
        # Bucket 0 sits after comp col 0, etc.
        bucket = min(max(0, round(avg_layer)), max(0, num_comp_cols - 1))
        mid_net_buckets[bucket].append(net_name)

    # Geometry constants
    card_w = 148.0
    card_h = 84.0
    card_gap_y = 22.0
    pill_h = 26.0
    pill_gap_y = 14.0
    pad_x = 24.0
    pad_top = 42.0
    pad_bottom = 26.0
    col_gap_x = 52.0

    def _pill_width(label: str) -> float:
        return max(66.0, min(140.0, len(label) * 7.2 + 24.0))

    # Build horizontal track of columns:
    # [left_nets?] -> [comp_col 0] -> [mid_nets 0?] -> [comp_col 1] -> ... -> [right_nets?]
    col_specs: list[tuple[str, Any, float]] = []
    if left_nets:
        w = max(_pill_width(n) for n in left_nets)
        col_specs.append(("net_left", left_nets, w))

    for idx, comp_list in enumerate(layers):
        col_specs.append(("comp", (idx, comp_list), card_w))
        if mid_net_buckets.get(idx):
            w = max(_pill_width(n) for n in mid_net_buckets[idx])
            col_specs.append(("net_mid", mid_net_buckets[idx], w))

    if right_nets:
        w = max(_pill_width(n) for n in right_nets)
        col_specs.append(("net_right", right_nets, w))

    # Compute column x positions and overall canvas height
    col_x: list[float] = []
    cur_x = pad_x
    for _, _, w in col_specs:
        col_x.append(cur_x)
        cur_x += w + col_gap_x
    total_w = max(720.0, cur_x - col_gap_x + pad_x)

    max_col_h = 220.0
    for kind, payload, _ in col_specs:
        if kind == "comp":
            cnt = len(payload[1])
            h = cnt * card_h + max(0, cnt - 1) * card_gap_y
        else:
            cnt = len(payload)
            h = cnt * pill_h + max(0, cnt - 1) * pill_gap_y
        max_col_h = max(max_col_h, h)

    gnd_bar_h = 44.0 if ground_nets else 0.0
    total_h = pad_top + max_col_h + gnd_bar_h + pad_bottom

    # Place components and nets
    comp_pos: dict[str, tuple[float, float]] = {}  # designator -> (x, y) top-left
    net_pos: dict[str, tuple[float, float, float, float]] = {}  # net -> (x, y, w, h)

    for (kind, payload, col_w), x0 in zip(col_specs, col_x):
        if kind == "comp":
            comp_list = payload[1]
            col_h = len(comp_list) * card_h + max(0, len(comp_list) - 1) * card_gap_y
            y0 = pad_top + (max_col_h - col_h) / 2.0
            for i, des in enumerate(comp_list):
                comp_pos[des] = (x0, y0 + i * (card_h + card_gap_y))
        else:
            net_list = payload
            col_h = len(net_list) * pill_h + max(0, len(net_list) - 1) * pill_gap_y
            y0 = pad_top + (max_col_h - col_h) / 2.0
            for i, net_name in enumerate(net_list):
                pw = _pill_width(net_name)
                px = x0 + (col_w - pw) / 2.0
                net_pos[net_name] = (px, y0 + i * (pill_h + pill_gap_y), pw, pill_h)

    # Place ground net pills along the bottom rail
    if ground_nets:
        gnd_y = pad_top + max_col_h + 14.0
        total_gnd_w = sum(_pill_width(n) for n in ground_nets) + max(0, len(ground_nets) - 1) * 16.0
        gx = (total_w - total_gnd_w) / 2.0
        for net_name in ground_nets:
            pw = _pill_width(net_name)
            net_pos[net_name] = (gx, gnd_y, pw, pill_h)
            gx += pw + 16.0

    # Column stage headers
    headers_svg: list[str] = []
    for (kind, payload, col_w), x0 in zip(col_specs, col_x):
        cx = x0 + col_w / 2.0
        if kind == "net_left":
            label = "INPUT / POWER"
        elif kind == "net_right":
            label = "TARGET / OUTPUT"
        elif kind == "net_mid":
            label = "SIGNAL NETS"
        else:
            idx = payload[0]
            label = f"STAGE {idx + 1}"
        headers_svg.append(
            f'<text x="{cx:.1f}" y="22" text-anchor="middle" fill="#64748b" '
            f'font-size="10" font-weight="700" letter-spacing="0.06em">{_esc(label)}</text>'
        )

    # Render wires (bezier curves connecting each component to its connected net pills)
    wires_svg: list[str] = []
    for des in selected:
        if des not in comp_pos:
            continue
        cx0, cy0 = comp_pos[des]
        comp_cy = cy0 + card_h / 2.0
        for net_name in sorted(comp_to_nets.get(des, set())):
            if net_name not in net_pos:
                continue
            nx, ny, nw, nh = net_pos[net_name]
            net_cx = nx + nw / 2.0
            net_cy = ny + nh / 2.0
            role = active_nets.get(net_name, "signal")

            wire_cls = "qpd-topo-wire"
            if role == "ground":
                wire_cls += " is-ground"
            elif role == "target_out":
                wire_cls += " is-target"

            if role == "ground":
                sx = cx0 + card_w / 2.0
                sy = cy0 + card_h
                ex = net_cx
                ey = ny
                my = (sy + ey) / 2.0
                d_path = f"M {sx:.1f},{sy:.1f} C {sx:.1f},{my:.1f} {ex:.1f},{my:.1f} {ex:.1f},{ey:.1f}"
            else:
                if net_cx < cx0 + card_w / 2.0:
                    sx, sy = cx0, comp_cy
                    ex, ey = nx + nw, net_cy
                else:
                    sx, sy = cx0 + card_w, comp_cy
                    ex, ey = nx, net_cy
                mx = (sx + ex) / 2.0
                d_path = f"M {sx:.1f},{sy:.1f} C {mx:.1f},{sy:.1f} {mx:.1f},{ey:.1f} {ex:.1f},{ey:.1f}"

            wires_svg.append(
                f'<path class="{wire_cls}" data-net="{_esc(net_name)}" '
                f'data-comp="{_esc(des)}" d="{d_path}"/>'
            )

    # Render net pills
    nets_svg: list[str] = []
    for net_name, (nx, ny, nw, nh) in net_pos.items():
        role = active_nets.get(net_name, "signal")
        cls = "qpd-topo-net"
        text_fill = "#e2e8f0"
        if role == "power_in":
            cls += " is-power"
            text_fill = "#7dd3fc"
        elif role == "target_out":
            cls += " is-target"
            text_fill = "#fdba74"
        elif role == "ground":
            cls += " is-ground"
            text_fill = "#94a3b8"

        disp_net = net_name if len(net_name) <= 16 else net_name[:15] + "…"
        nets_svg.append(
            f'<g class="{cls}" data-net="{_esc(net_name)}">'
            f'<rect class="qpd-topo-net-pill" x="{nx:.1f}" y="{ny:.1f}" '
            f'width="{nw:.1f}" height="{nh:.1f}" rx="13"/>'
            f'<text x="{nx + nw / 2.0:.1f}" y="{ny + nh / 2.0 + 4:.1f}" '
            f'text-anchor="middle" fill="{text_fill}" font-size="11" '
            f'font-family="ui-monospace,Consolas,monospace" font-weight="600">'
            f"{_esc(disp_net)}</text>"
            "</g>"
        )

    # Render component cards with inline schematic glyphs and badges
    comps_svg: list[str] = []
    for des in selected:
        if des not in comp_pos:
            continue
        comp = comp_map[des]
        x0, y0 = comp_pos[des]
        glyph_kind = _classify_glyph(comp)
        val = str(getattr(comp, "value", "") or "").strip()
        footprint = str(getattr(comp, "footprint", "") or "").strip()
        attrs = getattr(comp, "attributes", None) or {}
        lcsc = (
            str(getattr(comp, "supplier_part", "") or "").strip()
            or str(attrs.get("Supplier Part") or attrs.get("LCSC") or "").strip()
            or str(getattr(comp, "manufacturer_part", "") or "").strip()
        )
        nets_sorted = sorted(comp_to_nets.get(des, set()))
        nets_csv = ",".join(nets_sorted)

        sens = sens_map.get(des)
        is_root_cause = bool(sens and sens.get("is_root_cause"))
        eco = eco_map.get(des)
        soa = soa_map.get(des)
        soa_status = str(soa.get("status", "")).upper() if soa else ""

        comp_cls = ["qpd-topo-comp"]
        glyph_stroke = "#94a3b8"
        if is_root_cause:
            comp_cls.append("is-root-cause")
            glyph_stroke = "#f87171"
        if eco is not None:
            comp_cls.append("is-eco")
            if not is_root_cause:
                glyph_stroke = "#4ade80"
        if soa_status == "FAIL":
            comp_cls.append("is-soa-fail")
        elif soa_status == "WARN":
            comp_cls.append("is-soa-warn")

        sens_text = ""
        if sens is not None:
            m_name = f" ({sens['metric_name']})" if sens.get("metric_name") else ""
            sens_text = f"{_fmt_pct(sens['sensitivity_pct'])}{m_name}"

        eco_text = f"{eco[0]} → {eco[1]}" if eco is not None else ""

        soa_text = ""
        if soa is not None:
            p_str = _fmt_power_w(soa.get("measured_power_w"))
            soa_text = f"{soa_status} {p_str}".strip()
            if soa.get("recommendation"):
                soa_text += f" · {soa['recommendation']}"

        # Badges inside / around the card
        badges_svg: list[str] = []
        if is_root_cause and sens is not None:
            pct_label = _fmt_pct(sens["sensitivity_pct"])
            bw = max(46.0, len(pct_label) * 6.5 + 12.0)
            bx = x0 + card_w - bw - 4.0
            by = y0 - 9.0
            badges_svg.append(
                f'<rect class="qpd-badge-rc" x="{bx:.1f}" y="{by:.1f}" '
                f'width="{bw:.1f}" height="17" rx="8" fill="#ef4444"/>'
                f'<text x="{bx + bw / 2.0:.1f}" y="{by + 12:.1f}" text-anchor="middle" '
                'fill="#ffffff" font-size="10" font-family="ui-monospace,Consolas,monospace" '
                f'font-weight="700">{_esc(pct_label)}</text>'
            )

        if soa_status in {"WARN", "FAIL"}:
            p_str = _fmt_power_w(soa.get("measured_power_w")) if soa else ""
            soa_label = f"SOA {soa_status}" + (f" {p_str}" if p_str else "")
            bw = max(58.0, len(soa_label) * 6.0 + 12.0)
            bx = x0 + card_w - bw - 4.0
            by = y0 + card_h - 9.0
            fill = "#ef4444" if soa_status == "FAIL" else "#f59e0b"
            txt_color = "#ffffff" if soa_status == "FAIL" else "#0f172a"
            badges_svg.append(
                f'<rect class="qpd-badge-soa" x="{bx:.1f}" y="{by:.1f}" '
                f'width="{bw:.1f}" height="17" rx="8" fill="{fill}"/>'
                f'<text x="{bx + bw / 2.0:.1f}" y="{by + 12:.1f}" text-anchor="middle" '
                f'fill="{txt_color}" font-size="9.5" font-family="ui-monospace,Consolas,monospace" '
                f'font-weight="700">{_esc(soa_label)}</text>'
            )

        # Value line: show ECO old → new if modified, else component value
        if eco is not None:
            disp_val = eco_text if len(eco_text) <= 20 else eco_text[:19] + "…"
            val_svg = (
                f'<text class="qpd-eco-label" x="{x0 + card_w / 2.0:.1f}" y="{y0 + card_h - 10:.1f}" '
                'text-anchor="middle" fill="#4ade80" font-size="10.5" '
                f'font-family="ui-monospace,Consolas,monospace" font-weight="700">{_esc(disp_val)}</text>'
            )
        else:
            disp_val = val if len(val) <= 18 else val[:17] + "…"
            val_svg = (
                f'<text x="{x0 + card_w / 2.0:.1f}" y="{y0 + card_h - 10:.1f}" '
                'text-anchor="middle" fill="#94a3b8" font-size="10.5" '
                f'font-family="ui-monospace,Consolas,monospace">{_esc(disp_val)}</text>'
            )

        glyph_svg = _render_glyph_svg(glyph_kind, x0 + card_w / 2.0, y0 + 44.0, glyph_stroke)

        comps_svg.append(
            f'<g class="{" ".join(comp_cls)}" '
            f'data-comp="{_esc(des)}" '
            f'data-nets="{_esc(nets_csv)}" '
            f'data-value="{_esc(val)}" '
            f'data-footprint="{_esc(footprint)}" '
            f'data-lcsc="{_esc(lcsc)}" '
            f'data-sensitivity="{_esc(sens_text)}" '
            f'data-eco="{_esc(eco_text)}" '
            f'data-soa="{_esc(soa_text)}">'
            f'<rect class="qpd-topo-comp-bg" x="{x0:.1f}" y="{y0:.1f}" '
            f'width="{card_w:.1f}" height="{card_h:.1f}" rx="10"/>'
            f'<text x="{x0 + 10:.1f}" y="{y0 + 17:.1f}" fill="#e6edf7" font-size="12" '
            f'font-family="ui-monospace,Consolas,monospace" font-weight="700">{_esc(des)}</text>'
            f"{glyph_svg}"
            f"{val_svg}"
            f"{''.join(badges_svg)}"
            "</g>"
        )

    wrap_id = f"qpd-topo-{uuid.uuid4().hex[:8]}"
    trunc_note = (
        f' <span class="qpd-topo-key">(已展示关键 {len(selected)}/{total_count} 器件)</span>'
        if len(selected) < total_count
        else ""
    )

    return (
        f'<div class="qpd-topo-wrap" id="{wrap_id}">'
        f"<style>{_TOPO_STYLE}</style>"
        '<div class="qpd-topo-toolbar">'
        '<div class="qpd-topo-legend">'
        '<span class="qpd-topo-key"><span class="qpd-topo-dot" style="background:#ef4444"></span>根因器件 (Root Cause)</span>'
        '<span class="qpd-topo-key"><span class="qpd-topo-dot" style="background:#f97316"></span>目标/违规网络 (Target Net)</span>'
        '<span class="qpd-topo-key"><span class="qpd-topo-dot" style="background:#22c55e"></span>ECO 改参 (old → new)</span>'
        '<span class="qpd-topo-key"><span class="qpd-topo-dot" style="background:#f59e0b"></span>SOA 降额告警</span>'
        f"{trunc_note}"
        "</div>"
        '<div class="qpd-topo-status">悬停器件查看详情 · 点击网络标签高亮连线</div>'
        "</div>"
        '<div class="qpd-topo-stage">'
        f'<svg class="qpd-topo-svg" viewBox="0 0 {total_w:.0f} {total_h:.0f}" '
        'role="img" aria-label="Root-Cause Subcircuit Topology Map">'
        f'<g class="qpd-topo-headers">{"".join(headers_svg)}</g>'
        f'<g class="qpd-topo-wires">{"".join(wires_svg)}</g>'
        f'<g class="qpd-topo-nets">{"".join(nets_svg)}</g>'
        f'<g class="qpd-topo-comps">{"".join(comps_svg)}</g>'
        "</svg>"
        "</div>"
        '<div class="qpd-topo-tooltip"></div>'
        f"<script>{_build_inline_js(wrap_id)}</script>"
        "</div>"
    )
