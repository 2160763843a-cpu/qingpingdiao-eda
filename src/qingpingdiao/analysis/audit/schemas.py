"""Pydantic v2 data schemas for Full-Board Proactive Audit."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from qingpingdiao.analysis.schemas import CornerResult, SoaCheckItem

RiskSeverity = Literal["CRITICAL", "HIGH", "MEDIUM", "WARN", "INFO", "PASS"]
ModuleCategory = Literal["opamp_stage", "power_rail", "voltage_divider", "rc_filter"]

_SEVERITY_RANK: dict[RiskSeverity, int] = {
    "CRITICAL": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "WARN": 3,
    "INFO": 4,
    "PASS": 5,
}


class DiscoveredModule(BaseModel):
    """A functional analog or power sub-block discovered from the real circuit graph."""

    module_id: str
    name: str
    category: ModuleCategory
    seed_designators: list[str] = Field(default_factory=list)
    seed_nets: list[str] = Field(default_factory=list)
    component_designators: list[str] = Field(default_factory=list)
    net_names: list[str] = Field(default_factory=list)
    component_count: int = 0
    net_count: int = 0
    summary: str = ""


class AuditRisk(BaseModel):
    """A single real electrical risk or static ERC hazard ranked by severity."""

    risk_id: str
    severity: RiskSeverity
    code: str
    module_id: str
    module_name: str
    title: str
    measured_detail: str
    root_cause: str
    affected_designators: list[str] = Field(default_factory=list)
    affected_nets: list[str] = Field(default_factory=list)
    action_command: str = ""


class ModuleAuditResult(BaseModel):
    """Real ngspice simulation, SOA, EVA, and risk audit outcome for one discovered module."""

    module: DiscoveredModule
    status: Literal["PASS", "RISK_FOUND", "SIM_SKIPPED"] = "PASS"
    sim_skip_reason: str = ""
    stimuli_used: list[dict[str, Any]] = Field(default_factory=list)
    dc_voltages: dict[str, float] = Field(default_factory=dict)
    ac_metrics: dict[str, float] = Field(default_factory=dict)
    soa_checks: list[SoaCheckItem] = Field(default_factory=list)
    eva_corners: list[CornerResult] = Field(default_factory=list)
    eva_max_drift_pct: float | None = None
    risks: list[AuditRisk] = Field(default_factory=list)
    svg_topology: str = ""
    netlist_cir: str = ""


class TopologyGuidanceItem(BaseModel):
    """Actionable canvas topology guidance card item (especially for `.epro2`/`.epru` half-closed-loop)."""

    guidance_id: str
    code: str
    severity: RiskSeverity
    action_kind: Literal[
        "add_decoupling_cap",
        "add_rc_snubber",
        "add_series_damping",
        "manual_fix_fatal",
    ]
    title: str
    recommended_designator: str
    recommended_value: str
    lcsc_basic_part: str = ""
    target_nets: list[str] = Field(default_factory=list)
    highlight_designators: list[str] = Field(default_factory=list)
    step_by_step: str = ""
    is_epro2_manual_topology: bool = True


class PcbAuditSummary(BaseModel):
    """Companion PCB parasitic summary when an .epcb2 or .epro2 PCB block is present."""

    pcb_file: str
    pcb_name: str = ""
    track_count: int = 0
    via_count: int = 0
    net_count: int = 0


class BoardAuditReport(BaseModel):
    """Complete zero-config Full-Board Proactive Audit report."""

    project_name: str
    project_path: str
    read_only: bool = True
    auto_fix_applied: bool = False
    total_components: int = 0
    total_nets: int = 0
    total_sheets: int = 0
    static_issue_count: int = 0
    pcb_summary: PcbAuditSummary | None = None
    modules: list[ModuleAuditResult] = Field(default_factory=list)
    risks: list[AuditRisk] = Field(default_factory=list)
    risk_counts: dict[str, int] = Field(default_factory=dict)
    topology_guidance: list[TopologyGuidanceItem] = Field(default_factory=list)
    html_path: str | None = None
    json_path: str | None = None
    notes: list[str] = Field(default_factory=list)
    degradation_notes: list[str] = Field(default_factory=list)
