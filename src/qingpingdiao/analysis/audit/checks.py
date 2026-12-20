"""Static ERC, SOA, op-amp saturation, ADC over-range, AC, and EVA checks for board audit."""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Literal

from qingpingdiao.analysis.audit.discovery import (
    _ADC_SENSE_NET_RE,
    _build_module_stimuli,
    _comp_haystack,
    _find_opamp_io_and_rails,
    _is_opamp_ic,
    _is_power_ic,
)
from qingpingdiao.analysis.audit.schemas import (
    AuditRisk,
    DiscoveredModule,
    RiskSeverity,
    TopologyGuidanceItem,
)
from qingpingdiao.analysis.metrics import extract_ac_cutoff_hz, extract_ac_peaking_db
from qingpingdiao.analysis.optimizer import check_soa_derating
from qingpingdiao.analysis.root_cause import hunt_worst_corners, rank_sensitivity
from qingpingdiao.analysis.schemas import CornerResult, MetricTarget, SoaCheckItem, TopologyFinding
from qingpingdiao.analysis.topology import diagnose_topology
from qingpingdiao.eda.eprj3_parser import is_ground_net
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import ModelResolutionReport, SimulationRequest, SimulationResult

_REGULATOR_FB_NET_RE = re.compile(
    r"^(?:(?:V?FB|FEEDBACK|COMP|ADJ|VSENSE_FB)\d*(?:_\w+)?|"
    r"(?:BUCK|DCDC|LDO|REG|SMPS|PWR)_(?:V?FB|FEEDBACK|COMP|ADJ)\d*(?:_\w+)?)$",
    re.IGNORECASE,
)

_REGULATOR_FB_PIN_RE = re.compile(
    r"^(?:V?FB|FEEDBACK|COMP|ADJ|ADJUST|VSENSE|VSENSE_FB)\d*(?:_\w+)?$",
    re.IGNORECASE,
)

_EXPLICIT_ADC_NET_TOKEN_RE = re.compile(
    r"(?:^|_)(?:ADC\d*|AIN\d*|AD_\w+|VBAT_DET|BAT_ADC|V_MON|VMON)(?:_|$)",
    re.IGNORECASE,
)

_EXTENDED_REGULATOR_IC_RE = re.compile(
    r"(?:LM5\d{3}|LM25\d{2}|LM26\d{2}|LM337|TPS4\d+|MP45\d+|MP94\d+|MPQ\d+|"
    r"SY7\d+|XL60\d+|SX1308|AP63\d+|AP64\d+|RT62\d+|RT82\d+|RT90\d+|"
    r"LT1\d{3}|LT3\d{3}|LT8\d{3}|LTC3\d{3}|LTM4\d{3}|AOZ12\d+|AOZ22\d+|"
    r"TLV62\d+|TLV7\d+|SCT2\d+|JW5\d+|ETA\d+|REGULATOR|DCDC|DC-DC|SMPS)",
    re.IGNORECASE,
)

_MCU_OR_ADC_IC_RE = re.compile(
    r"(?:STM32|GD32|AT32|ESP32|ESP8266|RP2040|NRF5\d|ATMEGA|ATTINY|PIC1[68]|PIC32|"
    r"MSP430|LPC\d|CH32|MM32|APM32|HK32|HC32|STC\d|SAMD\d|TMS320|KINETIS|CORTEX|"
    r"ARDUINO|\bMCU\b|ADS1\d{3}|ADS8\d{3}|MCP3\d{3}|ADC0\d+|ADC1\d+|MAX11\d+|AD7\d{3}|"
    r"LTC24\d+|HX711|INA219|INA226|INA228|INA238|INA3221)",
    re.IGNORECASE,
)

_MCU_ADC_PIN_RE = re.compile(
    r"^(?:ADC\d*(?:_IN\d+|_\w+)?|AIN\d*(?:[PN+-])?|AD_IN\d*|AN\d+|"
    r"P[A-K]\d+(?:[/_].*)?|GPIO\d*(?:[/_].*)?|IO\d+(?:[/_].*)?)$",
    re.IGNORECASE,
)

