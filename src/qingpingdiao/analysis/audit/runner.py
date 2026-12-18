"""Board audit orchestration runner: project loading, per-module simulation, and report generation."""
from __future__ import annotations

import inspect
import logging
import math
import time
from pathlib import Path
from typing import Any, Literal

from qingpingdiao.analysis.audit.checks import (
    _check_adc_overrange,
    _check_opamp_saturation,
    _check_soa_risks,
    _convert_static_and_topology_risks,
    _make_action_command,
    _run_ac_checks,
    _run_eva_checks,
)
from qingpingdiao.analysis.audit.discovery import (
    _build_module_stimuli,
    _is_resistor,
    discover_functional_modules,
)
from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.schemas import (
    _SEVERITY_RANK,
    AuditRisk,
    BoardAuditReport,
    DiscoveredModule,
    ModuleAuditResult,
    PcbAuditSummary,
)
from qingpingdiao.analysis.schemas import SoaCheckItem
from qingpingdiao.eda.epcb2_parser import PcbParasiticModel, find_project_pcb, parse_epcb2
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import ModelResolutionReport, SimulationRequest, SimulationResult
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

try:
    from qingpingdiao.analysis.topology_svg import render_subcircuit_topology_svg
except ImportError:  # pragma: no cover - optional sibling module
    render_subcircuit_topology_svg = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


def _append_degradation_note(degradation_notes: list[str] | None, note: str) -> None:
    if degradation_notes is not None and note and note not in degradation_notes:
        degradation_notes.append(note)


def _render_module_svg_safe(
    sub_sch: SchematicModel,
    soa_checks: list[SoaCheckItem],
    module_name: str,
    target_nodes: list[str] | None = None,
    degradation_notes: list[str] | None = None,
) -> str:
    """Render an inline SVG topology preview if topology_svg is installed, else graceful empty string."""
    if render_subcircuit_topology_svg is None:
        return ""
    try:
        sig = inspect.signature(render_subcircuit_topology_svg)
        kwargs: dict[str, Any] = {}
        if "soa_items" in sig.parameters:
            kwargs["soa_items"] = soa_checks
        elif "soa_checks" in sig.parameters:
            kwargs["soa_checks"] = soa_checks
        if "target_nodes" in sig.parameters and target_nodes:
            kwargs["target_nodes"] = target_nodes
        if "title" in sig.parameters:
            kwargs["title"] = module_name
        svg = render_subcircuit_topology_svg(sub_sch, **kwargs)
        return str(svg) if isinstance(svg, str) and "<svg" in svg else ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("子电路 %r 拓扑 SVG 渲染失败，已降级跳过: %s", module_name, exc)
        _append_degradation_note(
            degradation_notes,
            f"子电路「{module_name}」拓扑 SVG 渲染失败，已降级跳过（{exc}）。",
        )
        return ""


