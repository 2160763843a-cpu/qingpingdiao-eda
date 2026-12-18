"""核心热-电结温 (Tj) 物理计算与全板工作点兜底仿真。"""
from __future__ import annotations

from typing import TYPE_CHECKING

from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.schemas import (
    BranchStress,
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
)

from .common import (
    _classify_thermal_component,
    _estimate_net_load_current,
    _find_ldo_in_out_pins,
    _find_mosfet_ds_pins,
    _get_resistance_ohm,
    _lookup_branch_current,
    _lookup_node_voltage,
    _lookup_package_rthja,
)
from .schemas import DomainStatus, ThermalAuditResult, ThermalCategory, ThermalComponentResult

if TYPE_CHECKING:
    from qingpingdiao.spice.runner import NgspiceRunner


def run_multidomain_op_with_fallback(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    op_req: SimulationRequest,
    runner: NgspiceRunner,
) -> tuple[SimulationResult, SchematicModel]:
    """Run DC OP for thermal analysis, falling back to an analog/power subcircuit if huge boards fail."""
    sim_res = runner.run_schematic(schematic, resolved, op_req)
    if sim_res.ok or len(schematic.components) <= 40:
        return sim_res, schematic

    # Filter out unmodeled/digital ICs to keep power rails & passive/discrete devices convergent
    from qingpingdiao.spice.models import resolve_models as _resolve_models

    keep_des = {
        m.designator
        for m in resolved.models
        if m.part_type in {"resistor", "capacitor", "inductor", "diode", "bjt", "mosfet"}
        and m.confidence != "unknown"
    }
    if not keep_des:
        return sim_res, schematic

    sub_comps = [c for c in schematic.components if c.designator in keep_des]
    used_nets = {p.net_name for c in sub_comps for p in c.pins if p.net_name}
    sub_nets = {k: v for k, v in schematic.nets.items() if k in used_nets}
    sub_model = schematic.model_copy(update={"components": sub_comps, "nets": sub_nets})
    sub_resolved = _resolve_models(sub_model)
    fallback_res = runner.run_schematic(sub_model, sub_resolved, op_req)
    if fallback_res.ok:
        return fallback_res, sub_model
    return sim_res, schematic


