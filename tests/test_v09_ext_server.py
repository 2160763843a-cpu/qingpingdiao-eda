"""Live local HTTP bridge & JLCEDA Pro `.eext` packaging tests (v0.9.0)."""
from __future__ import annotations

import http.client
import importlib.util
import json
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

from qingpingdiao import __version__
from qingpingdiao.eda.ext_server import create_ext_server

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE2_EPRJ3 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
EXT_DIR = REPO_ROOT / "extensions" / "jlceda-qingpingdiao"
BUILD_EEXT_PY = EXT_DIR / "build_eext.py"


@pytest.fixture()
def live_ext_server(tmp_path: Path):
    """Spin up a real 127.0.0.1 ephemeral-port ExtBridgeServer in a background thread."""
    report_dir = tmp_path / "reports"
    server = create_ext_server(host="127.0.0.1", port=0, report_dir=report_dir)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield ("127.0.0.1", port, report_dir)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _request_json(
    host: str,
    port: int,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=120)
    try:
        headers: dict[str, str] = {}
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, json.loads(raw)
    finally:
        conn.close()


def _request_raw(host: str, port: int, method: str, path: str) -> tuple[int, bytes, str]:
    conn = http.client.HTTPConnection(host, port, timeout=30)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        data = resp.read()
        ctype = resp.getheader("Content-Type", "")
        return resp.status, data, ctype
    finally:
        conn.close()


def test_non_loopback_host_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="127.0.0.1"):
        create_ext_server(host="0.0.0.0", port=0, report_dir=tmp_path)


def test_health_and_empty_latest_report(live_ext_server: tuple[str, int, Path]) -> None:
    host, port, _ = live_ext_server
    status, data = _request_json(host, port, "GET", "/health")
    assert status == 200
    assert data["ok"] is True
    assert data["service"] == "qingpingdiao"
    assert data["version"] == __version__
    assert isinstance(data["ngspice_ready"], bool)

    latest_status, latest_data = _request_json(host, port, "GET", "/api/latest-report")
    assert latest_status == 404
    assert latest_data["ok"] is False


def test_audit_stability_multidomain_and_report_serving(
    live_ext_server: tuple[str, int, Path],
) -> None:
    assert CASE2_EPRJ3.is_file(), f"Missing benchmark fixture: {CASE2_EPRJ3}"
    host, port, report_dir = live_ext_server

    # 1. Real /api/audit on case2_opamp_filter.eprj3
    status, audit_data = _request_json(
        host,
        port,
        "POST",
        "/api/audit",
        {"project_path": str(CASE2_EPRJ3), "max_modules": 4, "run_eva": False},
    )
    assert status == 200, audit_data
    assert audit_data["ok"] is True
    assert audit_data["report_url"].startswith("/reports/")
    html_file = Path(audit_data["html_path"])
    assert html_file.is_file()
    assert html_file.parent.resolve() == report_dir.resolve()

    # Fetch generated HTML through GET /reports/<file>
    rep_status, rep_bytes, ctype = _request_raw(host, port, "GET", audit_data["report_url"])
    assert rep_status == 200
    assert "text/html" in ctype
    html_text = rep_bytes.decode("utf-8")
    assert 'lang="zh-CN"' in html_text

    # /api/latest-report now returns the audit report
    lat_status, lat_data = _request_json(host, port, "GET", "/api/latest-report")
    assert lat_status == 200
    assert lat_data["ok"] is True
    assert lat_data["report_url"] == audit_data["report_url"]

    # 2. Real /api/stability on case2_opamp_filter.eprj3
    stab_status, stab_data = _request_json(
        host,
        port,
        "POST",
        "/api/stability",
        {"project_path": str(CASE2_EPRJ3), "target_ic": None},
    )
    assert stab_status == 200, stab_data
    assert stab_data["report_url"].startswith("/reports/")
    stab_rep_status, stab_bytes, _ = _request_raw(host, port, "GET", stab_data["report_url"])
    assert stab_rep_status == 200
    assert 'lang="zh-CN"' in stab_bytes.decode("utf-8")

    # 3. Real /api/multidomain on case2_opamp_filter.eprj3
    md_status, md_data = _request_json(
        host,
        port,
        "POST",
        "/api/multidomain",
        {"project_path": str(CASE2_EPRJ3), "ambient_temp_c": 85.0, "target_z_ohm": 0.5},
    )
    assert md_status == 200, md_data
    assert md_data["ok"] is True
    assert md_data["report_url"].startswith("/reports/")
    md_rep_status, md_bytes, _ = _request_raw(host, port, "GET", md_data["report_url"])
    assert md_rep_status == 200
    assert 'lang="zh-CN"' in md_bytes.decode("utf-8")