_NON_SIGNAL_IC_PINS = frozenset(
    {"GND", "AGND", "DGND", "PGND", "VSS", "VSSA", "VCC", "VDD", "VDDA", "VBAT", "NRST", "RESET"}
)


_SHELL_SENSITIVE_NODE_CHARS = frozenset(" \t$&|;()<>'\"`\\")


def _quote_cli_node(node: str) -> str:
    """Safely quote a schematic/SPICE node name for PowerShell and POSIX shells.

    EasyEDA Pro auto-generated net names frequently begin with ``$`` (e.g. ``$1N11589``).
    In both PowerShell and bash/zsh, double quotes still expand ``$`` variables,
    whereas single quotes preserve the literal net name verbatim.
    """
    if any(ch in _SHELL_SENSITIVE_NODE_CHARS for ch in node):
        escaped = node.replace("'", "''")
        return f"'{escaped}'"
    return node


def _make_action_command(
    project_path: Path,
    module: DiscoveredModule,
    *,
    kind: Literal["tune", "sim"] = "tune",
    node: str | None = None,
    tunables: list[str] | None = None,
    sim_type: str = "op",
) -> str:
    proj = project_path.as_posix()
    seed_arg = f" --seed {','.join(module.seed_designators)}" if module.seed_designators else ""
    q_node = _quote_cli_node(node) if node else ""
    if kind == "sim":
        probe_arg = f" --probe {q_node}" if q_node else ""
        return f'qpd sim "{proj}" --type {sim_type}{seed_arg}{probe_arg}'
    node_arg = f" --node {q_node}" if q_node else ""
    tunable_arg = "".join(f" --tunable {d}" for d in (tunables or [])[:2])
    return f'qpd tune "{proj}"{seed_arg}{node_arg}{tunable_arg}'


def _lookup_op_voltage(
    op_voltages: dict[str, float], net_name: str, sub_sch: SchematicModel
) -> float | None:
    if not net_name:
        return None
    if is_ground_net(net_name):
        return 0.0
    spice_node = sub_sch.nets[net_name].spice_node if net_name in sub_sch.nets else net_name
    for key in (spice_node.lower(), net_name.lower()):
        if key in op_voltages:
            return op_voltages[key]
    return None