def analyze_junction_thermal(
    schematic: SchematicModel,
    sim_result: SimulationResult,
    *,
    ambient_temp_c: float = 85.0,
) -> ThermalAuditResult:
    """基于真实 ngspice 工作点电压/支路电流与封装热阻 RθJA 计算器件结温 Tj。"""
    if not sim_result.ok:
        return ThermalAuditResult(
            ambient_temp_c=ambient_temp_c,
            max_junction_temp_c=None,
            hottest_designator=None,
            total_power_w=0.0,
            status="N/A",
            fail_count=0,
            warn_count=0,
            pass_count=0,
            components=[],
            skipped_unparsed=list(sim_result.skipped_unparsed or []),
            summary=(
                f"直流工作点仿真未收敛，无法计算有效器件功耗与结温（环温 {ambient_temp_c:g}°C）。"
            ),
            recommendations=[],
        )
    op_v = sim_result.op_voltages or {}
    stress_map: dict[str, BranchStress] = {
        s.designator.strip().upper(): s for s in (sim_result.branch_stresses or [])
    }

    items: list[ThermalComponentResult] = []

    for comp in schematic.components:
        cat = _classify_thermal_component(comp)
        if cat is None:
            continue

        des_up = comp.designator.strip().upper()
        stress = stress_map.get(des_up)

        v_drop: float | None = None
        i_branch: float | None = None
        power_w: float | None = None

        if stress is not None:
            if stress.peak_voltage_v is not None:
                v_drop = abs(float(stress.peak_voltage_v))
            if stress.rms_current_a is not None:
                i_branch = abs(float(stress.rms_current_a))
            if stress.power_w is not None:
                power_w = abs(float(stress.power_w))
            elif v_drop is not None and i_branch is not None:
                power_w = abs(v_drop * i_branch)

        if cat == "resistor":
            if power_w is None:
                r_val = _get_resistance_ohm(comp)
                if r_val is not None and r_val > 0 and len(comp.pins) >= 2:
                    va = _lookup_node_voltage(op_v, comp.pins[0])
                    vb = _lookup_node_voltage(op_v, comp.pins[1])
                    if va is not None and vb is not None:
                        v_drop = abs(va - vb)
                        i_branch = v_drop / r_val
                        power_w = v_drop * i_branch
            # Skip unpowered/micro-watt signal resistors unless explicitly stressed
            if power_w is None or (stress is None and power_w < 1e-4):
                continue

        elif cat == "ldo":
            if power_w is None:
                p_in, p_out = _find_ldo_in_out_pins(comp)
                if p_in is not None and p_out is not None:
                    vin = _lookup_node_voltage(op_v, p_in)
                    vout = _lookup_node_voltage(op_v, p_out)
                    if vin is not None and vout is not None:
                        # Ensure higher magnitude pin is treated as input if pin names were ambiguous
                        if abs(vout) > abs(vin):
                            vin, vout = vout, vin
                            p_in, p_out = p_out, p_in
                        v_drop = abs(vin - vout)
                        i_branch = _lookup_branch_current(op_v, comp.designator)
                        if i_branch is None:
                            i_branch = _estimate_net_load_current(
                                schematic,
                                p_out.net_name,
                                vout,
                                op_v,
                                stress_map,
                                exclude_designator=comp.designator,
                            )
                        power_w = abs(v_drop * i_branch)
            if power_w is None:
                continue

        elif cat == "mosfet":
            if power_w is None:
                p_d, p_s = _find_mosfet_ds_pins(comp)
                if p_d is not None and p_s is not None:
                    vd = _lookup_node_voltage(op_v, p_d)
                    vs = _lookup_node_voltage(op_v, p_s)
                    if vd is not None and vs is not None:
                        v_drop = abs(vd - vs)
                        i_branch = _lookup_branch_current(op_v, comp.designator)
                        if i_branch is None:
                            i_s = _estimate_net_load_current(
                                schematic, p_s.net_name, vs, op_v, stress_map, exclude_designator=comp.designator
                            )
                            i_d = _estimate_net_load_current(
                                schematic, p_d.net_name, vd, op_v, stress_map, exclude_designator=comp.designator
                            )
                            i_branch = max(i_s, i_d)
                        power_w = abs(v_drop * i_branch)
            if power_w is None:
                continue

        elif cat == "diode":
            if power_w is None and len(comp.pins) >= 2:
                va = _lookup_node_voltage(op_v, comp.pins[0])
                vk = _lookup_node_voltage(op_v, comp.pins[1])
                if va is not None and vk is not None:
                    v_drop = abs(va - vk)
                    i_branch = _lookup_branch_current(op_v, comp.designator)
                    if i_branch is None:
                        # Check cathode/anode connected load current
                        if va >= vk:
                            i_branch = _estimate_net_load_current(
                                schematic, comp.pins[1].net_name, vk, op_v, stress_map, exclude_designator=comp.designator
                            )
                        else:
                            i_branch = 0.0
                    power_w = abs(v_drop * i_branch)
            if power_w is None:
                continue

        v_val = round(v_drop if v_drop is not None else 0.0, 6)
        i_val = round(i_branch if i_branch is not None else 0.0, 6)
        p_val = round(power_w, 6)

        pkg_label, rth_ja, pkg_known = _lookup_package_rthja(comp)
        tj_c = round(ambient_temp_c + p_val * rth_ja, 2)
        margin_c = round(125.0 - tj_c, 2)

        if tj_c > 125.0:
            status: DomainStatus = "FAIL"
        elif tj_c > 105.0 or not pkg_known:
            status = "WARN"
        else:
            status = "PASS"

        rec = _build_thermal_recommendation(
            comp.designator, cat, pkg_label, pkg_known, rth_ja, p_val, tj_c, ambient_temp_c, status
        )

        items.append(
            ThermalComponentResult(
                designator=comp.designator,
                category=cat,
                part_name=(comp.manufacturer_part or comp.value or comp.designator).strip(),
                package=pkg_label,
                package_known=pkg_known,
                r_theta_ja_c_per_w=rth_ja,
                voltage_drop_v=v_val,
                current_a=i_val,
                power_w=p_val,
                ambient_temp_c=ambient_temp_c,
                junction_temp_c=tj_c,
                margin_to_125c=margin_c,
                status=status,
                recommendation=rec,
            )
        )

    items.sort(key=lambda x: (-x.junction_temp_c, x.designator))

    fail_n = sum(1 for x in items if x.status == "FAIL")
    warn_n = sum(1 for x in items if x.status == "WARN")
    pass_n = sum(1 for x in items if x.status == "PASS")
    total_p = round(sum(x.power_w for x in items), 6)
    max_tj: float | None = items[0].junction_temp_c if items else None
    hottest = items[0].designator if items else None

    overall: DomainStatus = "N/A" if not items else "PASS"
    if fail_n > 0:
        overall = "FAIL"
    elif warn_n > 0:
        overall = "WARN"

    recs = [x.recommendation for x in items if x.status in ("FAIL", "WARN")]
    if not items:
        summary = f"在 {ambient_temp_c:g}°C 环温下未检测到具备有效功耗数据的发热器件（LDO/MOSFET/二极管/功率电阻）。"
    elif overall == "FAIL":
        summary = (
            f"热-电结温审计不通过（环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，"
            f"最高结温 {max_tj:.1f}°C（{hottest}，超过 125°C 红线），不达标 {fail_n} 项、告警 {warn_n} 项，总功耗 {total_p:.3f} W。"
        )
    elif overall == "WARN":
        summary = (
            f"热-电结温存在告警（环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，"
            f"最高结温 {max_tj:.1f}°C（{hottest}），告警 {warn_n} 项，总功耗 {total_p:.3f} W。"
        )
    else:
        summary = (
            f"热-电结温审计通过（环温 {ambient_temp_c:g}°C）：共评估 {len(items)} 个器件，"
            f"最高结温 {max_tj:.1f}°C（{hottest}，距 125°C 裕量 {125.0 - max_tj:.1f}°C），总功耗 {total_p:.3f} W。"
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
        skipped_unparsed=list(sim_result.skipped_unparsed or []),
        summary=summary,
        recommendations=recs,
    )


