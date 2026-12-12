"""Multi-model compatibility benchmark harness for QingPingDiao."""
from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from qingpingdiao import __version__
from qingpingdiao.agent.schemas import (
    AgentRunResult,
    BenchmarkCase,
    BenchmarkMatrixRow,
    BenchmarkSummary,
    ProviderConfig,
)

OrchestratorFactory = Callable[[ProviderConfig], Any]

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SECRET_SUFFIXES = ("_API_KEY", "_SECRET", "_TOKEN")


def _sanitize_slug(raw: str) -> str:
    """Convert provider/model/case names into filesystem-safe directory slugs."""
    cleaned = _SLUG_RE.sub("_", raw.strip()).strip("._")
    return cleaned or "unnamed"


def _collect_secret_values(providers: list[ProviderConfig]) -> list[str]:
    """Collect configured API key values from the environment for output redaction."""
    secrets: set[str] = set()
    for provider in providers:
        env_name = provider.api_key_env.strip()
        if env_name:
            val = os.environ.get(env_name, "")
            if val:
                secrets.add(val)
    for key, val in os.environ.items():
        if val and len(val) >= 6 and key.upper().endswith(_SECRET_SUFFIXES):
            secrets.add(val)
    return sorted(secrets, key=len, reverse=True)


def _redact_text(text: str, secrets: list[str]) -> str:
    """Scrub any known secret values from text before persisting to disk."""
    redacted = text
    for secret in secrets:
        if secret in redacted:
            redacted = redacted.replace(secret, "***REDACTED***")
    return redacted


def _redact_payload(obj: Any, secrets: list[str]) -> Any:
    """Recursively scrub secret values from JSON-serializable structures."""
    if not secrets:
        return obj
    if isinstance(obj, str):
        return _redact_text(obj, secrets)
    if isinstance(obj, list):
        return [_redact_payload(item, secrets) for item in obj]
    if isinstance(obj, dict):
        return {k: _redact_payload(v, secrets) for k, v in obj.items()}
    return obj


