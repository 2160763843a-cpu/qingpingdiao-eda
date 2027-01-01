"""Local HTTP bridge server for the JLCEDA Pro `.eext` extension (`qpd serve-ext`).

Uses Python's standard library ``http.server.ThreadingHTTPServer`` (zero extra dependencies)
and binds strictly to loopback (default ``127.0.0.1:49630``). Every analysis endpoint invokes
real ``qingpingdiao`` parsing and ``ngspice`` simulation engines—never mocked or preset data.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import tempfile
import threading
import webbrowser
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from qingpingdiao import __version__
from qingpingdiao.config import load_config
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner

DEFAULT_EXT_HOST = "127.0.0.1"
DEFAULT_EXT_PORT = 49630

_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ALLOWED_ORIGIN_DOMAINS = (
    "lceda.cn",
    "oshwhub.com",
    "easyeda.com",
    "jlc-ext.com",
)
_ALLOWED_PROJECT_SUFFIXES = frozenset({".epro2", ".epru", ".eprj3", ".esch2"})
_ALLOWED_UPLOAD_SUFFIXES = frozenset({".epro2", ".epru", ".esch2"})
_ALLOWED_BOM_SUFFIXES = frozenset({".csv", ".tsv"})
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_\-]+")
_MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB JSON payload guard
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB live project snapshot upload guard
_LATEST_ECO_FILENAME = "latest_eco.json"
_UNVERIFIED_ECO_ERROR = "拒绝未通过真实 ngspice 仿真验证的改参提案"


def _is_allowed_host_header(raw_host: str | None) -> bool:
    """Allow only loopback ``Host`` headers to mitigate DNS rebinding."""
    if not raw_host or not raw_host.strip():
        return True
    try:
        hostname = urlsplit(f"//{raw_host.strip()}").hostname
    except ValueError:
        return False
    return bool(hostname and hostname.lower() in _ALLOWED_LOOPBACK_HOSTS)


def _is_allowed_origin(raw_origin: str | None) -> bool:
    """Allow missing/desktop-sandbox origins, loopback, and official JLCEDA web origins.

    Rejects arbitrary third-party ``http(s)://`` web pages from calling the local bridge.
    """
    if not raw_origin or not raw_origin.strip():
        return True
    origin = raw_origin.strip()
    if origin.lower() == "null":
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        # Desktop Electron / WebView clients (e.g. file://, app://, custom scheme).
        return True
    hostname = (parsed.hostname or "").lower()
    if hostname in _ALLOWED_LOOPBACK_HOSTS:
        return True
    return any(hostname == d or hostname.endswith(f".{d}") for d in _ALLOWED_ORIGIN_DOMAINS)


def _default_report_dir() -> Path:
    env_dir = os.environ.get("QPD_EXT_REPORT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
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


from qingpingdiao.pipelines import (
    build_multidomain_op_request as _build_multidomain_op_request,  # noqa: F401
)
from qingpingdiao.pipelines import (
    infer_rail_voltage as _infer_rail_voltage,  # noqa: F401
)
from qingpingdiao.pipelines import (
    load_optional_pcb as _load_optional_pcb,
)
from qingpingdiao.pipelines import (
    pick_primary_pdn_rail as _pick_primary_pdn_rail,
)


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


def _normalize_eco_changes(raw_changes: Any) -> list[dict[str, str]]:
    """Validate and normalize ECO parameter changes into a uniform schema."""
    if not isinstance(raw_changes, list) or not raw_changes:
        raise ValueError("改参提案缺少有效的器件修改项 (changes)")
    normalized: list[dict[str, str]] = []
    for idx, item in enumerate(raw_changes):
        if not isinstance(item, dict):
            raise TypeError(f"第 {idx + 1} 条改参记录必须为 JSON 对象")
        designator = str(item.get("designator") or "").strip()
        new_value = str(item.get("new_value") or "").strip()
        if not designator or not new_value:
            raise ValueError(f"第 {idx + 1} 条改参记录缺少 designator 或 new_value")
        old_value = str(item.get("old_value") or "").strip()
        lcsc_part = str(
            item.get("lcsc_part") or item.get("supplier_part") or ""
        ).strip()
        reason = str(item.get("reason") or "").strip()
        normalized.append(
            {
                "designator": designator,
                "old_value": old_value,
                "new_value": new_value,
                "lcsc_part": lcsc_part,
                "reason": reason,
            }
        )
    return normalized


def _validate_verified_eco_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure an ECO proposal passed real ngspice verification and has valid changes."""
    if not isinstance(payload, dict):
        raise TypeError("改参提案必须为 JSON 对象")
    if payload.get("verified_pass") is not True:
        raise ValueError(_UNVERIFIED_ECO_ERROR)
    changes = _normalize_eco_changes(payload.get("changes"))
    project_name = str(payload.get("project_name") or "").strip()
    summary = str(payload.get("summary") or "").strip()
    result: dict[str, Any] = {
        "project_name": project_name,
        "verified_pass": True,
        "summary": summary,
        "changes": changes,
        "updated_at": str(
            payload.get("updated_at") or datetime.now(UTC).isoformat()
        ),
    }
    project_path = str(payload.get("project_path") or "").strip()
    if project_path:
        result["project_path"] = project_path
    return result