def _build_thermal_recommendation(
    designator: str,
    category: ThermalCategory,
    package: str,
    pkg_known: bool,
    rth_ja: float,
    power_w: float,
    tj_c: float,
    ta_c: float,
    status: DomainStatus,
) -> str:
    if status == "FAIL":
        if category == "ldo":
            return (
                f"{designator}（{package}，RθJA={rth_ja:g}°C/W）在 {ta_c:g}°C 环温下功耗 {power_w:.3f}W、"
                f"结温达 {tj_c:.1f}°C（超出 125°C 安全限值）。建议更换为高效率 Buck 降压芯片，或升级至 TO-252/TO-220 封装并加大底层铺铜与散热过孔阵列。"
            )
        if category == "mosfet":
            return (
                f"{designator}（{package}）结温达 {tj_c:.1f}°C（功耗 {power_w:.3f}W）。"
                "建议选用更低 Rds(on) 的 MOSFET、改用 DFN/QFN 或 TO-252 散热封装并增加散热铜皮。"
            )
        if category == "resistor":
            return (
                f"{designator}（{package}）功耗 {power_w:.3f}W、估算温升后结温 {tj_c:.1f}°C 超限。"
                "建议升级封装（如 0805→1206/2512）或采用多颗电阻串联/并联分担功耗。"
            )
        return (
            f"{designator}（{package}）功耗 {power_w:.3f}W、结温 {tj_c:.1f}°C 超出 125°C。"
            "建议更换低正向压降肖特基二极管或更大散热封装。"
        )
    if status == "WARN":
        if not pkg_known:
            return (
                f"{designator} 封装未识别（{package}），已按保守热阻 {rth_ja:g}°C/W 估算结温 {tj_c:.1f}°C；"
                "请在原理图中补全标准封装名称（如 SOT-223、TO-252、0603、0805）以便精确核查。"
            )
        return (
            f"{designator}（{package}）在 {ta_c:g}°C 环温下结温 {tj_c:.1f}°C（超过 105°C 预警线，裕量不足）。"
            "建议在 PCB 上增加散热铺铜与热过孔，或适当降低器件压降/电流。"
        )
    return f"{designator}（{package}）结温 {tj_c:.1f}°C，距 125°C 具备 {125.0 - tj_c:.1f}°C 安全裕量。"