def _convert_static_and_topology_risks(
    schematic: SchematicModel,
    project_path: Path,
) -> list[AuditRisk]:
    """Convert real static ERC issues and topology defects into ranked AuditRisk entries."""
    risks: list[AuditRisk] = []
    findings: list[TopologyFinding] = diagnose_topology(schematic)
    proj = project_path.as_posix()

    seen_keys: set[tuple[str, str]] = set()
    for idx, f in enumerate(findings, start=1):
        key = (f.code, ",".join(sorted(f.affected_designators + f.affected_nets)))
        if key in seen_keys:
            continue
        seen_keys.add(key)

        sev: RiskSeverity
        if f.severity == "fatal" or f.code in {"POWER_GND_SHORT", "REVERSED_POLARITY"}:
            sev = "CRITICAL"
        elif f.severity == "error":
            sev = "HIGH"
        elif f.severity == "warning":
            sev = "WARN"
        else:
            sev = "INFO"

        code_zh_titles = {
            "POWER_GND_SHORT": "电源对地短路（致命故障）",
            "FLOATING_PIN": "关键引脚悬空未连接",
            "REVERSED_POLARITY": "有极性器件反接",
            "MISSING_DECOUPLING": "电源轨缺少去耦电容",
            "OPAMP_CLIPPING": "运放输出削波失真",
            "SWITCH_RINGING": "开关节点高频振铃",
        }
        nets_str = "、".join(f.affected_nets) if f.affected_nets else ""
        des_str = "、".join(f.affected_designators) if f.affected_designators else ""
        zh_title = code_zh_titles.get(f.code, f.title)
        if nets_str and nets_str not in zh_title:
            zh_title = f"{zh_title}（{nets_str}）"
        elif des_str and des_str not in zh_title:
            zh_title = f"{zh_title}（{des_str}）"

        zh_detail_map = {
            "MISSING_DECOUPLING": f"电源轨 {nets_str or '未知'} 附近未检测到对地去耦电容，建议就近并联 100 nF 陶瓷去耦电容。",
            "POWER_GND_SHORT": "已拒绝自动修复：请核查原理图连线并移除电源轨与地之间的短路。",
            "FLOATING_PIN": "已拒绝自动修复：请将悬空引脚连接至目标网络或显式端接。",
            "REVERSED_POLARITY": f"已拒绝自动修复：请翻转器件 {des_str or ''} 极性后再仿真。",
        }
        zh_root_map = {
            "MISSING_DECOUPLING": f"电源网络 {nets_str or '未知'} 缺少高频去耦回路，可能引入电源纹波与开关噪声。",
            "POWER_GND_SHORT": f"电源网络 {nets_str or '未知'} 与地网络直接短接。",
            "FLOATING_PIN": f"器件 {des_str or '未知'} 存在关键引脚悬空，导致电路工作点不确定。",
            "REVERSED_POLARITY": f"器件 {des_str or '未知'} 极性接反，上电可能损坏器件。",
        }

        seed_flag = f" --seed {f.affected_designators[0]}" if f.affected_designators else ""
        risks.append(
            AuditRisk(
                risk_id=f"ERC_{idx}",
                severity=sev,
                code=f.code,
                module_id="BOARD_ERC",
                module_name="整板静态 ERC 与拓扑检查",
                title=zh_title,
                measured_detail=zh_detail_map.get(
                    f.code,
                    f.proposed_patch or f"严重等级={f.severity}，允许自动修复={f.safe_to_auto_fix}",
                ),
                root_cause=zh_root_map.get(f.code, f.root_cause),
                affected_designators=list(f.affected_designators),
                affected_nets=list(f.affected_nets),
                action_command=f'qpd inspect "{proj}"{seed_flag}',
            )
        )

    for idx, issue in enumerate(schematic.issues, start=1):
        code_up = issue.code.strip().upper()
        key = (code_up, issue.component or issue.net or issue.message[:40])
        if any(
            r.code.upper() == code_up
            and (not issue.component or issue.component in r.affected_designators)
            for r in risks
        ):
            continue
        if key in seen_keys:
            continue
        seen_keys.add(key)
        sev = (
            "CRITICAL"
            if issue.severity == "error" and "SHORT" in code_up
            else (
                "HIGH"
                if issue.severity == "error"
                else ("WARN" if issue.severity == "warning" else "INFO")
            )
        )
        risks.append(
            AuditRisk(
                risk_id=f"STATIC_{idx}",
                severity=sev,
                code=code_up,
                module_id="BOARD_ERC",
                module_name="整板静态 ERC 与拓扑检查",
                title=f"静态 ERC 告警：{code_up}",
                measured_detail=issue.message,
                root_cause=issue.message,
                affected_designators=[issue.component] if issue.component else [],
                affected_nets=[issue.net] if issue.net else [],
                action_command=f'qpd inspect "{proj}"',
            )
        )

    return risks


