"""电源域分区并行热-电结温审计（含核心热计算统一导出）。"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.pipelines import build_multidomain_op_request, infer_rail_voltage
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

from .common import _get_resistance_ohm, _is_resistor, _sanitize_node_name
from .pdn import discover_power_rails
from .schemas import (
    DomainStatus,
    ThermalAuditResult,
    ThermalComponentResult,
    ThermalPartitionSummary,
)
from .thermal_core import (
    _build_thermal_recommendation,
    analyze_junction_thermal,
    run_multidomain_op_with_fallback,
)

if TYPE_CHECKING:
    from qingpingdiao.spice.runner import NgspiceRunner


_PASSIVE_LINEAR_PART_TYPES = frozenset(
    {"resistor", "capacitor", "inductor", "opamp", "ldo", "regulator", "vref"}
)
_PASSIVE_ONLY_PART_TYPES = frozenset({"resistor", "capacitor", "inductor"})


def _resolve_rail_spice_node(
    schematic: SchematicModel,
    sub: SchematicModel,
    rail_name: str,
) -> str:
    """Resolve the SPICE node identifier for ``rail_name`` in ``sub`` / ``schematic``."""
    target_up = rail_name.strip().upper()
    target_san = _sanitize_node_name(rail_name).upper()
    for model in (sub, schematic):
        if rail_name in model.nets:
            return _sanitize_node_name(model.nets[rail_name].spice_node or rail_name)
        for net_name, net_obj in model.nets.items():
            if net_name.strip().upper() == target_up or _sanitize_node_name(net_name).upper() == target_san:
                return _sanitize_node_name(net_obj.spice_node or net_name)
    for comp in sub.components:
        for pin in comp.pins:
            raw = (pin.net_name or "").strip()
            if raw.upper() == target_up or _sanitize_node_name(raw).upper() == target_san:
                return _sanitize_node_name(pin.spice_node or raw)
    return _sanitize_node_name(rail_name)


def _rails_directly_shorted(sub: SchematicModel, rail_a: str, rail_b: str) -> bool:
    """Return True if an inductor, switch, jumper, regulator, or 0-ohm resistor bridges two rails."""
    key_a = _sanitize_node_name(rail_a).upper()
    key_b = _sanitize_node_name(rail_b).upper()
    if key_a == key_b:
        return True
    for comp in sub.components:
        pin_keys = {
            _sanitize_node_name(p.net_name or p.spice_node).upper()
            for p in comp.pins
            if p.connected and (p.net_name or p.spice_node)
        }
        if key_a not in pin_keys or key_b not in pin_keys:
            continue
        des_up = comp.designator.strip().upper()
        if des_up.startswith(("L", "FB", "SW", "S", "K", "J", "U", "IC", "VR", "REG")):
            return True
        if _is_resistor(comp):
            r_val = _get_resistance_ohm(comp)
            if r_val is None or r_val <= 1e-3:
                return True
    return False


def _filter_subcircuit_by_types(
    sub: SchematicModel,
    sub_resolved: ModelResolutionReport,
    allowed_types: frozenset[str],
) -> SchematicModel:
    """Keep only components whose resolved ``part_type`` is in ``allowed_types`` and modeled."""
    keep_des = {
        m.designator
        for m in sub_resolved.models
        if m.part_type in allowed_types and m.confidence != "tier3_missing"
    }
    sub_comps = [c for c in sub.components if c.designator in keep_des]
    used_nets = {p.net_name for c in sub_comps for p in c.pins if p.net_name}
    sub_nets = {k: v for k, v in sub.nets.items() if k in used_nets}
    return sub.model_copy(update={"components": sub_comps, "nets": sub_nets})


def _safe_run_op(
    runner: NgspiceRunner,
    model: SchematicModel,
    resolved: ModelResolutionReport,
    req: SimulationRequest,
) -> SimulationResult:
    """Execute DC OP via ``runner`` without propagating runtime/IO exceptions."""
    try:
        return runner.run_schematic(model, resolved, req)
    except (RuntimeError, ValueError, OSError) as exc:
        return SimulationResult(ok=False, sim_type="op", error=str(exc))


def _all_rails_energized(
    schematic: SchematicModel,
    rails: list[str],
    op_voltages: dict[str, float],
    *,
    min_abs_v: float = 0.1,
) -> bool:
    """Return True if every discovered power rail has ``|V| >= min_abs_v`` in ``op_voltages``."""
    if not op_voltages:
        return False
    lower_map = {k.strip().lower(): float(v) for k, v in op_voltages.items()}
    for rail in rails:
        sp = _resolve_rail_spice_node(schematic, schematic, rail)
        v_val: float | None = None
        for cand in (sp, rail, _sanitize_node_name(rail)):
            if not cand:
                continue
            low = cand.strip().lower()
            for key in (low, f"v({low})"):
                if key in lower_map:
                    v_val = lower_map[key]
                    break
            if v_val is not None:
                break
        if v_val is None or abs(v_val) < min_abs_v:
            return False
    return True


def run_partitioned_thermal_audit(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    runner: NgspiceRunner,
    *,
    ambient_temp_c: float = 85.0,
    max_rails: int = 8,
    per_rail_timeout_s: float = 8.0,
) -> ThermalAuditResult:
    """两阶段热-电结温审计：先尝试全板 DC OP，未收敛或存在未激励下游电源域时自动按电源域分区并行仿真并合并。

    Stage 1：全板直流工作点（>60 器件时超时上限 6s）；仅当单轨收敛或所有发现电源轨均真实带电且有有效功耗时直接返回。
    Stage 2：按 ``discover_power_rails`` 提取独立电源域子电路并并行执行每轨 DC OP；
    单轨含非线性器件未收敛时自动降级为无源与已建模线性器件重试，绝不伪造功耗或结温。
    """
    rails = discover_power_rails(schematic, max_rails=max_rails)[:max_rails]

    # --- Stage 1: Whole-board DC OP ---
    op_req = build_multidomain_op_request(schematic)
    if len(schematic.components) > 60:
        op_req = op_req.model_copy(update={"timeout_s": min(int(op_req.timeout_s), 6)})

    stage1_sim = _safe_run_op(runner, schematic, resolved, op_req)
    stage1_thermal: ThermalAuditResult | None = None
    if stage1_sim.ok:
        stage1_thermal = analyze_junction_thermal(
            schematic, stage1_sim, ambient_temp_c=ambient_temp_c
        )
        if stage1_thermal.components and (
            len(rails) < 2
            or (
                stage1_thermal.total_power_w > 1e-6
                and _all_rails_energized(schematic, rails, stage1_sim.op_voltages)
            )
        ):
            return stage1_thermal

    # --- Stage 2: Partitioned per-rail DC OP ---
    if stage1_sim.ok and stage1_thermal is not None and len(rails) < 2:
        return stage1_thermal
    if not rails:
        return (
            stage1_thermal
            if stage1_thermal is not None
            else analyze_junction_thermal(schematic, stage1_sim, ambient_temp_c=ambient_temp_c)
        )

    rail_set = set(rails)
    timeout_int = max(1, math.ceil(per_rail_timeout_s))

    def _run_one_rail(
        rail: str,
    ) -> tuple[ThermalPartitionSummary, ThermalAuditResult | None, list[str], str | None]:
        v_rail = infer_rail_voltage(rail)
        sub = extract_analog_subcircuit(
            schematic,
            seed_nets=[rail],
            max_hops=2,
            exclude_digital_ics=True,
        )
        if not sub.components:
            summary = ThermalPartitionSummary(
                rail_name=rail,
                excitation_v=v_rail,
                component_count=0,
                converged=False,
                degraded_passive_only=False,
                evaluated_components=0,
                note="该电源域未提取到有效模拟/功率子电路器件。",
            )
            return summary, None, [], None

        rail_spice = _resolve_rail_spice_node(schematic, sub, rail)
        if rail_spice == "0":
            summary = ThermalPartitionSummary(
                rail_name=rail,
                excitation_v=v_rail,
                component_count=len(sub.components),
                converged=False,
                degraded_passive_only=False,
                evaluated_components=0,
                note="电源域节点与参考地重合，跳过激励。",
            )
            return summary, None, [], None

        primary_stim = StimulusSpec(
            name="VSUP_RAIL",
            node_pos=rail_spice,
            node_neg="0",
            kind="dc",
            params={"dc": v_rail},
        )
        primary_req = SimulationRequest(
            sim_type="op",
            stimuli=[primary_stim],
            probe_nodes=[],
            timeout_s=timeout_int,
        )

        # Optionally include one non-shorted opposite-polarity secondary rail present in the subcircuit
        dual_req: SimulationRequest | None = None
        for other_rail in rails:
            if other_rail == rail or other_rail not in sub.nets or other_rail not in rail_set:
                continue
            v_sec = infer_rail_voltage(other_rail)
            if v_rail * v_sec >= 0:
                continue
            sec_spice = _resolve_rail_spice_node(schematic, sub, other_rail)
            if sec_spice in ("0", rail_spice) or _rails_directly_shorted(sub, rail, other_rail):
                continue
            dual_req = SimulationRequest(
                sim_type="op",
                stimuli=[
                    primary_stim,
                    StimulusSpec(
                        name="VSUP_SEC",
                        node_pos=sec_spice,
                        node_neg="0",
                        kind="dc",
                        params={"dc": v_sec},
                    ),
                ],
                probe_nodes=[],
                timeout_s=timeout_int,
            )
            break

        sub_resolved = resolve_models(sub)
        sim = _safe_run_op(runner, sub, sub_resolved, dual_req or primary_req)
        if not sim.ok and dual_req is not None:
            sim = _safe_run_op(runner, sub, sub_resolved, primary_req)

        skipped = list(sim.skipped_unparsed or [])

        if sim.ok:
            rail_th = analyze_junction_thermal(sub, sim, ambient_temp_c=ambient_temp_c)
            summary = ThermalPartitionSummary(
                rail_name=rail,
                excitation_v=v_rail,
                component_count=len(sub.components),
                converged=True,
                degraded_passive_only=False,
                evaluated_components=len(rail_th.components),
                note=f"完整子电路 DC 工作点收敛，评估 {len(rail_th.components)} 颗发热器件。",
            )
            return summary, rail_th, skipped, None

        # Retry this rail with passive + modeled linear devices only
        deg_sub = _filter_subcircuit_by_types(sub, sub_resolved, _PASSIVE_LINEAR_PART_TYPES)
        deg_sim: SimulationResult | None = None
        if deg_sub.components and len(deg_sub.components) < len(sub.components):
            deg_resolved = resolve_models(deg_sub)
            deg_sim = _safe_run_op(runner, deg_sub, deg_resolved, primary_req)
            if not deg_sim.ok:
                pas_sub = _filter_subcircuit_by_types(sub, sub_resolved, _PASSIVE_ONLY_PART_TYPES)
                if pas_sub.components and len(pas_sub.components) < len(deg_sub.components):
                    pas_resolved = resolve_models(pas_sub)
                    deg_sim = _safe_run_op(runner, pas_sub, pas_resolved, primary_req)
                    if deg_sim.ok:
                        deg_sub = pas_sub

        if deg_sim is not None and deg_sim.ok:
            for item in deg_sim.skipped_unparsed or []:
                if item not in skipped:
                    skipped.append(item)
            deg_th = analyze_junction_thermal(deg_sub, deg_sim, ambient_temp_c=ambient_temp_c)
            note = (
                f"含非线性分立器件时 DC 工作点未收敛，已降级为无源及线性器件模型真实收敛"
                f"（评估 {len(deg_th.components)} 颗，非线性器件未计入）。"
            )
            deg_msg = (
                f"电源域 {rail}（{v_rail:g} V）：完整子电路未收敛，已降级为无源及已建模线性器件"
                f"完成真实评估（共 {len(deg_th.components)} 颗）。"
            )
            summary = ThermalPartitionSummary(
                rail_name=rail,
                excitation_v=v_rail,
                component_count=len(sub.components),
                converged=True,
                degraded_passive_only=True,
                evaluated_components=len(deg_th.components),
                note=note,
            )
            return summary, deg_th, skipped, deg_msg

        err_txt = (sim.error or "未知仿真错误").strip()
        if len(err_txt) > 80:
            err_txt = err_txt[:77] + "..."
        note = f"直流工作点未收敛（{err_txt}），已如实跳过，未估算结温。"
        deg_msg = f"电源域 {rail}（{v_rail:g} V）：直流工作点未收敛（{err_txt}），该电源域未纳入结温估算。"
        summary = ThermalPartitionSummary(
            rail_name=rail,
            excitation_v=v_rail,
            component_count=len(sub.components),
            converged=False,
            degraded_passive_only=False,
            evaluated_components=0,
            note=note,
        )
        return summary, None, skipped, deg_msg

    workers = max(1, min(4, len(rails)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(_run_one_rail, rails))

    partitions: list[ThermalPartitionSummary] = []
    degradation_notes: list[str] = []
    merged_by_des: dict[str, ThermalComponentResult] = {}
    merged_skipped: list[str] = []

    for s_item in stage1_sim.skipped_unparsed or []:
        if s_item and s_item not in merged_skipped:
            merged_skipped.append(s_item)

    for part_summary, rail_th, rail_skipped, deg_msg in outcomes:
        partitions.append(part_summary)
        if deg_msg:
            degradation_notes.append(deg_msg)
        for s_item in rail_skipped:
            if s_item and s_item not in merged_skipped:
                merged_skipped.append(s_item)
        if rail_th is not None:
            for comp_res in rail_th.components:
                key = comp_res.designator.strip().upper()
                prev = merged_by_des.get(key)
                if prev is None or (comp_res.power_w, comp_res.junction_temp_c) > (
                    prev.power_w,
                    prev.junction_temp_c,
                ):
                    merged_by_des[key] = comp_res

    items = sorted(merged_by_des.values(), key=lambda x: (-x.junction_temp_c, x.designator))
    fail_n = sum(1 for x in items if x.status == "FAIL")
    warn_n = sum(1 for x in items if x.status == "WARN")
    pass_n = sum(1 for x in items if x.status == "PASS")
    total_p = round(sum(x.power_w for x in items), 6)
    max_tj: float | None = items[0].junction_temp_c if items else None
    hottest: str | None = items[0].designator if items else None

    converged_rails = sum(1 for p in partitions if p.converged)
    degraded_rails = sum(1 for p in partitions if p.converged and p.degraded_passive_only)

    if not items and stage1_thermal is not None and stage1_thermal.components:
        return stage1_thermal

    if not items:
        overall: DomainStatus = "N/A"
        summary_text = (
            f"全板及 {len(partitions)} 个电源域分区直流工作点均未收敛或未检测到有效发热器件"
            f"（已收敛 {converged_rails}/{len(partitions)} 个电源域，环温 {ambient_temp_c:g}°C），"
            "无法计算器件功耗与结温。"
        )
        recs: list[str] = []
    else:
        overall = "FAIL" if fail_n > 0 else ("WARN" if warn_n > 0 else "PASS")
        deg_clause = f"，其中 {degraded_rails} 个降级为无源/线性模型" if degraded_rails else ""
        recs = [x.recommendation for x in items if x.status in ("FAIL", "WARN")]
        if overall == "FAIL":
            summary_text = (
                f"电源域分区热-电结温审计不通过（{converged_rails}/{len(partitions)} 个电源域收敛{deg_clause}，"
                f"环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，最高结温 {max_tj:.1f}°C（{hottest}，"
                f"超过 125°C 红线），不达标 {fail_n} 项、告警 {warn_n} 项，总功耗 {total_p:.3f} W。"
            )
        elif overall == "WARN":
            summary_text = (
                f"电源域分区热-电结温存在告警（{converged_rails}/{len(partitions)} 个电源域收敛{deg_clause}，"
                f"环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，最高结温 {max_tj:.1f}°C（{hottest}），"
                f"告警 {warn_n} 项，总功耗 {total_p:.3f} W。"
            )
        else:
            summary_text = (
                f"电源域分区热-电结温审计通过（{converged_rails}/{len(partitions)} 个电源域收敛{deg_clause}，"
                f"环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，最高结温 {max_tj:.1f}°C（{hottest}，"
                f"距 125°C 裕量 {125.0 - max_tj:.1f}°C），总功耗 {total_p:.3f} W。"
            )

    return ThermalAuditResult(
        ambient_temp_c=ambient_temp_c,
        max_junction_temp_c=max_tj,
        hottest_designator=hottest,
        total_power_w=total_p,
        status=overall,
        fail_count=fail_n,
        warn_count=warn_n,
        pass_count=pass_n,
        components=items,
        skipped_unparsed=merged_skipped,
        summary=summary_text,
        recommendations=recs,
        partitioned=True,
        partitions=partitions,
        degradation_notes=degradation_notes,
    )

__all__ = [
    "_PASSIVE_LINEAR_PART_TYPES",
    "_PASSIVE_ONLY_PART_TYPES",
    "_build_thermal_recommendation",
    "_filter_subcircuit_by_types",
    "_rails_directly_shorted",
    "_resolve_rail_spice_node",
    "_safe_run_op",
    "analyze_junction_thermal",
    "run_multidomain_op_with_fallback",
    "run_partitioned_thermal_audit",
]
