"""Code-review regression & high-risk edge-case tests.

Covers:
1. epro2_writer._write_epro2_temp Windows FD-leak fix on corrupted archives + standalone .epru writeback.
2. mcu_control trust-boundary validation & subprocess.TimeoutExpired -> RuntimeError handling.
3. audit.mcu_minimal._sim_rc_rise_time_ns graceful fallback on TimeoutExpired / OSError.
4. ext_server Transfer-Encoding: chunked parsing, upload validation/security, and /api/diff endpoint.
5. SimulationCache corrupted-entry self-healing, clear(), and LRU pruning.
"""
from __future__ import annotations

import base64
import gzip
import http.client
import json
import subprocess
import threading
import types
import zipfile
from pathlib import Path

import pytest

from qingpingdiao.analysis.audit.mcu_minimal import _sim_rc_rise_time_ns
from qingpingdiao.analysis.mcu_control import (
    simulate_mcu_closed_loop_control,
    simulate_mcu_control_bode,
    simulate_mcu_foc_current_loop,
)
from qingpingdiao.eda.epro2_writer import _write_epro2_temp, _write_epru_temp
from qingpingdiao.eda.ext_server import create_ext_server
from qingpingdiao.spice.cache import SimulationCache
from qingpingdiao.spice.runner import NgspiceRunner, SimulationResult

# ---------------------------------------------------------------------------
# 1. epro2_writer: BadZipFile FD leak fix & standalone .epru temp write
# ---------------------------------------------------------------------------


def test_write_epro2_temp_corrupt_zip_leaves_no_temp_files_or_winerror(tmp_path: Path) -> None:
    bad_zip = tmp_path / "corrupt.epro2"
    bad_zip.write_bytes(b"not-a-valid-zip-archive")

    with pytest.raises(zipfile.BadZipFile):
        _write_epro2_temp(bad_zip, "board.epru", b"data", tmp_path, "corrupt.epro2")

    # No leaked .tmp files left behind in dest_dir
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_epru_temp_persists_exact_bytes(tmp_path: Path) -> None:
    payload = b'["ATTR","e1","Value","16k"]\n'
    tmp_file = _write_epru_temp(payload, tmp_path, "sheet.epru")
    try:
        assert tmp_file.is_file()
        assert tmp_file.read_bytes() == payload
    finally:
        tmp_file.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 2. mcu_control & mcu_minimal: input validation & subprocess timeout safety
# ---------------------------------------------------------------------------


def test_mcu_control_rejects_invalid_passive_and_vref_bounds() -> None:
    with pytest.raises(ValueError, match="positive"):
        simulate_mcu_closed_loop_control(l_uh=0.0)
    with pytest.raises(ValueError, match="positive"):
        simulate_mcu_closed_loop_control(c_uf=-10.0)
    with pytest.raises(ValueError, match="non-negative"):
        simulate_mcu_closed_loop_control(r_esr_ohm=-0.01)
    with pytest.raises(ValueError, match="positive"):
        simulate_mcu_control_bode(r_load_ohm=0.0)
    with pytest.raises(ValueError, match="non-negative"):
        simulate_mcu_control_bode(r_dcr_ohm=-0.1)
    with pytest.raises(ValueError, match="v_ref_v"):
        simulate_mcu_foc_current_loop(v_ref_v=3.5, v_adc_max_v=3.3)
    with pytest.raises(ValueError, match="positive"):
        simulate_mcu_foc_current_loop(t_stop_ms=0.0)


def test_mcu_control_converts_subprocess_timeout_to_runtime_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_runner = types.SimpleNamespace(ready=True, executable=tmp_path / "ngspice_fake.exe")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="ngspice", timeout=25)),
    )
    with pytest.raises(RuntimeError, match="timed out"):
        simulate_mcu_closed_loop_control(runner=fake_runner)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="timed out"):
        simulate_mcu_control_bode(runner=fake_runner)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="timed out"):
        simulate_mcu_foc_current_loop(runner=fake_runner)  # type: ignore[arg-type]


def test_mcu_minimal_rc_rise_time_returns_none_on_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_runner = types.SimpleNamespace(ready=True, executable=tmp_path / "ngspice_fake.exe")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="ngspice", timeout=15)),
    )
    assert _sim_rc_rise_time_ns(fake_runner, 4700.0, 100e-12, 3.3, 5e-6) is None  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 3. ext_server: chunked Transfer-Encoding, upload security, and /api/diff