def _quote_cli_arg(value: str) -> str:
    """Quote a CLI argument safely for reproducible command lines."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    if any(ch in value for ch in (' ', '\t', '"', "'", ';', '&', '|', '(', ')')):
        return f'"{escaped}"'
    return escaped


def _build_repro_command(provider: ProviderConfig, case: BenchmarkCase) -> str:
    """Build an exact reproducible `qpd run` command without embedding any API key."""
    parts = [
        "qpd",
        "run",
        _quote_cli_arg(case.project_path),
        "--goal",
        _quote_cli_arg(case.goal),
        "--provider",
        _quote_cli_arg(provider.name),
        "--model",
        _quote_cli_arg(provider.model),
        "--base-url",
        _quote_cli_arg(provider.base_url),
        "--api-key-env",
        _quote_cli_arg(provider.api_key_env),
        "--protocol",
        _quote_cli_arg(provider.protocol),
    ]
    return " ".join(parts)


def load_provider_configs(yaml_path: Path, only_enabled: bool = True) -> list[ProviderConfig]:
    """Load provider configs from a YAML file, merging top-level `defaults` into each entry."""
    path = Path(yaml_path)
    if not path.is_file():
        raise FileNotFoundError(f"Provider config file not found: {path.as_posix()}")

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"Expected a YAML mapping in {path.as_posix()}")

    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise TypeError(f"`defaults` must be a mapping in {path.as_posix()}")

    raw_providers = raw.get("providers")
    if not isinstance(raw_providers, list):
        raise TypeError(f"`providers` must be a list in {path.as_posix()}")

    configs: list[ProviderConfig] = []
    for idx, entry in enumerate(raw_providers):
        if not isinstance(entry, dict):
            raise TypeError(f"Provider entry #{idx} must be a mapping in {path.as_posix()}")
        merged: dict[str, Any] = {**defaults, **entry}
        if isinstance(defaults.get("extra_headers"), dict) and isinstance(
            entry.get("extra_headers"), dict
        ):
            merged["extra_headers"] = {**defaults["extra_headers"], **entry["extra_headers"]}
        cfg = ProviderConfig.model_validate(merged)
        if not only_enabled or cfg.enabled:
            configs.append(cfg)
    return configs


def _resolve_case_entry(entry: dict[str, Any], base_dir: Path) -> BenchmarkCase:
    """Validate a single case dict and resolve relative `project_path` against `base_dir`."""
    data = dict(entry)
    raw_proj = data.get("project_path")
    if isinstance(raw_proj, str) and raw_proj.strip():
        proj_path = Path(raw_proj)
        if not proj_path.is_absolute():
            data["project_path"] = (base_dir / proj_path).resolve().as_posix()
    return BenchmarkCase.model_validate(data)


def load_benchmark_cases(path: Path) -> list[BenchmarkCase]:
    """Load benchmark cases from a YAML manifest (`cases.yaml`) or discover `case.yaml` files."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"Benchmark cases path not found: {target.as_posix()}")

    if target.is_file():
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "cases" in raw:
            items = raw["cases"]
        elif isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict) and "case_id" in raw:
            items = [raw]
        else:
            raise ValueError(f"Unsupported benchmark cases YAML format in {target.as_posix()}")

        if not isinstance(items, list):
            raise ValueError(f"`cases` must be a list in {target.as_posix()}")
        return [_resolve_case_entry(item, target.parent) for item in items]

    for manifest_name in ("cases.yaml", "cases.yml"):
        manifest = target / manifest_name
        if manifest.is_file():
            return load_benchmark_cases(manifest)

    discovered = sorted(
        [*target.rglob("case.yaml"), *target.rglob("case.yml")],
        key=lambda p: p.as_posix(),
    )
    if not discovered:
        raise ValueError(f"No cases.yaml or case.yaml files found under {target.as_posix()}")

    cases: list[BenchmarkCase] = []
    for case_file in discovered:
        raw = yaml.safe_load(case_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise TypeError(f"Expected a YAML mapping in {case_file.as_posix()}")
        cases.append(_resolve_case_entry(raw, case_file.parent))
    return cases


def _prepare_sandbox(source_project: Path, sandbox_dir: Path) -> Path:
    """Copy a benchmark fixture into an isolated sandbox directory."""
    if not source_project.exists():
        raise FileNotFoundError(f"Benchmark project fixture not found: {source_project.as_posix()}")

    if sandbox_dir.exists():
        shutil.rmtree(sandbox_dir)

    if source_project.is_dir():
        shutil.copytree(source_project, sandbox_dir)
        return sandbox_dir

    if source_project.is_file() and source_project.suffix.lower() == ".eprj3":
        shutil.copytree(source_project.parent, sandbox_dir)
        return sandbox_dir / source_project.name

    sandbox_dir.mkdir(parents=True, exist_ok=True)
    dest_file = sandbox_dir / source_project.name
    shutil.copy2(source_project, dest_file)
    return dest_file


def _default_orchestrator_factory(provider: ProviderConfig) -> Any:
    """Lazily construct the default AgentOrchestrator for a provider."""
    from qingpingdiao.agent.orchestrator import AgentOrchestrator

    return AgentOrchestrator(provider)


def _invoke_orchestrator(
    orchestrator: Any,
    sandbox_target: Path,
    case: BenchmarkCase,
    report_path: Path,
) -> AgentRunResult:
    """Call `orchestrator.run(...)` adapting to supported optional keyword arguments."""
    run_fn = orchestrator.run if hasattr(orchestrator, "run") else orchestrator
    sig = inspect.signature(run_fn)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    sandbox_str = sandbox_target.as_posix()
    report_str = report_path.as_posix()
    candidate_kwargs: dict[str, Any] = {
        "project_path": sandbox_str,
        "goal": case.goal,
        "report_output_path": report_str,
        "report_path": report_str,
        "expected_metrics": case.expected_metrics,
        "tunable_designators": case.tunable_designators,
        "sim_type": case.sim_type,
        "stimuli": case.stimuli,
        "is_fault_case": case.is_fault_case,
        "is_audit_case": case.is_audit_case,
    }
    if has_var_kw:
        kwargs = candidate_kwargs
    else:
        kwargs = {k: v for k, v in candidate_kwargs.items() if k in params}

    result = run_fn(**kwargs)
    if isinstance(result, AgentRunResult):
        return result
    return AgentRunResult.model_validate(result)


def _validate_dry_run(
    provider: ProviderConfig,
    case: BenchmarkCase,
    sandbox_target: Path,
) -> AgentRunResult:
    """Validate provider config and sandboxed fixture without making LLM HTTP calls."""
    issues: list[str] = []
    if not provider.name.strip():
        issues.append("provider.name is empty")
    if not provider.model.strip():
        issues.append("provider.model is empty")
    if not provider.base_url.strip():
        issues.append("provider.base_url is empty")
    if not provider.api_key_env.strip():
        issues.append("provider.api_key_env is empty")
    if not sandbox_target.exists():
        issues.append(f"sandbox fixture missing: {sandbox_target.as_posix()}")

    if issues:
        err = "; ".join(issues)
        return AgentRunResult(
            ok=False,
            provider=provider.name,
            model=provider.model,
            project_path=sandbox_target.as_posix(),
            goal=case.goal,
            final_answer=f"[dry-run] validation failed: {err}",
            passed=False,
            turns=0,
            tool_calls=[],
            error=err,
            duration_s=0.0,
        )

    return AgentRunResult(
        ok=True,
        provider=provider.name,
        model=provider.model,
        project_path=sandbox_target.as_posix(),
        goal=case.goal,
        final_answer="[dry-run] fixture and provider config validated (LLM HTTP calls skipped)",
        passed=True,
        turns=0,
        tool_calls=[],
        error=None,
        duration_s=0.0,
    )


def _format_markdown_table(
    providers: list[ProviderConfig],
    cases: list[BenchmarkCase],
    rows: list[BenchmarkMatrixRow],
) -> str:
    """Render the competition-ready Markdown compatibility matrix."""
    header = (
        "| Provider | Model | Case Results | Pass Rate | Avg Turns | Avg Duration | Repro Command |\n"
        "| --- | --- | --- | --- | --- | --- | --- |"
    )
    row_lookup: dict[tuple[str, str, str], BenchmarkMatrixRow] = {
        (r.provider, r.model, r.case_id): r for r in rows
    }

    lines = [header]
    for provider in providers:
        p_rows = [
            row_lookup[(provider.name, provider.model, case.case_id)]
            for case in cases
            if (provider.name, provider.model, case.case_id) in row_lookup
        ]
        case_badges = ", ".join(
            f"{r.case_id}: {'PASS' if r.passed else 'FAIL'}" for r in p_rows
        ) or "-"
        passed_count = sum(1 for r in p_rows if r.passed)
        total_count = len(cases)
        pass_pct = (passed_count / total_count * 100.0) if total_count else 0.0
        avg_turns = (sum(r.turns for r in p_rows) / len(p_rows)) if p_rows else 0.0
        avg_duration = (sum(r.duration_s for r in p_rows) / len(p_rows)) if p_rows else 0.0
        repro_cmd = _build_repro_command(provider, cases[0]) if cases else "-"
        safe_cmd = repro_cmd.replace("|", "\\|")
        lines.append(
            f"| {provider.name} | {provider.model} | {case_badges} | "
            f"{passed_count}/{total_count} ({pass_pct:.0f}%) | "
            f"{avg_turns:.1f} | {avg_duration:.2f}s | `{safe_cmd}` |"
        )
    return "\n".join(lines)


def _render_summary_markdown(
    summary: BenchmarkSummary,
    cases: list[BenchmarkCase],
    dry_run: bool,
) -> str:
    """Render full SUMMARY.md report with competition metadata, cases, and compatibility matrix."""
    mode_label = "DRY-RUN (fixture/config validation only)" if dry_run else "LIVE / ORCHESTRATOR"
    lines = [
        "# 清平调 (QingPingDiao) 多厂商模型兼容性实测报告",
        "",
        f"- **Run ID**: `{summary.run_id}`",
        f"- **Timestamp (UTC)**: `{summary.timestamp}`",
        f"- **Code Version**: `v{summary.code_version}`",
        f"- **Mode**: `{mode_label}`",
        f"- **Passed Providers (Unique)**: **{summary.passed_providers} / {summary.total_providers}**",
        "",
        "## Compatibility Matrix",
        "",
        summary.markdown_table,
        "",
        "## Benchmark Cases",
        "",
        "| Case ID | Name | Goal | Expected Metrics |",
        "| --- | --- | --- | --- |",
    ]
    for case in cases:
        metrics_str = json.dumps(case.expected_metrics, ensure_ascii=False) if case.expected_metrics else "-"
        safe_goal = case.goal.replace("|", "\\|")
        safe_metrics = metrics_str.replace("|", "\\|")
        lines.append(f"| {case.case_id} | {case.name} | {safe_goal} | `{safe_metrics}` |")
    lines.append("")
    return "\n".join(lines)


def run_multi_model_benchmark(
    providers: list[ProviderConfig],
    cases: list[BenchmarkCase],
    output_dir: Path,
    dry_run: bool = False,
    orchestrator_factory: OrchestratorFactory | None = None,
) -> BenchmarkSummary:
    """Execute a multi-provider compatibility benchmark with isolated sandboxes and evidence archival."""
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC)
    run_id = f"bench-{now.strftime('%Y%m%dT%H%M%SZ')}"
    timestamp = now.isoformat()
    secrets = _collect_secret_values(providers)
    factory = orchestrator_factory or _default_orchestrator_factory

    rows: list[BenchmarkMatrixRow] = []

    for provider in providers:
        provider_slug = f"{_sanitize_slug(provider.name)}_{_sanitize_slug(provider.model)}"
        for case in cases:
            case_slug = _sanitize_slug(case.case_id)
            evidence_dir = out_root / provider_slug / case_slug
            evidence_dir.mkdir(parents=True, exist_ok=True)
            sandbox_dir = evidence_dir / "project"
            report_path = evidence_dir / "report.html"
            repro_cmd = _build_repro_command(provider, case)

            t0 = time.perf_counter()
            sandbox_target: Path | None = None
            try:
                sandbox_target = _prepare_sandbox(Path(case.project_path), sandbox_dir)
                if dry_run:
                    run_result = _validate_dry_run(provider, case, sandbox_target)
                else:
                    orchestrator = factory(provider)
                    run_result = _invoke_orchestrator(
                        orchestrator=orchestrator,
                        sandbox_target=sandbox_target,
                        case=case,
                        report_path=report_path,
                    )
            except Exception as exc:  # noqa: BLE001
                elapsed = time.perf_counter() - t0
                safe_err = _redact_text(f"{type(exc).__name__}: {exc}", secrets)
                run_result = AgentRunResult(
                    ok=False,
                    provider=provider.name,
                    model=provider.model,
                    project_path=(
                        sandbox_target.as_posix() if sandbox_target is not None else case.project_path
                    ),
                    goal=case.goal,
                    final_answer="",
                    passed=False,
                    turns=0,
                    tool_calls=[],
                    error=safe_err,
                    duration_s=round(elapsed, 4),
                )

            if run_result.duration_s <= 0.0 and not dry_run:
                run_result = run_result.model_copy(
                    update={"duration_s": round(time.perf_counter() - t0, 4)}
                )

            # Scrub any secret values from result before storing or returning
            redacted_result_dict = _redact_payload(run_result.model_dump(mode="json"), secrets)
            sanitized_result = AgentRunResult.model_validate(redacted_result_dict)

            # Archive reproducible evidence
            (evidence_dir / "result.json").write_text(
                _redact_text(sanitized_result.model_dump_json(indent=2), secrets),
                encoding="utf-8",
            )
            trace_payload = _redact_payload(
                {
                    "run_id": run_id,
                    "provider": provider.name,
                    "model": provider.model,
                    "protocol": provider.protocol,
                    "base_url": provider.base_url,
                    "api_key_env": provider.api_key_env,
                    "case_id": case.case_id,
                    "goal": case.goal,
                    "dry_run": dry_run,
                    "sandbox_project_path": (
                        sandbox_target.as_posix() if sandbox_target is not None else ""
                    ),
                    "passed": sanitized_result.passed,
                    "ok": sanitized_result.ok,
                    "turns": sanitized_result.turns,
                    "duration_s": sanitized_result.duration_s,
                    "error": sanitized_result.error,
                    "tool_calls": [tc.model_dump(mode="json") for tc in sanitized_result.tool_calls],
                },
                secrets,
            )
            (evidence_dir / "trace.json").write_text(
                _redact_text(json.dumps(trace_payload, ensure_ascii=False, indent=2), secrets),
                encoding="utf-8",
            )
            (evidence_dir / "command.txt").write_text(
                _redact_text(repro_cmd + "\n", secrets),
                encoding="utf-8",
            )

            rows.append(
                BenchmarkMatrixRow(
                    provider=provider.name,
                    model=provider.model,
                    case_id=case.case_id,
                    passed=sanitized_result.passed,
                    turns=sanitized_result.turns,
                    tool_calls=len(sanitized_result.tool_calls),
                    duration_s=sanitized_result.duration_s,
                    error=sanitized_result.error,
                    evidence_dir=evidence_dir.as_posix(),
                )
            )

    # Competition rule: count unique provider names where ALL cases passed (1 count per provider)
    unique_provider_names = {p.name for p in providers}
    rows_by_provider_model: dict[tuple[str, str], list[BenchmarkMatrixRow]] = {}
    for row in rows:
        rows_by_provider_model.setdefault((row.provider, row.model), []).append(row)

    passed_provider_names: set[str] = set()
    if cases:
        expected_case_ids = {c.case_id for c in cases}
        for (prov_name, _model), pm_rows in rows_by_provider_model.items():
            row_by_case = {r.case_id: r for r in pm_rows}
            if expected_case_ids.issubset(row_by_case.keys()) and all(
                row_by_case[cid].passed for cid in expected_case_ids
            ):
                passed_provider_names.add(prov_name)

    markdown_table = _redact_text(_format_markdown_table(providers, cases, rows), secrets)
    summary = BenchmarkSummary(
        run_id=run_id,
        timestamp=timestamp,
        code_version=__version__,
        total_providers=len(unique_provider_names),
        passed_providers=len(passed_provider_names),
        rows=rows,
        markdown_table=markdown_table,
    )

    summary_md = _redact_text(_render_summary_markdown(summary, cases, dry_run=dry_run), secrets)
    (out_root / "summary.json").write_text(
        _redact_text(summary.model_dump_json(indent=2), secrets),
        encoding="utf-8",
    )
    (out_root / "SUMMARY.md").write_text(summary_md, encoding="utf-8")

    return summary
