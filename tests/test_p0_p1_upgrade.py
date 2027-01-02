"""End-to-end verification tests for P0 & P1 upgrades:
1. P1-3: 19-tool Agent Orchestrator brain, MCU closed-loop & specialized pass criteria.
2. P1-4: Official JLCEDA Pro DRC / CLI verification stamp in `project_diff` & `qpd diff --official-drc`.
3. P0-1: `/api/mcu-control` & `/api/ai-tune` zero-terminal JLCEDA `.eext` workflows.
4. P0-2: Interactive report <-> JLCEDA canvas `/api/cross-probe` queue & `.eext` bundle checks.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from qingpingdiao.agent.orchestrator import (
    DEFAULT_SYSTEM_PROMPT,
    AgentOrchestrator,
    _compute_passed,
    _is_tool_call_ok,
    _summarize_tool_output,
)
from qingpingdiao.agent.schemas import ProviderConfig
from qingpingdiao.analysis.project_diff import (
    OfficialDrcStamp,
    _count_drc_violations,
    diff_projects,
    verify_project_with_official_cli,
)
from qingpingdiao.cli import app
from qingpingdiao.eda.ext_server import create_ext_server
from qingpingdiao.spice.runner import NgspiceRunner

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_RC = REPO_ROOT / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"
CASE6_BUCK = REPO_ROOT / "benchmarks" / "case6_buck_pdn_4layer"
EXT_DIR = REPO_ROOT / "extensions" / "jlceda-qingpingdiao"


def _req_json(
    port: int,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        headers: dict[str, str] = {"Host": f"127.0.0.1:{port}"}
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. P1-3: 19-tool Agent Orchestrator brain & MCU closed-loop Agent run
# ---------------------------------------------------------------------------


def test_orchestrator_prompt_summaries_and_pass_criteria_cover_19_tools() -> None:
    for expected in (
        ".epro2",
        "audit_board",
        "analyze_multidomain",
        "analyze_loop_stability_tool",
        "simulate_mcu_pin_interface",
        "simulate_mcu_closed_loop",
    ):
        assert expected in DEFAULT_SYSTEM_PROMPT

    mcu_ok = {
        "ok": True,
        "mode": "pid",
        "status": "PASS",
        "bode": {"status": "PASS", "phase_margin_deg": 70.8},
    }
    mcu_bode_fail = {
        "ok": True,
        "mode": "pid",
        "status": "PASS",
        "bode": {"status": "FAIL", "phase_margin_deg": -20.0},
    }
    assert "PM=70.8" in _summarize_tool_output("simulate_mcu_closed_loop", mcu_ok)
    assert _is_tool_call_ok("simulate_mcu_closed_loop", mcu_ok) is True
    assert _compute_passed([("simulate_mcu_closed_loop", mcu_ok)], final_answer="整定完成") is True
    assert _compute_passed([("simulate_mcu_closed_loop", mcu_bode_fail)], final_answer="未稳定") is False

    pin_ok = {"ok": True, "mode": "adc", "status": "WARN"}
    assert "mode=adc" in _summarize_tool_output("simulate_mcu_pin_interface", pin_ok)
    assert _compute_passed([("simulate_mcu_pin_interface", pin_ok)], final_answer="ADC 采样源阻抗偏高") is True
    assert _compute_passed([("simulate_mcu_pin_interface", pin_ok)], final_answer="") is False


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
def test_agent_orchestrator_executes_real_mcu_pid_autotune_and_exports_c99(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_QPD_KEY", "sk-test-123456")
    cfg = ProviderConfig(
        name="mock_openai",
        model="gpt-test",
        base_url="https://api.example.invalid/v1",
        api_key_env="FAKE_QPD_KEY",
        protocol="openai",
    )
    out_hdr = tmp_path / "agent_pid_cfg.h"
    responses = [
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_mcu_1",
                                "type": "function",
                                "function": {
                                    "name": "simulate_mcu_closed_loop",
                                    "arguments": json.dumps(
                                        {
                                            "mode": "pid",
                                            "project_path": CASE6_BUCK.as_posix(),
                                            "auto_tune": True,
                                            "run_bode": True,
                                            "f_ctrl_hz": 20000.0,
                                            "export_header_path": out_hdr.as_posix(),
                                        }
                                    ),
                                },
                            }
                        ],
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "已完成 Buck 数字 PID 自动整定并通过 Bode 相位裕度验证，已导出 pid_cfg.h。",
                    }
                }
            ]
        },
    ]
    orch = AgentOrchestrator(cfg)
    idx = 0

    def fake_post(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal idx
        payload = responses[idx]
        idx += 1
        return SimpleNamespace(status_code=200, json=lambda: payload, text=json.dumps(payload))

    with patch.object(orch, "_post_with_retry", side_effect=fake_post):
        res = orch.run(
            project_path=CASE6_BUCK.as_posix(),
            goal="自动整定该 Buck 电路的 MCU 数字 PID 并导出 C99 头文件",
        )

    assert res.passed is True
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].tool_name == "simulate_mcu_closed_loop"
    assert res.tool_calls[0].ok is True
    assert out_hdr.is_file()
    assert "qpd_pid_step" in out_hdr.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 2. P1-4: Official JLCEDA Pro DRC / CLI verification stamp in `qpd diff`
# ---------------------------------------------------------------------------


def test_official_drc_violation_counter_and_cli_verification_stamp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ISCH_DrcError array with only 'warn' -> 0 errors, 2 warnings
    errs, warns = _count_drc_violations(
        [{"type": "warn", "rule": "ATTRMATCHCODE"}, {"type": "warn", "rule": "CHECKFLOATPIN"}]
    )
    assert (errs, warns) == (0, 2)
    errs2, warns2 = _count_drc_violations(
        [{"type": "fatalError", "rule": "OUT-OUT"}, {"type": "warn", "rule": "CHECKFLOATPIN"}]
    )
    assert (errs2, warns2) == (1, 1)

    # Absent CLI -> honest SKIPPED (never faked PASS)
    monkeypatch.setattr("qingpingdiao.eda.detector.detect_eda_cli", lambda: None)
    skipped = verify_project_with_official_cli(SAMPLE_RC)
    assert skipped.checked is False
    assert skipped.status == "SKIPPED"

    # Override stamp rendered into diff HTML report
    out_html = tmp_path / "diff_drc.html"
    stamp = OfficialDrcStamp(
        checked=True,
        status="WARN",
        source="嘉立创EDA画布原生 DRC (eda.sch_Drc.check)",
        error_count=0,
        warn_count=1,
        summary_zh="改参写回后经嘉立创EDA原生画布 DRC 实时复验通过（0 错误，1 项非致命告警）。",
    )
    rep = diff_projects(
        SAMPLE_RC,
        SAMPLE_RC,
        run_sim=False,
        official_drc_override=stamp,
        html_out=out_html,
    )
    assert rep.official_drc is not None and rep.official_drc.status == "WARN"
    html_text = out_html.read_text(encoding="utf-8")
    assert "嘉立创EDA画布原生 DRC" in html_text
    assert "官方 DRC 零错误通过" in html_text

    # CLI `qpd diff --no-sim --official-drc` runs cleanly
    cli_res = CliRunner().invoke(
        app,
        ["diff", str(SAMPLE_RC), str(SAMPLE_RC), "--no-sim", "--official-drc"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert "嘉立创官方 DRC" in cli_res.output


# ---------------------------------------------------------------------------
# 3. P0-1 & P0-2: Bridge `/api/mcu-control`, `/api/ai-tune`, `/api/cross-probe` & `.eext`
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
def test_ext_bridge_mcu_control_ai_tune_and_cross_probe_closed_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ensure deterministic zero-key local physics solver path is tested cleanly
    monkeypatch.setattr(
        "qingpingdiao.analysis.ext_workflows._discover_available_llm_provider",
        lambda *_a, **_kw: None,
    )
    report_dir = tmp_path / "ext_reports"
    server = create_ext_server(host="127.0.0.1", port=0, report_dir=report_dir)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        # 1) POST /api/mcu-control (Buck PID + Bode + C99 report)
        st_mcu, d_mcu = _req_json(
            port,
            "POST",
            "/api/mcu-control",
            {"project_path": str(CASE6_BUCK), "f_ctrl_hz": 20000},
        )
        assert st_mcu == 200, d_mcu
        assert d_mcu["ok"] is True
        assert d_mcu["status"] == "PASS"
        assert d_mcu["bode_status"] == "PASS"
        assert "qpd_pid_step" in d_mcu["c_header"]

        # Served HTML report contains injected localhost Cross-Probe script
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", d_mcu["report_url"], headers={"Host": f"127.0.0.1:{port}"})
        html_served = conn.getresponse().read().decode("utf-8")
        conn.close()
        assert 'id="qpd-local-cross-probe"' in html_served
        assert "pid_cfg.h" in html_served

        # 2) POST /api/ai-tune (zero-key natural-language goal -> saves verified ECO proposal!)
        st_ai, d_ai = _req_json(
            port,
            "POST",
            "/api/ai-tune",
            {
                "project_path": str(SAMPLE_RC),
                "goal": "将 VOUT 截止频率调优至 1000Hz",
                "active_project_name": "rc_filter_demo",
            },
        )
        assert st_ai == 200, d_ai
        assert d_ai["ok"] is True
        assert d_ai["engine_mode"] == "local_physics_solver"
        assert d_ai["verified_pass"] is True
        assert len(d_ai["changes"]) >= 1

        # Immediately query GET /api/latest-eco?project_name=rc_filter_demo (seamless canvas writeback!)
        st_eco, d_eco = _req_json(port, "GET", "/api/latest-eco?project_name=rc_filter_demo")
        assert st_eco == 200, d_eco
        assert d_eco["verified_pass"] is True
        assert d_eco["changes"][0]["designator"] == "R1"

        # 3) POST /api/cross-probe & GET /api/cross-probe/pop FIFO queue
        st_bad_cp, _ = _req_json(port, "POST", "/api/cross-probe", {})
        assert st_bad_cp == 400

        st_cp, d_cp = _req_json(
            port,
            "POST",
            "/api/cross-probe",
            {"designators": ["R65", "U10"], "nets": ["IA"]},
        )
        assert st_cp == 200 and d_cp["ok"] is True
        assert d_cp["queued"]["designators"] == ["R65", "U10"]

        st_pop1, d_pop1 = _req_json(port, "GET", "/api/cross-probe/pop")
        assert st_pop1 == 200 and d_pop1["item"]["designators"] == ["R65", "U10"]
        assert d_pop1["item"]["nets"] == ["IA"]

        st_pop2, d_pop2 = _req_json(port, "GET", "/api/cross-probe/pop")
        assert st_pop2 == 200 and d_pop2["item"] is None
    finally:
        server.shutdown()
        server.server_close()


def test_eext_manifest_and_compiled_bundle_expose_p0_features(tmp_path: Path) -> None:
    manifest = json.loads((EXT_DIR / "extension.json").read_text(encoding="utf-8"))
    sch_fns = {item["registerFn"] for item in manifest["headerMenus"]["sch"][0]["menuItems"]}
    assert {
        "runBoardAudit",
        "runMultidomainAnalysis",
        "runStabilityAnalysis",
        "runMcuControlTune",
        "runAiGoalTune",
        "applyVerifiedEco",
    } <= sch_fns

    build_py = EXT_DIR / "build_eext.py"
    spec = importlib.util.spec_from_file_location("build_eext_p0", build_py)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    out_eext = tmp_path / "jlceda-qingpingdiao-p0-check.eext"
    module.build_eext(ext_dir=EXT_DIR, output_path=out_eext)
    with zipfile.ZipFile(out_eext, "r") as zf:
        js_code = zf.read("dist/index.js").decode("utf-8")
    for sym in (
        "runMcuControlTune",
        "runAiGoalTune",
        "doCrossProbeSelect",
        "setIntervalTimer",
        "sch_Drc",
        "/api/mcu-control",
        "/api/ai-tune",
        "/api/cross-probe/pop",
    ):
        assert sym in js_code
    assert "window.open(" not in js_code
    assert "sys_Window.open(" not in js_code
