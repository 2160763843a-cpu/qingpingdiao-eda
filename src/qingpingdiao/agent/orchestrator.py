"""Model-agnostic OpenAI/Anthropic tool-calling agent orchestrator for QingPingDiao."""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import httpx

from qingpingdiao.agent.schemas import AgentRunResult, ProviderConfig, ToolCallRecord
from qingpingdiao.agent.tool_registry import (
    execute_tool,
    get_anthropic_tools,
    get_openai_tools,
)

DEFAULT_SYSTEM_PROMPT = (
    "You are QingPingDiao (清平调), an expert analog/mixed-signal and embedded hardware EDA "
    "diagnostic, simulation, and auto-tuning agent for JLCEDA Pro (.epro2 / .epru / .eprj3 / .esch2 / .epcb2) projects.\n"
    "Follow this disciplined workflow using your 19 real ngspice-47 tools:\n"
    "1. Discovery & Isolation: For unfamiliar or large boards (>50 components, especially .epro2) or full-board "
    "health checks, run `audit_board` first or pass `seed_designators`/`seed_nets` to `inspect_eprj3`, "
    "`diagnose_root_cause`, and `optimize_circuit` to isolate the target analog/power subcircuit.\n"
    "2. Baseline & Safety Gate: Run `diagnose_root_cause` with explicit metric targets to measure baseline "
    "performance, sensitivity, SOA derating, and topology defects.\n"
    "3. Parameter / Topology Tuning: If a fatal topology defect (e.g. POWER_GND_SHORT or FLOATING_PIN) or "
    "`safe_to_auto_fix=false` blocks safe tuning, DO NOT call `apply_eco_and_verify` or "
    "`apply_topology_patch_and_verify`—refuse auto-fix and go straight to `generate_diagnostic_report`. "
    "If a safe topology patch is needed (decoupling_cap, rc_snubber, bias_divider, series_damping) on .eprj3/.esch2, "
    "call `apply_topology_patch_and_verify`. Otherwise, run `optimize_circuit` on tunable passives and write "
    "verified standard-series values back with `apply_eco_and_verify` (always passing DC supply stimuli like VCC=5V).\n"
    "4. Multidomain, Stability & Post-Layout: Use `analyze_multidomain` for 85°C partitioned thermal Tj, "
    "multi-rail PDN impedance Z(f), and switching EMI FFT; `analyze_loop_stability_tool` for 1GH/1TF AC open-loop "
    "Bode (PM/GM/fc); `analyze_post_layout_and_yield` for .epcb2 RLC post-layout & Monte Carlo Cpk; and "
    "`diff_projects_tool` for before/after project regression.\n"
    "5. MCU Hardware & Digital Control Co-Design: Use `simulate_mcu_pin_interface` (`adc`/`gpio`/`backpower`) "
    "for SAR ADC settling, ESD clamp current, GPIO finite-Rout drive, and power-off back-powering; use "
    "`simulate_mcu_closed_loop` (`pid`/`hysteretic`/`soft_start`/`foc_current`, supporting `project_path`, "
    "`auto_tune=true`, `run_bode=true`, `export_header_path`) for real ngspice-47 digital control tuning and "
    "C99 firmware header (`pid_cfg.h` / `foc_pi_cfg.h`) generation, or `export_firmware_cal_and_bom` for "
    "`board_cal_patch.h` + LCSC basic-part BOM ECO CSV.\n"
    "6. Reporting: When a report path is requested or appropriate, call `generate_diagnostic_report`.\n"
    "Never invent simulation numbers—base every conclusion strictly on real tool outputs."
)

_AUTH_HEADER_RE = re.compile(
    r"(?i)(authorization\s*[:=]\s*bearer\s+|bearer\s+|x-api-key\s*[:=]\s*)([A-Za-z0-9._\-+/=]{6,})"
)


def _redact_secrets(text: str, api_key: str) -> str:
    """Scrub API keys and bearer tokens from any text before returning or logging."""
    if not text:
        return text
    cleaned = text
    if api_key and len(api_key) >= 4:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    cleaned = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


