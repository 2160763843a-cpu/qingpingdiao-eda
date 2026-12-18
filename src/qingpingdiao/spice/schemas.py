"""Pydantic v2 schemas for SPICE model resolution and ngspice simulation I/O."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ModelConfidence = Literal[
    "passive_native",
    "tier1_library",
    "tier2_behavioral_macro",
    "tier3_missing",
]

SimulationType = Literal["op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"]

StimulusKind = Literal["dc", "ac", "pulse", "pwl", "sine", "load_step"]


class ResolvedModel(BaseModel):
    """Resolved SPICE model/subcircuit definition for a single schematic component."""

    designator: str
    raw_value: str = ""
    part_type: str = ""
    spice_prefix: str = ""
    model_name: str = ""
    subckt_or_model_card: str = ""
    confidence: ModelConfidence
    assumptions: list[str] = Field(default_factory=list)
    pin_order: list[str] = Field(default_factory=list)


class ModelResolutionReport(BaseModel):
    """Aggregate report of SPICE model resolution across a schematic."""

    models: list[ResolvedModel] = Field(default_factory=list)
    missing_designators: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class StimulusSpec(BaseModel):
    """Independent voltage/current source or load-step stimulus specification."""

    name: str
    node_pos: str
    node_neg: str = "0"
    kind: StimulusKind
    params: dict[str, float | str] = Field(default_factory=dict)


class SimulationRequest(BaseModel):
    """Parameters governing a single ngspice simulation run."""

    sim_type: SimulationType
    stimuli: list[StimulusSpec] = Field(default_factory=list)
    probe_nodes: list[str] = Field(default_factory=list)
    tran_step: str = "1u"
    tran_stop: str = "5m"
    ac_points_per_dec: int = 100
    ac_fstart: float = 10.0
    ac_fstop: float = 1e6
    temperatures: list[float] = Field(default_factory=lambda: [25.0])
    mc_runs: int = 20
    mc_tolerance: float = 0.05
    mc_seed: int = 42
    timeout_s: int = 30
    include_parasitics: bool = True
    use_cache: bool = True


class ConvergenceAttempt(BaseModel):
    """Record of one convergence-ladder attempt executed by the ngspice runner."""

    stage: int
    strategy: str
    options: list[str] = Field(default_factory=list)
    succeeded: bool
    error_summary: str = ""


class BranchStress(BaseModel):
    """Electrical stress metrics computed for a component during simulation."""

    designator: str
    peak_voltage_v: float | None = None
    rms_current_a: float | None = None
    power_w: float | None = None


class SimulationResult(BaseModel):
    """Structured output returned by the ngspice simulation runner."""

    ok: bool
    sim_type: SimulationType
    netlist: str = ""
    x_name: str = ""
    x_values: list[float] = Field(default_factory=list)
    waveforms: dict[str, list[float]] = Field(default_factory=dict)
    op_voltages: dict[str, float] = Field(default_factory=dict)
    branch_stresses: list[BranchStress] = Field(default_factory=list)
    convergence_attempts: list[ConvergenceAttempt] = Field(default_factory=list)
    corners: dict[str, dict[str, list[float]]] = Field(default_factory=dict)
    skipped_unparsed: list[str] = Field(default_factory=list)
    raw_stdout: str = ""
    error: str | None = None
    cache_hit: bool = False
