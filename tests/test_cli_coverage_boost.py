"""CLI coverage tests for workflow_cmds.py (tune/run/bench) and multidomain_cmds.py."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qingpingdiao.agent.orchestrator import AgentRunResult, ToolCallRecord
from qingpingdiao.cli import app
from qingpingdiao.cli import workflow_cmds as wf_mod

ROOT = Path(__file__).resolve().parent.parent
CASE1 = ROOT / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
CASE2_DIR = ROOT / "benchmarks" / "case2_opamp_filter"
CASE5 = ROOT / "benchmarks" / "case5_power_amp_adc" / "case5_power_amp_adc.eprj3"
MODELS_EXAMPLE = ROOT / "benchmarks" / "models.example.yaml"
CASES_YAML = ROOT / "benchmarks" / "cases.yaml"


def test_cli_tune_error_branches_and_apply_report(tmp_path: Path) -> None:
    runner = CliRunner()

    # Missing file
    res_missing = runner.invoke(app, ["tune", str(tmp_path / "nope.eprj3")])
    assert res_missing.exit_code == 1

    # Invalid E-series
    res_bad_series = runner.invoke(app, ["tune", str(CASE1), "--series", "E48"])
    assert res_bad_series.exit_code == 1

    # Full tune + --apply + --report on sandbox copy of case2
    case2_copy = tmp_path / "case2_copy"
    shutil.copytree(CASE2_DIR, case2_copy)
    eprj3 = case2_copy / "case2_opamp_filter.eprj3"
    report_html = tmp_path / "tune_report.html"

    res_ok = runner.invoke(
        app,
        [
            "tune",
            str(eprj3),
            "--target-fc",
            "1000",
            "--tunable",
            "R1",
            "--series",
            "E24",
            "--apply",
            "--report",
            str(report_html),
        ],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert "ECO 回写完成" in res_ok.output
    assert report_html.is_file()
    assert report_html.stat().st_size > 10_000


def test_cli_run_validation_and_mocked_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = CliRunner()

    # 1) Missing project path
    r1 = runner.invoke(app, ["run", str(tmp_path / "missing.eprj3"), "--goal", "test"])
    assert r1.exit_code == 1

    # 2) Neither --models nor inline credentials provided
    r2 = runner.invoke(app, ["run", str(CASE1), "--goal", "test"])
    assert r2.exit_code == 1

    # 3) Bad --models file
    r3 = runner.invoke(app, ["run", str(CASE1), "--goal", "test", "--models", str(tmp_path / "bad.yaml")])
    assert r3.exit_code == 1

    # 4) Provider not found in models YAML
    r4 = runner.invoke(
        app,
        ["run", str(CASE1), "--goal", "test", "--models", str(MODELS_EXAMPLE), "--provider", "no_such_vendor"],
    )
    assert r4.exit_code == 1

    # 5) Invalid --protocol
    r5 = runner.invoke(
        app,
        [
            "run",
            str(CASE1),
            "--goal",
            "test",
            "--model",
            "demo-model",
            "--base-url",
            "https://example.invalid/v1",
            "--api-key-env",
            "DEMO_KEY",
            "--protocol",
            "grpc",
        ],
    )
    assert r5.exit_code == 1

    # 6) Mocked PASS run with ECO apply_eco_and_verify + final_answer
    saved_ecos: list[dict[str, object]] = []
    monkeypatch.setattr(wf_mod, "_save_verified_eco_best_effort", lambda **kw: saved_ecos.append(kw))

    def _fake_pass_run(
        self: object,
        *,
        project_path: str,
        goal: str,
        report_output_path: str | None = None,
    ) -> AgentRunResult:
        return AgentRunResult(
            ok=True,
            provider="openai",
            model="gpt-mock",
            project_path=project_path,
            goal=goal,
            passed=True,
            turns=2,
            duration_s=1.23,
            eco_applied=True,
            report_path=report_output_path or "",
            final_answer="已完成闭环验证，**PASS**。",
            tool_calls=[
                ToolCallRecord(
                    step=1,
                    tool_name="apply_eco_and_verify",
                    arguments={"updates": {"R1": "620"}},
                    ok=True,
                    duration_ms=42.5,
                    result_summary="ECO verified PASS",
                )
            ],
        )

    monkeypatch.setattr(wf_mod.AgentOrchestrator, "run", _fake_pass_run)
    r_pass = runner.invoke(
        app,
        [
            "run",
            str(CASE1),
            "--goal",
            "调优 VOUT 至 2.0V",
            "--models",
            str(MODELS_EXAMPLE),
            "--provider",
            "openai",
            "--model",
            "gpt-mock",
            "--base-url",
            "https://example.invalid/v1",
            "--api-key-env",
            "DEMO_KEY",
            "--protocol",
            "openai",
            "--report",
            str(tmp_path / "agent.html"),
        ],
    )
    assert r_pass.exit_code == 0, r_pass.output
    assert "apply_eco_and_verify" in r_pass.output
    assert len(saved_ecos) == 1

    # 7) Mocked FAIL run with inline anthropic config -> exit code 1
    def _fake_fail_run(
        self: object,
        *,
        project_path: str,
        goal: str,
        report_output_path: str | None = None,
    ) -> AgentRunResult:
        return AgentRunResult(
            ok=False,
            provider="anthropic",
            model="claude-mock",
            project_path=project_path,
            goal=goal,
            final_answer="",
            passed=False,
            turns=1,
            duration_s=0.5,
            eco_applied=False,
            error="Simulated failure",
            tool_calls=[
                ToolCallRecord(
                    step=1,
                    tool_name="inspect_eprj3",
                    arguments={},
                    ok=False,
                    duration_ms=10.0,
                    result_summary="failed",
                )
            ],
        )

    monkeypatch.setattr(wf_mod.AgentOrchestrator, "run", _fake_fail_run)
    r_fail = runner.invoke(
        app,
        [
            "run",
            str(CASE1),
            "--goal",
            "test fail",
            "--provider",
            "anthropic",
            "--model",
            "claude-mock",
            "--base-url",
            "https://example.invalid/v1",
            "--api-key-env",
            "DEMO_KEY",
            "--protocol",
            "anthropic",
        ],
    )
    assert r_fail.exit_code == 1
    assert "Simulated failure" in r_fail.output


def test_cli_bench_dry_run_and_error_branches(tmp_path: Path) -> None:
    runner = CliRunner()

    # Bad YAML path
    r_bad = runner.invoke(
        app,
        ["bench", "--models", str(tmp_path / "missing.yaml"), "--cases", str(CASES_YAML)],
    )
    assert r_bad.exit_code == 1

    # YAML with zero enabled providers and no --dry-run
    disabled_yaml = tmp_path / "disabled.yaml"
    disabled_yaml.write_text(
        "providers:\n"
        "  - name: demo\n"
        "    model: demo-m\n"
        "    base_url: https://example.invalid/v1\n"
        "    api_key_env: DEMO_KEY\n"
        "    enabled: false\n",
        encoding="utf-8",
    )
    r_none = runner.invoke(
        app,
        ["bench", "--models", str(disabled_yaml), "--cases", str(CASES_YAML), "--out", str(tmp_path / "out_none")],
    )
    assert r_none.exit_code == 1

    # Valid --dry-run
    out_dir = tmp_path / "bench_dry"
    r_dry = runner.invoke(
        app,
        ["bench", "--models", str(MODELS_EXAMPLE), "--cases", str(CASES_YAML), "--out", str(out_dir), "--dry-run"],
    )
    assert r_dry.exit_code == 0, r_dry.output
    assert (out_dir / "SUMMARY.md").is_file()


def test_cli_post_layout_and_multidomain_full_branches(tmp_path: Path) -> None:
    runner = CliRunner()

    # 1) post-layout error branches
    assert runner.invoke(app, ["post-layout", str(tmp_path / "nope.eprj3")]).exit_code == 1
    # case1 has no PCB file -> exit 1
    assert runner.invoke(app, ["post-layout", str(CASE1)]).exit_code == 1

    # 2) post-layout fast E2E on case5 (--mc-runs 5)
    pl_html = tmp_path / "case5_pl.html"
    r_pl = runner.invoke(app, ["post-layout", str(CASE5), "--mc-runs", "5", "--out", str(pl_html)])
    assert r_pl.exit_code == 0, r_pl.output
    assert pl_html.is_file()
    assert "Post-Layout & Yield" in r_pl.output

    # 3) multidomain missing path
    assert runner.invoke(app, ["multidomain", str(tmp_path / "nope.eprj3")]).exit_code == 1

    # 4) multidomain auto multi-rail + HTML + JSON
    md_html = tmp_path / "md_multi.html"
    md_json = tmp_path / "md_multi.json"
    r_multi = runner.invoke(
        app,
        ["multidomain", str(CASE1), "--ambient-c", "85", "--html", str(md_html), "--json", str(md_json)],
    )
    assert r_multi.exit_code == 0, r_multi.output
    assert md_html.is_file()
    assert md_json.is_file()
    parsed = json.loads(md_json.read_text(encoding="utf-8"))
    assert parsed["ok"] is True

    # 5) multidomain explicit single --rail + HTML + JSON
    single_html = tmp_path / "md_single.html"
    single_json = tmp_path / "md_single.json"
    r_single = runner.invoke(
        app,
        [
            "multidomain",
            str(CASE1),
            "--rail",
            "VIN",
            "--target-z",
            "1.0",
            "--html",
            str(single_html),
            "--json",
            str(single_json),
        ],
    )
    assert r_single.exit_code == 0, r_single.output
    assert single_html.is_file()
    assert single_json.is_file()
