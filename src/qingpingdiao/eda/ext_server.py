"""Local HTTP bridge server for the JLCEDA Pro `.eext` extension (`qpd serve-ext`).

Uses Python's standard library ``http.server.ThreadingHTTPServer`` (zero extra dependencies)
and binds strictly to loopback (default ``127.0.0.1:49630``). Every analysis endpoint invokes
real ``qingpingdiao`` parsing and ``ngspice`` simulation engines—never mocked or preset data.
"""
from __future__ import annotations

import json
import re
import threading
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from qingpingdiao import __version__
from qingpingdiao.config import load_config
from qingpingdiao.eda.epcb2_parser import PcbParasiticModel, find_project_pcb, parse_epcb2
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

DEFAULT_EXT_HOST = "127.0.0.1"
DEFAULT_EXT_PORT = 49630

_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_\-]+")
_MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB JSON payload guard


def _default_report_dir() -> Path:
    return Path.home() / ".qingpingdiao" / "ext_reports"


def _sanitize_stem(name: str) -> str:
    cleaned = _SAFE_STEM_RE.sub("_", name.strip()).strip("_")
    return cleaned[:48] or "project"


def _make_report_filename(prefix: str, project_path: Path) -> str:
    stem = _sanitize_stem(project_path.stem)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return f"{prefix}_{stem}_{stamp}.html"


def _load_schematic(path: Path) -> SchematicModel:
    if path.is_file() and path.suffix.lower() == ".esch2":
        return parse_esch2_sheet(path)
    return parse_eprj3_project(path)


def _load_optional_pcb(target_path: Path) -> PcbParasiticModel | None:
    try:
        if target_path.is_file() and target_path.suffix.lower() in {".epro2", ".epru"}:
            return parse_epcb2(target_path)
        pcb_file = find_project_pcb(target_path)
        if pcb_file is not None and pcb_file.is_file():
            return parse_epcb2(pcb_file)
    except (OSError, ValueError):
        return None
    return None


def _infer_rail_voltage(net_name: str) -> float:
    upper = net_name.strip().upper()
    if any(tok in upper for tok in ("24V", "V24", "+24")):
        return 24.0
    if any(tok in upper for tok in ("12V", "V12", "+12")):
        return 12.0
    if any(tok in upper for tok in ("9V", "V9", "+9")):
        return 9.0
    if any(tok in upper for tok in ("3V3", "3.3V", "+3.3", "VDD_3V3", "V3V3")):
        return 3.3
    if any(tok in upper for tok in ("1V8", "1.8V", "+1.8")):
        return 1.8
    return 5.0


def _build_multidomain_op_request(model: SchematicModel) -> SimulationRequest:
    supply_candidates: list[tuple[int, str, str]] = []
    for net_name, net_obj in model.nets.items():
        if net_obj.is_ground or net_obj.spice_node == "0":
            continue
        upper = net_name.upper()
        if upper in ("VBUS", "V12_IN", "VIN_12V", "VIN", "12V", "24V", "+12V", "+24V"):
            supply_candidates.append((3, net_name, net_obj.spice_node))
        elif net_obj.is_power or upper in (
            "VCC",
            "VDD",
            "5V",
            "+5V",
            "VCC_5V",
            "3V3",
            "+3V3",
            "VDD_3V3",
        ):
            supply_candidates.append((2, net_name, net_obj.spice_node))

    if supply_candidates:
        supply_candidates.sort(key=lambda item: (-item[0], item[1]))
        _, rail_name, spice_node = supply_candidates[0]
        dc_v = _infer_rail_voltage(rail_name)
        return SimulationRequest(
            sim_type="op",
            stimuli=[
                StimulusSpec(
                    name="VSUP_MD",
                    node_pos=spice_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": dc_v},
                )
            ],
            probe_nodes=[],
        )

    for net_obj in model.nets.values():
        if not net_obj.is_ground and net_obj.spice_node != "0":
            return SimulationRequest(
                sim_type="op",
                stimuli=[
                    StimulusSpec(
                        name="V1",
                        node_pos=net_obj.spice_node,
                        node_neg="0",
                        kind="dc",
                        params={"dc": 3.3},
                    )
                ],
                probe_nodes=[],
            )
    return SimulationRequest(sim_type="op", stimuli=[], probe_nodes=[])


