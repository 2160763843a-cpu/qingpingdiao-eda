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
from qingpingdiao.eda.ext_server import create_ext_server, save_verified_eco_proposal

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
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=120)
    try:
        headers: dict[str, str] = dict(extra_headers or {})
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


def _request_raw(
    host: str,
    port: int,
    method: str,
    path: str,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, bytes, str]:
    conn = http.client.HTTPConnection(host, port, timeout=30)
    try:
        conn.request(method, path, headers=dict(extra_headers or {}))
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
    assert data["auth_required"] is False

    latest_status, latest_data = _request_json(host, port, "GET", "/api/latest-report")
    assert latest_status == 404
    assert latest_data["ok"] is False

    eco_status, eco_data = _request_json(host, port, "GET", "/api/latest-eco")
    assert eco_status == 404
    assert eco_data["ok"] is False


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
            "MCU数字控制整定(C99)",
            "AI目标自动调优",
            "一键应用改参并对比",
        ]
        assert items[-1]["id"] == "qpd_sch_apply_eco"
        assert items[-1]["registerFn"] == "applyVerifiedEco"

        js_code = zf.read("dist/index.js").decode("utf-8")
        assert "var edaEsbuildExportName" in js_code
        assert "applyVerifiedEco" in js_code
        assert "eda.sch_PrimitiveComponent.modify" in js_code
        assert "getState_OtherProperty" in js_code
        assert "X-QPD-Token" in js_code
        assert "/api/latest-eco" in js_code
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


