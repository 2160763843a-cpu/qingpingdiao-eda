"""Backward-compatibility shim for Full-Board Proactive Audit.

Implementation lives in the :mod:`qingpingdiao.analysis.audit` subpackage.
"""
from __future__ import annotations

from qingpingdiao.analysis.audit.checks import (
    _convert_static_and_topology_risks,
    _lookup_op_voltage,
    _make_action_command,
)
from qingpingdiao.analysis.audit.discovery import (
    _ADC_SENSE_NET_RE,
    _NEG_RAIL_PATTERNS,
    _OPAMP_RE,
    _POS_RAIL_PATTERNS,
    _POWER_IC_RE,
    _build_module_stimuli,
    _comp_haystack,
    _find_opamp_io_and_rails,
    _find_regulator_output_nets,
    _find_signal_input_and_output_nets,
    _infer_rail_voltage,
    _is_capacitor,
    _is_opamp_ic,
    _is_power_ic,
    _is_resistor,
    _is_supply_like_net,
    _two_pin_nets,
    discover_functional_modules,
)
from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.runner import (
    _audit_single_module,
    _load_project_and_pcb,
    _render_module_svg_safe,
    audit_board_project,
)
from qingpingdiao.analysis.audit.schemas import (
    _SEVERITY_RANK,
    AuditRisk,
    BoardAuditReport,
    DiscoveredModule,
    ModuleAuditResult,
    ModuleCategory,
    PcbAuditSummary,
    RiskSeverity,
)

__all__ = [
    "_ADC_SENSE_NET_RE",
    "_NEG_RAIL_PATTERNS",
    "_OPAMP_RE",
    "_POS_RAIL_PATTERNS",
    "_POWER_IC_RE",
    "_SEVERITY_RANK",
    "AuditRisk",
    "BoardAuditReport",
    "DiscoveredModule",
    "ModuleAuditResult",
    "ModuleCategory",
    "PcbAuditSummary",
    "RiskSeverity",
    "_audit_single_module",
    "_build_module_stimuli",
    "_comp_haystack",
    "_convert_static_and_topology_risks",
    "_find_opamp_io_and_rails",
    "_find_regulator_output_nets",
    "_find_signal_input_and_output_nets",
    "_infer_rail_voltage",
    "_is_capacitor",
    "_is_opamp_ic",
    "_is_power_ic",
    "_is_resistor",
    "_is_supply_like_net",
    "_load_project_and_pcb",
    "_lookup_op_voltage",
    "_make_action_command",
    "_render_module_svg_safe",
    "_two_pin_nets",
    "audit_board_project",
    "discover_functional_modules",
    "render_board_audit_html",
]