def build_epro2_topology_guidance(
    schematic: SchematicModel,
    project_path: Path,
    risks: list[AuditRisk],
) -> list[TopologyGuidanceItem]:
    """Build actionable `.epro2`/`.epru` canvas topology guidance cards for defects requiring new parts or rewiring.

    `.epro2` / `.epru` supports native atomic parameter ECO write-back, whereas adding brand-new
    components or wires in JLCEDA Pro is best performed interactively on the schematic canvas
    guided by exact net names, highlight designators, and JLCPCB SMT Basic Parts.
    """
    if project_path.suffix.lower() not in {".epro2", ".epru"}:
        return []

    ground_net = next(
        (name for name, net in schematic.nets.items() if net.is_ground),
        "GND",
    )
    items: list[TopologyGuidanceItem] = []
    seen_keys: set[tuple[str, tuple[str, ...]]] = set()
    dec_idx = 1
    snub_idx = 1

    for r in risks:
        code = r.code.upper()
        key = (code, tuple(sorted(r.affected_nets or r.affected_designators)))
        if key in seen_keys:
            continue

        if code == "MISSING_DECOUPLING":
            seen_keys.add(key)
            rail = r.affected_nets[0] if r.affected_nets else "VCC"
            des = f"C_DEC{dec_idx}"
            dec_idx += 1
            hl = list(r.affected_designators)
            hl_hint = f"（定位附近芯片：{', '.join(hl[:4])}）" if hl else ""
            items.append(
                TopologyGuidanceItem(
                    guidance_id=f"TOPO_GUIDE_{len(items) + 1}",
                    code=code,
                    severity=r.severity,
                    action_kind="add_decoupling_cap",
                    title=f"为电源轨 {rail} 就近补齐高频去耦电容",
                    recommended_designator=des,
                    recommended_value="100nF (50V X7R 0402/0603)",
                    lcsc_basic_part="C1525 (0402) / C14663 (0603) · 立创 SMT 基础库",
                    target_nets=[rail, ground_net],
                    highlight_designators=hl,
                    step_by_step=(
                        f"在嘉立创EDA原理图画布中按 `Ctrl+F` 搜索网络 `{rail}`{hl_hint}，"
                        f"放置去耦电容 `{des} = 100nF`，两端分别连接 `{rail}` 与 `{ground_net}`，"
                        "保存后再次运行「清平调 → 一键全板体检」复验。"
                    ),
                )
            )
        elif code == "SWITCH_RINGING":
            seen_keys.add(key)
            sw_net = r.affected_nets[0] if r.affected_nets else "SW"
            r_des = f"R_SNUB{snub_idx}"
            c_des = f"C_SNUB{snub_idx}"
            snub_idx += 1
            items.append(
                TopologyGuidanceItem(
                    guidance_id=f"TOPO_GUIDE_{len(items) + 1}",
                    code=code,
                    severity=r.severity,
                    action_kind="add_rc_snubber",
                    title=f"为开关节点 {sw_net} 增加 RC 吸收网络抑制过冲振铃",
                    recommended_designator=f"{r_des} + {c_des}",
                    recommended_value="47Ω (0805) 串联 10nF (50V X7R 0603)",
                    lcsc_basic_part="C17713 (47Ω 0805) + C1589 (10nF 0603) · 立创 SMT 基础库",
                    target_nets=[sw_net, ground_net],
                    highlight_designators=list(r.affected_designators),
                    step_by_step=(
                        f"在画布中定位开关网络 `{sw_net}`，串联放置 `{r_des} (47Ω)` 与 `{c_des} (10nF)`"
                        f" 跨接于 `{sw_net}` 与 `{ground_net}` 之间，随后运行瞬态/EMI 复验。"
                    ),
                )
            )
        elif code in {"POWER_GND_SHORT", "FLOATING_PIN", "REVERSED_POLARITY"}:
            seen_keys.add(key)
            target_desc = "、".join(r.affected_designators or r.affected_nets) or "异常节点"
            items.append(
                TopologyGuidanceItem(
                    guidance_id=f"TOPO_GUIDE_{len(items) + 1}",
                    code=code,
                    severity=r.severity,
                    action_kind="manual_fix_fatal",
                    title=f"人工核查并修正致命拓扑异常（{target_desc}）",
                    recommended_designator=",".join(r.affected_designators) or "-",
                    recommended_value="人工改线 / 极性核查（安全拒改保护）",
                    lcsc_basic_part="无需新增物料",
                    target_nets=list(r.affected_nets),
                    highlight_designators=list(r.affected_designators),
                    step_by_step=(
                        f"清平调已触发安全拒改机制。请在画布中按 `Ctrl+F` 高亮定位 `{target_desc}`，"
                        f"核查原因：{r.root_cause} 人工修正连线或器件方向后重新执行体检。"
                    ),
                )
            )
    return items