def test_auth_token_protection(tmp_path: Path) -> None:
    report_dir = tmp_path / "auth_reports"
    secret_token = "qpd-secret-token-2026"
    server = create_ext_server(
        host="127.0.0.1",
        port=0,
        report_dir=report_dir,
        auth_token=secret_token,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Plant a report file to verify /reports/* is also protected
        demo_html = report_dir / "demo.html"
        demo_html.write_text("<html><body>demo</body></html>", encoding="utf-8")

        # /health stays accessible without token and advertises auth_required=True
        h_status, h_data = _request_json("127.0.0.1", port, "GET", "/health")
        assert h_status == 200
        assert h_data["ok"] is True
        assert h_data["auth_required"] is True

        # CORS preflight exposes X-QPD-Token
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("OPTIONS", "/api/latest-eco", headers={"Origin": "https://pro.lceda.cn"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 204
            allow_headers = resp.getheader("Access-Control-Allow-Headers", "")
            assert "X-QPD-Token" in allow_headers
        finally:
            conn.close()

        # Without token -> 401 on /api/* and /reports/*
        s1, d1 = _request_json("127.0.0.1", port, "GET", "/api/latest-eco")
        assert s1 == 401 and d1["ok"] is False
        s2, _, _ = _request_raw("127.0.0.1", port, "GET", "/reports/demo.html")
        assert s2 == 401
        s3, d3 = _request_json(
            "127.0.0.1",
            port,
            "POST",
            "/api/propose-eco",
            {
                "verified_pass": True,
                "changes": [{"designator": "R1", "old_value": "10k", "new_value": "20k"}],
            },
        )
        assert s3 == 401 and d3["ok"] is False

        # Wrong token -> 401
        sw1, _ = _request_json(
            "127.0.0.1",
            port,
            "GET",
            "/api/latest-eco",
            extra_headers={"X-QPD-Token": "wrong-token"},
        )
        assert sw1 == 401
        sw2, _ = _request_json("127.0.0.1", port, "GET", "/api/latest-eco?token=wrong-token")
        assert sw2 == 401

        # Correct token via X-QPD-Token header -> 200
        ok_post_status, ok_post_data = _request_json(
            "127.0.0.1",
            port,
            "POST",
            "/api/propose-eco",
            {
                "project_name": "case2",
                "verified_pass": True,
                "summary": "调优通过",
                "changes": [
                    {
                        "designator": "R1",
                        "old_value": "10k",
                        "new_value": "20k",
                        "lcsc_part": "C25804",
                        "reason": "截止频率达标",
                    }
                ],
            },
            extra_headers={"X-QPD-Token": secret_token},
        )
        assert ok_post_status == 200
        assert ok_post_data["ok"] is True

        ok_hdr_status, ok_hdr_data = _request_json(
            "127.0.0.1",
            port,
            "GET",
            "/api/latest-eco",
            extra_headers={"X-QPD-Token": secret_token},
        )
        assert ok_hdr_status == 200
        assert ok_hdr_data["verified_pass"] is True

        # Correct token via ?token= query param -> 200
        ok_qs_status, ok_qs_data = _request_json(
            "127.0.0.1",
            port,
            "GET",
            f"/api/latest-eco?token={secret_token}",
        )
        assert ok_qs_status == 200
        assert ok_qs_data["ok"] is True
        assert ok_qs_data["changes"][0]["designator"] == "R1"

        rep_qs_status, rep_bytes, _ = _request_raw(
            "127.0.0.1",
            port,
            "GET",
            f"/reports/demo.html?token={secret_token}",
        )
        assert rep_qs_status == 200
        assert b"demo" in rep_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_propose_and_latest_eco_endpoints(
    live_ext_server: tuple[str, int, Path],
    tmp_path: Path,
) -> None:
    host, port, report_dir = live_ext_server

    # Helper rejects unverified or empty changes
    with pytest.raises(ValueError, match="拒绝未通过真实 ngspice 仿真验证的改参提案"):
        save_verified_eco_proposal(
            report_dir,
            {
                "verified_pass": False,
                "changes": [{"designator": "R1", "old_value": "10k", "new_value": "15k"}],
            },
        )
    with pytest.raises(ValueError, match="changes"):
        save_verified_eco_proposal(report_dir, {"verified_pass": True, "changes": []})

    # POST /api/propose-eco rejects verified_pass=False with 400 and Chinese error
    bad_status, bad_data = _request_json(
        host,
        port,
        "POST",
        "/api/propose-eco",
        {
            "project_path": str(CASE2_EPRJ3),
            "verified_pass": False,
            "summary": "未验证改参",
            "changes": [{"designator": "R1", "old_value": "10k", "new_value": "15k"}],
        },
    )
    assert bad_status == 400
    assert bad_data["ok"] is False
    assert "拒绝未通过真实 ngspice 仿真验证的改参提案" in bad_data["error"]
    assert not (report_dir / "latest_eco.json").exists()

    # POST /api/propose-eco accepts verified_pass=True and saves latest_eco.json
    good_status, good_data = _request_json(
        host,
        port,
        "POST",
        "/api/propose-eco",
        {
            "project_path": str(CASE2_EPRJ3),
            "verified_pass": True,
            "summary": "带宽与相位裕度通过真实 ngspice 验证",
            "changes": [
                {
                    "designator": "R1",
                    "old_value": "10k",
                    "new_value": "20k",
                    "lcsc_part": "C25804",
                    "reason": "将 -3dB 截止频率精确收敛至 1kHz",
                },
                {
                    "designator": "C1",
                    "old_value": "10nF",
                    "new_value": "8.2nF",
                    "lcsc_part": "",
                    "reason": "提升相位裕度至 62°",
                },
            ],
        },
    )
    assert good_status == 200, good_data
    assert good_data["ok"] is True
    assert good_data["verified_pass"] is True
    assert good_data["project_name"] == "case2_opamp_filter"
    assert (report_dir / "latest_eco.json").is_file()

    # GET /api/latest-eco returns the saved verified proposal
    get_status, get_data = _request_json(host, port, "GET", "/api/latest-eco")
    assert get_status == 200
    assert get_data == {
        "ok": True,
        "project_name": "case2_opamp_filter",
        "verified_pass": True,
        "summary": "带宽与相位裕度通过真实 ngspice 验证",
        "changes": [
            {
                "designator": "R1",
                "old_value": "10k",
                "new_value": "20k",
                "lcsc_part": "C25804",
                "reason": "将 -3dB 截止频率精确收敛至 1kHz",
            },
            {
                "designator": "C1",
                "old_value": "10nF",
                "new_value": "8.2nF",
                "lcsc_part": "",
                "reason": "提升相位裕度至 62°",
            },
        ],
    }

    # POST /api/propose-eco also accepts eco_path JSON file
    eco_json = tmp_path / "verified_eco.json"
    eco_json.write_text(
        json.dumps(
            {
                "project_name": "custom_proj",
                "verified_pass": True,
                "summary": "来自 eco_path 的验证提案",
                "changes": [
                    {
                        "designator": "R2",
                        "old_value": "1k",
                        "new_value": "2.2k",
                        "lcsc_part": "C25879",
                        "reason": "降低功耗",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ep_status, ep_data = _request_json(
        host,
        port,
        "POST",
        "/api/propose-eco",
        {"project_path": str(CASE2_EPRJ3), "eco_path": str(eco_json)},
    )
    assert ep_status == 200, ep_data
    assert ep_data["project_name"] == "custom_proj"
    assert ep_data["changes"][0]["designator"] == "R2"

    # Tampering latest_eco.json to verified_pass=False causes GET /api/latest-eco to return 400
    (report_dir / "latest_eco.json").write_text(
        json.dumps(
            {
                "verified_pass": False,
                "changes": [{"designator": "R2", "old_value": "1k", "new_value": "2.2k"}],
            }
        ),
        encoding="utf-8",
    )
    tamper_status, tamper_data = _request_json(host, port, "GET", "/api/latest-eco")
    assert tamper_status == 400
    assert tamper_data["ok"] is False


def test_eext_bundle_includes_smart_name_and_multipage_writeback(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("build_eext_live", BUILD_EEXT_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    out_eext = tmp_path / "jlceda-qingpingdiao-check.eext"
    module.build_eext(ext_dir=EXT_DIR, output_path=out_eext)
    with zipfile.ZipFile(out_eext, "r") as zf:
        js_code = zf.read("dist/index.js").decode("utf-8")
    assert "getState_Name" in js_code
    assert "getAllSchematicPagesInfo" in js_code
    assert "getCurrentSchematicPageInfo" in js_code
    assert "modifyPayload.name" in js_code
    assert "uploadActiveProjectSnapshot" in js_code
    assert "getProjectFile" in js_code
    assert "uploadActiveProjectSnapshot('before')" in js_code
    assert "uploadActiveProjectSnapshot('after')" in js_code
    assert "/api/diff" in js_code
    assert "window.open(" not in js_code
    assert "sys_Window.open(" not in js_code


def test_upload_project_snapshot_and_latest_report_open_browser(
    live_ext_server: tuple[str, int, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    host, port, report_dir = live_ext_server
    sample_esch2 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "sch" / "Schematic1" / "P1.esch2"
    raw_bytes = sample_esch2.read_bytes()

    # 1. Raw binary upload -> saves snapshot and returns valid project_path
    conn = http.client.HTTPConnection(host, port, timeout=30)
    try:
        conn.request(
            "POST",
            "/api/upload-project?filename=case2_live.esch2",
            body=raw_bytes,
            headers={"Content-Type": "application/octet-stream"},
        )
        resp = conn.getresponse()
        up_data = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200, up_data
        assert up_data["ok"] is True
        snap_path = Path(up_data["project_path"])
        assert snap_path.is_file()
        assert snap_path.parent.resolve() == (report_dir / "_snapshots").resolve()
    finally:
        conn.close()

    # 2. Base64 JSON upload fallback also works and unsupported suffix is rejected (400)
    b64_status, b64_data = _request_json(
        host,
        port,
        "POST",
        "/api/upload-project",
        {"filename": "live_b64.esch2", "content_base64": base64.b64encode(raw_bytes).decode("ascii")},
    )
    assert b64_status == 200 and b64_data["ok"] is True

    bad_status, bad_data = _request_json(
        host,
        port,
        "POST",
        "/api/upload-project",
        {"filename": "evil.exe", "content_base64": base64.b64encode(b"MZ").decode("ascii")},
    )
    assert bad_status == 400 and bad_data["ok"] is False

    # 3. Run real /api/audit against the uploaded snapshot directly
    aud_status, aud_data = _request_json(
        host,
        port,
        "POST",
        "/api/audit",
        {"project_path": str(snap_path), "max_modules": 4, "run_eva": False},
    )
    assert aud_status == 200 and aud_data["ok"] is True

    # 4. GET /api/latest-report?open_in_browser=true triggers webbrowser.open on backend
    opened_urls: list[str] = []
    monkeypatch.setattr("qingpingdiao.eda.ext_server.webbrowser.open", lambda u: opened_urls.append(u) or True)
    lr_status, lr_data = _request_json(host, port, "GET", "/api/latest-report?open_in_browser=true")
    assert lr_status == 200 and lr_data["ok"] is True
    assert len(opened_urls) == 1
    assert opened_urls[0].endswith(lr_data["report_url"])


def test_per_project_eco_lookup_and_env_report_dir(
    live_ext_server: tuple[str, int, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qingpingdiao.eda.ext_server import _default_report_dir

    custom_dir = tmp_path / "env_isolated_reports"
    monkeypatch.setenv("QPD_EXT_REPORT_DIR", str(custom_dir))
    assert _default_report_dir() == custom_dir

    host, port, _ = live_ext_server
    # Save project A proposal, then overwrite latest_eco.json with project B
    for proj, des, val in (("case2_opamp_filter", "R1", "1.8k"), ("other_board", "R9", "4.7k")):
        st, data = _request_json(
            host,
            port,
            "POST",
            "/api/propose-eco",
            {
                "project_name": proj,
                "verified_pass": True,
                "summary": f"{proj} verified",
                "changes": [{"designator": des, "old_value": "10k", "new_value": val}],
            },
        )
        assert st == 200 and data["ok"] is True

    # Default lookup returns latest (other_board), while ?project_name= returns case2_opamp_filter
    st_latest, d_latest = _request_json(host, port, "GET", "/api/latest-eco")
    assert st_latest == 200 and d_latest["project_name"] == "other_board"

    st_proj, d_proj = _request_json(
        host, port, "GET", "/api/latest-eco?project_name=case2_opamp_filter"
    )
    assert st_proj == 200
    assert d_proj["project_name"] == "case2_opamp_filter"
    assert d_proj["changes"][0]["designator"] == "R1"
    assert d_proj["changes"][0]["new_value"] == "1.8k"


def test_user_ngspice_dir_resolution_and_default_install_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qingpingdiao import config as cfg_mod

    fake_home = tmp_path / "home"
    fake_site_pkg = tmp_path / "site_packages"
    fake_site_pkg.mkdir(parents=True)
    user_exe = fake_home / ".qingpingdiao" / "tools" / "ngspice" / "Spice64" / "bin" / "ngspice_con.exe"
    user_exe.parent.mkdir(parents=True)
    user_exe.write_bytes(b"fake")

    monkeypatch.delenv("NGSPICE_PATH", raising=False)
    monkeypatch.setattr(cfg_mod.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(cfg_mod, "project_root", lambda: fake_site_pkg)
    monkeypatch.setattr(cfg_mod.shutil, "which", lambda _cmd: None)

    assert cfg_mod.default_ngspice_install_dir() == fake_home / ".qingpingdiao" / "tools" / "ngspice"
    assert cfg_mod.resolve_ngspice_path() == user_exe

    # Inside a source checkout containing pyproject.toml, repo-local .tools/ngspice is preferred
    (fake_site_pkg / "pyproject.toml").write_text('[project]\nname = "qingpingdiao"\n', encoding="utf-8")
    assert cfg_mod.default_ngspice_install_dir() == fake_site_pkg / ".tools" / "ngspice"


def test_serve_ext_auto_setup_ngspice_behavior(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    from qingpingdiao.cli import app
    from qingpingdiao.cli import ext_and_model_cmds as cmds
    from qingpingdiao.spice.provisioner import NgspiceInfo

    fake_bin = tmp_path / "ngspice_con.exe"
    fake_bin.write_bytes(b"fake")
    ready_info = NgspiceInfo(executable=fake_bin, version="ngspice-47", ready=True)
    missing_info = NgspiceInfo(executable=None, version="", ready=False)

    # 1. Already ready -> does not call provision_ngspice
    prov_calls: list[int] = []
    monkeypatch.setattr(cmds, "find_ngspice", lambda: ready_info)
    monkeypatch.setattr(cmds, "provision_ngspice", lambda: prov_calls.append(1) or ready_info)
    assert cmds._ensure_ngspice_for_bridge(auto_setup=True) == ready_info
    assert prov_calls == []

    # 2. Missing on Windows with auto_setup=True -> provisions automatically
    monkeypatch.setattr(cmds, "find_ngspice", lambda: missing_info)
    monkeypatch.setattr(cmds.sys, "platform", "win32")
    res = cmds._ensure_ngspice_for_bridge(auto_setup=True)
    assert res == ready_info
    assert prov_calls == [1]

    # 3. Provisioning error degrades gracefully without crashing
    def _fail() -> NgspiceInfo:
        raise RuntimeError("network offline")

    monkeypatch.setattr(cmds, "provision_ngspice", _fail)
    res_fail = cmds._ensure_ngspice_for_bridge(auto_setup=True)
    assert res_fail.ready is False

    # 4. Opt-out via auto_setup=False skips provisioning
    prov_calls.clear()
    monkeypatch.setattr(cmds, "provision_ngspice", lambda: prov_calls.append(1) or ready_info)
    res_skip = cmds._ensure_ngspice_for_bridge(auto_setup=False)
    assert res_skip.ready is False
    assert prov_calls == []

    # 5. Non-Windows prints guidance without calling Windows .7z provisioner
    monkeypatch.setattr(cmds.sys, "platform", "linux")
    res_linux = cmds._ensure_ngspice_for_bridge(auto_setup=True)
    assert res_linux.ready is False
    assert prov_calls == []

    # 6. CLI exposes --auto-setup-ngspice / --no-auto-setup-ngspice and wires it end-to-end
    import typer.main

    click_app = typer.main.get_command(app)
    serve_cmd = click_app.commands["serve-ext"]  # type: ignore[attr-defined]
    auto_param = next(p for p in serve_cmd.params if p.name == "auto_setup_ngspice")
    assert "--auto-setup-ngspice" in auto_param.opts
    assert "--no-auto-setup-ngspice" in auto_param.secondary_opts

    cli_runner = CliRunner()
    help_res = cli_runner.invoke(
        app,
        ["serve-ext", "--help"],
        env={"NO_COLOR": "1", "COLUMNS": "160", "TERMINAL_WIDTH": "160", "TERM": "dumb"},
    )
    assert help_res.exit_code == 0
    assert "ngspice-47" in help_res.output

    # Passing --no-auto-setup-ngspice through CLI forwards auto_setup=False without starting server
    seen_auto: list[bool] = []
    monkeypatch.setattr(
        cmds,
        "_ensure_ngspice_for_bridge",
        lambda *, auto_setup: seen_auto.append(auto_setup) or ready_info,
    )
    monkeypatch.setattr(
        "qingpingdiao.eda.ext_server.serve_extension_bridge",
        lambda **_kwargs: None,
    )
    run_res = cli_runner.invoke(app, ["serve-ext", "--no-auto-setup-ngspice"])
    assert run_res.exit_code == 0, run_res.output
    assert seen_auto == [False]


