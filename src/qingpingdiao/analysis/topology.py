"""Topology-level defect diagnosis and safe SPICE netlist patching."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable

from qingpingdiao.analysis.schemas import TopologyFinding
from qingpingdiao.eda.eprj3_parser import format_spice_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel, SchematicNet, StaticIssue
from qingpingdiao.spice.schemas import SimulationResult

_GROUND_NAMES = frozenset({"0", "gnd", "agnd", "dgnd", "pgnd", "vss", "gnd_earth", "earth"})
_SUPPLY_RAIL_RE = re.compile(
    r"^(?:\+|-)?(?:vcc|vdd|vin|vbus|vbat|avcc|dvcc|avdd|dvdd|3v3|3\.3v|5v|12v|24v|1v8|1\.8v|2v5|2\.5v)(?:_.*)?$",
    re.IGNORECASE,
)
_CRITICAL_PIN_RE = re.compile(
    r"^(?:vcc|vdd|vss|gnd|vin|v\+|v-|in\+|in-|out|vout|fb|en|enable|gate|base|clk|rst|reset)$",
    re.IGNORECASE,
)
_OPAMP_HINT_RE = re.compile(
    r"(?:opamp|op-amp|lm358|lm324|tl07[124]|tl08[124]|opa\d+|ne553[24]|mcp6\d+|ad8\d+|ina\d+|lmv\d+)",
    re.IGNORECASE,
)
_POLARIZED_CAP_HINT_RE = re.compile(
    r"(?:electrolytic|tantalum|polar|c_pol|cp_|cap_pol|al_elec|smd_elec)",
    re.IGNORECASE,
)
_CONTROL_RE = re.compile(r"^\s*\.control\b", re.IGNORECASE)
_END_RE = re.compile(r"^\s*\.end\b", re.IGNORECASE)


def _sanitize_node(node: str) -> str:
    cleaned = node.strip()
    if not cleaned or cleaned.lower() in _GROUND_NAMES:
        return "0"
    sanitized = re.sub(r"[^A-Za-z0-9_]", "_", cleaned)
    return sanitized or "0"


def _is_ground_name(name: str) -> bool:
    return name.strip().lower() in _GROUND_NAMES


def _is_supply_rail(net: SchematicNet) -> bool:
    if net.is_ground or _is_ground_name(net.name) or _is_ground_name(net.spice_node):
        return False
    return bool(net.is_power or _SUPPLY_RAIL_RE.match(net.name.strip()))


def _extract_waveform_node(key: str) -> str:
    """Extract bare node name from ngspice vector keys like ``v(vout)`` or ``vout``."""
    stripped = key.strip()
    match = re.match(r"^[vi]\((.+)\)$", stripped, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return stripped


def _is_voltage_waveform(key: str) -> bool:
    low = key.strip().lower()
    return not (low.startswith("i(") or low.endswith("#branch"))


def _get_static_issues(schematic: SchematicModel) -> list[StaticIssue]:
    issues = getattr(schematic, "issues", None)
    if issues:
        return list(issues)
    legacy = getattr(schematic, "static_issues", None)
    if legacy:
        return list(legacy)
    return []


def _is_opamp_component(comp: SchematicComponent) -> bool:
    text = " ".join(
        [
            comp.value,
            comp.manufacturer_part,
            comp.footprint,
            " ".join(comp.attributes.values()),
        ]
    )
    if _OPAMP_HINT_RE.search(text):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return ({"IN+", "IN-"} <= pin_names or {"+", "-"} <= pin_names) and (
        "OUT" in pin_names or "VOUT" in pin_names
    )


def _is_polarized_cap(comp: SchematicComponent) -> bool:
    if not comp.designator.strip().upper().startswith("C"):
        return False
    text = " ".join(
        [
            comp.value,
            comp.footprint,
            comp.manufacturer_part,
            " ".join(f"{k}:{v}" for k, v in comp.attributes.items()),
        ]
    )
    if _POLARIZED_CAP_HINT_RE.search(text):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return bool({"+" , "-"} <= pin_names or {"ANODE", "CATHODE"} <= pin_names)


def _check_fatal_wiring(schematic: SchematicModel) -> list[TopologyFinding]:
    """Convert fatal static issues and reversed-polarity defects into non-auto-fixable findings."""
    findings: list[TopologyFinding] = []
    power_nodes = {
        net.spice_node.lower() for net in schematic.nets.values() if _is_supply_rail(net)
    } | {
        net.name.lower() for net in schematic.nets.values() if _is_supply_rail(net)
    }

    for issue in _get_static_issues(schematic):
        code_upper = issue.code.strip().upper()
        if code_upper == "POWER_GND_SHORT":
            findings.append(
                TopologyFinding(
                    code="POWER_GND_SHORT",
                    severity="fatal",
                    title="Power-to-Ground Short Circuit",
                    affected_designators=[issue.component] if issue.component else [],
                    affected_nets=[issue.net] if issue.net else [],
                    root_cause=issue.message or "Power rail is directly shorted to ground.",
                    safe_to_auto_fix=False,
                    proposed_patch=(
                        "Auto-fix refused: inspect schematic wiring and remove the short "
                        "between the power rail and ground."
                    ),
                )
            )
        elif code_upper == "FLOATING_PIN":
            pin_label = (issue.pin or "").strip()
            comp_obj = schematic.get_component(issue.component) if issue.component else None
            pin_name = ""
            is_nc_pin = False
            if comp_obj and pin_label:
                for p in comp_obj.pins:
                    if p.pin_number == pin_label or p.pin_name == pin_label:
                        pin_name = p.pin_name
                        is_nc_pin = bool(p.no_connect) or bool(
                            re.fullmatch(
                                r"(?:NC\d*|N\.?C\.?\d*|DNC\d*|NO[_\s-]?CONN(?:ECT)?)",
                                (p.pin_name or "").strip(),
                                re.IGNORECASE,
                            )
                        )
                        break
            if is_nc_pin:
                continue
            is_severe = (
                issue.severity == "error"
                or bool(_CRITICAL_PIN_RE.match(pin_name))
                or bool(_CRITICAL_PIN_RE.match(pin_label))
            )
            findings.append(
                TopologyFinding(
                    code="FLOATING_PIN",
                    severity="fatal" if is_severe else "warning",
                    title=(
                        "Severe Floating Critical Pin"
                        if is_severe
                        else "Floating Unconnected Pin"
                    ),
                    affected_designators=[issue.component] if issue.component else [],
                    affected_nets=[issue.net] if issue.net else [],
                    root_cause=issue.message or f"Pin {pin_label} is floating.",
                    safe_to_auto_fix=False,
                    proposed_patch=(
                        "Auto-fix refused: connect the floating pin to its intended net or "
                        "explicitly terminate it in the schematic."
                    ),
                )
            )

    # Check reversed diode / polarized capacitor polarity
    for comp in schematic.components:
        des_upper = comp.designator.strip().upper()
        attrs_lower = {k.strip().lower(): v.strip().lower() for k, v in comp.attributes.items()}

        explicit_reversed = (
            attrs_lower.get("polarity") in {"reversed", "reverse", "inverted"}
            or attrs_lower.get("polarity_reversed") in {"true", "1", "yes"}
            or attrs_lower.get("reversed") in {"true", "1", "yes"}
        )

        inferred_reversed = False
        affected_nets: list[str] = []
        reason = ""

        if _is_polarized_cap(comp) and len(comp.pins) >= 2:
            pos_pin = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"+", "POS", "ANODE", "P", "1"}),
                None,
            )
            neg_pin = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"-", "NEG", "CATHODE", "N", "2"}),
                None,
            )
            if pos_pin and neg_pin:
                pos_is_gnd = _is_ground_name(pos_pin.spice_node) or _is_ground_name(pos_pin.net_name)
                neg_is_pwr = (
                    neg_pin.spice_node.lower() in power_nodes
                    or neg_pin.net_name.lower() in power_nodes
                    or bool(_SUPPLY_RAIL_RE.match(neg_pin.net_name.strip()))
                )
                if pos_is_gnd and neg_is_pwr:
                    inferred_reversed = True
                    affected_nets = [neg_pin.net_name, pos_pin.net_name]
                    reason = (
                        f"Polarized capacitor {comp.designator} has positive terminal on "
                        f"'{pos_pin.net_name}' (GND) and negative terminal on positive rail "
                        f"'{neg_pin.net_name}'."
                    )

        elif des_upper.startswith("D") and len(comp.pins) >= 2:
            anode = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"A", "ANODE", "+", "1"}),
                None,
            )
            cathode = next(
                (p for p in comp.pins if p.pin_name.strip().upper() in {"K", "C", "CATHODE", "-", "2"}),
                None,
            )
            if anode and cathode:
                anode_is_pwr = (
                    anode.spice_node.lower() in power_nodes
                    or anode.net_name.lower() in power_nodes
                    or bool(_SUPPLY_RAIL_RE.match(anode.net_name.strip()))
                )
                cathode_is_gnd = _is_ground_name(cathode.spice_node) or _is_ground_name(
                    cathode.net_name
                )
                if anode_is_pwr and cathode_is_gnd:
                    inferred_reversed = True
                    affected_nets = [anode.net_name, cathode.net_name]
                    reason = (
                        f"Diode {comp.designator} is forward-biased directly from power rail "
                        f"'{anode.net_name}' to ground '{cathode.net_name}' (likely reversed)."
                    )

        if explicit_reversed or inferred_reversed:
            if not affected_nets:
                affected_nets = [p.net_name for p in comp.pins if p.net_name]
            if not reason:
                reason = (
                    f"Component {comp.designator} ({comp.value or 'polarized part'}) is "
                    "annotated with reversed polarity."
                )
            findings.append(
                TopologyFinding(
                    code="REVERSED_POLARITY",
                    severity="fatal",
                    title=f"Reversed Polarity on {comp.designator}",
                    affected_designators=[comp.designator],
                    affected_nets=affected_nets,
                    root_cause=reason,
                    safe_to_auto_fix=False,
                    proposed_patch=(
                        f"Auto-fix refused: flip component {comp.designator} polarity in "
                        "the schematic before re-simulating."
                    ),
                )
            )

    return findings


def _find_supply_node_name(schematic: SchematicModel) -> str:
    for net in schematic.nets.values():
        if _is_supply_rail(net):
            return _sanitize_node(net.spice_node or net.name)
    return "vcc"


def _check_opamp_clipping(
    schematic: SchematicModel,
    sim_result: SimulationResult | None,
    supply_v: float,
) -> list[TopologyFinding]:
    """Detect single-supply op-amp output clipping near 0 V or supply_v."""
    if (
        sim_result is None
        or not sim_result.ok
        or sim_result.sim_type == "ac"
        or not sim_result.waveforms
    ):
        return []

    opamps = [c for c in schematic.components if _is_opamp_component(c)]
    opamp_out_nodes: dict[str, list[str]] = {}
    for comp in opamps:
        for pin in comp.pins:
            if pin.pin_name.strip().upper() in {"OUT", "VOUT", "O", "OUTPUT"}:
                node_key = _sanitize_node(pin.spice_node or pin.net_name).lower()
                opamp_out_nodes.setdefault(node_key, []).append(comp.designator)

    supply_node = _find_supply_node_name(schematic)
    findings: list[TopologyFinding] = []
    seen_nodes: set[str] = set()

    for wf_key, samples in sim_result.waveforms.items():
        if not _is_voltage_waveform(wf_key) or len(samples) < 5:
            continue
        raw_node = _extract_waveform_node(wf_key)
        node_norm = _sanitize_node(raw_node).lower()
        if node_norm in seen_nodes or _is_ground_name(node_norm):
            continue

        matched_opamps = opamp_out_nodes.get(node_norm, [])
        is_known_opamp_out = bool(matched_opamps)

        # Skip static power rails unless explicitly mapped to an op-amp output pin
        if not is_known_opamp_out and _SUPPLY_RAIL_RE.match(raw_node):
            continue

        y_min = min(samples)
        y_max = max(samples)
        ptp = y_max - y_min

        # If not explicitly mapped to an op-amp output pin, require dynamic swing so DC rails don't trigger
        if not is_known_opamp_out and ptp < 0.1:
            continue

        # Also skip waveforms when no op-amp exists and node isn't an output-like name
        if not opamps and not is_known_opamp_out:
            low_name = raw_node.lower()
            if not any(tok in low_name for tok in ("out", "amp", "op", "vo")):
                continue

        n = len(samples)
        low_clip_ratio = sum(1 for y in samples if y <= 0.05) / n
        high_clip_ratio = sum(1 for y in samples if y >= supply_v - 0.05) / n

        if low_clip_ratio > 0.10 or high_clip_ratio > 0.10:
            seen_nodes.add(node_norm)
            reasons: list[str] = []
            if low_clip_ratio > 0.10:
                reasons.append(f"{low_clip_ratio * 100:.1f}% of samples clipped near 0 V")
            if high_clip_ratio > 0.10:
                reasons.append(
                    f"{high_clip_ratio * 100:.1f}% of samples clipped near {supply_v:g} V"
                )
            affected_des = matched_opamps or [c.designator for c in opamps]
            mid_v = supply_v / 2.0
            patch_lines = [
                f"* Topology patch: mid-rail bias divider ({mid_v:g}V) for single-supply op-amp",
                f"R_QPD_BIAS_TOP {supply_node} vref_mid 100k",
                "R_QPD_BIAS_BOT vref_mid 0 100k",
                "C_QPD_BIAS_BYP vref_mid 0 10u",
            ]
            findings.append(
                TopologyFinding(
                    code="OPAMP_RAIL_CLIPPING",
                    severity="error",
                    title=f"Single-Supply Op-Amp Rail Clipping on {raw_node}",
                    affected_designators=affected_des,
                    affected_nets=[raw_node],
                    root_cause=(
                        f"Waveform '{wf_key}' exhibits rail clipping ({'; '.join(reasons)}) "
                        f"under a {supply_v:g} V single supply; AC signal lacks mid-rail DC bias."
                    ),
                    safe_to_auto_fix=True,
                    proposed_patch=(
                        f"Inject a 100k/100k mid-rail bias divider (vref_mid = {mid_v:g} V) "
                        "with 10uF bypass capacitor to center the op-amp operating point."
                    ),
                    patch_spice_lines=patch_lines,
                )
            )

    return findings


def _estimate_snubber_values(
    schematic: SchematicModel,
    node_name: str,
) -> tuple[str, str, list[str]]:
    """Estimate RC snubber R and C values from schematic L/C on node_name, with safe defaults."""
    node_norm = _sanitize_node(node_name).lower()
    l_val: float | None = None
    c_val: float | None = None
    designators: list[str] = []

    for comp in schematic.components:
        des_upper = comp.designator.strip().upper()
        connected = any(
            _sanitize_node(p.spice_node or p.net_name).lower() == node_norm for p in comp.pins
        )
        if not connected:
            continue
        if des_upper.startswith(("L", "C", "Q", "M")):
            designators.append(comp.designator)
        if des_upper.startswith("L") and comp.numeric_value and comp.numeric_value > 0:
            l_val = comp.numeric_value
        elif des_upper.startswith("C") and comp.numeric_value and comp.numeric_value > 0:
            c_val = comp.numeric_value

    if l_val is not None and c_val is not None:
        z0 = math.sqrt(l_val / c_val)
        # Middlebrook optimal parallel RC damper (n = C_d / C = 5 => R_d ~= 0.65 * Z0)
        r_snub = max(0.5, min(1000.0, 0.65 * z0))
        c_snub = max(1e-9, min(220e-6, 5.0 * c_val))
        return format_spice_value(r_snub), format_spice_value(c_snub), designators

    return "10", "4.7u", designators


def _check_excessive_ringing(
    schematic: SchematicModel,
    sim_result: SimulationResult | None,
) -> list[TopologyFinding]:
    """Detect transient overshoot >20% or sustained oscillation and propose an RC snubber."""
    if (
        sim_result is None
        or not sim_result.ok
        or sim_result.sim_type not in ("tran", "temp_sweep", "monte_carlo")
        or not sim_result.waveforms
    ):
        return []

    findings: list[TopologyFinding] = []
    seen_nodes: set[str] = set()

    for wf_key, samples in sim_result.waveforms.items():
        if not _is_voltage_waveform(wf_key) or len(samples) < 12:
            continue
        raw_node = _extract_waveform_node(wf_key)
        node_clean = _sanitize_node(raw_node)
        node_norm = node_clean.lower()
        if node_norm in seen_nodes or _is_ground_name(node_norm):
            continue

        tail_start = max(1, int(len(samples) * 0.8))
        v_init = samples[0]
        v_steady = sum(samples[tail_start:]) / len(samples[tail_start:])
        step_amp = abs(v_steady - v_init)

        overshoot_pct = 0.0
        if step_amp > 0.05:
            if v_steady > v_init:
                overshoot_pct = max(0.0, (max(samples) - v_steady) / step_amp * 100.0)
            else:
                overshoot_pct = max(0.0, (v_steady - min(samples)) / step_amp * 100.0)

        # Count zero-crossings around v_steady across the settled/ringing window
        mid_idx = max(1, len(samples) // 5)
        ring_window = samples[mid_idx:]
        amp_thresh = max(0.05, 0.10 * max(step_amp, abs(v_steady), 0.5))
        crossings = 0
        prev_sign = 0
        for y in ring_window:
            diff = y - v_steady
            if abs(diff) < amp_thresh * 0.25:
                continue
            sign = 1 if diff > 0 else -1
            if prev_sign != 0 and sign != prev_sign:
                crossings += 1
            prev_sign = sign
        window_ptp = max(ring_window) - min(ring_window)
        sustained_osc = crossings >= 4 and window_ptp > amp_thresh

        if overshoot_pct > 20.0 or sustained_osc:
            seen_nodes.add(node_norm)
            r_str, c_str, des_list = _estimate_snubber_values(schematic, raw_node)
            snub_node = f"qpd_snub_{node_clean}"
            patch_lines = [
                f"* Topology patch: RC snubber damping network on {node_clean}",
                f"R_QPD_SNUB_{node_clean} {node_clean} {snub_node} {r_str}",
                f"C_QPD_SNUB_{node_clean} {snub_node} 0 {c_str}",
            ]
            details: list[str] = []
            if overshoot_pct > 20.0:
                details.append(f"overshoot={overshoot_pct:.1f}% (>20%)")
            if sustained_osc:
                details.append(
                    f"sustained oscillation ({crossings} crossings, Vpp={window_ptp:.3f} V)"
                )
            findings.append(
                TopologyFinding(
                    code="EXCESSIVE_RINGING",
                    severity="error" if overshoot_pct > 35.0 else "warning",
                    title=f"Excessive Transient Ringing on {raw_node}",
                    affected_designators=des_list,
                    affected_nets=[raw_node],
                    root_cause=(
                        f"Node '{raw_node}' exhibits underdamped transient ringing "
                        f"({', '.join(details)})."
                    ),
                    safe_to_auto_fix=True,
                    proposed_patch=(
                        f"Add RC snubber (R={r_str}, C={c_str}) from {node_clean} to GND "
                        "or insert a series gate damping resistor to damp LC resonance."
                    ),
                    patch_spice_lines=patch_lines,
                )
            )

    return findings


def _check_missing_decoupling(schematic: SchematicModel) -> list[TopologyFinding]:
    """Check that every non-ground supply rail has at least one decoupling capacitor to ground."""
    findings: list[TopologyFinding] = []
    caps = [c for c in schematic.components if c.designator.strip().upper().startswith("C")]

    for net in schematic.nets.values():
        if not _is_supply_rail(net):
            continue
        rail_keys = {
            _sanitize_node(net.name).lower(),
            _sanitize_node(net.spice_node).lower(),
        }
        has_decap = False
        for cap in caps:
            pin_nodes = {
                _sanitize_node(p.spice_node or p.net_name).lower() for p in cap.pins
            }
            if (pin_nodes & rail_keys) and ("0" in pin_nodes):
                has_decap = True
                break

        if not has_decap:
            node_clean = _sanitize_node(net.spice_node or net.name)
            findings.append(
                TopologyFinding(
                    code="MISSING_DECOUPLING",
                    severity="warning",
                    title=f"Missing Decoupling Capacitance on {net.name}",
                    affected_designators=[],
                    affected_nets=[net.name],
                    root_cause=(
                        f"Supply rail '{net.name}' has no decoupling or bulk capacitor "
                        "connected to ground."
                    ),
                    safe_to_auto_fix=True,
                    proposed_patch=(
                        f"Place a 100nF ceramic decoupling capacitor between {net.name} and GND."
                    ),
                    patch_spice_lines=[
                        f"* Topology patch: 100nF decoupling capacitor on {node_clean}",
                        f"C_QPD_DECAP_{node_clean} {node_clean} 0 100n",
                    ],
                )
            )

    return findings


def diagnose_topology(
    schematic: SchematicModel,
    sim_result: SimulationResult | None = None,
    supply_v: float = 5.0,
) -> list[TopologyFinding]:
    """Run topology-level defect rules across static schematic data and simulation waveforms."""
    findings: list[TopologyFinding] = []
    findings.extend(_check_fatal_wiring(schematic))
    findings.extend(_check_opamp_clipping(schematic, sim_result, supply_v=supply_v))
    findings.extend(_check_excessive_ringing(schematic, sim_result))
    findings.extend(_check_missing_decoupling(schematic))
    return findings


def apply_topology_patch_to_netlist(
    netlist: str,
    findings: Iterable[TopologyFinding],
) -> tuple[str, list[str]]:
    """Safely inject ``safe_to_auto_fix=True`` patches before ``.control`` / ``.end``.

    If any ``fatal`` finding is present, auto-patching is explicitly refused and the
    original netlist is returned unchanged alongside the refusal messages.
    """
    finding_list = list(findings)
    fatal_findings = [f for f in finding_list if f.severity == "fatal"]
    if fatal_findings:
        refusals = [
            f"REFUSED (fatal): {f.code} - {f.title}" for f in fatal_findings
        ]
        return netlist, refusals

    patch_lines: list[str] = []
    notes: list[str] = []
    for finding in finding_list:
        if not finding.safe_to_auto_fix:
            notes.append(f"REFUSED (unsafe): {finding.code} - {finding.title}")
            continue
        if not finding.patch_spice_lines:
            continue
        patch_lines.extend(finding.patch_spice_lines)
        notes.append(f"APPLIED: {finding.code} ({len(finding.patch_spice_lines)} lines)")

    if not patch_lines:
        return netlist, notes

    lines = netlist.splitlines()
    insert_idx: int | None = None
    for idx, line in enumerate(lines):
        if _CONTROL_RE.match(line):
            insert_idx = idx
            break
    if insert_idx is None:
        for idx, line in enumerate(lines):
            if _END_RE.match(line):
                insert_idx = idx
                break

    if insert_idx is None:
        patched_lines = lines + patch_lines
    else:
        patched_lines = lines[:insert_idx] + patch_lines + lines[insert_idx:]

    trailing_nl = "\n" if netlist.endswith("\n") else ""
    return "\n".join(patched_lines) + trailing_nl, notes
