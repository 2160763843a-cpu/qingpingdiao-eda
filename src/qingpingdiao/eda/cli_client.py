"""Typed Python client for the JLCEDA Pro / EasyEDA Pro CLI.

This module wraps both:
- **Official JLCEDA Pro CLI subcommands & ``eda.*`` JS APIs** (e.g. ``doctor``,
  ``mode query``, ``format validate``, ``eda.sch_ManufactureData.getSimulationNetlistFile``,
  ``eda.sch_SimulationEngine.pushData``, ``eda.sch_Drc.check``, ``eda.lib_SimulationModel.search``).
- **QingPingDiao composite wrapper methods** (e.g. ``update_component_attribute``,
  ``add_schematic_component_and_wires``) that orchestrate multiple official
  ``eda.sch_Source*`` / ``eda.sch_Document`` calls and persistence barriers.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from qingpingdiao.eda.detector import detect_eda_cli

# Official JLCEDA Pro 4.1.126 ESCH_SimulationNetlistType enum values
VALID_SIMULATION_NETLIST_TYPES: frozenset[str] = frozenset({"Ngspice"})

# Official JLCEDA Pro 4.1.126 ESCH_SpiceSimulationEnginePushEventType &
# ESCH_DynamicSimulationEnginePushEventType enum values
SPICE_PUSH_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "SIMULATION_RESULT",
        "VALIDATION_RESULT",
        "LOG_RESULT",
        "ERROR_RESULT",
    }
)
DYNAMIC_PUSH_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "SESSION_STATE",
        "STREAM_DATA",
        "STREAM_SNAPSHOT",
        "ENGINE_LOG",
        "ENGINE_ERROR",
    }
)
VALID_SIMULATION_PUSH_EVENT_TYPES: frozenset[str] = (
    SPICE_PUSH_EVENT_TYPES | DYNAMIC_PUSH_EVENT_TYPES
)


def build_simulation_result_payload(
    analysis: str,
    x_values: list[float],
    waveforms: dict[str, list[float]],
    *,
    x_key: str | None = None,
    max_points: int = 2000,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an official ``SCH_SimulationEngine.pushData('SIMULATION_RESULT', ...)`` payload.

    Follows the official JLCEDA Pro 4.1.126 ``SCH_SimulationEngine.pushData`` schema::

        {
            "analysis": "tran",
            "points": [{"t": 0.0, "vout": 3.3}, ...],
        }
    """
    analysis_norm = analysis.strip().lower() or "tran"
    axis_key = x_key or ("f" if analysis_norm == "ac" else "t")
    n = len(x_values)
    stride = max(1, (n + max_points - 1) // max_points) if max_points > 0 and n > max_points else 1

    points: list[dict[str, float]] = []
    for idx in range(0, n, stride):
        pt: dict[str, float] = {axis_key: float(x_values[idx])}
        for sig_name, series in waveforms.items():
            if idx < len(series):
                pt[sig_name] = float(series[idx])
        points.append(pt)

    payload: dict[str, Any] = {
        "analysis": analysis_norm,
        "points": points,
    }
    if metadata:
        payload["metadata"] = dict(metadata)
    return payload


class EdaCliError(RuntimeError):
    """Raised when a JLCEDA Pro / EasyEDA Pro CLI invocation fails or returns a non-ok envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        command: list[str] | None = None,
        returncode: int | None = None,
        raw_output: str | None = None,
        cause: Any = None,
    ) -> None:
        self.code = code
        self.message = message
        self.command = command or []
        self.returncode = returncode
        self.raw_output = raw_output
        self.cause = cause
        super().__init__(f"[{code}] {message}")


def _to_posix_path(path: Path | str) -> str:
    """Normalize a filesystem path to use forward slashes for CLI / JS arguments."""
    return str(path).replace("\\", "/")


def _parse_json_envelope(stdout: str) -> dict[str, Any] | None:
    """Parse a JSON envelope from CLI stdout, tolerating surrounding whitespace or noise."""
    text = stdout.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return None


class EdaCliClient:
    """Wrapper around `lceda-pro.exe` / `easyeda-pro.exe` headless CLI commands."""

    def __init__(
        self,
        executable: Path | str | None = None,
        default_timeout_ms: int = 60000,
    ) -> None:
        if executable is None:
            detected = detect_eda_cli()
            if detected is None:
                raise EdaCliError(
                    code="CLI_NOT_FOUND",
                    message="Could not locate JLCEDA Pro / EasyEDA Pro CLI executable.",
                )
            self.executable = detected.executable
        else:
            self.executable = Path(executable)
        self.default_timeout_ms = default_timeout_ms

    def _run(self, args: list[str], timeout_s: float | None = None) -> Any:
        """Execute a CLI subcommand and unwrap its JSON envelope."""
        cmd = [str(self.executable), *args]
        effective_timeout = (
            timeout_s if timeout_s is not None else max(self.default_timeout_ms / 1000.0 + 15.0, 30.0)
        )
        try:
            completed = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=effective_timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise EdaCliError(
                code="REQUEST_TIMEOUT",
                message=f"CLI command timed out after {effective_timeout:.1f}s.",
                command=cmd,
                cause=exc,
            ) from exc
        except OSError as exc:
            raise EdaCliError(
                code="EXECUTION_ERROR",
                message=f"Failed to launch CLI executable: {exc}",
                command=cmd,
                cause=exc,
            ) from exc

        envelope = _parse_json_envelope(completed.stdout or "")
        if envelope is None:
            stderr_msg = (completed.stderr or "").strip()
            detail = stderr_msg or (completed.stdout or "").strip() or "Empty stdout"
            raise EdaCliError(
                code="INVALID_RESPONSE",
                message=f"CLI did not return a valid JSON envelope (rc={completed.returncode}): {detail}",
                command=cmd,
                returncode=completed.returncode,
                raw_output=completed.stdout,
            )

        if not envelope.get("ok"):
            err = envelope.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or "CLI_ERROR")
                message = str(err.get("message") or "CLI command returned ok=false.")
                cause = err.get("cause")
            else:
                code = "CLI_ERROR"
                message = str(err or "CLI command returned ok=false.")
                cause = None
            raise EdaCliError(
                code=code,
                message=message,
                command=cmd,
                returncode=completed.returncode,
                raw_output=completed.stdout,
                cause=cause,
            )

        return envelope.get("value")

    def doctor(self) -> dict[str, Any]:
        """Probe the local JLCEDA Pro CLI endpoint and return bridge status."""
        value = self._run(["doctor"])
        return value if isinstance(value, dict) else {"value": value}

    def mode_query(self) -> dict[str, Any]:
        """Query the current JLCEDA Pro editor mode (e.g. HALF_OFFLINE, FULL_OFFLINE)."""
        value = self._run(["mode", "query"])
        return value if isinstance(value, dict) else {"value": value}

    def list_sessions(self) -> list[dict[str, Any]]:
        """List all active editor sessions."""
        value = self._run(["session", "list"])
        if isinstance(value, list):
            return value
        if isinstance(value, dict) and isinstance(value.get("sessions"), list):
            return value["sessions"]
        return []

    def open_session(
        self,
        project_path: Path | str | None = None,
        headless: bool = True,
    ) -> str:
        """Open a project (or bare editor) and return its session ID."""
        args = ["open", "--headless", "true" if headless else "false"]
        if project_path is not None:
            args.extend(["--path", _to_posix_path(project_path)])

        value = self._run(args)
        if isinstance(value, (str, int)):
            return str(value)
        if isinstance(value, dict):
            for key in ("sessionId", "session", "id"):
                if value.get(key) is not None:
                    return str(value[key])
        raise EdaCliError(
            code="INVALID_SESSION",
            message=f"Could not extract session id from open response: {value!r}",
            command=[str(self.executable), *args],
        )

    def close_session(self, session_id: str, destroy: bool = True) -> Any:
        """Close an active editor session, optionally destroying its window."""
        args = ["session", "close", "--session", str(session_id)]
        if destroy:
            args.append("--destroy")
        return self._run(args)

    @contextmanager
    def session_context(
        self,
        project_path: Path | str | None = None,
        headless: bool = True,
    ) -> Iterator[str]:
        """Context manager that opens a session and always closes it with `--destroy`."""
        session_id = self.open_session(project_path=project_path, headless=headless)
        try:
            yield session_id
        finally:
            self.close_session(session_id, destroy=True)

    def invoke_js(
        self,
        session_id: str,
        code: str,
        args: dict[str, Any] | None = None,
        timeout_ms: int = 60000,
    ) -> Any:
        """Execute an async JS snippet inside an editor session via a temporary `--code-file`."""
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".js",
                encoding="utf-8",
                delete=False,
            ) as tmp:
                tmp.write(code)
                tmp_path = Path(tmp.name)

            cmd_args = [
                "invoke",
                "--session",
                str(session_id),
                "--code-file",
                _to_posix_path(tmp_path),
                "--timeout",
                str(timeout_ms),
            ]
            if args is not None:
                cmd_args.extend(["--args", json.dumps(args, ensure_ascii=False)])

            return self._run(cmd_args, timeout_s=max(timeout_ms / 1000.0 + 15.0, 30.0))
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def export_simulation_netlist(
        self,
        session_id: str,
        filename: str = "netlist",
        netlist_type: str = "Ngspice",
        *,
        open_first_schematic: bool = False,
    ) -> dict[str, Any]:
        """Export a simulation netlist via official ``eda.sch_ManufactureData.getSimulationNetlistFile``.

        Official JLCEDA Pro 4.1.126 API signature::

            await eda.sch_ManufactureData.getSimulationNetlistFile(
                fileName?: string,
                netlistType?: ESCH_SimulationNetlistType  // 'Ngspice'
            ): Promise<File | undefined>

        Note:
            This is a canvas-dependent API. An active schematic page must be open in
            the editor session; otherwise JLCEDA Pro returns ``undefined``. Passing
            ``open_first_schematic=True`` attempts to open the first schematic page
            via ``eda.dmt_Schematic.getAllSchematicPagesInfo()`` and
            ``eda.dmt_EditorControl.openDocument()`` before exporting.
        """
        if netlist_type not in VALID_SIMULATION_NETLIST_TYPES:
            raise ValueError(
                f"Unsupported simulation netlist_type {netlist_type!r}; "
                f"expected one of {sorted(VALID_SIMULATION_NETLIST_TYPES)}."
            )
        code = (
            "const { filename, netlistType, openFirstSchematic } = __CLI__.args;\n"
            "if (openFirstSchematic && eda.dmt_Schematic && eda.dmt_EditorControl) {\n"
            "  if (eda.dmt_Project && typeof eda.dmt_Project.waitForReady === 'function') {\n"
            "    await eda.dmt_Project.waitForReady(undefined, 15000);\n"
            "  }\n"
            "  const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();\n"
            "  if (Array.isArray(pages) && pages.length > 0 && pages[0]?.uuid) {\n"
            "    const tabId = await eda.dmt_EditorControl.openDocument(pages[0].uuid);\n"
            "    if (tabId && typeof eda.dmt_EditorControl.waitForDocumentReady === 'function') {\n"
            "      await eda.dmt_EditorControl.waitForDocumentReady(tabId, 15000);\n"
            "    }\n"
            "  }\n"
            "}\n"
            "if (eda.sch_Document && "
            "typeof eda.sch_Document.waitForAllDocsConsistent === 'function') {\n"
            "  await eda.sch_Document.waitForAllDocsConsistent();\n"
            "}\n"
            "const file = await eda.sch_ManufactureData.getSimulationNetlistFile(\n"
            "  filename,\n"
            "  netlistType,\n"
            ");\n"
            "if (!file) {\n"
            "  throw new Error("
            "'getSimulationNetlistFile returned empty result (ensure a schematic page is active)'"
            ");\n"
            "}\n"
            "if (typeof file === 'string') {\n"
            "  return { filename, netlist_type: netlistType, size: file.length, content: file };\n"
            "}\n"
            "if (typeof file.text === 'function') {\n"
            "  const text = await file.text();\n"
            "  return {\n"
            "    filename: file.name || filename,\n"
            "    netlist_type: netlistType,\n"
            "    size: typeof file.size === 'number' ? file.size : text.length,\n"
            "    content: text,\n"
            "  };\n"
            "}\n"
            "return file;\n"
        )
        value = self.invoke_js(
            session_id,
            code,
            args={
                "filename": filename,
                "netlistType": netlist_type,
                "openFirstSchematic": open_first_schematic,
            },
        )
        if isinstance(value, dict):
            return value
        return {"filename": filename, "netlist_type": netlist_type, "content": str(value)}

    def export_ngspice_netlist(self, session_id: str, filename: str = "netlist") -> Any:
        """Export an Ngspice simulation netlist from the active schematic.

        Convenience wrapper over :meth:`export_simulation_netlist` calling the official
        ``eda.sch_ManufactureData.getSimulationNetlistFile(filename, 'Ngspice')`` API.
        """
        return self.export_simulation_netlist(
            session_id,
            filename=filename,
            netlist_type="Ngspice",
        )

    def push_simulation_result(
        self,
        session_id: str,
        payload: dict[str, Any],
        event_type: str = "SIMULATION_RESULT",
    ) -> dict[str, Any]:
        """Push simulation data to JLCEDA Pro via official ``eda.sch_SimulationEngine.pushData``.

        Official JLCEDA Pro 4.1.126 API signature (synchronous, ``isAsync: false``)::

            eda.sch_SimulationEngine.pushData(
                eventType: ESCH_SpiceSimulationEnginePushEventType
                         | ESCH_DynamicSimulationEnginePushEventType,
                props: { [key: string]: any }
            ): void

        Supported Spice event types: ``SIMULATION_RESULT``, ``VALIDATION_RESULT``,
        ``LOG_RESULT``, ``ERROR_RESULT``.
        Supported Dynamic event types: ``SESSION_STATE``, ``STREAM_DATA``,
        ``STREAM_SNAPSHOT``, ``ENGINE_LOG``, ``ENGINE_ERROR``.
        """
        if event_type not in VALID_SIMULATION_PUSH_EVENT_TYPES:
            raise ValueError(
                f"Unsupported simulation push event_type {event_type!r}; "
                f"expected one of {sorted(VALID_SIMULATION_PUSH_EVENT_TYPES)}."
            )
        if not isinstance(payload, dict):
            raise TypeError(f"payload must be a dict, got {type(payload).__name__}")

        code = (
            "const { eventType, payload } = __CLI__.args;\n"
            "if (!eda.sch_SimulationEngine || "
            "typeof eda.sch_SimulationEngine.pushData !== 'function') {\n"
            "  throw new Error('eda.sch_SimulationEngine.pushData is not available');\n"
            "}\n"
            "const ret = eda.sch_SimulationEngine.pushData(eventType, payload);\n"
            "const resolved = (ret && typeof ret.then === 'function') ? await ret : ret;\n"
            "return { pushed: true, event_type: eventType, result: resolved ?? null };\n"
        )
        value = self.invoke_js(
            session_id,
            code,
            args={"eventType": event_type, "payload": payload},
        )
        if isinstance(value, dict):
            return value
        return {"pushed": True, "event_type": event_type, "result": value}

    def search_sim_models(self, session_id: str, keyword: str) -> Any:
        """Search built-in / cloud simulation models via official ``eda.lib_SimulationModel.search``."""
        code = (
            "const { keyword } = __CLI__.args;\n"
            "const results = await eda.lib_SimulationModel.search(keyword);\n"
            "return results ?? [];\n"
        )
        return self.invoke_js(session_id, code, args={"keyword": keyword})

    def update_component_attribute(
        self,
        session_id: str,
        project_id: str,
        schematic_name: str,
        page_name: str,
        component_id: str,
        key: str,
        value: Any,
    ) -> Any:
        """QingPingDiao wrapper: update a schematic component attribute and await persistence barriers.

        Orchestrates the official ``eda.sch_SourcePrimitiveComponent.updateAttribute`` API
        followed by ``eda.sch_SourceDocument.waitForPersistReady`` and
        ``eda.sch_Document.waitForAllDocsConsistent``.
        """
        code = (
            "const { projectId, schematicName, pageName, componentId, key, value } = __CLI__.args;\n"
            "const result = await eda.sch_SourcePrimitiveComponent.updateAttribute(\n"
            "  projectId,\n"
            "  schematicName,\n"
            "  pageName,\n"
            "  componentId,\n"
            "  key,\n"
            "  value,\n"
            ");\n"
            "if (eda.sch_SourceDocument && "
            "typeof eda.sch_SourceDocument.waitForPersistReady === 'function') {\n"
            "  await eda.sch_SourceDocument.waitForPersistReady();\n"
            "}\n"
            "if (eda.sch_Document && "
            "typeof eda.sch_Document.waitForAllDocsConsistent === 'function') {\n"
            "  await eda.sch_Document.waitForAllDocsConsistent();\n"
            "}\n"
            "return result;\n"
        )
        return self.invoke_js(
            session_id,
            code,
            args={
                "projectId": project_id,
                "schematicName": schematic_name,
                "pageName": page_name,
                "componentId": component_id,
                "key": key,
                "value": value,
            },
        )

    def add_schematic_component_and_wires(
        self,
        session_id: str,
        project_id: str,
        schematic_name: str,
        page_name: str,
        components: list[dict[str, Any]],
        wires: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """QingPingDiao composite wrapper: batch-add schematic components and wires with barriers.

        Note:
            ``add_schematic_component_and_wires`` is a **QingPingDiao EdaCliClient wrapper method**,
            NOT a native JLCEDA Pro API name. Internally it invokes the official
            ``eda.sch_SourcePrimitiveComponent.add`` and ``eda.sch_SourcePrimitiveWire.add``
            Source APIs, then awaits ``eda.sch_SourceDocument.waitForPersistReady`` and
            ``eda.sch_Document.waitForAllDocsConsistent``.
        """
        code = (
            "const { projectId, schematicName, pageName, components, wires } = __CLI__.args;\n"
            "const addedComponents = [];\n"
            "for (const comp of components || []) {\n"
            "  const res = await eda.sch_SourcePrimitiveComponent.add(\n"
            "    projectId,\n"
            "    schematicName,\n"
            "    pageName,\n"
            "    comp,\n"
            "  );\n"
            "  addedComponents.push(res);\n"
            "}\n"
            "const addedWires = [];\n"
            "for (const wire of wires || []) {\n"
            "  const res = await eda.sch_SourcePrimitiveWire.add(\n"
            "    projectId,\n"
            "    schematicName,\n"
            "    pageName,\n"
            "    wire,\n"
            "  );\n"
            "  addedWires.push(res);\n"
            "}\n"
            "if (eda.sch_SourceDocument && "
            "typeof eda.sch_SourceDocument.waitForPersistReady === 'function') {\n"
            "  await eda.sch_SourceDocument.waitForPersistReady();\n"
            "}\n"
            "if (eda.sch_Document && "
            "typeof eda.sch_Document.waitForAllDocsConsistent === 'function') {\n"
            "  await eda.sch_Document.waitForAllDocsConsistent();\n"
            "}\n"
            "return { components: addedComponents, wires: addedWires };\n"
        )
        value = self.invoke_js(
            session_id,
            code,
            args={
                "projectId": project_id,
                "schematicName": schematic_name,
                "pageName": page_name,
                "components": components,
                "wires": wires,
            },
        )
        return value if isinstance(value, dict) else {"value": value}

    def run_sch_drc(self, session_id: str) -> Any:
        """Run schematic Design Rule Check (DRC) via official ``eda.sch_Drc.check``."""
        code = "return await eda.sch_Drc.check();\n"
        return self.invoke_js(session_id, code)

    def format_validate(self, file_path: Path | str) -> dict[str, Any]:
        """Validate an EasyEDA/JLCEDA file format via official ``lceda-pro format validate``."""
        value = self._run(["format", "validate", "--file", _to_posix_path(file_path)])
        return value if isinstance(value, dict) else {"value": value}