def _audit_single_module(
    schematic: SchematicModel,
    module: DiscoveredModule,
    project_path: Path,
    runner: NgspiceRunner,
    *,
    run_eva: bool = True,
    render_svg: bool = False,
    eva_time_budget_s: float = 8.0,
    degradation_notes: list[str] | None = None,
) -> ModuleAuditResult:
    """Extract, simulate in real ngspice, check SOA/EVA/clipping/ADC limits for one module."""
    max_hops = 2 if module.category in ("opamp_stage", "power_rail") else 1
    sub_sch = extract_analog_subcircuit(
        schematic,
        seed_designators=module.seed_designators or None,
        seed_nets=module.seed_nets or None,
        max_hops=max_hops,
    )
    resolved: ModelResolutionReport = resolve_models(sub_sch)

    stim_op, _in_net, out_net = _build_module_stimuli(sub_sch, module, for_ac=False)
    stimuli_payload = [s.model_dump(mode="json") for s in stim_op]

    if not runner.ready:
        skip_reason = "本机未检测到 ngspice 仿真引擎。"
        skip_risk = AuditRisk(
            risk_id=f"{module.module_id}_SKIP",
            severity="INFO",
            code="SIM_SKIPPED",
            module_id=module.module_id,
            module_name=module.name,
            title="跳过仿真（未安装 ngspice）",
            measured_detail=skip_reason,
            root_cause="本机未找到 ngspice 可执行文件，请先运行 `qpd setup-ngspice` 完成安装。",
            affected_designators=list(module.seed_designators),
            affected_nets=list(module.seed_nets),
            action_command="qpd setup-ngspice",
        )
        return ModuleAuditResult(
            module=module,
            status="SIM_SKIPPED",
            sim_skip_reason=skip_reason,
            stimuli_used=stimuli_payload,
            risks=[skip_risk],
            svg_topology=(
                _render_module_svg_safe(
                    sub_sch, [], module.name, degradation_notes=degradation_notes
                )
                if render_svg
                else ""
            ),
        )

    if not stim_op:
        skip_reason = "无法从子电路网络名称自动推断物理合理的直流电源/输入激励。"
        skip_risk = AuditRisk(
            risk_id=f"{module.module_id}_SKIP",
            severity="INFO",
            code="SIM_SKIPPED",
            module_id=module.module_id,
            module_name=module.name,
            title="跳过仿真（缺少可推断激励）",
            measured_detail=skip_reason,
            root_cause="该独立子电路中未识别到明确的电源轨或输入信号网络，建议手动指定激励后仿真。",
            affected_designators=list(module.seed_designators),
            affected_nets=list(module.seed_nets),
            action_command=_make_action_command(project_path, module, kind="sim", sim_type="op"),
        )
        return ModuleAuditResult(
            module=module,
            status="SIM_SKIPPED",
            sim_skip_reason=skip_reason,
            stimuli_used=[],
            risks=[skip_risk],
            svg_topology=(
                _render_module_svg_safe(
                    sub_sch, [], module.name, degradation_notes=degradation_notes
                )
                if render_svg
                else ""
            ),
        )

    probe_nodes = (
        [sub_sch.nets[out_net].spice_node] if (out_net and out_net in sub_sch.nets) else []
    )
    op_req = SimulationRequest(sim_type="op", stimuli=stim_op, probe_nodes=probe_nodes)
    op_res: SimulationResult = runner.run_schematic(sub_sch, resolved, op_req)

    if not op_res.ok:
        skip_reason = f"ngspice 直流工作点 (.op) 仿真未收敛：{op_res.error or '未知收敛错误'}"
        skip_risk = AuditRisk(
            risk_id=f"{module.module_id}_SKIP",
            severity="INFO",
            code="SIM_SKIPPED",
            module_id=module.module_id,
            module_name=module.name,
            title="直流工作点仿真未收敛",
            measured_detail=skip_reason,
            root_cause="ngspice 在该子电路上未能收敛，请检查边界网络悬空状态或器件 SPICE 模型映射。",
            affected_designators=list(module.seed_designators),
            affected_nets=list(module.seed_nets),
            action_command=_make_action_command(
                project_path, module, kind="sim", node=out_net, sim_type="op"
            ),
        )
        return ModuleAuditResult(
            module=module,
            status="SIM_SKIPPED",
            sim_skip_reason=skip_reason,
            stimuli_used=stimuli_payload,
            risks=[skip_risk],
            svg_topology=(
                _render_module_svg_safe(
                    sub_sch, [], module.name, degradation_notes=degradation_notes
                )
                if render_svg
                else ""
            ),
        )

    risks: list[AuditRisk] = []
    tunable_resistors = [c.designator for c in sub_sch.components if _is_resistor(c)]

    # 1. SOA Power & Voltage Derating Check
    soa_checks, soa_risks = _check_soa_risks(sub_sch, op_res, module, project_path, out_net)
    risks.extend(soa_risks)

    # 2. Op-Amp Rail Saturation / Clipping Check
    risks.extend(
        _check_opamp_saturation(sub_sch, op_res, module, project_path, tunable_resistors)
    )

    # 3. ADC / Sense Input Over-Range Check (> 3.35V or < -0.1V)
    risks.extend(
        _check_adc_overrange(sub_sch, op_res, module, project_path, out_net, tunable_resistors)
    )

    # 4. AC Small-Signal Sweep for Op-Amp Stages & RC Filters
    ac_metrics, ac_req, ac_res, ac_risks = _run_ac_checks(
        sub_sch, resolved, module, project_path, runner, out_net, tunable_resistors
    )
    risks.extend(ac_risks)

    # 5. Optional EVA Worst-Case Corner Check (real ngspice temperature + tolerance corners)
    eva_corners = []
    eva_max_drift_pct = None
    if run_eva:
        eva_corners, eva_max_drift_pct, eva_risks = _run_eva_checks(
            sub_sch,
            resolved,
            module,
            project_path,
            runner,
            out_net=out_net,
            op_req=op_req,
            op_res=op_res,
            ac_req=ac_req,
            ac_res=ac_res,
            ac_metrics=ac_metrics,
            tunable_resistors=tunable_resistors,
            eva_time_budget_s=eva_time_budget_s,
        )
        risks.extend(eva_risks)

    clean_dc = {
        k: round(v, 4)
        for k, v in sorted(op_res.op_voltages.items())
        if ":" not in k and "." not in k and math.isfinite(v)
    }

    svg_str = (
        _render_module_svg_safe(
            sub_sch,
            soa_checks,
            module.name,
            target_nodes=[out_net] if out_net else None,
            degradation_notes=degradation_notes,
        )
        if render_svg
        else ""
    )
    status: Literal["PASS", "RISK_FOUND", "SIM_SKIPPED"] = (
        "RISK_FOUND"
        if any(r.severity in ("CRITICAL", "HIGH", "MEDIUM", "WARN") for r in risks)
        else "PASS"
    )

    return ModuleAuditResult(
        module=module,
        status=status,
        stimuli_used=stimuli_payload,
        dc_voltages=clean_dc,
        ac_metrics=ac_metrics,
        soa_checks=soa_checks,
        eva_corners=eva_corners,
        eva_max_drift_pct=eva_max_drift_pct,
        risks=risks,
        svg_topology=svg_str,
    )