def _check_soa_risks(
    sub_sch: SchematicModel,
    op_res: SimulationResult,
    module: DiscoveredModule,
    project_path: Path,
    out_net: str | None,
) -> tuple[list[SoaCheckItem], list[AuditRisk]]:
    soa_checks = check_soa_derating(sub_sch, op_res)
    risks: list[AuditRisk] = []
    for s_idx, item in enumerate(soa_checks, start=1):
        if item.status == "FAIL":
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_SOA_{s_idx}",
                    severity="CRITICAL",
                    code="SOA_FAIL",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"SOA 过载超限：{item.designator} ({item.footprint})",
                    measured_detail=(
                        f"实测功耗 P={item.measured_power_w:.4g} W（额定 {item.rated_power_w} W），"
                        f"压降 V={item.measured_voltage_v:.4g} V"
                        if item.measured_power_w is not None and item.measured_voltage_v is not None
                        else item.recommendation
                    ),
                    root_cause=item.recommendation or "器件实际功耗或耐压超过封装额定值。",
                    affected_designators=[item.designator],
                    action_command=_make_action_command(
                        project_path, module, kind="tune", node=out_net, tunables=[item.designator]
                    ),
                )
            )
        elif item.status == "WARN" and item.rated_power_w is not None:
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_SOA_{s_idx}",
                    severity="MEDIUM",
                    code="SOA_DERATING_WARN",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"SOA 降额裕量告警：{item.designator} ({item.footprint})",
                    measured_detail=(
                        f"实测功耗 P={item.measured_power_w:.4g} W，降额上限 {item.derated_power_w:.4g} W"
                        if item.measured_power_w is not None and item.derated_power_w is not None
                        else item.recommendation
                    ),
                    root_cause=item.recommendation,
                    affected_designators=[item.designator],
                    action_command=_make_action_command(
                        project_path, module, kind="tune", node=out_net, tunables=[item.designator]
                    ),
                )
            )
    return soa_checks, risks


def _check_opamp_saturation(
    sub_sch: SchematicModel,
    op_res: SimulationResult,
    module: DiscoveredModule,
    project_path: Path,
    tunable_resistors: list[str],
) -> list[AuditRisk]:
    if module.category != "opamp_stage":
        return []
    risks: list[AuditRisk] = []
    opamp_info, rail_volts = _find_opamp_io_and_rails(sub_sch)
    for comp, op_out, vpos_net, vneg_net in opamp_info:
        v_out = _lookup_op_voltage(op_res.op_voltages, op_out, sub_sch)
        v_pos = _lookup_op_voltage(op_res.op_voltages, vpos_net, sub_sch)
        if v_pos is None and vpos_net in rail_volts:
            v_pos = rail_volts[vpos_net]
        v_neg = _lookup_op_voltage(op_res.op_voltages, vneg_net, sub_sch)
        if v_neg is None:
            v_neg = rail_volts.get(vneg_net, 0.0)
        if (
            v_out is not None
            and v_pos is not None
            and v_neg is not None
            and (v_pos - v_neg) > 1.0
            and (v_out >= v_pos - 0.25 or v_out <= v_neg + 0.25)
        ):
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_SAT_{comp.designator}",
                    severity="HIGH",
                    code="OPAMP_RAIL_SATURATION",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"运放输出饱和/削波风险（{comp.designator} 节点 {op_out}）",
                    measured_detail=(
                        f"直流工作点 V({op_out})={v_out:.3f} V，"
                        f"供电轨范围 [{v_neg:.2f} V, {v_pos:.2f} V]"
                    ),
                    root_cause=(
                        f"运放 {comp.designator} 输出节点 {op_out} 距离供电轨不足 0.25 V，"
                        "存在直流偏置削波或闭环增益过大的风险。"
                    ),
                    affected_designators=[comp.designator, *tunable_resistors[:2]],
                    affected_nets=[op_out],
                    action_command=_make_action_command(
                        project_path,
                        module,
                        kind="tune",
                        node=op_out,
                        tunables=tunable_resistors[:2],
                    ),
                )
            )
    return risks