def _pick_primary_pdn_rail(model: SchematicModel) -> str:
    gnd_nets = {name for name, net in model.nets.items() if net.is_ground or net.spice_node == "0"}
    cap_counts: dict[str, int] = {}
    for comp in model.components:
        des = comp.designator.strip().upper()
        if not des.startswith("C") or des.startswith(("CN", "CON", "CONN")):
            continue
        pin_nets = [p.net_name for p in comp.pins if p.connected and p.net_name]
        if not any(n in gnd_nets for n in pin_nets):
            continue
        for n in pin_nets:
            if n not in gnd_nets:
                cap_counts[n] = cap_counts.get(n, 0) + 1

    def _rail_priority(net_name: str) -> tuple[int, int, int, str]:
        net_obj = model.nets.get(net_name)
        is_pwr = 1 if (net_obj and net_obj.is_power) else 0
        upper = net_name.upper()
        preferred = (
            1
            if any(tok in upper for tok in ("3V3", "VDD", "VCC", "5V", "VBUS", "12V", "24V", "VOUT"))
            else 0
        )
        return (cap_counts.get(net_name, 0), is_pwr, preferred, net_name)

    non_gnd = [
        name for name, net in model.nets.items() if not net.is_ground and net.spice_node != "0"
    ]
    if not non_gnd:
        return "VCC"
    non_gnd.sort(key=_rail_priority, reverse=True)
    return non_gnd[0]


def _resolve_safe_report_path(report_dir: Path, raw_filename: str) -> tuple[Path | None, int]:
    """Validate and resolve a `/reports/<filename>` target strictly inside ``report_dir``.

    Returns ``(resolved_path, HTTPStatus)``; on path traversal returns ``(None, 403)``,
    and when missing returns ``(None, 404)``.
    """
    decoded = unquote(raw_filename)
    if (
        not decoded
        or "\x00" in decoded
        or "/" in decoded
        or "\\" in decoded
        or ".." in decoded
        or Path(decoded).is_absolute()
    ):
        return None, HTTPStatus.FORBIDDEN

    base_dir = report_dir.resolve()
    candidate = (base_dir / decoded).resolve()
    try:
        rel = candidate.relative_to(base_dir)
    except ValueError:
        return None, HTTPStatus.FORBIDDEN
    if len(rel.parts) != 1:
        return None, HTTPStatus.FORBIDDEN
    if not candidate.is_file():
        return None, HTTPStatus.NOT_FOUND
    return candidate, HTTPStatus.OK


class ExtBridgeServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding report directory and latest-report state."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        report_dir: Path,
    ) -> None:
        self.report_dir = report_dir.resolve()
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self._state_lock = threading.Lock()
        self._latest_report: Path | None = None
        super().__init__(server_address, _ExtBridgeRequestHandler)

    def record_latest_report(self, path: Path) -> None:
        with self._state_lock:
            self._latest_report = path.resolve()

    def get_latest_report(self) -> Path | None:
        with self._state_lock:
            if self._latest_report is not None and self._latest_report.is_file():
                return self._latest_report
        html_files = [p for p in self.report_dir.glob("*.html") if p.is_file()]
        if not html_files:
            return None
        html_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return html_files[0].resolve()