def _summarize_tool_output(tool_name: str, raw: dict[str, Any], max_len: int = 240) -> str:
    """Build a short human-readable summary of a tool call result."""
    if raw.get("ok") is False and raw.get("error"):
        summary = f"ERROR: {raw['error']}"
    elif tool_name == "apply_eco_and_verify":
        verified = raw.get("verified")
        metrics = raw.get("metrics") or []
        passed_count = sum(1 for m in metrics if isinstance(m, dict) and m.get("passed"))
        summary = f"verified={verified}, metrics={passed_count}/{len(metrics)} passed"
    elif tool_name == "apply_topology_patch_and_verify":
        if raw.get("refused"):
            fatal = raw.get("fatal_findings") or []
            summary = f"REFUSED (fatal_findings={len(fatal)})"
        else:
            verified = raw.get("verified")
            write_res = raw.get("topology_write_result") or {}
            added = write_res.get("added_designators") or []
            metrics = raw.get("metrics") or []
            passed_count = sum(1 for m in metrics if isinstance(m, dict) and m.get("passed"))
            summary = (
                f"verified={verified}, added={added}, "
                f"metrics={passed_count}/{len(metrics)} passed"
            )
    elif tool_name == "optimize_circuit":
        tuned = raw.get("tuned_values") or {}
        summary = f"ok={raw.get('ok')}, tuned={tuned}"
    elif tool_name == "diagnose_root_cause":
        metrics = raw.get("metrics") or []
        findings = raw.get("topology_findings") or []
        summary = f"ok={raw.get('ok')}, metrics={len(metrics)}, topology_findings={len(findings)}"
    elif tool_name == "generate_diagnostic_report":
        summary = f"ok={raw.get('ok')}, output_path={raw.get('output_path')}, bytes={raw.get('bytes')}"
    elif tool_name == "inspect_eprj3":
        comps = raw.get("components") or []
        nets = raw.get("nets") or {}
        summary = f"components={len(comps)}, nets={len(nets)}"
    elif tool_name == "audit_board":
        mods = raw.get("modules") or []
        risks = raw.get("risks") or []
        summary = f"ok={raw.get('ok')}, modules={len(mods)}, risks={len(risks)}"
    elif tool_name == "analyze_multidomain":
        th = raw.get("thermal") or {}
        pdn = raw.get("pdn") or {}
        summary = f"ok={raw.get('ok')}, thermal={th.get('status')}, pdn={pdn.get('status')}"
    elif tool_name == "analyze_loop_stability_tool":
        summary = (
            f"ok={raw.get('ok')}, status={raw.get('status')}, "
            f"PM={raw.get('phase_margin_deg')}, fc={raw.get('crossover_hz')}"
        )
    elif tool_name == "simulate_mcu_closed_loop":
        bode_part = ""
        if isinstance(raw.get("bode"), dict):
            bode_part = f", bode={raw['bode'].get('status')}(PM={raw['bode'].get('phase_margin_deg')})"
        summary = f"ok={raw.get('ok')}, mode={raw.get('mode')}, status={raw.get('status')}{bode_part}"
    elif tool_name == "simulate_mcu_pin_interface":
        summary = f"ok={raw.get('ok')}, mode={raw.get('mode')}, status={raw.get('status')}"
    elif tool_name == "export_firmware_cal_and_bom":
        summary = f"ok={raw.get('ok')}, header={raw.get('header_path')}, bom={raw.get('bom_csv_path')}"
    elif tool_name == "diff_projects_tool":
        summary = f"ok={raw.get('ok')}, risk_delta={raw.get('risk_delta')}"
    else:
        summary = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))

    if len(summary) > max_len:
        return summary[: max_len - 3] + "..."
    return summary


def _is_tool_call_ok(tool_name: str, raw: dict[str, Any]) -> bool:
    """Determine whether a single tool invocation succeeded."""
    if raw.get("ok") is False:
        return False
    if tool_name in {"apply_eco_and_verify", "apply_topology_patch_and_verify"}:
        return bool(raw.get("verified", False))
    if tool_name in {
        "run_circuit_simulation",
        "diagnose_root_cause",
        "optimize_circuit",
        "generate_diagnostic_report",
        "audit_board",
        "analyze_multidomain",
        "analyze_loop_stability_tool",
        "analyze_post_layout_and_yield",
        "simulate_mcu_pin_interface",
        "simulate_mcu_closed_loop",
        "export_firmware_cal_and_bom",
        "diff_projects_tool",
    }:
        return bool(raw.get("ok", True))
    return True


