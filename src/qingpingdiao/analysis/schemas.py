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


class MonteCarloYieldReport(BaseModel):
    """Mass-production Monte Carlo tolerance distribution, Yield %, and Cpk summary."""

    metric_name: str
    node: str = ""
    unit: str = ""
    total_runs: int
    pass_count: int
    yield_pct: float
    mean: float
    std: float
    min_val: float
    max_val: float
    p5: float
    p95: float
    lsl: float | None = None
    usl: float | None = None
    cpk: float | None = None
    samples: list[float] = Field(default_factory=list)


class PostLayoutComparison(BaseModel):
    """Pre-Layout vs Post-Layout comparison driven by real .epcb2 trace/via RLC extraction."""

    pcb_file: str
    pcb_name: str = ""
    stackup_summary: str = ""
    extracted_nets: list[dict[str, Any]] = Field(default_factory=list)
    injected_nets: list[str] = Field(default_factory=list)
    pre_metrics: list[MetricEvaluation] = Field(default_factory=list)
    post_metrics: list[MetricEvaluation] = Field(default_factory=list)
    x_name: str = "time"
    x_values: list[float] = Field(default_factory=list)
    pre_waveform: dict[str, list[float]] = Field(default_factory=dict)
    post_waveform: dict[str, list[float]] = Field(default_factory=dict)
    layout_recommendations: list[str] = Field(default_factory=list)


class AdcCosimWaveform(BaseModel):
    """Co-simulation overlay comparing Analog ngspice signal, 12-bit ADC quantization, and C99 IIR filter."""

    node_name: str = "ADC_PIN"
    adc_bits: int = 12
    vref_v: float = 3.3
    iir_alpha: float = 0.15
    effective_lsb_mv: float = 0.806
    raw_ripple_vpp: float = 0.0
    filtered_ripple_vpp: float = 0.0
    ripple_reduction_pct: float = 0.0
    time_s: list[float] = Field(default_factory=list)
    analog_v: list[float] = Field(default_factory=list)
    adc_quantized_v: list[float] = Field(default_factory=list)
    firmware_filtered_v: list[float] = Field(default_factory=list)


class BomEcoItem(BaseModel):
    """LCSC SMT Basic-Library part selection & BOM revision entry for an ECO change."""

    designator: str
    old_value: str = ""
    new_value: str
    footprint: str = ""
    lcsc_part: str = ""
    mpn: str = ""
    basic_library: bool = True
    unit_price_cny: float | None = None
    rating: str = ""
    source: Literal["lceda_online", "offline_catalog"] = "offline_catalog"


class DiagnosticReportData(BaseModel):
    """Complete diagnostic, optimization, and embedded-guidance payload for reporting."""

    project_name: str
    goal_summary: str
    passed: bool
    before_metrics: list[MetricEvaluation] = Field(default_factory=list)
    after_metrics: list[MetricEvaluation] = Field(default_factory=list)
    before_waveform: dict[str, list[float]] = Field(default_factory=dict)
    after_waveform: dict[str, list[float]] = Field(default_factory=dict)
    eva_waveforms: dict[str, dict[str, list[float]]] = Field(default_factory=dict)
    x_name: str = "freq"
    x_values: list[float] = Field(default_factory=list)
    netlist_cir: str = ""
    sensitivity: list[SensitivityItem] = Field(default_factory=list)
    corners: list[CornerResult] = Field(default_factory=list)
    soa_checks: list[SoaCheckItem] = Field(default_factory=list)
    topology_findings: list[TopologyFinding] = Field(default_factory=list)
    eco_changes: list[dict[str, Any]] = Field(default_factory=list)
    model_confidences: dict[str, str] = Field(default_factory=dict)
    convergence_summary: str = ""
    embedded: EmbeddedRecommendation | None = None
    post_layout: PostLayoutComparison | None = None
    monte_carlo_before: list[MonteCarloYieldReport] = Field(default_factory=list)
    monte_carlo_after: list[MonteCarloYieldReport] = Field(default_factory=list)
    adc_cosim: AdcCosimWaveform | None = None
    bom_eco: list[BomEcoItem] = Field(default_factory=list)
    skipped_unparsed: list[str] = Field(default_factory=list)
