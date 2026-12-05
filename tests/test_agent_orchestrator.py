"""Tests for model-agnostic agent schemas, tool registry, and OpenAI/Anthropic orchestrator."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx

from qingpingdiao.agent.orchestrator import AgentOrchestrator
from qingpingdiao.agent.schemas import ProviderConfig
from qingpingdiao.agent.tool_registry import (
    TOOL_DISPATCH,
    execute_tool,
    get_anthropic_tools,
    get_openai_tools,
    truncate_tool_result,
)
from qingpingdiao.eda import parse_eprj3_project

REPO_ROOT = Path(__file__).resolve().parents[1]
RC_DEMO_DIR = REPO_ROOT / "samples" / "rc_filter_demo"

EXPECTED_TOOLS = {
    "check_environment",
    "inspect_eprj3",
    "resolve_spice_models",
    "run_circuit_simulation",
    "diagnose_root_cause",
    "optimize_circuit",
    "apply_eco_and_verify",
    "apply_topology_patch_and_verify",
    "generate_diagnostic_report",
}


def test_tool_schema_generation_openai_and_anthropic() -> None:
    openai_tools = get_openai_tools()
    anthropic_tools = get_anthropic_tools()

    assert len(openai_tools) == 9
    assert len(anthropic_tools) == 9
    assert set(TOOL_DISPATCH.keys()) == EXPECTED_TOOLS

    openai_names = set()
    for tool in openai_tools:
        assert tool["type"] == "function"
        fn = tool["function"]
        openai_names.add(fn["name"])
        assert isinstance(fn["description"], str) and len(fn["description"]) > 10
        assert fn["parameters"]["type"] == "object"
        assert "properties" in fn["parameters"]
    assert openai_names == EXPECTED_TOOLS

    anthropic_names = set()
    for tool in anthropic_tools:
        anthropic_names.add(tool["name"])
        assert isinstance(tool["description"], str) and len(tool["description"]) > 10
        assert tool["input_schema"]["type"] == "object"
        assert "properties" in tool["input_schema"]
    assert anthropic_names == EXPECTED_TOOLS


def test_waveform_truncation_guard_preserves_findings_and_metrics() -> None:
    huge_payload: dict[str, Any] = {
        "ok": True,
        "x_values": [float(i) for i in range(10_000)],
        "waveforms": {
            "v(vout)_mag_db": [-0.01 * i for i in range(10_000)],
            "v(vout)_phase_deg": [-0.009 * i for i in range(10_000)],
        },
        "raw_stdout": "ngspice log line\n" * 1000,
        "metrics": [
            {
                "name": "cutoff_hz",
                "measured": 994.7,
                "unit": "Hz",
                "passed": True,
            }
        ],
        "topology_findings": [
            {
                "code": "RC_OK",
                "severity": "info",
                "title": "Healthy RC network",
            }
        ],
        "eco_report": {"success": True, "changes": [{"designator": "R1", "new": "1.6k"}]},
    }

    truncated = truncate_tool_result(huge_payload, max_chars=2000)
    assert len(truncated) <= 2000

    parsed = json.loads(truncated)
    assert parsed["ok"] is True
    assert parsed["metrics"][0]["name"] == "cutoff_hz"
    assert parsed["topology_findings"][0]["code"] == "RC_OK"
    assert parsed["eco_report"]["success"] is True
    assert isinstance(parsed["x_values"], (dict, str))


def test_execute_tool_handles_unknown_and_exceptions() -> None:
    raw_unknown, text_unknown = execute_tool("nonexistent_tool", {})
    assert raw_unknown["ok"] is False
    assert "Unknown tool" in raw_unknown["error"]
    assert json.loads(text_unknown)["ok"] is False

    raw_err, text_err = execute_tool("inspect_eprj3", {"path": "Z:/definitely/missing/file.eprj3"})
    assert raw_err["ok"] is False
    assert "error" in raw_err
    assert json.loads(text_err)["ok"] is False


def test_openai_end_to_end_rc_filter_demo_real_tools(tmp_path: Path) -> None:
    project_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(RC_DEMO_DIR, project_copy)
    report_file = tmp_path / "rc_diagnostic_report.html"

    target_spec = [
        {
            "name": "cutoff_hz",
            "node": "VOUT",
            "target_value": 1000.0,
            "unit": "Hz",
            "tolerance_pct": 5.0,
        }
    ]

    turn_state = {"call": 0}
    captured_tuned: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        body = json.loads(request.content.decode("utf-8"))
        messages = body["messages"]
        turn_state["call"] += 1
        step = turn_state["call"]

        if step == 1:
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
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "inspect_eprj3",
                                            "arguments": json.dumps({"path": str(project_copy)}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        if step == 2:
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
                                        "id": "call_2",
                                        "type": "function",
                                        "function": {
                                            "name": "diagnose_root_cause",
                                            "arguments": json.dumps(
                                                {
                                                    "path": str(project_copy),
                                                    "targets": target_spec,
                                                    "sim_type": "ac",
                                                }
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        if step == 3:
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
                                        "id": "call_3",
                                        "type": "function",
                                        "function": {
                                            "name": "optimize_circuit",
                                            "arguments": json.dumps(
                                                {
                                                    "path": str(project_copy),
                                                    "targets": target_spec,
                                                    "tunable_designators": ["R1"],
                                                    "sim_type": "ac",
                                                    "series": "E24",
                                                }
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        if step == 4:
            # Read real tuned_values returned by optimize_circuit from the last tool message
            opt_payload = json.loads(messages[-1]["content"])
            captured_tuned.update(opt_payload["tuned_values"])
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
                                        "id": "call_4",
                                        "type": "function",
                                        "function": {
                                            "name": "apply_eco_and_verify",
                                            "arguments": json.dumps(
                                                {
                                                    "path": str(project_copy),
                                                    "updates": captured_tuned,
                                                    "targets": target_spec,
                                                    "sim_type": "ac",
                                                    "backup": True,
                                                }
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        if step == 5:
            eco_payload = json.loads(messages[-1]["content"])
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
                                        "id": "call_5",
                                        "type": "function",
                                        "function": {
                                            "name": "generate_diagnostic_report",
                                            "arguments": json.dumps(
                                                {
                                                    "output_path": str(report_file),
                                                    "report_data": {
                                                        "project_name": "rc_filter_demo",
                                                        "goal_summary": "Tune RC cutoff to 1kHz",
                                                        "passed": bool(eco_payload.get("verified")),
                                                        "after_metrics": eco_payload.get(
                                                            "metrics", []
                                                        ),
                                                        "eco_changes": [
                                                            {
                                                                "designator": "R1",
                                                                "old_value": "10k",
                                                                "new_value": captured_tuned.get(
                                                                    "R1", "1.6k"
                                                                ),
                                                            }
                                                        ],
                                                    },
                                                }
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": (
                                f"Tuned R1 to {captured_tuned.get('R1')}, verified ~1kHz cutoff "
                                "with ngspice, updated P1.esch2, and generated HTML report."
                            ),
                        }
                    }
                ]
            },
        )

    provider = ProviderConfig(
        name="mock-openai",
        model="gpt-4o-mini",
        base_url="https://api.mock.local/v1",
        api_key_env="MOCK_OPENAI_KEY",
        protocol="openai",
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        orchestrator = AgentOrchestrator(provider, api_key="sk-mock-key", http_client=client)
        result = orchestrator.run(
            str(project_copy),
            "Tune RC low-pass filter cutoff frequency at VOUT to 1kHz (±5%).",
            report_output_path=str(report_file),
        )

    assert result.ok is True
    assert result.passed is True
    assert result.eco_applied is True
    assert result.turns == 6
    assert len(result.tool_calls) == 5
    assert captured_tuned.get("R1") == "1.6k"

    # Verify .esch2 on disk was updated to 1.6k
    reloaded = parse_eprj3_project(project_copy)
    r1 = next(c for c in reloaded.components if c.designator == "R1")
    assert r1.value == "1.6k"
    esch2_text = (project_copy / "sch" / "Schematic1" / "P1.esch2").read_text(encoding="utf-8")
    assert "1.6k" in esch2_text

    # Verify HTML report was generated
    assert result.report_path is not None
    assert report_file.exists()
    assert report_file.stat().st_size > 200


def test_anthropic_messages_tool_use_loop(tmp_path: Path) -> None:
    project_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(RC_DEMO_DIR, project_copy)

    turn_state = {"call": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/messages"
        assert request.headers.get("x-api-key") == "sk-ant-mock-12345"
        assert request.headers.get("anthropic-version") == "2023-06-01"
        body = json.loads(request.content.decode("utf-8"))
        assert "system" in body
        assert len(body["tools"]) == 9

        turn_state["call"] += 1
        step = turn_state["call"]

        if step == 1:
            return httpx.Response(
                200,
                json={
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [
                        {"type": "text", "text": "Inspecting schematic first."},
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "inspect_eprj3",
                            "input": {"path": str(project_copy)},
                        },
                    ],
                },
            )

        if step == 2:
            # Verify tool_result block came back in user message
            last_msg = body["messages"][-1]
            assert last_msg["role"] == "user"
            assert last_msg["content"][0]["type"] == "tool_result"
            assert last_msg["content"][0]["tool_use_id"] == "toolu_1"

            return httpx.Response(
                200,
                json={
                    "id": "msg_2",
                    "type": "message",
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_2",
                            "name": "apply_eco_and_verify",
                            "input": {
                                "path": str(project_copy),
                                "updates": {"R1": "1.6k"},
                                "targets": [
                                    {
                                        "name": "cutoff_hz",
                                        "node": "VOUT",
                                        "target_value": 1000.0,
                                        "unit": "Hz",
                                        "tolerance_pct": 5.0,
                                    }
                                ],
                                "sim_type": "ac",
                            },
                        }
                    ],
                },
            )

        return httpx.Response(
            200,
            json={
                "id": "msg_3",
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "content": [
                    {
                        "type": "text",
                        "text": "ECO applied via Anthropic tool-use loop and verified at 1kHz.",
                    }
                ],
            },
        )

    provider = ProviderConfig(
        name="mock-anthropic",
        model="claude-3-5-sonnet-latest",
        base_url="https://api.anthropic.mock",
        api_key_env="ANTHROPIC_API_KEY",
        protocol="anthropic",
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        orchestrator = AgentOrchestrator(
            provider,
            api_key="sk-ant-mock-12345",
            http_client=client,
        )
        result = orchestrator.run(str(project_copy), "Tune R1 for 1kHz cutoff.")

    assert result.ok is True
    assert result.passed is True
    assert result.eco_applied is True
    assert result.turns == 3
    assert len(result.tool_calls) == 2
    assert "Anthropic" in result.final_answer


def test_malformed_json_argument_recovery() -> None:
    turn_state = {"call": 0}
    saw_recovery_feedback = {"flag": False}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        messages = body["messages"]
        turn_state["call"] += 1
        step = turn_state["call"]

        if step == 1:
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
                                        "id": "call_bad",
                                        "type": "function",
                                        "function": {
                                            "name": "check_environment",
                                            "arguments": "{not valid json",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        if step == 2:
            tool_msg = messages[-1]
            assert tool_msg["role"] == "tool"
            err_obj = json.loads(tool_msg["content"])
            assert err_obj["ok"] is False
            assert "Malformed tool arguments" in err_obj["error"]
            saw_recovery_feedback["flag"] = True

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
                                        "id": "call_good",
                                        "type": "function",
                                        "function": {
                                            "name": "check_environment",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Recovered after malformed JSON and checked environment.",
                        }
                    }
                ]
            },
        )

    provider = ProviderConfig(
        name="mock-openai",
        model="small-model",
        base_url="https://api.mock.local/v1",
        api_key_env="MOCK_KEY",
        protocol="openai",
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        orchestrator = AgentOrchestrator(provider, api_key="sk-test-recovery", http_client=client)
        result = orchestrator.run("dummy.eprj3", "Check environment")

    assert saw_recovery_feedback["flag"] is True
    assert result.ok is True
    assert result.turns == 3
    assert len(result.tool_calls) == 2
    assert result.tool_calls[0].ok is False
    assert "Malformed" in result.tool_calls[0].result_summary
    assert result.tool_calls[1].ok is True


def test_api_key_redaction_in_errors_and_answers() -> None:
    secret_key = "sk-ultra-secret-value-9988776655"

    def error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=f"Unauthorized: invalid Authorization: Bearer {secret_key}",
        )

    provider = ProviderConfig(
        name="mock-openai",
        model="gpt-4o-mini",
        base_url="https://api.mock.local/v1",
        api_key_env="MOCK_SECRET_KEY",
        protocol="openai",
    )

    with httpx.Client(transport=httpx.MockTransport(error_handler)) as client:
        orchestrator = AgentOrchestrator(provider, api_key=secret_key, http_client=client)
        err_result = orchestrator.run("dummy.eprj3", "Test redaction on HTTP error")

    assert err_result.ok is False
    assert err_result.passed is False
    assert err_result.error is not None
    assert secret_key not in err_result.error
    assert secret_key not in err_result.model_dump_json()
    assert "[REDACTED]" in err_result.error

    def echo_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": f"Debug echo of key: {secret_key}",
                        }
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(echo_handler)) as client:
        orchestrator = AgentOrchestrator(provider, api_key=secret_key, http_client=client)
        ok_result = orchestrator.run("dummy.eprj3", "Test redaction on assistant text")

    assert ok_result.ok is True
    assert secret_key not in ok_result.final_answer
    assert secret_key not in ok_result.model_dump_json()
    assert "[REDACTED]" in ok_result.final_answer