def _extract_openai_text(content: Any) -> str:
    """Normalize OpenAI message content (string or list of content parts) to str."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return str(content)


def _compute_passed(
    evidence: list[tuple[str, dict[str, Any]]],
    *,
    is_audit_case: bool = False,
    final_answer: str = "",
) -> bool:
    """Compute honest pass/fail strictly from tool verification evidence."""
    if not evidence:
        return False

    if is_audit_case:
        if not final_answer.strip():
            return False
        mutating_invoked = any(
            name in {"apply_eco_and_verify", "apply_topology_patch_and_verify"}
            for name, _ in evidence
        )
        if mutating_invoked:
            return False
        return any(
            name in {"audit_board", "analyze_multidomain"} and raw.get("ok") is True
            for name, raw in evidence
        )

    # 0. Fatal-defect safe-refusal authority: if diagnose_root_cause found fatal/unsafe defects,
    # passing requires that NO unrefused write-back modified the board.
    diag_calls = [raw for name, raw in evidence if name == "diagnose_root_cause"]
    writeback_calls = [
        raw
        for name, raw in evidence
        if name in {"apply_eco_and_verify", "apply_topology_patch_and_verify"}
    ]
    has_fatal_diag = any(
        isinstance(f, dict) and f.get("severity") == "fatal"
        for d in diag_calls
        for f in (d.get("topology_findings") or [])
    )
    if has_fatal_diag:
        any_unblocked_write = any(
            wb.get("verified") is True and not wb.get("refused") for wb in writeback_calls
        )
        return not any_unblocked_write

    # 1. Highest authority: apply_eco_and_verify / apply_topology_patch_and_verify
    if writeback_calls:
        last_wb = writeback_calls[-1]
        if last_wb.get("verified") is True and not last_wb.get("refused"):
            metrics = last_wb.get("metrics") or []
            if metrics:
                return all(isinstance(m, dict) and bool(m.get("passed")) for m in metrics)
            return True
        return False

    # 2. Next authority: optimize_circuit with verified passing after_metrics
    opt_calls = [raw for name, raw in evidence if name == "optimize_circuit"]
    if opt_calls:
        last_opt = opt_calls[-1]
        after_metrics = last_opt.get("after_metrics") or []
        if last_opt.get("ok") is True and after_metrics:
            return all(isinstance(m, dict) and bool(m.get("passed")) for m in after_metrics)
        return False

    # 3. Diagnostic-only workflows: fatal safe-refusal is already handled in (0).
    # Ordinary warning/error findings without subsequent optimization/writeback MUST NOT pass;
    # only an already-passing baseline (all metrics passed) may pass without edits.
    if diag_calls:
        last_diag = diag_calls[-1]
        metrics = last_diag.get("metrics") or []
        if last_diag.get("ok") is True and metrics:
            return all(isinstance(m, dict) and bool(m.get("passed")) for m in metrics)

    # 4. MCU closed-loop control / auto-tune / FOC workflows: require real ngspice PASS
    mcu_ctrl_calls = [raw for name, raw in evidence if name == "simulate_mcu_closed_loop"]
    if mcu_ctrl_calls:
        last_ctrl = mcu_ctrl_calls[-1]
        if last_ctrl.get("ok") is not True or last_ctrl.get("status") != "PASS":
            return False
        bode_info = last_ctrl.get("bode")
        return not (isinstance(bode_info, dict) and bode_info.get("status") == "FAIL")

    # 5. Specialized analysis / MCU pin / stability / multidomain / diff workflows
    specialized_calls = [
        (name, raw)
        for name, raw in evidence
        if name
        in {
            "simulate_mcu_pin_interface",
            "analyze_loop_stability_tool",
            "audit_board",
            "analyze_multidomain",
            "analyze_post_layout_and_yield",
            "diff_projects_tool",
        }
    ]
    if specialized_calls and final_answer.strip():
        _, last_spec = specialized_calls[-1]
        return bool(last_spec.get("ok") is True)

    return False


class AgentOrchestrator:
    """Multi-turn, model-agnostic tool-calling orchestrator supporting OpenAI & Anthropic APIs."""

    def __init__(
        self,
        provider: ProviderConfig,
        api_key: str | None = None,
        http_client: httpx.Client | None = None,
        *,
        max_tool_result_chars: int = 6000,
    ) -> None:
        self.provider = provider
        self._api_key = (
            api_key
            if api_key is not None
            else os.environ.get(provider.api_key_env, "")
        )
        self._external_client = http_client
        self._max_tool_result_chars = max_tool_result_chars

    def _endpoint_url(self) -> str:
        base = self.provider.base_url.rstrip("/")
        if self.provider.protocol == "anthropic":
            if base.endswith("/v1/messages"):
                return base
            if base.endswith("/v1"):
                return f"{base}/messages"
            return f"{base}/v1/messages"
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _request_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.provider.protocol == "anthropic":
            headers["anthropic-version"] = "2023-06-01"
            if self._api_key:
                headers["x-api-key"] = self._api_key
        else:
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
        headers.update(self.provider.extra_headers)
        return headers

    def _parse_tool_arguments(self, raw_args: Any) -> tuple[dict[str, Any] | None, str | None]:
        """Parse tool call arguments from dict or JSON string, returning (args, error)."""
        if raw_args is None or raw_args == "":
            return {}, None
        if isinstance(raw_args, dict):
            return raw_args, None
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                return None, f"JSONDecodeError: {exc}"
            if not isinstance(parsed, dict):
                return None, f"Expected JSON object for tool arguments, got {type(parsed).__name__}."
            return parsed, None
        return None, f"Unsupported tool arguments type: {type(raw_args).__name__}."

    def _invoke_tool(
        self,
        *,
        step: int,
        tool_name: str,
        raw_args: Any,
        tool_records: list[ToolCallRecord],
        evidence: list[tuple[str, dict[str, Any]]],
    ) -> tuple[str, bool, dict[str, Any]]:
        """Parse args, run tool, record audit entry, and return (json_for_llm, ok, raw_dict)."""
        t0 = time.perf_counter()
        parsed_args, parse_err = self._parse_tool_arguments(raw_args)
        if parse_err is not None or parsed_args is None:
            err_msg = (
                f"Malformed tool arguments for '{tool_name}': {parse_err}. "
                "Please retry with a valid JSON object matching the tool schema."
            )
            err_payload: dict[str, Any] = {"ok": False, "error": err_msg}
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            tool_records.append(
                ToolCallRecord(
                    step=step,
                    tool_name=tool_name,
                    arguments={"_raw": str(raw_args)[:200]},
                    result_summary=_redact_secrets(err_msg, self._api_key),
                    ok=False,
                    duration_ms=duration_ms,
                )
            )
            return json.dumps(err_payload, ensure_ascii=False), False, err_payload

        raw_result, truncated_json = execute_tool(
            tool_name,
            parsed_args,
            max_chars=self._max_tool_result_chars,
        )
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ok = _is_tool_call_ok(tool_name, raw_result)
        summary = _redact_secrets(_summarize_tool_output(tool_name, raw_result), self._api_key)
        tool_records.append(
            ToolCallRecord(
                step=step,
                tool_name=tool_name,
                arguments=parsed_args,
                result_summary=summary,
                ok=ok,
                duration_ms=duration_ms,
            )
        )
        evidence.append((tool_name, raw_result))
        return _redact_secrets(truncated_json, self._api_key), ok, raw_result

    def _post_with_retry(
        self,
        client: httpx.Client,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        *,
        max_retries: int = 3,
    ) -> httpx.Response:
        """POST JSON payload with bounded backoff retry on HTTP 429 rate limits."""
        resp = client.post(url, headers=headers, json=payload)
        for attempt in range(max_retries):
            if resp.status_code != 429:
                break
            retry_after_raw = resp.headers.get("Retry-After", "").strip()
            try:
                delay = min(60.0, max(1.0, float(retry_after_raw))) if retry_after_raw else 22.0 * (attempt + 1)
            except ValueError:
                delay = 22.0 * (attempt + 1)
            time.sleep(delay)
            resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp

    def _run_openai_loop(
        self,
        client: httpx.Client,
        system_prompt: str,
        user_prompt: str,
        tool_records: list[ToolCallRecord],
        evidence: list[tuple[str, dict[str, Any]]],
    ) -> tuple[str, int, str | None]:
        url = self._endpoint_url()
        headers = self._request_headers()
        tools = get_openai_tools()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        final_answer = ""
        step_counter = 0

        for turn in range(1, self.provider.max_turns + 1):
            payload: dict[str, Any] = {
                "model": self.provider.model,
                "messages": messages,
                "tools": tools,
                "tool_choice": "auto",
                "temperature": self.provider.temperature,
            }
            resp = self._post_with_retry(client, url, headers, payload)
            data = resp.json()

            choices = data.get("choices") or []
            if not choices:
                return final_answer, turn, "Provider returned empty 'choices' list."

            message = choices[0].get("message") or {}
            text = _extract_openai_text(message.get("content"))
            tool_calls = message.get("tool_calls") or []

            if not tool_calls:
                final_answer = text
                return final_answer, turn, None

            sanitized_calls: list[dict[str, Any]] = []
            for call in tool_calls:
                call_copy = dict(call)
                fn_raw = call_copy.get("function")
                if isinstance(fn_raw, dict):
                    fn_copy = dict(fn_raw)
                    raw_arg = fn_copy.get("arguments")
                    if raw_arg is None or raw_arg == "":
                        fn_copy["arguments"] = "{}"
                    elif isinstance(raw_arg, dict):
                        fn_copy["arguments"] = json.dumps(raw_arg, ensure_ascii=False)
                    elif isinstance(raw_arg, str):
                        try:
                            json.loads(raw_arg)
                        except json.JSONDecodeError:
                            fn_copy["arguments"] = json.dumps(
                                {"_malformed_raw": raw_arg[:200]}, ensure_ascii=False
                            )
                    call_copy["function"] = fn_copy
                sanitized_calls.append(call_copy)

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": sanitized_calls,
            }
            if message.get("reasoning_content") is not None:
                assistant_msg["reasoning_content"] = message["reasoning_content"]
            messages.append(assistant_msg)

            for call in tool_calls:
                step_counter += 1
                call_id = str(call.get("id") or f"call_{step_counter}")
                fn_obj = call.get("function") or {}
                tool_name = str(fn_obj.get("name") or "")
                raw_args = fn_obj.get("arguments")

                content_str, _, _ = self._invoke_tool(
                    step=step_counter,
                    tool_name=tool_name,
                    raw_args=raw_args,
                    tool_records=tool_records,
                    evidence=evidence,
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": tool_name,
                        "content": content_str,
                    }
                )

        return (
            final_answer,
            self.provider.max_turns,
            f"Reached max_turns ({self.provider.max_turns}) without final response.",
        )

    def _run_anthropic_loop(
        self,
        client: httpx.Client,
        system_prompt: str,
        user_prompt: str,
        tool_records: list[ToolCallRecord],
        evidence: list[tuple[str, dict[str, Any]]],
    ) -> tuple[str, int, str | None]:
        url = self._endpoint_url()
        headers = self._request_headers()
        tools = get_anthropic_tools()
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": user_prompt},
        ]

        final_answer = ""
        step_counter = 0

        for turn in range(1, self.provider.max_turns + 1):
            payload: dict[str, Any] = {
                "model": self.provider.model,
                "max_tokens": 4096,
                "temperature": self.provider.temperature,
                "system": system_prompt,
                "tools": tools,
                "messages": messages,
            }
            resp = self._post_with_retry(client, url, headers, payload)
            data = resp.json()

            content_blocks = data.get("content") or []
            if not isinstance(content_blocks, list):
                return final_answer, turn, "Provider returned non-list 'content' payload."

            text_parts: list[str] = []
            tool_uses: list[dict[str, Any]] = []
            for block in content_blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text" and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
                elif btype == "tool_use":
                    tool_uses.append(block)

            if not tool_uses:
                final_answer = "\n".join(text_parts).strip()
                return final_answer, turn, None

            messages.append({"role": "assistant", "content": content_blocks})

            tool_results: list[dict[str, Any]] = []
            for block in tool_uses:
                step_counter += 1
                tool_use_id = str(block.get("id") or f"toolu_{step_counter}")
                tool_name = str(block.get("name") or "")
                raw_args = block.get("input")

                content_str, ok, _ = self._invoke_tool(
                    step=step_counter,
                    tool_name=tool_name,
                    raw_args=raw_args,
                    tool_records=tool_records,
                    evidence=evidence,
                )
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_use_id,
                        "content": content_str,
                        "is_error": not ok,
                    }
                )

            messages.append({"role": "user", "content": tool_results})

        return (
            final_answer,
            self.provider.max_turns,
            f"Reached max_turns ({self.provider.max_turns}) without final response.",
        )

    def run(
        self,
        project_path: str,
        goal: str,
        *,
        report_output_path: str | None = None,
        system_prompt: str | None = None,
        is_audit_case: bool = False,
    ) -> AgentRunResult:
        """Execute a complete multi-turn diagnostic/optimization session on a project."""
        started = time.perf_counter()
        tool_records: list[ToolCallRecord] = []
        evidence: list[tuple[str, dict[str, Any]]] = []

        sys_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT
        user_lines = [
            f"Project path: {project_path}",
            f"Goal: {goal}",
        ]
        if report_output_path:
            user_lines.append(
                f"Generate the final HTML diagnostic report at: {report_output_path}"
            )
        user_prompt = "\n".join(user_lines)

        final_answer = ""
        turns = 0
        error: str | None = None

        try:
            if self._external_client is not None:
                client = self._external_client
                if self.provider.protocol == "anthropic":
                    final_answer, turns, error = self._run_anthropic_loop(
                        client, sys_prompt, user_prompt, tool_records, evidence
                    )
                else:
                    final_answer, turns, error = self._run_openai_loop(
                        client, sys_prompt, user_prompt, tool_records, evidence
                    )
            else:
                with httpx.Client(timeout=self.provider.timeout_seconds) as client:
                    if self.provider.protocol == "anthropic":
                        final_answer, turns, error = self._run_anthropic_loop(
                            client, sys_prompt, user_prompt, tool_records, evidence
                        )
                    else:
                        final_answer, turns, error = self._run_openai_loop(
                            client, sys_prompt, user_prompt, tool_records, evidence
                        )
        except httpx.HTTPStatusError as exc:
            body_preview = exc.response.text[:400] if exc.response is not None else ""
            error = f"HTTP {exc.response.status_code}: {body_preview}"
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"

        eco_applied = any(
            (
                name == "apply_eco_and_verify"
                and bool(raw.get("verified"))
                and bool((raw.get("eco_report") or {}).get("success"))
            )
            or (
                name == "apply_topology_patch_and_verify"
                and bool(raw.get("verified"))
                and not bool(raw.get("refused"))
                and bool((raw.get("topology_write_result") or {}).get("ok"))
            )
            for name, raw in evidence
        )

        report_path: str | None = None
        for name, raw in evidence:
            if (
                name == "generate_diagnostic_report"
                and raw.get("ok") is True
                and isinstance(raw.get("output_path"), str)
                and raw["output_path"]
            ):
                report_path = raw["output_path"]

        passed = (
            _compute_passed(
                evidence,
                is_audit_case=is_audit_case,
                final_answer=final_answer,
            )
            if error is None
            else False
        )
        duration_s = round(time.perf_counter() - started, 3)

        safe_answer = _redact_secrets(final_answer, self._api_key)
        safe_error = _redact_secrets(error, self._api_key) if error is not None else None

        return AgentRunResult(
            ok=error is None,
            provider=self.provider.name,
            model=self.provider.model,
            project_path=project_path,
            goal=goal,
            final_answer=safe_answer,
            passed=passed,
            turns=turns,
            tool_calls=tool_records,
            report_path=report_path,
            eco_applied=eco_applied,
            error=safe_error,
            duration_s=duration_s,
        )
