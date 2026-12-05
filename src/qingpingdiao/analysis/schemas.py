"""Pydantic v2 schemas for circuit analysis, diagnosis, optimization, and reporting."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SoaStatus = Literal["PASS", "WARN", "FAIL"]
FindingSeverity = Literal["info", "warning", "error", "fatal"]


class MetricTarget(BaseModel):
    """Target specification for a single extracted circuit metric."""

    name: str
    node: str
    target_value: float
    unit: str = ""
    tolerance_pct: float | None = None
    min_value: float | None = None
    max_value: float | None = None


class MetricEvaluation(BaseModel):
    """Evaluation result comparing a measured metric against its target."""

    name: str
    measured: float
    unit: str = ""
    passed: bool
    error_pct: float | None = None
    detail: str = ""

    @field_validator("measured", mode="before")
    @classmethod
    def _coerce_measured(cls, v: Any) -> float:
        if v is None:
            return float("nan")
        return float(v)


class SensitivityItem(BaseModel):
    """Sensitivity of a target metric to a single component parameter."""

    designator: str
    nominal_value: str
    metric_name: str
    sensitivity_pct: float
    impact_delta: float
    net_nodes: list[str] = Field(default_factory=list)

    @field_validator("nominal_value", mode="before")
    @classmethod
    def _coerce_nominal_value(cls, v: Any) -> str:
        return "" if v is None else str(v)


class CornerResult(BaseModel):
    """Metric evaluation results for a single PVT or Monte Carlo corner."""

    corner_name: str
    params: dict[str, str | float] = Field(default_factory=dict)
    metrics: list[MetricEvaluation] = Field(default_factory=list)
    passed: bool


class SoaCheckItem(BaseModel):
    """Safe Operating Area (SOA) power/voltage derating check for one component."""

    designator: str
    footprint: str
    category: str
    measured_power_w: float | None = None
    rated_power_w: float | None = None
    derated_power_w: float | None = None
    measured_voltage_v: float | None = None
    derated_voltage_v: float | None = None
    status: SoaStatus = "PASS"
    recommendation: str = ""


class TopologyFinding(BaseModel):
    """Structural or topology-level diagnostic finding on a schematic."""

    code: str
    severity: FindingSeverity
    title: str
    affected_designators: list[str] = Field(default_factory=list)
    affected_nets: list[str] = Field(default_factory=list)
    root_cause: str
    safe_to_auto_fix: bool
    proposed_patch: str = ""
    patch_spice_lines: list[str] = Field(default_factory=list)


class EmbeddedRecommendation(BaseModel):
    """ADC front-end sampling and digital filtering recommendation for MCU firmware."""

    adc_bits: int
    adc_clock_mhz: float
    source_impedance_ohm: float
    settling_time_us: float
    recommended_sample_cycles: int
    iir_alpha: float
    moving_avg_window: int
    firmware_snippet_c: str
    notes: list[str] = Field(default_factory=list)


class OptimizationResult(BaseModel):
    """Result of closed-loop parameter optimization with standard-series snapping and SOA."""

    ok: bool
    before_metrics: list[MetricEvaluation] = Field(default_factory=list)
    after_metrics: list[MetricEvaluation] = Field(default_factory=list)
    tuned_values: dict[str, str] = Field(default_factory=dict)
    ideal_values: dict[str, float] = Field(default_factory=dict)
    standard_series: str
    soa_checks: list[SoaCheckItem] = Field(default_factory=list)
    iterations: int
    notes: list[str] = Field(default_factory=list)


class DiagnosticReportData(BaseModel):
    """Complete diagnostic, optimization, and embedded-guidance payload for reporting."""

    project_name: str
    goal_summary: str
    passed: bool
    before_metrics: list[MetricEvaluation] = Field(default_factory=list)
    after_metrics: list[MetricEvaluation] = Field(default_factory=list)
    before_waveform: dict[str, list[float]] = Field(default_factory=dict)
    after_waveform: dict[str, list[float]] = Field(default_factory=dict)
    x_name: str = "freq"
    x_values: list[float] = Field(default_factory=list)
    sensitivity: list[SensitivityItem] = Field(default_factory=list)
    corners: list[CornerResult] = Field(default_factory=list)
    soa_checks: list[SoaCheckItem] = Field(default_factory=list)
    topology_findings: list[TopologyFinding] = Field(default_factory=list)
    eco_changes: list[dict[str, Any]] = Field(default_factory=list)
    model_confidences: dict[str, str] = Field(default_factory=dict)
    convergence_summary: str = ""
    embedded: EmbeddedRecommendation | None = None
