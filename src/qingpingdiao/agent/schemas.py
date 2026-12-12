"""Pydantic v2 schemas for the model-agnostic agent orchestrator and benchmark harness."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ProviderProtocol = Literal["openai", "anthropic"]


class ProviderConfig(BaseModel):
    """Configuration for an LLM provider endpoint (OpenAI-compatible or Anthropic)."""

    name: str
    model: str
    base_url: str
    api_key_env: str
    protocol: ProviderProtocol = "openai"
    enabled: bool = True
    temperature: float = 0.1
    max_turns: int = 16
    timeout_seconds: int = 180
    extra_headers: dict[str, str] = Field(default_factory=dict)


class ToolCallRecord(BaseModel):
    """Structured record of a single tool invocation during an agent run."""

    step: int
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result_summary: str
    ok: bool
    duration_ms: float


class AgentRunResult(BaseModel):
    """End-to-end outcome of running the agent orchestrator on a circuit project."""

    ok: bool
    provider: str
    model: str
    project_path: str
    goal: str
    final_answer: str
    passed: bool
    turns: int
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    report_path: str | None = None
    eco_applied: bool = False
    error: str | None = None
    duration_s: float = 0.0


class BenchmarkCase(BaseModel):
    """Single benchmark scenario definition for evaluating providers."""

    case_id: str
    name: str
    project_path: str
    goal: str
    expected_metrics: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tunable_designators: list[str] = Field(default_factory=list)
    sim_type: str = "ac"
    stimuli: list[dict[str, Any]] = Field(default_factory=list)
    is_fault_case: bool = False
    is_audit_case: bool = False


class BenchmarkMatrixRow(BaseModel):
    """One provider x case cell in the benchmark matrix."""

    provider: str
    model: str
    case_id: str
    passed: bool
    turns: int
    tool_calls: int
    duration_s: float
    error: str | None = None
    evidence_dir: str = ""


class BenchmarkSummary(BaseModel):
    """Aggregated summary of a multi-provider benchmark run."""

    run_id: str
    timestamp: str
    code_version: str
    total_providers: int
    passed_providers: int
    rows: list[BenchmarkMatrixRow] = Field(default_factory=list)
    markdown_table: str = ""
