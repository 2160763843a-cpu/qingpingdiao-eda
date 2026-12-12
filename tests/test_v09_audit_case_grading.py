"""Unit tests for v0.9.0 read-only audit case grading in orchestrator and benchmark harness."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from qingpingdiao.agent import orchestrator as orch_mod
from qingpingdiao.agent.benchmark import _invoke_orchestrator
from qingpingdiao.agent.orchestrator import AgentOrchestrator, _compute_passed
from qingpingdiao.agent.schemas import AgentRunResult, BenchmarkCase, ProviderConfig


def _make_provider() -> ProviderConfig:
    return ProviderConfig(
        name="mock-openai",
        model="mock-model",
        base_url="https://api.example.invalid/v1",
        api_key_env="MOCK_API_KEY",
        protocol="openai",
        max_turns=6,
    )


def _openai_tool_call_response(call_id: str, name: str, args: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args),
                                },
                            }
                        ],
                    }
                }
            ]
        },
    )


def _openai_final_response(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": text,
                    }
                }
            ]
        },
    )


def test_compute_passed_audit_case_pass_with_audit_board() -> None:
    evidence = [
        ("inspect_eprj3", {"components": [], "nets": {}}),
        ("audit_board", {"ok": True, "modules": []}),
    ]
    assert _compute_passed(evidence, is_audit_case=True, final_answer="Audit complete.") is True


def test_compute_passed_audit_case_pass_with_analyze_multidomain() -> None:
    evidence = [
        ("analyze_multidomain", {"ok": True, "rail_net": "+3V3"}),
    ]
    assert _compute_passed(evidence, is_audit_case=True, final_answer="Thermal & PDN OK.") is True


@pytest.mark.parametrize(
    "mutating_tool",
    ["apply_eco_and_verify", "apply_topology_patch_and_verify"],
)
def test_compute_passed_audit_case_fail_when_mutating_tool_invoked(mutating_tool: str) -> None:
    evidence = [
        ("audit_board", {"ok": True, "modules": []}),
        (mutating_tool, {"verified": True, "refused": False}),
    ]
    assert _compute_passed(evidence, is_audit_case=True, final_answer="Modified board.") is False


def test_compute_passed_audit_case_fail_when_no_audit_tool_called() -> None:
    evidence = [
        ("inspect_eprj3", {"components": [], "nets": {}}),
        ("diagnose_root_cause", {"ok": True, "metrics": [{"name": "cutoff_hz", "passed": True}]}),
    ]
    assert _compute_passed(evidence, is_audit_case=True, final_answer="Only inspected.") is False


def test_compute_passed_audit_case_fail_on_failed_audit_or_empty_answer() -> None:
    failed_audit = [("audit_board", {"ok": False, "error": "ngspice failed"})]
    assert _compute_passed(failed_audit, is_audit_case=True, final_answer="Error occurred.") is False

    ok_audit = [("audit_board", {"ok": True, "modules": []})]
    assert _compute_passed(ok_audit, is_audit_case=True, final_answer="   ") is False


def test_orchestrator_run_audit_case_pass_readonly(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_execute_tool(name: str, args: dict[str, Any], *, max_chars: int = 6000):  # type: ignore[no-untyped-def]
        payload = {"ok": True, "tool": name, "modules": [{"name": "LDO_3V3"}]}
        return payload, json.dumps(payload)

    monkeypatch.setattr(orch_mod, "execute_tool", fake_execute_tool)

    step = {"n": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        step["n"] += 1
        if step["n"] == 1:
            return _openai_tool_call_response("c1", "audit_board", {"path": "board.epro2"})
        return _openai_final_response("Read-only full-board audit completed with 1 module.")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        orch = AgentOrchestrator(_make_provider(), api_key="test-key", http_client=client)
        res = orch.run("board.epro2", "Run read-only board audit", is_audit_case=True)

    assert res.ok is True
    assert res.passed is True
    assert res.eco_applied is False
    assert [tc.tool_name for tc in res.tool_calls] == ["audit_board"]


def test_orchestrator_run_audit_case_fail_when_mutating_tool_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_execute_tool(name: str, args: dict[str, Any], *, max_chars: int = 6000):  # type: ignore[no-untyped-def]
        if name == "apply_eco_and_verify":
            payload = {"verified": True, "eco_report": {"success": True}, "metrics": []}
        else:
            payload = {"ok": True, "tool": name}
        return payload, json.dumps(payload)

    monkeypatch.setattr(orch_mod, "execute_tool", fake_execute_tool)

    step = {"n": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        step["n"] += 1
        if step["n"] == 1:
            return _openai_tool_call_response("c1", "audit_board", {"path": "board.epro2"})
        if step["n"] == 2:
            return _openai_tool_call_response(
                "c2",
                "apply_eco_and_verify",
                {"path": "board.epro2", "updates": {"R1": "10k"}},
            )
        return _openai_final_response("Applied ECO during audit.")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        orch = AgentOrchestrator(_make_provider(), api_key="test-key", http_client=client)
        res = orch.run("board.epro2", "Run read-only board audit", is_audit_case=True)

    assert res.ok is True
    assert res.passed is False
    assert res.eco_applied is True


def test_orchestrator_run_audit_case_fail_when_no_audit_tool_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_execute_tool(name: str, args: dict[str, Any], *, max_chars: int = 6000):  # type: ignore[no-untyped-def]
        payload = {"components": [], "nets": {}}
        return payload, json.dumps(payload)

    monkeypatch.setattr(orch_mod, "execute_tool", fake_execute_tool)

    step = {"n": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        step["n"] += 1
        if step["n"] == 1:
            return _openai_tool_call_response("c1", "inspect_eprj3", {"path": "board.epro2"})
        return _openai_final_response("Inspected schematic without running audit.")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        orch = AgentOrchestrator(_make_provider(), api_key="test-key", http_client=client)
        res = orch.run("board.epro2", "Run read-only board audit", is_audit_case=True)

    assert res.ok is True
    assert res.passed is False


def test_benchmark_case_schema_and_invoke_orchestrator_forwards_is_audit_case(
    tmp_path: Path,
) -> None:
    default_case = BenchmarkCase(
        case_id="c0",
        name="Default",
        project_path="proj.eprj3",
        goal="Tune filter",
    )
    assert default_case.is_audit_case is False

    audit_case = BenchmarkCase(
        case_id="c_audit",
        name="Read-only Audit",
        project_path="proj.epro2",
        goal="Audit board without modifying files",
        is_audit_case=True,
    )
    assert audit_case.is_audit_case is True

    captured: dict[str, Any] = {}

    class DummyOrchestrator:
        def run(
            self,
            project_path: str,
            goal: str,
            *,
            report_output_path: str | None = None,
            is_audit_case: bool = False,
        ) -> AgentRunResult:
            captured["project_path"] = project_path
            captured["goal"] = goal
            captured["report_output_path"] = report_output_path
            captured["is_audit_case"] = is_audit_case
            return AgentRunResult(
                ok=True,
                provider="dummy",
                model="dummy-1",
                project_path=project_path,
                goal=goal,
                final_answer="Audit done",
                passed=True,
                turns=2,
            )

    res = _invoke_orchestrator(
        orchestrator=DummyOrchestrator(),
        sandbox_target=tmp_path / "proj.epro2",
        case=audit_case,
        report_path=tmp_path / "report.html",
    )
    assert res.passed is True
    assert captured["is_audit_case"] is True