def _load_project_and_pcb(
    project_path: Path,
    degradation_notes: list[str] | None = None,
) -> tuple[SchematicModel, PcbParasiticModel | None, str | None]:
    """Load schematic (.epro2/.eprj3/.esch2) and companion PCB model if present."""
    p = Path(project_path)
    if p.is_file() and p.suffix.lower() in {".epro2", ".epru"}:
        from qingpingdiao.eda.epro2_parser import parse_epro2_project

        sch, pcb_model = parse_epro2_project(p)
        return sch, pcb_model, p.as_posix() if pcb_model is not None else None

    if p.is_file() and p.suffix.lower() == ".esch2":
        sch = parse_esch2_sheet(p)
        return sch, None, None

    sch = parse_eprj3_project(p)
    pcb_path = find_project_pcb(p)
    pcb_model: PcbParasiticModel | None = None
    if pcb_path is not None and pcb_path.is_file():
        try:
            pcb_model = parse_epcb2(pcb_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("伴随 PCB 文件 %s 解析失败，已降级为仅原理图模式: %s", pcb_path, exc)
            _append_degradation_note(
                degradation_notes,
                f"伴随 PCB 文件 {pcb_path.name} 解析失败，已降级为仅原理图模式（{exc}）。",
            )
            pcb_model = None
    return sch, pcb_model, pcb_path.as_posix() if (pcb_path and pcb_model is not None) else None


def audit_board_project(
    project_path: Path,
    *,
    max_modules: int = 6,
    run_eva: bool = True,
    auto_fix: bool = False,
    total_time_budget_s: float | None = 25.0,
    html_out: Path | None = None,
    json_out: Path | None = None,
    bom_csv_path: Path | str | None = None,
) -> BoardAuditReport:
    """Run zero-config Full-Board Proactive Audit on an .epro2, .eprj3, or .esch2 project.

    Defaults to strictly read-only (``auto_fix=False``). All electrical findings are backed
    by real schematic parsing and real ``ngspice`` simulations.
    """
    target = Path(project_path)
    degradation_notes: list[str] = []
    schematic, pcb_model, pcb_file_str = _load_project_and_pcb(
        target, degradation_notes=degradation_notes
    )

    notes: list[str] = []
    if bom_csv_path is not None:
        from qingpingdiao.eda.bom_enrichment import enrich_schematic_from_bom_csv

        schematic, bom_report = enrich_schematic_from_bom_csv(schematic, bom_csv_path)
        notes.append(
            f"已加载外部 BOM 表 {Path(bom_csv_path).name}：匹配 {bom_report.matched_designators} 颗器件，"
            f"补齐 {len(bom_report.enriched_values)} 颗阻容感标称值。"
        )

    pcb_summary: PcbAuditSummary | None = None
    if pcb_model is not None and pcb_file_str is not None:
        pcb_summary = PcbAuditSummary(
            pcb_file=pcb_file_str,
            pcb_name=pcb_model.pcb_name,
            track_count=pcb_model.track_count,
            via_count=pcb_model.via_count,
            net_count=len(pcb_model.nets),
        )

    all_risks: list[AuditRisk] = _convert_static_and_topology_risks(schematic, target)
    discovered = discover_functional_modules(schematic, max_modules=max_modules)

    runner = NgspiceRunner()
    module_results: list[ModuleAuditResult] = []
    audit_start = time.monotonic()
    eva_degraded = False
    for idx, mod in enumerate(discovered):
        elapsed = time.monotonic() - audit_start
        remaining = (total_time_budget_s - elapsed) if total_time_budget_s is not None else None
        if remaining is not None and remaining <= 0.5 and idx > 0:
            notes.append(
                f"已达到整板体检总耗时预算（{total_time_budget_s:g}s），提前跳过剩余 "
                f"{len(discovered) - idx} 个低优先级模块以确保响应速度。"
            )
            break
        mod_run_eva = run_eva
        mod_eva_budget = 8.0
        if remaining is not None and mod_run_eva:
            if remaining < 4.0:
                mod_run_eva = False
                if not eva_degraded:
                    notes.append(
                        f"剩余总耗时预算不足（{remaining:.1f}s < 4s），后续模块自动降级跳过 EVA 极值扰动。"
                    )
                    eva_degraded = True
            else:
                mod_eva_budget = min(8.0, max(2.0, remaining * 0.45))

        m_res = _audit_single_module(
            schematic,
            mod,
            target,
            runner,
            run_eva=mod_run_eva,
            render_svg=(idx < 4),
            eva_time_budget_s=mod_eva_budget,
            degradation_notes=degradation_notes,
        )
        module_results.append(m_res)
        all_risks.extend(m_res.risks)

    all_risks.sort(key=lambda r: (_SEVERITY_RANK.get(r.severity, 99), r.module_id, r.code))

    risk_counts: dict[str, int] = {
        sev: sum(1 for r in all_risks if r.severity == sev)
        for sev in ("CRITICAL", "HIGH", "MEDIUM", "WARN", "INFO", "PASS")
    }

    auto_fix_applied = False
    if auto_fix:
        has_critical = risk_counts.get("CRITICAL", 0) > 0
        if has_critical:
            notes.append(
                "已拒绝自动修复（refused）：检测到致命（CRITICAL）静态 ERC 或 SOA 过载隐患，请先人工核查并排除严重连线/耐压故障。"
            )
        else:
            notes.append(
                "已请求自动修复：请使用报告中生成的 `qpd tune --apply` 命令执行定向 ECO 参数写回。"
            )

    dedup_degradation = list(dict.fromkeys(degradation_notes))
    report = BoardAuditReport(
        project_name=schematic.project_name or target.stem,
        project_path=target.as_posix(),
        read_only=not auto_fix_applied,
        auto_fix_applied=auto_fix_applied,
        total_components=len(schematic.components),
        total_nets=len(schematic.nets),
        total_sheets=len(schematic.sheets),
        static_issue_count=len(schematic.issues),
        pcb_summary=pcb_summary,
        modules=module_results,
        risks=all_risks,
        risk_counts=risk_counts,
        notes=notes,
        degradation_notes=dedup_degradation,
    )

    if html_out is not None:
        html_path = Path(html_out)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_board_audit_html(report), encoding="utf-8")
        report.html_path = html_path.as_posix()

    if json_out is not None:
        json_path = Path(json_out)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        report.json_path = json_path.as_posix()

    return report


__all__ = [
    "_audit_single_module",
    "_convert_static_and_topology_risks",
    "_load_project_and_pcb",
    "_render_module_svg_safe",
    "audit_board_project",
]