def test_reports_path_traversal_rejected(live_ext_server: tuple[str, int, Path]) -> None:
    host, port, report_dir = live_ext_server
    # Plant a secret file outside report_dir
    secret = report_dir.parent / "secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")

    for bad_path in (
        "/reports/../secret.txt",
        "/reports/%2e%2e/secret.txt",
        "/reports/..%5csecret.txt",
        "/reports/sub/file.html",
    ):
        status, body, _ = _request_raw(host, port, "GET", bad_path)
        assert status in (403, 404), f"Expected 403/404 for {bad_path}, got {status}"
        assert b"TOP_SECRET" not in body

    # Normal missing report returns 404
    missing_status, _, _ = _request_raw(host, port, "GET", "/reports/does_not_exist.html")
    assert missing_status == 404


def test_build_eext_creates_valid_package(tmp_path: Path) -> None:
    assert BUILD_EEXT_PY.is_file()
    spec = importlib.util.spec_from_file_location("build_eext", BUILD_EEXT_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    out_eext = tmp_path / "jlceda-qingpingdiao-test.eext"
    built = module.build_eext(ext_dir=EXT_DIR, output_path=out_eext)
    assert built == out_eext.resolve()
    assert built.is_file()

    with zipfile.ZipFile(built, "r") as zf:
        names = set(zf.namelist())
        assert "extension.json" in names
        assert "dist/index.js" in names
        assert "src/index.ts" in names
        assert "README.md" in names

        manifest = json.loads(zf.read("extension.json").decode("utf-8"))
        assert manifest["name"] == "jlceda-qingpingdiao"
        assert manifest["entry"] == "./dist/index"
        sch_menus = manifest["headerMenus"]["sch"]
        assert len(sch_menus) == 1
        assert sch_menus[0]["title"] == "清平调"

        items = sch_menus[0]["menuItems"]
        titles = [item["title"] for item in items]
        assert titles == [
            "一键全板体检",
            "多域热/PDN/EMI分析",
            "环路稳定性波特图",
            "工程改版对比",
            "打开最新中文报告",
        ]

        js_code = zf.read("dist/index.js").decode("utf-8")
        assert "var edaEsbuildExportName" in js_code
        for item in items:
            fn_name = item["registerFn"]
            assert fn_name in js_code


def test_untrusted_origin_and_host_rejected(live_ext_server: tuple[str, int, Path]) -> None:
    host, port, _ = live_ext_server

    # 1. Third-party web Origin must be blocked on GET/POST/OPTIONS with no ACAO reflection
    for method, path in (("GET", "/health"), ("POST", "/api/audit"), ("OPTIONS", "/api/audit")):
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request(method, path, headers={"Origin": "https://evil.example"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 403, f"Expected 403 for {method} {path}, got {resp.status}"
            assert resp.getheader("Access-Control-Allow-Origin") is None
        finally:
            conn.close()

    # 2. DNS rebinding Host header must be blocked
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        conn.putrequest("GET", "/health", skip_host=True)
        conn.putheader("Host", "rebind.evil.example:49630")
        conn.endheaders()
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 403
    finally:
        conn.close()

    # 3. Official JLCEDA Origin and desktop sandbox Origin ('null') are accepted & reflected
    for allowed_origin in ("https://pro.lceda.cn", "http://127.0.0.1:49630", "null"):
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request("GET", "/health", headers={"Origin": allowed_origin})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 200, f"Expected 200 for Origin={allowed_origin}"
            assert resp.getheader("Access-Control-Allow-Origin") == allowed_origin
        finally:
            conn.close()


def test_project_path_suffix_validation(
    live_ext_server: tuple[str, int, Path],
    tmp_path: Path,
) -> None:
    host, port, _ = live_ext_server
    bogus_file = tmp_path / "notes.txt"
    bogus_file.write_text("not a project", encoding="utf-8")
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()

    for bad_target in (bogus_file, empty_dir):
        status, data = _request_json(
            host,
            port,
            "POST",
            "/api/audit",
            {"project_path": str(bad_target)},
        )
        assert status == 400
        assert data["ok"] is False
