"""多物理场联合分析包：热-电结温 (Tj)、PDN 电源阻抗 Z(f) 与开关节点 EMI FFT 频谱。

全部计算均基于真实嘉立创 EDA 原理图/PCB 解析数据与真实 ngspice 仿真结果，
严禁预设或伪造任何诊断结论；所有面向用户的文案、图表与离线 HTML 报告均为简体中文。
"""
from __future__ import annotations

from .common import (
    _AUTO_NET_RE as _AUTO_NET_RE,
)
from .common import (
    _CORE_RAIL_RE as _CORE_RAIL_RE,
)
from .common import (
    _DEFAULT_UNKNOWN_RTHJA as _DEFAULT_UNKNOWN_RTHJA,
)
from .common import (
    _DIODE_RE as _DIODE_RE,
)
from .common import (
    _DNP_VALUES as _DNP_VALUES,
)
from .common import (
    _ELECTROLYTIC_RE as _ELECTROLYTIC_RE,
)
from .common import (
    _GATE_DRIVE_NET_RE as _GATE_DRIVE_NET_RE,
)
from .common import (
    _LDO_RE as _LDO_RE,
)
from .common import (
    _MOSFET_RE as _MOSFET_RE,
)
from .common import (
    _MULTIRAIL_PALETTE as _MULTIRAIL_PALETTE,
)
from .common import (
    _NON_RAIL_SIGNAL_RE as _NON_RAIL_SIGNAL_RE,
)
from .common import (
    _RTHJA_PATTERNS as _RTHJA_PATTERNS,
)
from .common import (
    _SWITCH_NODE_RE as _SWITCH_NODE_RE,
)
from .common import (
    _SWITCH_PIN_NAMES as _SWITCH_PIN_NAMES,
)
from .common import (
    _SWITCHING_IC_RE as _SWITCHING_IC_RE,
)
from .common import (
    _UUID_HEX_RE as _UUID_HEX_RE,
)
from .common import (
    _classify_thermal_component as _classify_thermal_component,
)
from .common import (
    _comp_haystack as _comp_haystack,
)
from .common import (
    _estimate_net_load_current as _estimate_net_load_current,
)
from .common import (
    _find_ldo_in_out_pins as _find_ldo_in_out_pins,
)
from .common import (
    _find_mosfet_ds_pins as _find_mosfet_ds_pins,
)
from .common import (
    _format_cap_zh as _format_cap_zh,
)
from .common import (
    _format_freq_zh as _format_freq_zh,
)
from .common import (
    _format_ohm_zh as _format_ohm_zh,
)
from .common import (
    _get_capacitance_f as _get_capacitance_f,
)
from .common import (
    _get_resistance_ohm as _get_resistance_ohm,
)
from .common import (
    _is_capacitor as _is_capacitor,
)
from .common import (
    _is_resistor as _is_resistor,
)
from .common import (
    _lookup_branch_current as _lookup_branch_current,
)
from .common import (
    _lookup_node_voltage as _lookup_node_voltage,
)
from .common import (
    _lookup_package_rthja as _lookup_package_rthja,
)
from .common import (
    _sanitize_node_name as _sanitize_node_name,
)
from .emi import (
    _build_switching_tran_stimuli as _build_switching_tran_stimuli,
)
from .emi import (
    _discover_switching_nodes as _discover_switching_nodes,
)
from .emi import (
    _find_waveform_key as _find_waveform_key,
)
from .emi import (
    _infer_supply_voltage as _infer_supply_voltage,
)
from .emi import (
    _is_inductor as _is_inductor,
)
from .emi import (
    _is_mosfet_component as _is_mosfet_component,
)
from .emi import (
    _is_switching_ic as _is_switching_ic,
)
from .emi import (
    _render_emi_svg as _render_emi_svg,
)
from .emi import (
    analyze_emi_fft,
    auto_analyze_switching_emi,
)
from .html_report import (
    _status_badge_html as _status_badge_html,
)
from .html_report import (
    render_multidomain_html,
)
from .pdn import (
    _estimate_cap_package_and_esl as _estimate_cap_package_and_esl,
)
from .pdn import (
    _render_multirail_pdn_svg as _render_multirail_pdn_svg,
)
from .pdn import (
    _render_pdn_svg as _render_pdn_svg,
)
from .pdn import (
    analyze_multirail_pdn,
    analyze_pdn_impedance,
    discover_power_rails,
)
from .schemas import (
    DecouplingCapInfo,
    DomainStatus,
    EmiPeak,
    EmiSpectrumResult,
    MultiRailPdnResult,
    PdnImpedanceResult,
    ThermalAuditResult,
    ThermalCategory,
    ThermalComponentResult,
    ThermalPartitionSummary,
)
from .thermal import (
    _PASSIVE_LINEAR_PART_TYPES as _PASSIVE_LINEAR_PART_TYPES,
)
from .thermal import (
    _PASSIVE_ONLY_PART_TYPES as _PASSIVE_ONLY_PART_TYPES,
)
from .thermal import (
    _build_thermal_recommendation as _build_thermal_recommendation,
)
from .thermal import (
    _filter_subcircuit_by_types as _filter_subcircuit_by_types,
)
from .thermal import (
    _rails_directly_shorted as _rails_directly_shorted,
)
from .thermal import (
    _resolve_rail_spice_node as _resolve_rail_spice_node,
)
from .thermal import (
    _safe_run_op as _safe_run_op,
)
from .thermal import (
    analyze_junction_thermal,
    run_multidomain_op_with_fallback,
    run_partitioned_thermal_audit,
)

__all__ = [
    "DecouplingCapInfo",
    "DomainStatus",
    "EmiPeak",
    "EmiSpectrumResult",
    "MultiRailPdnResult",
    "PdnImpedanceResult",
    "ThermalAuditResult",
    "ThermalCategory",
    "ThermalComponentResult",
    "ThermalPartitionSummary",
    "analyze_emi_fft",
    "analyze_junction_thermal",
    "analyze_multirail_pdn",
    "analyze_pdn_impedance",
    "auto_analyze_switching_emi",
    "discover_power_rails",
    "render_multidomain_html",
    "run_multidomain_op_with_fallback",
    "run_partitioned_thermal_audit",
]