def _is_power_regulator_ic(comp: SchematicComponent) -> bool:
    """Return True if ``comp`` is a DC-DC buck/boost converter or linear LDO regulator IC."""
    if _is_power_ic(comp):
        return True
    des_up = comp.designator.strip().upper()
    if not des_up.startswith(("U", "IC", "VR", "REG")):
        return False
    if _is_opamp_ic(comp):
        return False
    hay = _comp_haystack(comp)
    if _MCU_OR_ADC_IC_RE.search(hay):
        return False
    if _EXTENDED_REGULATOR_IC_RE.search(hay):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    has_pwr_in = bool(pin_names & {"VIN", "PVIN", "IN"})
    has_reg_ctrl = bool(
        pin_names & {"SW", "LX", "PH", "BST", "BOOT", "FB", "VFB", "ADJ", "ADJUST", "COMP", "VSENSE"}
    )
    if has_pwr_in and has_reg_ctrl:
        return True
    return bool(
        {"SW", "FB"} <= pin_names
        or {"SW", "VFB"} <= pin_names
        or {"SW", "VSENSE"} <= pin_names
        or {"BST", "SW"} <= pin_names
        or {"BOOT", "SW"} <= pin_names
    )


def _connects_to_mcu_or_adc(net_name: str, schematic: SchematicModel) -> bool:
    """Return True if ``net_name`` connects directly to an MCU or ADC IC signal pin."""
    for comp in schematic.components:
        des_up = comp.designator.strip().upper()
        if not des_up.startswith(("U", "IC", "MCU", "ADC")):
            continue
        if _is_power_regulator_ic(comp):
            continue
        matching_pins = [p for p in comp.pins if p.net_name == net_name]
        if not matching_pins:
            continue
        is_mcu_ic = bool(_MCU_OR_ADC_IC_RE.search(_comp_haystack(comp)))
        for pin in matching_pins:
            pname = pin.pin_name.strip().upper()
            if pname in _NON_SIGNAL_IC_PINS:
                continue
            if is_mcu_ic or (pname and _MCU_ADC_PIN_RE.match(pname)):
                return True
    return False


def _is_regulator_feedback_node(net_name: str, schematic: SchematicModel) -> bool:
    """Return True when ``net_name`` is a DC-DC buck/boost or LDO regulator feedback node.

    Regulator ``FB``/``ADJ``/``COMP`` dividers feed an internal error amplifier rather than
    an MCU ADC input, so open-loop divider simulation must not emit a false MCU ADC over-range
    alarm.
    """
    if not net_name or _EXPLICIT_ADC_NET_TOKEN_RE.search(net_name):
        return False
    if _connects_to_mcu_or_adc(net_name, schematic):
        return False

    if _REGULATOR_FB_NET_RE.match(net_name.strip()):
        return True

    for comp in schematic.components:
        if not _is_power_regulator_ic(comp):
            continue
        for pin in comp.pins:
            if pin.net_name != net_name:
                continue
            pname = pin.pin_name.strip()
            if pname and _REGULATOR_FB_PIN_RE.match(pname):
                return True
    return False


def _check_adc_overrange(
    sub_sch: SchematicModel,
    op_res: SimulationResult,
    module: DiscoveredModule,
    project_path: Path,
    out_net: str | None,
    tunable_resistors: list[str],
    *,
    full_schematic: SchematicModel | None = None,
) -> list[AuditRisk]:
    risks: list[AuditRisk] = []
    adc_checked: set[str] = set()
    topology_sch = full_schematic if full_schematic is not None else sub_sch
    for net_name in sub_sch.nets:
        is_adc_candidate = bool(_ADC_SENSE_NET_RE.search(net_name)) or (
            module.category == "voltage_divider" and net_name == out_net
        )
        if not is_adc_candidate or net_name in adc_checked:
            continue
        adc_checked.add(net_name)
        if _is_regulator_feedback_node(net_name, topology_sch):
            continue
        v_meas = _lookup_op_voltage(op_res.op_voltages, net_name, sub_sch)
        if v_meas is not None and (v_meas > 3.35 or v_meas < -0.1):
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_ADC_{net_name}",
                    severity="HIGH",
                    code="ADC_OVERRANGE",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"ADC / 采样节点超量程风险（{net_name}）",
                    measured_detail=(
                        f"直流电压 V({net_name})={v_meas:.3f} V（超出 0–3.3 V MCU ADC 安全量程）"
                    ),
                    root_cause=(
                        f"节点 {net_name} 实测直流电压为 {v_meas:.3f} V，超出常见 3.3 V MCU ADC 输入耐压范围，"
                        "可能导致钳位二极管导通或采样饱和失真。"
                    ),
                    affected_designators=tunable_resistors[:2] or list(module.seed_designators),
                    affected_nets=[net_name],
                    action_command=_make_action_command(
                        project_path,
                        module,
                        kind="tune",
                        node=net_name,
                        tunables=tunable_resistors[:2],
                    ),
                )
            )
    return risks