def _write_json_atomic(target_path: Path, payload: dict[str, Any], prefix: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=prefix,
            suffix=".tmp",
            delete=False,
        ) as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
            tmp_path = Path(fh.name)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def save_verified_eco_proposal(report_dir: Path, payload: dict[str, Any]) -> Path:
    """Atomically save a verified ECO proposal to ``report_dir / 'latest_eco.json'``.

    Also mirrors the proposal under ``report_dir / 'eco_proposals' / '<project>.json'``
    when ``project_name`` is present so multi-project lookups can match by project.

    Raises ``ValueError`` unless ``payload["verified_pass"] is True`` and
    ``payload["changes"]`` is a non-empty list of valid parameter updates.
    """
    validated = _validate_verified_eco_payload(payload)
    target_dir = Path(report_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / _LATEST_ECO_FILENAME
    _write_json_atomic(target_path, validated, prefix="latest_eco_")

    proj_name = str(validated.get("project_name") or "").strip()
    if proj_name:
        proj_key = _sanitize_stem(proj_name).lower()
        per_proj_path = target_dir / "eco_proposals" / f"{proj_key}.json"
        _write_json_atomic(per_proj_path, validated, prefix=f"eco_{proj_key}_")
    return target_path


class ExtBridgeServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding report directory, optional auth token, and latest-report state."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        report_dir: Path,
        auth_token: str | None = None,
    ) -> None:
        self.report_dir = report_dir.resolve()
        self.report_dir.mkdir(parents=True, exist_ok=True)
        cleaned_token = auth_token.strip() if isinstance(auth_token, str) else ""
        self.auth_token: str | None = cleaned_token or None
        self._state_lock = threading.Lock()
        self._latest_report: Path | None = None
        self._cross_probe_queue: list[dict[str, Any]] = []
        self._cross_probe_seq = 0
        super().__init__(server_address, _ExtBridgeRequestHandler)

    def enqueue_cross_probe(
        self,
        *,
        designators: list[str],
        nets: list[str],
        pins: list[str],
    ) -> dict[str, Any]:
        with self._state_lock:
            self._cross_probe_seq += 1
            item: dict[str, Any] = {
                "id": self._cross_probe_seq,
                "designators": designators,
                "nets": nets,
                "pins": pins,
            }
            self._cross_probe_queue.append(item)
            if len(self._cross_probe_queue) > 16:
                self._cross_probe_queue = self._cross_probe_queue[-16:]
            return item

    def pop_cross_probe(self) -> dict[str, Any] | None:
        with self._state_lock:
            if not self._cross_probe_queue:
                return None
            return self._cross_probe_queue.pop(0)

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

    server: ExtBridgeServer

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean during automated tests and CLI sessions.
        return

    def _send_cors_headers(self) -> None:
        raw_origin = self.headers.get("Origin")
        if raw_origin and _is_allowed_origin(raw_origin):
            self.send_header("Access-Control-Allow-Origin", raw_origin.strip())
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-QPD-Token")

    def _reject_if_untrusted_client(self) -> bool:
        """Return True (and send 403) when ``Host`` or ``Origin`` fails loopback/origin policy."""
        raw_host = self.headers.get("Host")
        if not _is_allowed_host_header(raw_host):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": f"非法 Host 请求头，仅允许本机回环访问: {raw_host!r}"},
            )
            return True
        raw_origin = self.headers.get("Origin")
        if not _is_allowed_origin(raw_origin):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": f"拒绝来自未授权站点的跨域请求: {raw_origin!r}"},
            )
            return True
        return False

    def _reject_if_unauthorized(self) -> bool:
        """Return True (and send 401) when ``auth_token`` is configured and request lacks a match."""
        expected = self.server.auth_token
        if not expected:
            return False
        supplied = (self.headers.get("X-QPD-Token") or "").strip()
        if not supplied:
            query_tokens = parse_qs(urlsplit(self.path).query).get("token")
            if query_tokens:
                supplied = query_tokens[0].strip()
        if not supplied or not hmac.compare_digest(supplied, expected):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {
                    "ok": False,
                    "error": "未授权访问：缺少或错误的访问令牌（请通过 X-QPD-Token 请求头或 token 参数提供）",
                },
            )
            return True
        return False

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

    def _read_request_body(self, max_bytes: int) -> bytes:
        """Read HTTP request body supporting both ``Content-Length`` and ``Transfer-Encoding: chunked``.

        JLCEDA Pro's ``eda.sys_ClientUrl.request`` transmits POST payloads using
        HTTP/1.1 chunked transfer encoding without a ``Content-Length`` header.
        """
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks: list[bytes] = []
            total = 0
            while True:
                size_line = self.rfile.readline(65536)
                if not size_line:
                    break
                size_token = size_line.split(b";", 1)[0].strip()
                if not size_token:
                    continue
                try:
                    chunk_size = int(size_token, 16)
                except ValueError as exc:
                    raise ValueError("分块传输头格式非法") from exc
                if chunk_size < 0:
                    raise ValueError("分块大小非法")
                if chunk_size == 0:
                    # Drain trailing CRLF / trailer headers until blank line
                    while True:
                        trailer = self.rfile.readline(65536)
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                total += chunk_size
                if total > max_bytes:
                    raise ValueError("请求体大小超出允许范围")
                chunk = self.rfile.read(chunk_size)
                if len(chunk) < chunk_size:
                    raise ValueError("分块传输数据不完整")
                chunks.append(chunk)
                # Consume trailing CRLF after each chunk
                self.rfile.readline(4)
            return b"".join(chunks)

        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("请求头 Content-Length 非法") from exc
        if length < 0 or length > max_bytes:
            raise ValueError("请求体大小超出允许范围")
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _read_json_body(self) -> tuple[dict[str, Any] | None, str | None]:
        try:
            raw = self._read_request_body(_MAX_BODY_BYTES)
        except ValueError as exc:
            return None, str(exc)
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
        if self._reject_if_untrusted_client():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self._reject_if_untrusted_client():
            return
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
                    "auth_required": bool(self.server.auth_token),
                },
            )
            return

        if self._reject_if_unauthorized():
            return

        if raw_path == "/api/latest-eco":
            self._handle_latest_eco()
            return

        if raw_path == "/api/cross-probe/pop":
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "item": self.server.pop_cross_probe()},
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
            qs = parse_qs(urlsplit(self.path).query)
            open_vals = qs.get("open_in_browser") or []
            if open_vals and open_vals[0].lower() in {"1", "true", "yes"}:
                self._maybe_open_report_in_browser({"open_in_browser": True}, latest.name)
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
            from qingpingdiao.analysis.ext_workflows import inject_local_cross_probe_script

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
            raw_html = target.read_bytes()
            if target.suffix.lower() in {".html", ".htm"}:
                raw_html = inject_local_cross_probe_script(raw_html)
            self._send_html(HTTPStatus.OK, raw_html)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"未知接口路径: {raw_path}"})

    def do_POST(self) -> None:
        if self._reject_if_untrusted_client():
            return
        if self._reject_if_unauthorized():
            return
        parsed_url = urlsplit(self.path)
        raw_path = parsed_url.path

        if raw_path == "/api/upload-project":
            try:
                self._handle_upload_project(parsed_url.query)
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": f"工程快照保存失败: {exc}"},
                )
            return

        body, err = self._read_json_body()
        if err is not None or body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": err or "无效请求"})
            return
        for key, vals in parse_qs(parsed_url.query).items():
            if not vals or key == "token" or key in body:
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
            elif raw_path == "/api/propose-eco":
                self._handle_propose_eco(body)
            elif raw_path == "/api/mcu-control":
                self._handle_mcu_control(body)
            elif raw_path == "/api/ai-tune":
                self._handle_ai_tune(body)
            elif raw_path == "/api/cross-probe":
                self._handle_cross_probe(body)
            else:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": f"未知接口路径: {raw_path}"},
                )
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"工程文件不存在: {exc}"})
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": f"分析执行失败: {exc}"},
            )

    def _handle_upload_project(self, query_str: str) -> None:
        """Accept an exported ``.epro2`` / ``.epru`` / ``.esch2`` snapshot from JLCEDA Pro."""
        raw_bytes = self._read_request_body(_MAX_UPLOAD_BYTES)
        if not raw_bytes:
            raise ValueError("上传的工程快照为空")

        content_type = (self.headers.get("Content-Type") or "").lower()
        qs = parse_qs(query_str)
        raw_filename = (qs.get("filename") or [""])[0].strip()

        if "application/json" in content_type:
            try:
                payload = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"JSON 快照解析失败: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError("JSON 快照必须为对象")
            raw_filename = str(payload.get("filename") or raw_filename or "current_project.epro2").strip()
            b64 = str(payload.get("content_base64") or "").strip()
            if not b64:
                raise ValueError("缺少必填字段: content_base64")
            try:
                file_bytes = base64.b64decode(b64, validate=True)
            except Exception as exc:
                raise ValueError(f"Base64 工程数据解码失败: {exc}") from exc
        else:
            file_bytes = raw_bytes
            if not raw_filename:
                raw_filename = "current_project.epro2"

        if not file_bytes:
            raise ValueError("上传的工程快照为空")

        safe_name = Path(unquote(raw_filename)).name
        suffix = Path(safe_name).suffix.lower() or ".epro2"
        if suffix not in _ALLOWED_UPLOAD_SUFFIXES:
            allowed = ", ".join(sorted(_ALLOWED_UPLOAD_SUFFIXES))
            raise ValueError(f"不支持的快照文件类型: {suffix}（仅支持 {allowed}）")

        stem = _sanitize_stem(Path(safe_name).stem)
        snap_dir = self.server.report_dir / "_snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (snap_dir / f"{stem}{suffix}").resolve()

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=snap_dir,
                prefix=f"{stem}_",
                suffix=".tmp",
                delete=False,
            ) as fh:
                fh.write(file_bytes)
                fh.flush()
                os.fsync(fh.fileno())
                tmp_path = Path(fh.name)
            os.replace(tmp_path, dest_path)
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "filename": dest_path.name,
                "project_path": dest_path.as_posix(),
                "size": len(file_bytes),
            },
        )

    def _maybe_open_report_in_browser(self, body: dict[str, Any], filename: str) -> None:
        if not bool(body.get("open_in_browser", False)):
            return
        raw_host, port = self.server.server_address[:2]
        host = (
            raw_host.decode("utf-8", errors="replace")
            if isinstance(raw_host, (bytes, bytearray))
            else str(raw_host)
        )
        url = f"http://{host}:{port}/reports/{filename}"
        if self.server.auth_token:
            url = f"{url}?token={quote(self.server.auth_token, safe='')}"
        try:
            webbrowser.open(url)
        except (OSError, webbrowser.Error):
            return

    def _require_project_path(self, body: dict[str, Any], key: str = "project_path") -> Path:
        raw = str(body.get(key) or "").strip()
        if not raw:
            raise ValueError(f"缺少必填参数: {key}")
        if "\x00" in raw:
            raise ValueError(f"非法工程路径: {key}")
        path = Path(raw)
        if not path.exists():
            raise FileNotFoundError(raw)
        if path.is_file():
            if path.suffix.lower() not in _ALLOWED_PROJECT_SUFFIXES:
                allowed = ", ".join(sorted(_ALLOWED_PROJECT_SUFFIXES))
                raise ValueError(f"不支持的工程文件类型: {path.suffix or '(无后缀)'}（仅支持 {allowed}）")
            return path
        if path.is_dir():
            has_marker = (
                (path / "project.json").is_file()
                or (path / "SHEET").is_dir()
                or any(
                    p.is_file() and p.suffix.lower() in _ALLOWED_PROJECT_SUFFIXES
                    for p in path.iterdir()
                )
            )
            if not has_marker:
                raise ValueError(f"目录不包含有效的嘉立创EDA工程文件: {raw}")
            return path
        raise ValueError(f"非法工程路径类型: {raw}")

    def _optional_bom_path(self, body: dict[str, Any], key: str = "bom_csv_path") -> Path | None:
        raw = str(body.get(key) or "").strip()
        if not raw:
            return None
        if "\x00" in raw:
            raise ValueError(f"非法 BOM 路径: {key}")
        path = Path(raw)
        if not path.exists():
            raise FileNotFoundError(raw)
        if not path.is_file() or path.suffix.lower() not in _ALLOWED_BOM_SUFFIXES:
            allowed = ", ".join(sorted(_ALLOWED_BOM_SUFFIXES))
            raise ValueError(f"不支持的 BOM 文件类型: {path.suffix or '(无后缀)'}（仅支持 {allowed}）")
        return path

    def _handle_audit(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.board_audit import audit_board_project

        project_path = self._require_project_path(body, "project_path")
        bom_path = self._optional_bom_path(body)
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
            bom_csv_path=bom_path,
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
        if bom_path is not None:
            payload["bom_csv_path"] = bom_path.as_posix()
        self._send_json(HTTPStatus.OK, payload)

    def _handle_multidomain(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.multidomain import (
            analyze_multirail_pdn,
            analyze_pdn_impedance,
            auto_analyze_switching_emi,
            render_multidomain_html,
            run_partitioned_thermal_audit,
        )

        project_path = self._require_project_path(body, "project_path")
        bom_path = self._optional_bom_path(body)
        ambient_temp_c = float(body.get("ambient_temp_c", 85.0))
        target_z_ohm = float(body.get("target_z_ohm", 0.5))
        explicit_rail = str(body.get("rail_net") or "").strip()

        model = _load_schematic(project_path)
        bom_report = None
        if bom_path is not None:
            from qingpingdiao.eda.bom_enrichment import enrich_schematic_from_bom_csv

            model, bom_report = enrich_schematic_from_bom_csv(model, bom_path)
        pcb_model = _load_optional_pcb(project_path)
        resolved = resolve_models(model)
        sim_runner = NgspiceRunner()
        thermal = run_partitioned_thermal_audit(
            model,
            resolved,
            sim_runner,
            ambient_temp_c=ambient_temp_c,
        )
        sim_ok = thermal.status != "N/A"
        sim_error = None if sim_ok else thermal.summary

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
            project_path=project_path.as_posix(),
        )
        html_path.write_text(html_text, encoding="utf-8")
        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        resp_payload: dict[str, Any] = {
            "ok": True,
            "project_name": project_title,
            "simulation_ok": sim_ok,
            "simulation_error": sim_error,
            "rail_net": selected_rail,
            "pcb_found": pcb_model.pcb_path if pcb_model is not None else None,
            "thermal": thermal.model_dump(mode="json"),
            "pdn": pdn.model_dump(mode="json"),
            "multi_pdn": multi_pdn.model_dump(mode="json") if multi_pdn is not None else None,
            "emi": emi.model_dump(mode="json") if emi is not None else None,
            "html_path": html_path.as_posix(),
            "report_url": f"/reports/{filename}",
        }
        if bom_report is not None:
            resp_payload["bom_enrichment"] = bom_report.model_dump(mode="json")
        self._send_json(HTTPStatus.OK, resp_payload)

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
        html_text = render_stability_html(
            project_title,
            result,
            project_path=project_path.as_posix(),
        )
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
        verify_official_cli = bool(body.get("verify_official_cli", False))
        official_drc = body.get("official_drc")

        filename = _make_report_filename("diff", after_path)
        html_path = self.server.report_dir / filename

        report = diff_projects(
            before_path,
            after_path,
            run_sim=run_sim,
            verify_official_cli=verify_official_cli,
            official_drc_override=official_drc if isinstance(official_drc, dict) else None,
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

    def _handle_latest_eco(self) -> None:
        qs = parse_qs(urlsplit(self.path).query)
        req_proj = (qs.get("project_name") or [""])[0].strip()
        eco_file = self.server.report_dir / _LATEST_ECO_FILENAME
        if req_proj:
            proj_key = _sanitize_stem(req_proj).lower()
            per_proj_file = self.server.report_dir / "eco_proposals" / f"{proj_key}.json"
            if per_proj_file.is_file():
                eco_file = per_proj_file
        if not eco_file.is_file():
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {
                    "ok": False,
                    "error": "尚无已验证的改参提案，请先运行 qpd tune 或 qpd run",
                },
            )
            return
        try:
            raw_payload = json.loads(eco_file.read_text(encoding="utf-8"))
            validated = _validate_verified_eco_payload(raw_payload)
        except (OSError, json.JSONDecodeError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f"已保存的改参提案文件损坏: {exc}"},
            )
            return
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "project_name": validated["project_name"],
                "verified_pass": True,
                "summary": validated["summary"],
                "changes": validated["changes"],
            },
        )

    def _handle_propose_eco(self, body: dict[str, Any]) -> None:
        project_path: Path | None = None
        if str(body.get("project_path") or "").strip():
            project_path = self._require_project_path(body, "project_path")

        proposal: dict[str, Any]
        raw_eco_path = str(body.get("eco_path") or "").strip()
        if raw_eco_path:
            if "\x00" in raw_eco_path:
                raise ValueError("非法改参提案路径: eco_path")
            eco_src = Path(raw_eco_path)
            if not eco_src.exists():
                raise FileNotFoundError(raw_eco_path)
            if not eco_src.is_file() or eco_src.suffix.lower() != ".json":
                raise ValueError("eco_path 必须是存在的 .json 改参提案文件")
            try:
                loaded = json.loads(eco_src.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"解析 eco_path JSON 失败: {exc}") from exc
            if not isinstance(loaded, dict):
                raise ValueError("eco_path 内容必须为 JSON 对象")
            proposal = dict(loaded)
            if "verified_pass" in body and body.get("verified_pass") is not True:
                proposal["verified_pass"] = body.get("verified_pass")
            if not proposal.get("project_name") and body.get("project_name"):
                proposal["project_name"] = body["project_name"]
            if not proposal.get("summary") and body.get("summary"):
                proposal["summary"] = body["summary"]
        else:
            proposal = dict(body)

        if project_path is not None:
            proposal.setdefault("project_path", project_path.as_posix())
            if not str(proposal.get("project_name") or "").strip():
                proposal["project_name"] = project_path.stem

        with self.server._state_lock:
            saved_path = save_verified_eco_proposal(self.server.report_dir, proposal)
        validated = _validate_verified_eco_payload(proposal)
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "project_name": validated["project_name"],
                "verified_pass": True,
                "summary": validated["summary"],
                "changes": validated["changes"],
                "eco_file": saved_path.as_posix(),
            },
        )

    def _handle_mcu_control(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.ext_workflows import run_mcu_control_report

        project_path = self._require_project_path(body, "project_path")
        mode = str(body.get("mode") or "auto").strip()
        f_ctrl_hz = float(body.get("f_ctrl_hz", 20_000.0))
        i_target_a = float(body.get("i_target_a", 20.0))
        raw_vref = body.get("v_ref_v")
        v_ref_v = float(raw_vref) if raw_vref is not None else None

        payload, html_text = run_mcu_control_report(
            project_path,
            mode=mode,
            f_ctrl_hz=f_ctrl_hz,
            i_target_a=i_target_a,
            v_ref_v=v_ref_v,
        )
        filename = _make_report_filename("mcu_control", project_path)
        html_path = self.server.report_dir / filename
        html_path.write_text(html_text, encoding="utf-8")
        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        payload.update(
            {
                "html_path": html_path.as_posix(),
                "report_url": f"/reports/{filename}",
            }
        )
        self._send_json(HTTPStatus.OK, payload)

    def _handle_ai_tune(self, body: dict[str, Any]) -> None:
        from qingpingdiao.analysis.ext_workflows import run_ai_goal_tune

        project_path = self._require_project_path(body, "project_path")
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ValueError("缺少必填参数: goal（请输入中文或英文调优目标）")
        active_project_name = str(body.get("active_project_name") or "").strip()
        provider = str(body.get("provider") or "").strip() or None
        raw_models = str(body.get("models_path") or "").strip()
        models_path = Path(raw_models) if raw_models else None

        filename = _make_report_filename("ai_tune", project_path)
        html_path = self.server.report_dir / filename

        payload = run_ai_goal_tune(
            project_path,
            goal,
            html_out=html_path,
            active_project_name=active_project_name,
            provider=provider,
            models_path=models_path,
        )
        changes = payload.get("changes") or []
        if payload.get("verified_pass") and changes:
            with self.server._state_lock:
                eco_file = save_verified_eco_proposal(
                    self.server.report_dir,
                    {
                        "project_name": payload.get("project_name") or project_path.stem,
                        "project_path": project_path.as_posix(),
                        "verified_pass": True,
                        "summary": payload.get("summary") or f"AI 目标调优验证通过: {goal}",
                        "changes": changes,
                    },
                )
            payload["eco_file"] = eco_file.as_posix()

        self.server.record_latest_report(html_path)
        self._maybe_open_report_in_browser(body, filename)

        payload.update(
            {
                "html_path": html_path.as_posix(),
                "report_url": f"/reports/{filename}",
            }
        )
        self._send_json(HTTPStatus.OK, payload)

    def _handle_cross_probe(self, body: dict[str, Any]) -> None:
        def _clean_list(raw_val: Any) -> list[str]:
            if isinstance(raw_val, str):
                return [s.strip() for s in raw_val.split(",") if s.strip()]
            if isinstance(raw_val, list):
                return [str(s).strip() for s in raw_val if str(s).strip()]
            return []

        designators = _clean_list(body.get("designators"))[:16]
        nets = _clean_list(body.get("nets"))[:16]
        pins = _clean_list(body.get("pins"))[:16]
        if not (designators or nets or pins):
            raise ValueError("cross-probe 至少需要提供 designators、nets 或 pins 之一")

        item = self.server.enqueue_cross_probe(
            designators=designators,
            nets=nets,
            pins=pins,
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "queued": item})


def create_ext_server(
    host: str = DEFAULT_EXT_HOST,
    port: int = DEFAULT_EXT_PORT,
    report_dir: Path | None = None,
    auth_token: str | None = None,
) -> ExtBridgeServer:
    """Create (without starting) the local loopback HTTP bridge server for JLCEDA Pro."""
    clean_host = host.strip()
    if clean_host not in _ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"出于安全限制，清平调扩展桥接仅允许绑定本机回环地址 (127.0.0.1)，收到: {host!r}"
        )
    resolved_dir = Path(report_dir) if report_dir is not None else _default_report_dir()
    return ExtBridgeServer(
        (clean_host, int(port)),
        report_dir=resolved_dir,
        auth_token=auth_token,
    )


def serve_extension_bridge(
    host: str = DEFAULT_EXT_HOST,
    port: int = DEFAULT_EXT_PORT,
    report_dir: Path | None = None,
    auth_token: str | None = None,
) -> None:
    """Start the local JLCEDA Pro extension bridge server and serve until interrupted."""
    server = create_ext_server(
        host=host,
        port=port,
        report_dir=report_dir,
        auth_token=auth_token,
    )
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
    "save_verified_eco_proposal",
    "serve_extension_bridge",
]
