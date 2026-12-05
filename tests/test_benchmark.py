"""Tests for the multi-model compatibility benchmark harness."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from qingpingdiao.agent.benchmark import (
    _prepare_sandbox,
    load_benchmark_cases,
    load_provider_configs,
    run_multi_model_benchmark,
)
from qingpingdiao.agent.schemas import (
    AgentRunResult,
    BenchmarkCase,
    ProviderConfig,
    ToolCallRecord,
)
from qingpingdiao.eda import parse_eprj3_project


def _create_dummy_eprj3_fixture(root: Path, name: str = "rc_filter.eprj3") -> Path:
    proj_dir = root / name
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "project.json").write_text(
        json.dumps({"name": name, "version": "3.0"}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "sheet1.esch2").write_text("R1 10k\nC1 100n\n", encoding="utf-8")
    return proj_dir


def test_load_provider_configs_from_example_yaml() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    example_yaml = repo_root / "benchmarks" / "models.example.yaml"

    all_providers = load_provider_configs(example_yaml, only_enabled=False)
    assert len(all_providers) == 12

    for cfg in all_providers:
        assert cfg.temperature == pytest.approx(0.1)
        assert cfg.max_turns == 16
        assert cfg.timeout_seconds == 180
        assert cfg.enabled is False

    by_name = {cfg.name: cfg for cfg in all_providers}
    assert by_name["anthropic"].protocol == "anthropic"
    assert by_name["openai"].protocol == "openai"
    assert by_name["local_ollama"].model == "qwen2.5:14b"

    enabled_only = load_provider_configs(example_yaml, only_enabled=True)
    assert enabled_only == []


def test_load_provider_configs_merges_defaults_and_filters_enabled(tmp_path: Path) -> None:
    cfg_path = tmp_path / "models.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "defaults": {
                    "temperature": 0.2,
                    "max_turns": 12,
                    "timeout_seconds": 90,
                    "extra_headers": {"X-Shared": "1"},
                },
                "providers": [
                    {
                        "name": "p1",
                        "model": "m1",
                        "base_url": "https://example.com/v1",
                        "api_key_env": "P1_API_KEY",
                        "enabled": True,
                        "temperature": 0.0,
                        "extra_headers": {"X-Custom": "2"},
                    },
                    {
                        "name": "p2",
                        "model": "m2",
                        "base_url": "https://example.com/v1",
                        "api_key_env": "P2_API_KEY",
                        "enabled": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    enabled = load_provider_configs(cfg_path, only_enabled=True)
    assert len(enabled) == 1
    assert enabled[0].name == "p1"
    assert enabled[0].temperature == pytest.approx(0.0)
    assert enabled[0].max_turns == 12
    assert enabled[0].timeout_seconds == 90
    assert enabled[0].extra_headers == {"X-Shared": "1", "X-Custom": "2"}


def test_load_benchmark_cases_manifest_and_subdir_discovery(tmp_path: Path) -> None:
    # 1. Manifest file mode
    manifest_root = tmp_path / "manifest_suite"
    proj1 = _create_dummy_eprj3_fixture(manifest_root, "proj1.eprj3")
    manifest = manifest_root / "cases.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "cases": [
                    {
                        "case_id": "rc_lpf",
                        "name": "RC Lowpass Filter",
                        "project_path": "proj1.eprj3",
                        "goal": "Tune cutoff to 1kHz",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded_manifest = load_benchmark_cases(manifest)
    assert len(loaded_manifest) == 1
    assert loaded_manifest[0].case_id == "rc_lpf"
    assert Path(loaded_manifest[0].project_path) == proj1.resolve()

    # 2. Subdirectory case.yaml auto-discovery mode
    disco_root = tmp_path / "disco_suite"
    c1_dir = disco_root / "01_rc"
    c2_dir = disco_root / "02_buck"
    p_c1 = _create_dummy_eprj3_fixture(c1_dir, "proj.eprj3")
    p_c2 = _create_dummy_eprj3_fixture(c2_dir, "proj.eprj3")
    (c1_dir / "case.yaml").write_text(
        yaml.safe_dump(
            {
                "case_id": "case_rc",
                "name": "RC Case",
                "project_path": "proj.eprj3",
                "goal": "Tune R1",
            }
        ),
        encoding="utf-8",
    )
    (c2_dir / "case.yaml").write_text(
        yaml.safe_dump(
            {
                "case_id": "case_buck",
                "name": "Buck Case",
                "project_path": "proj.eprj3",
                "goal": "Fix ripple",
            }
        ),
        encoding="utf-8",
    )

    discovered = load_benchmark_cases(disco_root)
    assert [c.case_id for c in discovered] == ["case_rc", "case_buck"]
    assert Path(discovered[0].project_path) == p_c1.resolve()
    assert Path(discovered[1].project_path) == p_c2.resolve()


def test_isolated_eprj3_sandboxing(tmp_path: Path) -> None:
    fixture_dir = _create_dummy_eprj3_fixture(tmp_path / "fixtures", "demo.eprj3")
    original_sheet = (fixture_dir / "sheet1.esch2").read_text(encoding="utf-8")

    providers = [
        ProviderConfig(
            name="vendor_a",
            model="model-a",
            base_url="https://a.example/v1",
            api_key_env="VENDOR_A_KEY",
        ),
        ProviderConfig(
            name="vendor_b",
            model="model-b",
            base_url="https://b.example/v1",
            api_key_env="VENDOR_B_KEY",
        ),
    ]
    cases = [
        BenchmarkCase(
            case_id="rc_1k",
            name="RC 1kHz",
            project_path=fixture_dir.as_posix(),
            goal="Tune cutoff frequency to 1kHz",
        )
    ]

    seen_sandboxes: list[Path] = []

    class MutatingMockOrchestrator:
        def __init__(self, provider: ProviderConfig) -> None:
            self.provider = provider

        def run(self, project_path: str, goal: str) -> AgentRunResult:
            proj = Path(project_path)
            seen_sandboxes.append(proj)
            # Verify sandbox starts clean (unmutated by other providers)
            assert (proj / "sheet1.esch2").read_text(encoding="utf-8") == original_sheet
            assert not (proj / "mutated_marker.txt").exists()

            # Mutate the sandboxed project
            (proj / "sheet1.esch2").write_text(
                f"MUTATED BY {self.provider.name}\n",
                encoding="utf-8",
            )
            (proj / "mutated_marker.txt").write_text(
                self.provider.name,
                encoding="utf-8",
            )
            return AgentRunResult(
                ok=True,
                provider=self.provider.name,
                model=self.provider.model,
                project_path=proj.as_posix(),
                goal=goal,
                final_answer="mutated sandbox",
                passed=True,
                turns=2,
                eco_applied=True,
                duration_s=0.1,
            )

    out_dir = tmp_path / "out"
    summary = run_multi_model_benchmark(
        providers=providers,
        cases=cases,
        output_dir=out_dir,
        dry_run=False,
        orchestrator_factory=MutatingMockOrchestrator,
    )

    assert summary.passed_providers == 2
    assert len(seen_sandboxes) == 2
    assert seen_sandboxes[0] != seen_sandboxes[1]
    assert seen_sandboxes[0] != fixture_dir
    assert seen_sandboxes[1] != fixture_dir

    # Source fixture must remain completely untouched
    assert (fixture_dir / "sheet1.esch2").read_text(encoding="utf-8") == original_sheet
    assert not (fixture_dir / "mutated_marker.txt").exists()


def test_multi_provider_run_summary_evidence_and_zero_secret_leakage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_openai = "sk-openai-dummy-secret-918273645"
    secret_deepseek = "sk-deepseek-dummy-secret-55667788"
    secret_anthropic = "sk-ant-dummy-secret-11223344"

    monkeypatch.setenv("TEST_OPENAI_API_KEY", secret_openai)
    monkeypatch.setenv("TEST_DEEPSEEK_API_KEY", secret_deepseek)
    monkeypatch.setenv("TEST_ANTHROPIC_API_KEY", secret_anthropic)

    fixture1 = _create_dummy_eprj3_fixture(tmp_path / "fixtures", "rc_lpf.eprj3")
    fixture2 = _create_dummy_eprj3_fixture(tmp_path / "fixtures", "fault_case.eprj3")

    providers = [
        ProviderConfig(
            name="openai",
            model="gpt-4.1",
            base_url="https://api.openai.com/v1",
            api_key_env="TEST_OPENAI_API_KEY",
        ),
        ProviderConfig(
            name="deepseek",
            model="deepseek-chat",
            base_url="https://api.deepseek.com/v1",
            api_key_env="TEST_DEEPSEEK_API_KEY",
        ),
        ProviderConfig(
            name="anthropic",
            model="claude-sonnet-4-20250514",
            protocol="anthropic",
            base_url="https://api.anthropic.com",
            api_key_env="TEST_ANTHROPIC_API_KEY",
        ),
    ]
    cases = [
        BenchmarkCase(
            case_id="case_lpf",
            name="RC LPF 1kHz",
            project_path=fixture1.as_posix(),
            goal="Tune cutoff_hz to 1000Hz",
            expected_metrics={"cutoff_hz": {"target": 1000, "tolerance_pct": 5}},
        ),
        BenchmarkCase(
            case_id="case_fault",
            name="Floating Node Fault",
            project_path=fixture2.as_posix(),
            goal="Diagnose floating node fault",
            is_fault_case=True,
        ),
    ]

    class MockOrchestrator:
        def __init__(self, provider: ProviderConfig) -> None:
            self.provider = provider

        def run(self, project_path: str, goal: str, **kwargs: Any) -> AgentRunResult:
            # Provider 3 fails on the second case and tries to leak its secret in error/answer
            if self.provider.name == "anthropic" and "floating" in goal.lower():
                return AgentRunResult(
                    ok=False,
                    provider=self.provider.name,
                    model=self.provider.model,
                    project_path=project_path,
                    goal=goal,
                    final_answer=f"Failed while using key {secret_anthropic}",
                    passed=False,
                    turns=4,
                    tool_calls=[
                        ToolCallRecord(
                            step=1,
                            tool_name="inspect_schematic",
                            arguments={"note": secret_anthropic},
                            result_summary=f"err with {secret_anthropic}",
                            ok=False,
                            duration_ms=12.5,
                        )
                    ],
                    error=f"Auth header rejected for {secret_anthropic}",
                    duration_s=1.5,
                )

            return AgentRunResult(
                ok=True,
                provider=self.provider.name,
                model=self.provider.model,
                project_path=project_path,
                goal=goal,
                final_answer="All target metrics passed.",
                passed=True,
                turns=3,
                tool_calls=[
                    ToolCallRecord(
                        step=1,
                        tool_name="run_simulation",
                        arguments={"sim_type": "ac"},
                        result_summary="ok",
                        ok=True,
                        duration_ms=42.0,
                    )
                ],
                duration_s=0.8,
            )

    out_dir = tmp_path / "bench_out"
    summary = run_multi_model_benchmark(
        providers=providers,
        cases=cases,
        output_dir=out_dir,
        dry_run=False,
        orchestrator_factory=MockOrchestrator,
    )

    assert summary.total_providers == 3
    assert summary.passed_providers == 2
    assert len(summary.rows) == 6

    summary_json_path = out_dir / "summary.json"
    summary_md_path = out_dir / "SUMMARY.md"
    assert summary_json_path.is_file()
    assert summary_md_path.is_file()

    parsed_summary = json.loads(summary_json_path.read_text(encoding="utf-8"))
    assert parsed_summary["passed_providers"] == 2
    assert parsed_summary["total_providers"] == 3
    assert len(parsed_summary["rows"]) == 6

    md_text = summary_md_path.read_text(encoding="utf-8")
    assert "| Provider | Model | Case Results | Pass Rate | Avg Turns | Avg Duration | Repro Command |" in md_text
    assert "| openai | gpt-4.1 |" in md_text
    assert "| deepseek | deepseek-chat |" in md_text
    assert "| anthropic | claude-sonnet-4-20250514 |" in md_text
    assert "2/2 (100%)" in md_text
    assert "1/2 (50%)" in md_text
    assert "qpd run" in md_text

    # Verify evidence directory layout for every (provider, case)
    for prov in providers:
        for case in cases:
            ev_dir = out_dir / f"{prov.name}_{prov.model}" / case.case_id
            assert (ev_dir / "result.json").is_file()
            assert (ev_dir / "trace.json").is_file()
            assert (ev_dir / "command.txt").is_file()
            assert (ev_dir / "project").is_dir()
            cmd_txt = (ev_dir / "command.txt").read_text(encoding="utf-8")
            assert "qpd run" in cmd_txt
            assert f"--api-key-env {prov.api_key_env}" in cmd_txt

    # Security guarantee: ZERO secret leakage in any file written to disk
    all_secrets = (secret_openai, secret_deepseek, secret_anthropic)
    for written_file in out_dir.rglob("*"):
        if written_file.is_file():
            content = written_file.read_text(encoding="utf-8", errors="ignore")
            for secret in all_secrets:
                assert secret not in content, f"Secret leaked in {written_file.as_posix()}"


def test_passed_providers_counts_unique_vendor_once(tmp_path: Path) -> None:
    fixture = _create_dummy_eprj3_fixture(tmp_path / "fixtures", "rc.eprj3")
    providers = [
        ProviderConfig(
            name="openai",
            model="gpt-4.1",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
        ),
        ProviderConfig(
            name="openai",
            model="gpt-4.1-mini",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
        ),
    ]
    cases = [
        BenchmarkCase(
            case_id="c1",
            name="Case 1",
            project_path=fixture.as_posix(),
            goal="Verify circuit",
        )
    ]

    summary = run_multi_model_benchmark(
        providers=providers,
        cases=cases,
        output_dir=tmp_path / "out",
        dry_run=True,
    )
    assert summary.total_providers == 1
    assert summary.passed_providers == 1


def test_dry_run_mode_validates_without_calling_llm(tmp_path: Path) -> None:
    fixture = _create_dummy_eprj3_fixture(tmp_path / "fixtures", "rc.eprj3")
    provider = ProviderConfig(
        name="local_ollama",
        model="qwen2.5:14b",
        base_url="http://localhost:11434/v1",
        api_key_env="OLLAMA_API_KEY",
    )
    case = BenchmarkCase(
        case_id="rc_check",
        name="RC Check",
        project_path=fixture.as_posix(),
        goal="Validate RC filter",
    )

    def _forbidden_factory(_provider: ProviderConfig) -> Any:
        raise AssertionError("Orchestrator must not be called in dry_run mode")

    out_dir = tmp_path / "dry_out"
    summary = run_multi_model_benchmark(
        providers=[provider],
        cases=[case],
        output_dir=out_dir,
        dry_run=True,
        orchestrator_factory=_forbidden_factory,
    )

    assert summary.total_providers == 1
    assert summary.passed_providers == 1
    assert summary.rows[0].passed is True
    assert summary.rows[0].turns == 0

    # Colon in model name ("qwen2.5:14b") must be sanitized into a valid Windows path
    ev_dir = out_dir / "local_ollama_qwen2.5_14b" / "rc_check"
    assert (ev_dir / "result.json").is_file()
    assert (ev_dir / "trace.json").is_file()
    assert (ev_dir / "command.txt").is_file()
    assert (out_dir / "summary.json").is_file()
    assert (out_dir / "SUMMARY.md").is_file()

    # Missing fixture in dry_run fails cleanly without crashing
    missing_case = BenchmarkCase(
        case_id="missing_case",
        name="Missing Fixture",
        project_path=(tmp_path / "does_not_exist.eprj3").as_posix(),
        goal="Should fail cleanly",
    )
    missing_summary = run_multi_model_benchmark(
        providers=[provider],
        cases=[missing_case],
        output_dir=tmp_path / "dry_missing_out",
        dry_run=True,
        orchestrator_factory=_forbidden_factory,
    )
    assert missing_summary.passed_providers == 0
    assert missing_summary.rows[0].passed is False
    assert missing_summary.rows[0].error is not None


def test_prepare_sandbox_preserves_esch2_for_eprj3_file(tmp_path: Path) -> None:
    """Regression test (P0-1): copying an .eprj3 file must copy its parent tree including .esch2."""
    repo_root = Path(__file__).resolve().parents[1]
    real_eprj3 = repo_root / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
    assert real_eprj3.is_file()

    sandbox_dir = tmp_path / "sandbox_case1"
    sandbox_target = _prepare_sandbox(real_eprj3, sandbox_dir)

    assert sandbox_target == sandbox_dir / real_eprj3.name
    assert sandbox_target.is_file()
    esch2_files = list(sandbox_dir.rglob("*.esch2"))
    assert esch2_files, "Expected .esch2 schematic files to be copied into sandbox"
    assert (sandbox_dir / "sch" / "Schematic1" / "P1.esch2").is_file()

    parsed = parse_eprj3_project(sandbox_target)
    assert len(parsed.components) >= 2

    # Also verify via run_multi_model_benchmark dry_run with .eprj3 file path
    provider = ProviderConfig(
        name="mock_vendor",
        model="mock-model",
        base_url="https://api.mock.local/v1",
        api_key_env="MOCK_API_KEY",
    )
    case = BenchmarkCase(
        case_id="case1_eprj3_file",
        name="Case 1 File Path",
        project_path=real_eprj3.as_posix(),
        goal="Verify sandbox preserves .esch2",
    )
    out_dir = tmp_path / "bench_eprj3_file"
    summary = run_multi_model_benchmark(
        providers=[provider],
        cases=[case],
        output_dir=out_dir,
        dry_run=True,
    )
    assert summary.passed_providers == 1
    ev_project = out_dir / "mock_vendor_mock-model" / "case1_eprj3_file" / "project"
    assert (ev_project / real_eprj3.name).is_file()
    assert list(ev_project.rglob("*.esch2")), "Expected .esch2 inside benchmark evidence sandbox"