def _run_ac_checks(
    sub_sch: SchematicModel,
    resolved: ModelResolutionReport,
    module: DiscoveredModule,
    project_path: Path,
    runner: NgspiceRunner,
    out_net: str | None,
    tunable_resistors: list[str],
) -> tuple[dict[str, float], SimulationRequest | None, SimulationResult | None, list[AuditRisk]]:
    ac_metrics: dict[str, float] = {}
    ac_req: SimulationRequest | None = None
    ac_res: SimulationResult | None = None
    risks: list[AuditRisk] = []

    if module.category not in ("opamp_stage", "rc_filter") or not out_net:
        return ac_metrics, ac_req, ac_res, risks

    stim_ac, _, _ = _build_module_stimuli(sub_sch, module, for_ac=True)
    if not any(s.kind == "ac" for s in stim_ac):
        return ac_metrics, ac_req, ac_res, risks

    out_spice = sub_sch.nets[out_net].spice_node if out_net in sub_sch.nets else out_net
    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=stim_ac,
        probe_nodes=[out_spice],
        ac_points_per_dec=30,
    )
    ac_res = runner.run_schematic(sub_sch, resolved, ac_req)
    if not ac_res.ok:
        return ac_metrics, ac_req, ac_res, risks

    try:
        fc: float | None = extract_ac_cutoff_hz(ac_res, out_spice)
    except ValueError:
        fc = None
    try:
        pk: float | None = extract_ac_peaking_db(ac_res, out_spice)
    except ValueError:
        pk = None

    if fc is not None and math.isfinite(fc):
        ac_metrics["cutoff_hz"] = round(fc, 3)
    if pk is not None and math.isfinite(pk):
        ac_metrics["peaking_db"] = round(pk, 3)
        if pk > 3.0:
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_PEAK",
                    severity="HIGH",
                    code="AC_PEAKING_INSTABILITY",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"高频 AC 增益尖峰超标（节点 {out_net}）",
                    measured_detail=(
                        f"增益尖峰={pk:.2f} dB（截止频率 fc={fc:.1f} Hz）"
                        if fc
                        else f"增益尖峰={pk:.2f} dB"
                    ),
                    root_cause="电路品质因数 Q 过高或相位裕度不足，导致频响出现超过 3 dB 的谐振尖峰。",
                    affected_designators=tunable_resistors[:2] or list(module.seed_designators),
                    affected_nets=[out_net],
                    action_command=_make_action_command(
                        project_path,
                        module,
                        kind="tune",
                        node=out_net,
                        tunables=tunable_resistors[:2],
                    ),
                )
            )
        elif pk > 1.5:
            risks.append(
                AuditRisk(
                    risk_id=f"{module.module_id}_PEAK",
                    severity="MEDIUM",
                    code="AC_PEAKING_WARN",
                    module_id=module.module_id,
                    module_name=module.name,
                    title=f"AC 通带增益尖峰偏高（节点 {out_net}）",
                    measured_detail=f"增益尖峰={pk:.2f} dB",
                    root_cause="通带谐振尖峰超过 1.5 dB，建议复核阻尼电阻与电容配比。",
                    affected_designators=tunable_resistors[:2] or list(module.seed_designators),
                    affected_nets=[out_net],
                    action_command=_make_action_command(
                        project_path,
                        module,
                        kind="tune",
                        node=out_net,
                        tunables=tunable_resistors[:2],
                    ),
                )
            )
    return ac_metrics, ac_req, ac_res, risks


