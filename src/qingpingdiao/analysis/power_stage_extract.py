"""Extract real Buck LC or FOC current-sense power-stage parameters from JLCEDA schematics."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from qingpingdiao.eda.eprj3_parser import (
    _rcl_designator_kind,
    decode_smd_mpn_value,
    extract_plaintext_passive_value,
    is_ground_net,
    is_power_net,
    parse_engineering_value,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.eda.models import SchematicComponent, SchematicModel

# Acceptable physical ranges for power-stage passives
_IND_MIN_H = 1e-6  # 1 uH
_IND_MAX_H = 1e-2  # 10 mH
_CAP_MIN_F = 1e-6  # 1 uF
_CAP_MAX_F = 5e-2  # 50 mF
_SHUNT_MIN_OHM = 5e-4  # 0.5 mOhm
_SHUNT_MAX_OHM = 5e-2  # 50 mOhm

# Patterns for non-inductor / EMI / switching / CSA recognition
_NON_POWER_IND_RE = re.compile(
    r"(?:FERRITE|BEAD|BLM\d|MPZ\d|UPZ\d|FCM\d|FBM[JH]\d|CBG\d|LED|NCD\d{4})",
    re.IGNORECASE,
)
_EMI_DESIGNATOR_RE = re.compile(r"(?:EMI|FILT|CMC|CHOK|FB)", re.IGNORECASE)
_BUCK_DESIGNATOR_RE = re.compile(r"(?:BUCK|PWR|POWER|MAIN|SW|DCDC|OUT)", re.IGNORECASE)
_SW_NET_RE = re.compile(r"(?:^|_)(?:SW|LX|PH|PHASE|SWITCH|BUCK_SW)(?:$|_|\d)", re.IGNORECASE)
_IN_RAIL_RE = re.compile(r"(?:IN|VIN|BUS|BAT|PROT|PWR|PVDD|DCBUS|VBUS|SYS)", re.IGNORECASE)
_SHUNT_HINT_RE = re.compile(r"(?:SHUNT|CS|ISEN|SENSE|CURR|IA|IB|IC|IBUS)", re.IGNORECASE)
_CSA_OPAMP_RE = re.compile(
    r"(?:RS62[124]|INA\d+|LM358|LM324|TLV\d+|OPA\d+|AD8\d+|MCP6\d+|MAX4\d+|"
    r"TSC\d+|NCS\d+|LMV\d+|SGM8\d+|TP1\d+|OPAMP|CSA)",
    re.IGNORECASE,
)
_ELECTROLYTIC_FP_RE = re.compile(
    r"(?:ELEC|ALUM|RADIAL|CAP[-_]?TH|SMD[-_]?D\d|CASE[-_]?[A-E]|TANT|PANASONIC)",
    re.IGNORECASE,
)

# Rail voltage extraction patterns from net names
_V_RKM_RE = re.compile(r"(?:^|[+_ -])(\d{1,2})[Vv](\d{1,2})(?:$|[_ -]|[A-Za-z])")
_V_SUFFIX_RE = re.compile(r"(?:^|[+_ -])(\d{1,2}(?:\.\d+)?)\s*[Vv](?:$|[_ -])")
_V_PREFIX_RE = re.compile(r"(?:^|_)V(\d{1,2})(?:_(\d{1,2}))?(?:$|_[A-Za-z])", re.IGNORECASE)


@dataclass(frozen=True)
class ExtractedPowerStage:
    """Extracted real Buck LC or FOC current-sense parameters for control-loop tuning."""

    project_name: str
    detected: bool
    stage_kind: Literal["buck", "foc_current", "default_fallback"]
    v_in_v: float = 12.0
    v_target_v: float = 5.0
    l_uh: float = 47.0
    c_uf: float = 100.0
    r_esr_ohm: float = 0.05
    r_dcr_ohm: float = 0.08
    r_shunt_ohm: float | None = None
    csa_gain: float | None = None
    v_ref_v: float | None = None
    inductor_designator: str = ""
    capacitor_designator: str = ""
    shunt_designator: str = ""
    notes: list[str] = field(default_factory=list)


def _resolve_passive_value(comp: SchematicComponent, expected_kind: str) -> float | None:
    """Return numeric SI value for an R/C/L component matching ``expected_kind``."""
    if _rcl_designator_kind(comp.designator) != expected_kind:
        return None
    if comp.numeric_value is not None and math.isfinite(comp.numeric_value):
        return float(comp.numeric_value)

    candidates = [
        comp.value,
        comp.attributes.get("Value", ""),
        comp.attributes.get("Resistance", ""),
        comp.attributes.get("Capacitance", ""),
        comp.attributes.get("Inductance", ""),
        comp.manufacturer_part,
    ]
    for raw in candidates:
        if not raw or not raw.strip():
            continue
        try:
            return parse_engineering_value(raw)
        except ValueError:
            pass
        pt = extract_plaintext_passive_value(raw, comp.designator)
        if pt is not None:
            return pt
        decoded = decode_smd_mpn_value(raw, comp.designator)
        if decoded is not None:
            return decoded
    return None


def _infer_voltage_from_net_name(net_name: str) -> float | None:
    """Extract a plausible DC rail voltage in (0.5, 100.0] V from a net name."""
    cleaned = (net_name or "").strip()
    if not cleaned or cleaned.startswith("$") or is_ground_net(cleaned):
        return None

    # e.g., 3V3, 1V8, VCC_3V3, +3V3_DIG
    m_rkm = _V_RKM_RE.search(cleaned)
    if m_rkm:
        val = float(f"{m_rkm.group(1)}.{m_rkm.group(2)}")
        if 0.5 < val <= 100.0:
            return val

    # e.g., 24V, 12V, 5V, VOUT_5V, +3.3V, VCC_5V
    m_suf = _V_SUFFIX_RE.search(cleaned)
    if m_suf:
        val = float(m_suf.group(1))
        if 0.5 < val <= 100.0:
            return val

    # e.g., V24_IN, V24_PROT, V12_PWR, V5_OUT
    m_pre = _V_PREFIX_RE.search(cleaned)
    if m_pre:
        if m_pre.group(2):
            val = float(f"{m_pre.group(1)}.{m_pre.group(2)}")
        else:
            val = float(m_pre.group(1))
        if 0.5 < val <= 100.0:
            return val

    return None


def _estimate_cap_esr(cap_f: float, footprint: str) -> float:
    """Estimate single-capacitor ESR (Ohm) from capacitance and package."""
    fp = (footprint or "").upper()
    if _ELECTROLYTIC_FP_RE.search(fp) or cap_f >= 1e-4:
        # Electrolytic / large bulk capacitor
        if cap_f >= 4.7e-4:
            return 0.04
        if cap_f >= 1e-4:
            return 0.06
        return 0.12
    # SMD MLCC (1 uF - 47 uF)
    if cap_f >= 2.2e-5:
        return 0.015
    return 0.025


def _estimate_parallel_esr(caps: list[tuple[SchematicComponent, float]]) -> float:
    """Compute effective parallel ESR of output bulk capacitors."""
    if not caps:
        return 0.05
    inv_sum = sum(1.0 / _estimate_cap_esr(val, comp.footprint) for comp, val in caps)
    esr = (1.0 / inv_sum) if inv_sum > 0 else 0.05
    return round(max(0.005, min(0.5, esr)), 4)


def _estimate_inductor_dcr(l_uh: float) -> float:
    """Estimate typical power-inductor DC resistance (Ohm) from inductance in uH."""
    return round(max(0.015, min(0.25, 0.02 + 0.0012 * l_uh)), 4)


def _collect_all_net_names(schematic: SchematicModel) -> set[str]:
    names = set(schematic.nets.keys())
    for comp in schematic.components:
        for pin in comp.pins:
            if pin.net_name:
                names.add(pin.net_name)
    return names


def _infer_rail_voltages(
    schematic: SchematicModel,
    out_net: str | None = None,
) -> tuple[float, float, list[str]]:
    """Infer ``(v_in_v, v_target_v, notes)`` ensuring ``0 < v_target_v < v_in_v``."""
    notes: list[str] = []
    all_nets = _collect_all_net_names(schematic)

    net_voltages: dict[str, float] = {}
    for name in sorted(all_nets):
        v = _infer_voltage_from_net_name(name)
        if v is not None:
            net_voltages[name] = v

    v_target: float | None = None
    if out_net:
        v_target = _infer_voltage_from_net_name(out_net)
        if v_target is not None:
            notes.append(f"由输出网络 {out_net} 推断目标电压 V_target = {v_target:g} V。")

    if v_target is None and net_voltages:
        unique_vs = sorted(set(net_voltages.values()))
        if len(unique_vs) >= 2:
            # Prefer a typical regulated rail (e.g., 5V / 3.3V / 12V) below the highest rail
            candidates = [v for v in unique_vs[:-1] if v >= 1.0]
            v_target = candidates[-1] if candidates else unique_vs[0]
        else:
            v_target = unique_vs[0]

    if v_target is None:
        v_target = 5.0

    # Infer v_in strictly greater than v_target
    v_in: float | None = None
    higher_in_nets = [
        (name, v)
        for name, v in net_voltages.items()
        if v > v_target + 0.25 and _IN_RAIL_RE.search(name)
    ]
    if higher_in_nets:
        higher_in_nets.sort(key=lambda item: (-item[1], item[0]))
        in_name, v_in = higher_in_nets[0]
        notes.append(f"由输入电源网络 {in_name} 推断输入电压 V_in = {v_in:g} V。")
    else:
        higher_any = sorted(
            [(name, v) for name, v in net_voltages.items() if v > v_target + 0.25],
            key=lambda item: (-item[1], item[0]),
        )
        if higher_any:
            in_name, v_in = higher_any[0]
            notes.append(f"由高压电源网络 {in_name} 推断输入电压 V_in = {v_in:g} V。")

    if v_in is None or v_in <= v_target:
        if v_target < 10.0:
            v_in = 12.0
        elif v_target < 20.0:
            v_in = 24.0
        else:
            v_in = round(v_target * 2.0, 2)
        notes.append(f"未检出高于输出电压的输入轨命名，按工程默认取 V_in = {v_in:g} V。")

    return float(v_in), float(v_target), notes


def _detect_buck_stage(
    schematic: SchematicModel,
) -> tuple[SchematicComponent, float, str, list[tuple[SchematicComponent, float]]] | None:
    """Find the primary Buck power inductor and its output-rail bulk capacitors."""
    # Map net_name -> bulk capacitors connected between net_name and GND
    bulk_caps_by_net: dict[str, list[tuple[SchematicComponent, float]]] = {}
    net_has_active_or_diode: set[str] = set()

    for comp in schematic.components:
        des_upper = comp.designator.strip().upper()
        kind = _rcl_designator_kind(comp.designator)
        if kind == "C":
            val = _resolve_passive_value(comp, "C")
            if val is None or not (_CAP_MIN_F <= val <= _CAP_MAX_F):
                continue
            pin_nets = [p.net_name for p in comp.pins if p.net_name]
            has_gnd = any(is_ground_net(n) for n in pin_nets)
            if not has_gnd:
                continue
            for n in {n for n in pin_nets if not is_ground_net(n)}:
                bulk_caps_by_net.setdefault(n, []).append((comp, val))
        elif des_upper.startswith(("U", "IC", "D", "Q")):
            for p in comp.pins:
                if p.net_name and not is_ground_net(p.net_name):
                    net_has_active_or_diode.add(p.net_name)

    best: tuple[float, SchematicComponent, float, str, list[tuple[SchematicComponent, float]]] | None = None

    for comp in schematic.components:
        if _rcl_designator_kind(comp.designator) != "L":
            continue
        meta_text = f"{comp.value} {comp.manufacturer_part} {comp.footprint}"
        if _NON_POWER_IND_RE.search(meta_text):
            continue
        ind_val = _resolve_passive_value(comp, "L")
        if ind_val is None or not (_IND_MIN_H <= ind_val <= _IND_MAX_H):
            continue

        non_gnd_nets = list(dict.fromkeys(p.net_name for p in comp.pins if p.net_name and not is_ground_net(p.net_name)))
        if len(non_gnd_nets) < 2:
            continue

        # Evaluate both orientations (sw_net -> out_net)
        for idx in range(2):
            sw_net = non_gnd_nets[idx]
            out_net = non_gnd_nets[1 - idx]
            caps = bulk_caps_by_net.get(out_net, [])
            if not caps:
                continue

            c_total_uf = sum(v for _, v in caps) * 1e6
            score = 0.0

            if _BUCK_DESIGNATOR_RE.search(comp.designator):
                score += 30.0
            if _EMI_DESIGNATOR_RE.search(comp.designator):
                score -= 30.0
            if _SW_NET_RE.search(sw_net):
                score += 25.0
            if sw_net in net_has_active_or_diode:
                score += 15.0
            if _infer_voltage_from_net_name(out_net) is not None:
                score += 20.0
            elif is_power_net(out_net):
                score += 10.0
            if _IN_RAIL_RE.search(out_net) and not _BUCK_DESIGNATOR_RE.search(comp.designator):
                score -= 10.0
            score += math.log10(c_total_uf + 1.0) * 5.0
            score += math.log10(ind_val * 1e6 + 1.0) * 1.5

            if best is None or score > best[0]:
                best = (score, comp, ind_val, out_net, caps)

    if best is None:
        return None
    _, ind_comp, ind_val, out_net, caps = best
    caps_sorted = sorted(caps, key=lambda item: (-item[1], item[0].designator))
    return ind_comp, ind_val, out_net, caps_sorted


def _detect_foc_current_sense(
    schematic: SchematicModel,
) -> tuple[SchematicComponent | None, float | None, float | None, float | None, str]:
    """Detect FOC current-sense shunt resistor, CSA op-amp gain, and mid-rail VREF bias.

    Returns ``(shunt_comp, r_shunt_ohm, csa_gain, v_ref_v, opamp_designator)``.
    """
    # 1. Find candidate shunt resistors (0.5 mOhm - 50 mOhm)
    shunts: list[tuple[float, SchematicComponent, float]] = []
    shunt_nets: set[str] = set()
    for comp in schematic.components:
        if _rcl_designator_kind(comp.designator) != "R":
            continue
        r_val = _resolve_passive_value(comp, "R")
        if r_val is None or not (_SHUNT_MIN_OHM <= r_val <= _SHUNT_MAX_OHM):
            continue
        pin_nets = [p.net_name for p in comp.pins if p.net_name]
        score = 0.0
        if _SHUNT_HINT_RE.search(comp.designator):
            score += 20.0
        if any(_SHUNT_HINT_RE.search(n) for n in pin_nets):
            score += 15.0
        if "2512" in (comp.footprint or "") or "2010" in (comp.footprint or ""):
            score += 5.0
        shunts.append((score, comp, r_val))
        for n in pin_nets:
            if not is_ground_net(n):
                shunt_nets.add(n)

    if not shunts:
        return None, None, None, None, ""

    shunts.sort(key=lambda item: (-item[0], item[1].designator))
    _, best_shunt, best_r_shunt = shunts[0]

    # 2. Find CSA op-amps and estimate closed-loop gain from R_fb / R_in
    all_resistors: list[tuple[SchematicComponent, float, list[str]]] = []
    for comp in schematic.components:
        if _rcl_designator_kind(comp.designator) != "R":
            continue
        r_val = _resolve_passive_value(comp, "R")
        if r_val is None or r_val < 10.0:
            continue
        p_nets = [p.net_name for p in comp.pins if p.net_name]
        if len(p_nets) >= 2:
            all_resistors.append((comp, r_val, p_nets[:2]))

    best_gain_score = -1.0
    best_gain: float | None = None
    best_v_ref_v: float | None = None
    best_opamp_des = ""

    for comp in schematic.components:
        if _rcl_designator_kind(comp.designator) is not None:
            continue
        id_text = " ".join(
            [
                comp.designator,
                comp.value,
                comp.manufacturer_part,
                comp.attributes.get("Name", ""),
                comp.attributes.get("device_title", ""),
            ]
        )
        if not _CSA_OPAMP_RE.search(id_text):
            continue

        opamp_sig_nets = {
            p.net_name
            for p in comp.pins
            if p.net_name and not is_ground_net(p.net_name) and not is_power_net(p.net_name)
        }
        if not opamp_sig_nets:
            continue

        # Group resistors attached to each signal net of this op-amp
        res_by_net: dict[str, list[tuple[SchematicComponent, float, str]]] = {}
        for r_comp, r_val, (n1, n2) in all_resistors:
            if n1 in opamp_sig_nets:
                res_by_net.setdefault(n1, []).append((r_comp, r_val, n2))
            if n2 in opamp_sig_nets:
                res_by_net.setdefault(n2, []).append((r_comp, r_val, n1))

        for attached in res_by_net.values():
            if len(attached) < 2:
                continue
            for i in range(len(attached)):
                for j in range(i + 1, len(attached)):
                    rc1, rv1, other1 = attached[i]
                    rc2, rv2, other2 = attached[j]
                    if rc1.designator == rc2.designator:
                        continue
                    # Identify feedback (larger) vs input (smaller) resistor
                    if rv1 >= rv2:
                        r_fb, fb_other = rv1, other1
                        r_in, in_other = rv2, other2
                    else:
                        r_fb, fb_other = rv2, other2
                        r_in, in_other = rv1, other1

                    ratio = r_fb / r_in
                    if not (1.0 < ratio <= 500.0):
                        continue

                    pair_score = 10.0
                    # Feedback resistor spans two pins of the op-amp (OUT <-> IN-)
                    if fb_other in opamp_sig_nets:
                        pair_score += 30.0
                    # Input resistor connects directly to a detected shunt net
                    if in_other in shunt_nets:
                        pair_score += 25.0
                    elif _SHUNT_HINT_RE.search(in_other):
                        pair_score += 15.0
                    # Bias leg to VREF also confirms differential amplifier ratio
                    vref_candidate: float | None = None
                    if "VREF" in fb_other.upper():
                        pair_score += 10.0
                        inferred = _infer_voltage_from_net_name(fb_other)
                        vref_candidate = inferred if (inferred is not None and 0.1 < inferred < 3.3) else 1.65

                    if pair_score > best_gain_score:
                        best_gain_score = pair_score
                        best_gain = round(ratio, 3)
                        best_v_ref_v = vref_candidate
                        best_opamp_des = comp.designator

    return best_shunt, best_r_shunt, best_gain, best_v_ref_v, best_opamp_des


def extract_power_stage_from_schematic(schematic: SchematicModel) -> ExtractedPowerStage:
    """Extract Buck LC or FOC current-sense parameters from a parsed ``SchematicModel``."""
    project_name = schematic.project_name or "unknown_project"
    notes: list[str] = []

    buck = _detect_buck_stage(schematic)
    shunt_comp, r_shunt_ohm, csa_gain, v_ref_v, opamp_des = _detect_foc_current_sense(schematic)
    shunt_des = shunt_comp.designator if shunt_comp is not None else ""

    if buck is not None:
        ind_comp, ind_val_h, out_net, bulk_caps = buck
        l_uh = round(ind_val_h * 1e6, 3)
        c_uf = round(sum(val for _, val in bulk_caps) * 1e6, 3)
        r_esr_ohm = _estimate_parallel_esr(bulk_caps)
        r_dcr_ohm = _estimate_inductor_dcr(l_uh)
        cap_des = bulk_caps[0][0].designator

        v_in_v, v_target_v, rail_notes = _infer_rail_voltages(schematic, out_net=out_net)
        notes.append(
            f"检测到 Buck 功率级：电感 {ind_comp.designator} = {l_uh:g} uH，"
            f"输出网络 {out_net} 并联滤波电容共 {len(bulk_caps)} 颗（主电容 {cap_des}，总计 {c_uf:g} uF，"
            f"估算 ESR ≈ {r_esr_ohm:g} Ω，DCR ≈ {r_dcr_ohm:g} Ω）。"
        )
        notes.extend(rail_notes)
        if shunt_comp is not None and r_shunt_ohm is not None:
            csa_part = (
                f"，运放 {opamp_des} 估算增益 ≈ {csa_gain:g} V/V"
                if csa_gain is not None
                else ""
            )
            notes.append(
                f"同时检出电流采样分流电阻 {shunt_des} = {r_shunt_ohm * 1e3:g} mΩ{csa_part}。"
            )

        return ExtractedPowerStage(
            project_name=project_name,
            detected=True,
            stage_kind="buck",
            v_in_v=v_in_v,
            v_target_v=v_target_v,
            l_uh=l_uh,
            c_uf=c_uf,
            r_esr_ohm=r_esr_ohm,
            r_dcr_ohm=r_dcr_ohm,
            r_shunt_ohm=r_shunt_ohm,
            csa_gain=csa_gain,
            v_ref_v=v_ref_v,
            inductor_designator=ind_comp.designator,
            capacitor_designator=cap_des,
            shunt_designator=shunt_des,
            notes=notes,
        )

    if shunt_comp is not None and r_shunt_ohm is not None and csa_gain is not None:
        v_in_v, v_target_v, rail_notes = _infer_rail_voltages(schematic, out_net=None)
        notes.append(
            f"检测到 FOC 电流采样级：分流电阻 {shunt_des} = {r_shunt_ohm * 1e3:g} mΩ，"
            f"采样运放 {opamp_des} 反馈网络估算增益 ≈ {csa_gain:g} V/V。"
        )
        notes.extend(rail_notes)
        return ExtractedPowerStage(
            project_name=project_name,
            detected=True,
            stage_kind="foc_current",
            v_in_v=v_in_v,
            v_target_v=v_target_v,
            r_shunt_ohm=r_shunt_ohm,
            csa_gain=csa_gain,
            v_ref_v=v_ref_v,
            shunt_designator=shunt_des,
            notes=notes,
        )

    notes.append(
        "未在原理图中识别出完整的 Buck 功率电感/输出电容或 FOC 电流采样级，已回退使用默认 Buck 功率级参数"
        "（12V -> 5V, L=47uH, C=100uF, ESR=0.05Ω, DCR=0.08Ω）。"
    )
    if shunt_comp is not None and r_shunt_ohm is not None:
        notes.append(
            f"仅检出分流电阻 {shunt_des} = {r_shunt_ohm * 1e3:g} mΩ，未检出配套电流采样运放反馈网络。"
        )
    return ExtractedPowerStage(
        project_name=project_name,
        detected=False,
        stage_kind="default_fallback",
        r_shunt_ohm=r_shunt_ohm,
        csa_gain=csa_gain,
        v_ref_v=v_ref_v,
        shunt_designator=shunt_des,
        notes=notes,
    )


def extract_power_stage_from_project(project_path: Path | str) -> ExtractedPowerStage:
    """Load an ``.epro2``/``.epru``/``.eprj3``/``.esch2`` project and extract its power stage."""
    p = Path(project_path)
    if not p.exists():
        raise FileNotFoundError(f"Project path not found: {p}")

    if p.is_file() and p.suffix.lower() in {".epro2", ".epru"}:
        from qingpingdiao.eda.epro2_parser import parse_epro2_project

        schematic, _ = parse_epro2_project(p)
    elif p.is_file() and p.suffix.lower() == ".esch2":
        schematic = parse_esch2_sheet(p)
    else:
        schematic = parse_eprj3_project(p)

    return extract_power_stage_from_schematic(schematic)


__all__ = [
    "ExtractedPowerStage",
    "extract_power_stage_from_project",
    "extract_power_stage_from_schematic",
]