class _ExtBridgeRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the local JLCEDA Pro extension bridge."""

    server: ExtBridgeServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean during automated tests and CLI sessions.
        return

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, html_bytes: bytes) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.end_headers()
        self.wfile.write(html_bytes)

    def _read_json_body(self) -> tuple[dict[str, Any] | None, str | None]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}, None
        try:
            length = int(raw_len)
        except ValueError:
            return None, "请求头 Content-Length 非法"
        if length < 0 or length > _MAX_BODY_BYTES:
            return None, "请求体大小超出允许范围"
        raw = self.rfile.read(length)
        if not raw:
            return {}, None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, f"JSON 请求体解析失败: {exc}"
        if not isinstance(parsed, dict):
            return None, "请求体必须为 JSON 对象"
        return parsed, None

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        raw_path = urlsplit(self.path).path

        if raw_path == "/health":
            cfg = load_config()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "qingpingdiao",
                    "version": __version__,
                    "ngspice_ready": cfg.ngspice_path is not None,
                },
            )
            return

        if raw_path == "/api/latest-report":
            latest = self.server.get_latest_report()
            if latest is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "尚无已生成的中文分析报告"},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "filename": latest.name,
                    "html_path": latest.as_posix(),
                    "report_url": f"/reports/{latest.name}",
                },
            )
            return

        if raw_path.startswith("/reports/"):
            rel_part = raw_path[len("/reports/") :]
            target, status = _resolve_safe_report_path(self.server.report_dir, rel_part)
            if target is None:
                msg = (
                    "非法报告路径，拒绝访问"
                    if status == HTTPStatus.FORBIDDEN
                    else "请求的报告文件不存在"
                )
                self._send_json(status, {"ok": False, "error": msg})
                return
            self._send_html(HTTPStatus.OK, target.read_bytes())
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口路径: {raw_path}"})

    def do_POST(self) -> None:
        parsed_url = urlsplit(self.path)
        raw_path = parsed_url.path
        body, err = self._read_json_body()
        if err is not None or body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": err or "无效请求"})
            return
        for key, vals in parse_qs(parsed_url.query).items():
            if not vals or key in body:
                continue
            val = vals[0]
            if key in {"open_in_browser", "run_eva", "run_sim"}:
                body[key] = val.lower() in {"1", "true", "yes"}
            else:
                body[key] = val

        try:
            if raw_path == "/api/audit":
                self._handle_audit(body)
            elif raw_path == "/api/multidomain":
                self._handle_multidomain(body)
            elif raw_path == "/api/stability":
                self._handle_stability(body)
            elif raw_path == "/api/diff":
                self._handle_diff(body)
            else:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": f"未知接口路径: {raw_path}"},
                )
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"工程文件不存在: {exc}"})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": f"分析执行失败: {exc}"},
            )

    def _maybe_open_report_in_browser(self, body: dict[str, Any], filename: str) -> None:
        if not bool(body.get("open_in_browser", False)):
            return
        host, port = self.server.server_address[:2]
        url = f"http://{host}:{port}/reports/{filename}"
        try:
            webbrowser.open(url)
        except (OSError, webbrowser.Error):
            return

    def _require_project_path(self, body: dict[str, Any], key: str = "project_path") -> Path:
        raw = str(body.get(key) or "").strip()
        if not raw:
            raise ValueError(f"缺少必填参数: {key}")
        path = Path(raw)
        if not path.exists():
            raise FileNotFoundError(raw)
        return path

    def _handle_audit(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.board_audit import audit_board_project

        project_path = self._require_project_path(body, "project_path")
        max_modules = int(body.get("max_modules", 6))
        run_eva = bool(body.get("run_eva", True))

        filename = _make_report_filename("audit", project_path)
        html_path = self.server.report_dir / filename

        report = audit_board_project(
            project_path,
            max_modules=max_modules,
            run_eva=run_eva,
            auto_fix=False,
            html_out=html_path,
        )
        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        payload = report.model_dump(mode="json")
        payload.update(
            {
                "ok": True,
                "html_path": html_path.as_posix(),
                "report_url": f"/reports/{filename}",
            }
        )
        self._send_json(HTTPStatus.OK, payload)

    def _handle_multidomain(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.multidomain import (
            analyze_junction_thermal,
            analyze_multirail_pdn,
            analyze_pdn_impedance,
            auto_analyze_switching_emi,
            render_multidomain_html,
            run_multidomain_op_with_fallback,
        )

        project_path = self._require_project_path(body, "project_path")
        ambient_temp_c = float(body.get("ambient_temp_c", 85.0))
        target_z_ohm = float(body.get("target_z_ohm", 0.5))
        explicit_rail = str(body.get("rail_net") or "").strip()

        model = _load_schematic(project_path)
        pcb_model = _load_optional_pcb(project_path)
        resolved = resolve_models(model)
        op_req = _build_multidomain_op_request(model)
        sim_runner = NgspiceRunner()
        sim_res, thermal_model = run_multidomain_op_with_fallback(
            model, resolved, op_req, sim_runner
        )

        thermal = analyze_junction_thermal(thermal_model, sim_res, ambient_temp_c=ambient_temp_c)

        multi_pdn = None
        emi = None
        if explicit_rail:
            selected_rail = explicit_rail
            pdn = analyze_pdn_impedance(
                model,
                selected_rail,
                pcb_model=pcb_model,
                target_z_ohm=target_z_ohm,
            )
        else:
            multi_pdn = analyze_multirail_pdn(
                model,
                pcb_model=pcb_model,
                target_z_ohm=target_z_ohm,
            )
            emi = auto_analyze_switching_emi(model, sim_runner, resolved=resolved)
            preferred_rail = _pick_primary_pdn_rail(model)
            matched_pdn = next(
                (item for item in multi_pdn.results if item.rail_net == preferred_rail),
                None,
            )
            if matched_pdn is not None:
                selected_rail = matched_pdn.rail_net
                pdn = matched_pdn
            elif multi_pdn.results:
                pdn = multi_pdn.results[0]
                selected_rail = pdn.rail_net
            else:
                selected_rail = preferred_rail
                pdn = analyze_pdn_impedance(
                    model,
                    selected_rail,
                    pcb_model=pcb_model,
                    target_z_ohm=target_z_ohm,
                )

        project_title = model.project_name or project_path.stem
        filename = _make_report_filename("multidomain", project_path)
        html_path = self.server.report_dir / filename
        html_text = render_multidomain_html(
            project_title,
            thermal=thermal,
            pdn=pdn,
            multi_pdn=multi_pdn,
            emi=emi,
        )
        html_path.write_text(html_text, encoding="utf-8")
        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "project_name": project_title,
                "simulation_ok": sim_res.ok,
                "simulation_error": sim_res.error,
                "rail_net": selected_rail,
                "pcb_found": pcb_model.pcb_path if pcb_model is not None else None,
                "thermal": thermal.model_dump(mode="json"),
                "pdn": pdn.model_dump(mode="json"),
                "multi_pdn": multi_pdn.model_dump(mode="json") if multi_pdn is not None else None,
                "emi": emi.model_dump(mode="json") if emi is not None else None,
                "html_path": html_path.as_posix(),
                "report_url": f"/reports/{filename}",
            },
        )

    def _handle_stability(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.stability import (
            analyze_loop_stability,
            render_stability_html,
        )

        project_path = self._require_project_path(body, "project_path")
        target_ic = body.get("target_ic")
        target_ic_str = str(target_ic).strip() if target_ic else None
        break_node = body.get("break_node")
        break_node_str = str(break_node).strip() if break_node else None

        model = _load_schematic(project_path)
        result = analyze_loop_stability(
            model,
            target_ic=target_ic_str,
            break_node=break_node_str,
        )

        project_title = model.project_name or project_path.stem
        filename = _make_report_filename("stability", project_path)
        html_path = self.server.report_dir / filename
        html_text = render_stability_html(project_title, result)
        html_path.write_text(html_text, encoding="utf-8")
        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        payload = result.model_dump(mode="json")
        payload.update(
            {
                "project_name": project_title,
                "html_path": html_path.as_posix(),
                "report_url": f"/reports/{filename}",
            }
        )
        self._send_json(HTTPStatus.OK, payload)

    def _handle_diff(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.project_diff import diff_projects

        before_path = self._require_project_path(body, "before_path")
        after_path = self._require_project_path(body, "after_path")
        run_sim = bool(body.get("run_sim", True))

        filename = _make_report_filename("diff", after_path)
        html_path = self.server.report_dir / filename

        report = diff_projects(
            before_path,
            after_path,
            run_sim=run_sim,
            html_out=html_path,
        )
        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        payload = report.model_dump(mode="json")
        payload.update(
            {
                "ok": True,
                "html_path": html_path.as_posix(),
                "report_url": f"/reports/{filename}",
            }
        )
        self._send_json(HTTPStatus.OK, payload)


def create_ext_server(
    host: str = DEFAULT_EXT_HOST,
    port: int = DEFAULT_EXT_PORT,
    report_dir: Path | None = None,
) -> ExtBridgeServer:
    """Create (without starting) the local loopback HTTP bridge server for JLCEDA Pro."""
    clean_host = host.strip()
    if clean_host not in _ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"出于安全限制，清平调扩展桥接仅允许绑定本机回环地址 (127.0.0.1)，收到: {host!r}"
        )
    resolved_dir = Path(report_dir) if report_dir is not None else _default_report_dir()
    return ExtBridgeServer((clean_host, int(port)), report_dir=resolved_dir)


def serve_extension_bridge(
    host: str = DEFAULT_EXT_HOST,
    port: int = DEFAULT_EXT_PORT,
    report_dir: Path | None = None,
) -> None:
    """Start the local JLCEDA Pro extension bridge server and serve until interrupted."""
    server = create_ext_server(host=host, port=port, report_dir=report_dir)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


__all__ = [
    "DEFAULT_EXT_HOST",
    "DEFAULT_EXT_PORT",
    "ExtBridgeServer",
    "create_ext_server",
    "serve_extension_bridge",
]
