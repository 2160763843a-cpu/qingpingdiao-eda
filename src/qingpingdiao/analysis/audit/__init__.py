"""Zero-config Full-Board Proactive Audit subpackage."""
from __future__ import annotations

from qingpingdiao.analysis.audit.discovery import discover_functional_modules
from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.mcu_minimal import audit_mcu_minimal_system
from qingpingdiao.analysis.audit.runner import audit_board_project
from qingpingdiao.analysis.audit.schemas import (
    AuditRisk,
    BoardAuditReport,
    DiscoveredModule,
    ModuleAuditResult,
    ModuleCategory,
    PcbAuditSummary,
    RiskSeverity,
    TopologyGuidanceItem,
)

__all__ = [
    "AuditRisk",
    "BoardAuditReport",
    "DiscoveredModule",
    "ModuleAuditResult",
    "ModuleCategory",
    "PcbAuditSummary",
    "RiskSeverity",
    "TopologyGuidanceItem",
    "audit_board_project",
    "audit_mcu_minimal_system",
    "discover_functional_modules",
    "render_board_audit_html",
]