def _run_eva_checks(
    sub_sch: SchematicModel,
    resolved: ModelResolutionReport,
    module: DiscoveredModule,
    project_path: Path,
    runner: NgspiceRunner,
    *,
    out_net: str | None,
    op_req: SimulationRequest,
    op_res: SimulationResult,
    ac_req: SimulationRequest | None,
    ac_res: SimulationResult | None,
    ac_metrics: dict[str, float],
    tunable_resistors: list[str],
    eva_time_budget_s: float,
) -> tuple[list[CornerResult], float | None, list[AuditRisk]]:
    if not out_net:
        return [], None, []

    out_spice = sub_sch.nets[out_net].spice_node if out_net in sub_sch.nets else out_net
    eva_req: SimulationRequest | None = None
    eva_target: MetricTarget | None = None
    base_val: float | None = None
    eva_base_sim: SimulationResult | None = None

    if ac_req is not None and "cutoff_hz" in ac_metrics and ac_metrics["cutoff_hz"] > 0:
        eva_req = ac_req.model_copy(update={"temperatures": [-40.0, 25.0, 85.0], "timeout_s": 4.0})
        base_val = ac_metrics["cutoff_hz"]
        eva_base_sim = ac_res
        eva_target = MetricTarget(
            name="cutoff_hz",
            node=out_spice,
            target_value=base_val,
            unit="Hz",
            tolerance_pct=15.0,
        )
    else:
        v_dc = _lookup_op_voltage(op_res.op_voltages, out_net, sub_sch)
        if v_dc is not None and abs(v_dc) >= 0.05:
            eva_req = op_req.model_copy(
                update={"temperatures": [-40.0, 25.0, 85.0], "timeout_s": 4.0}
            )
            base_val = v_dc
            eva_base_sim = op_res
            eva_target = MetricTarget(
                name="dc_voltage",
                node=out_spice,
                target_value=base_val,
                unit="V",
                tolerance_pct=10.0,
            )

    if eva_req is None or eva_target is None or base_val is None:
        return [], None, []

    sens = rank_sensitivity(
        sub_sch,
        resolved,
        eva_req,
        eva_target,
        runner,
        max_params=10,
        time_budget_s=eva_time_budget_s,
        base_sim=eva_base_sim,
        max_workers=min(4, max(1, os.cpu_count() or 2)),
    )
    eva_corners = hunt_worst_corners(
        sub_sch,
        resolved,
        eva_req,
        [eva_target],
        runner,
        sensitivity=sens,
    )
    drifts: list[float] = []
    for corner in eva_corners:
        for ev in corner.metrics:
            if not math.isnan(ev.measured) and abs(base_val) > 1e-9:
                drifts.append(abs(ev.measured - base_val) / abs(base_val) * 100.0)

    if not drifts:
        return eva_corners, None, []

    eva_max_drift_pct = round(max(drifts), 2)
    risks: list[AuditRisk] = []
    if eva_max_drift_pct > 8.0:
        top_des = sens[0].designator if sens else (tunable_resistors[0] if tunable_resistors else "")
        is_extreme = eva_max_drift_pct > 15.0
        target_tunables = [top_des] if top_des else tunable_resistors[:2]
        risks.append(
            AuditRisk(
                risk_id=f"{module.module_id}_EVA",
                severity="HIGH" if is_extreme else "MEDIUM",
                code="EVA_EXTREME_DRIFT" if is_extreme else "EVA_SENSITIVITY_DRIFT",
                module_id=module.module_id,
                module_name=module.name,
                title=(
                    f"EVA 极限边界漂移{'超标' if is_extreme else '偏高'}"
                    f"（节点 {out_net} · {eva_target.name}）"
                ),
                measured_detail=f"PVT/EVA 最坏组合最大漂移 = {eva_max_drift_pct:.1f}%",
                root_cause=(
                    f"在极限温度与器件容差叠加下，节点 {out_net} 的 {eva_target.name} 偏移达 "
                    f"{eva_max_drift_pct:.1f}%（主导敏感器件：{top_des or '无源阻容器件'}）。"
                    if is_extreme
                    else "无源器件容差与温度灵敏度叠加漂移超过 8% 裕量，建议提升关键阻容精度或重新匹配参数。"
                ),
                affected_designators=target_tunables,
                affected_nets=[out_net],
                action_command=_make_action_command(
                    project_path, module, kind="tune", node=out_net, tunables=target_tunables
                ),
            )
        )
    return eva_corners, eva_max_drift_pct, risks