# ---------------------------------------------------------------------------


def _chunk_encode(data: bytes, chunk_size: int = 16) -> bytes:
    parts: list[bytes] = []
    for i in range(0, len(data), chunk_size):
        piece = data[i : i + chunk_size]
        parts.append(f"{len(piece):x}\r\n".encode("ascii") + piece + b"\r\n")
    parts.append(b"0\r\n\r\n")
    return b"".join(parts)


class TestExtServerEdgeCases:
    def test_chunked_upload_and_invalid_upload_rejections(self, tmp_path: Path) -> None:
        server = create_ext_server(host="127.0.0.1", port=0, report_dir=tmp_path)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            # 1) Valid chunked raw binary upload (same wire format as JLCEDA sys_ClientUrl)
            raw_content = b"PK\x03\x04dummy-epro2-snapshot"
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.putrequest("POST", "/api/upload-project?filename=../../evil_board.epro2")
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.endheaders()
            conn.send(_chunk_encode(raw_content, chunk_size=7))
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 200
            assert data["ok"] is True
            assert data["size"] == len(raw_content)
            # Traversal stripped: stored strictly inside _snapshots/
            saved = Path(data["project_path"])
            assert saved.parent == (tmp_path / "_snapshots").resolve()
            assert saved.read_bytes() == raw_content

            # 2) Reject unsupported extension (.exe)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/api/upload-project?filename=malware.exe",
                body=b"MZ...",
                headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/octet-stream"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 400
            assert body["ok"] is False

            # 3) Reject malformed base64 JSON upload
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            bad_json = json.dumps({"filename": "x.epro2", "content_base64": "!!!not-base64!!!"}).encode()
            conn.request(
                "POST",
                "/api/upload-project",
                body=bad_json,
                headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 400
            assert body["ok"] is False

            # 4) Valid JSON base64 upload
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            ok_json = json.dumps(
                {"filename": "ok.epru", "content_base64": base64.b64encode(b"hello-epru").decode()}
            ).encode()
            conn.request(
                "POST",
                "/api/upload-project",
                body=ok_json,
                headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 200
            assert body["ok"] is True
            assert Path(body["project_path"]).read_bytes() == b"hello-epru"
        finally:
            server.shutdown()
            server.server_close()

    @pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
    def test_api_diff_endpoint_generates_report(self, tmp_path: Path) -> None:
        sample = Path(__file__).resolve().parents[1] / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"
        server = create_ext_server(host="127.0.0.1", port=0, report_dir=tmp_path)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            payload = json.dumps({
                "before_path": str(sample),
                "after_path": str(sample),
                "open_in_browser": False,
            }).encode("utf-8")
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            conn.request(
                "POST",
                "/api/diff",
                body=payload,
                headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 200
            assert data["ok"] is True
            assert data["report_url"].startswith("/reports/")
            report_name = data["report_url"].removeprefix("/reports/")
            assert (tmp_path / report_name).is_file()
        finally:
            server.shutdown()
            server.server_close()


# ---------------------------------------------------------------------------
# 4. SimulationCache: corrupt entry self-healing, clear(), and LRU pruning
# ---------------------------------------------------------------------------


def test_simulation_cache_self_heals_corrupt_entries_and_prunes_lru(tmp_path: Path) -> None:
    cache = SimulationCache(cache_dir=tmp_path, max_entries=2)
    sim_ok = SimulationResult(ok=True, sim_type="op", returncode=0, metrics={"v(out)": 3.3})

    # Write 3 distinct keys -> max_entries=2 triggers LRU pruning down to <= 2 files
    assert cache.put("a" * 64, sim_ok) is True
    assert cache.put("b" * 64, sim_ok) is True
    assert cache.put("c" * 64, sim_ok) is True
    assert len(list(tmp_path.glob("*.json.gz"))) <= 2

    # Corrupt a cache entry on disk -> get() self-heals by unlinking and returning None
    corrupt_key = "d" * 64
    corrupt_path = tmp_path / f"{corrupt_key}.json.gz"
    corrupt_path.write_bytes(gzip.compress(b'{"schema_version": 999, "bad": true}'))
    assert cache.get(corrupt_key) is None
    assert not corrupt_path.exists()

    # clear() removes all remaining entries
    removed = cache.clear()
    assert removed >= 1
    assert list(tmp_path.glob("*.json.gz")) == []
