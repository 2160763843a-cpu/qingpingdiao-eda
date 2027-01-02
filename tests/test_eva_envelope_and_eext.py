"""Tests for real ngspice EVA multi-corner waveform envelope & JLCEDA .eext silent preflight."""
from __future__ import annotations

import http.client
import importlib.util
import json
import shutil
import subprocess
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

from qingpingdiao.analysis.root_cause import (
    _align_eva_corner_waveforms,
    _build_eva_corner_overrides,
    _collect_passive_nominals,
    capture_eva_waveforms,
    hunt_worst_corners,
    rank_sensitivity,
)
from qingpingdiao.analysis.schemas import MetricTarget
from qingpingdiao.eda import parse_eprj3_project
from qingpingdiao.eda.ext_server import create_ext_server
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
    resolve_models,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RC_DEMO_DIR = REPO_ROOT / "samples" / "rc_filter_demo"
CASE2_EPRJ3 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
EXT_DIR = REPO_ROOT / "extensions" / "jlceda-qingpingdiao"
BUILD_EEXT_PY = EXT_DIR / "build_eext.py"


def _load_build_eext_module():
    spec = importlib.util.spec_from_file_location("build_eext_eva_test", BUILD_EEXT_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. Real ngspice EVA Multi-Corner Waveform Envelope Tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
def test_capture_eva_waveforms_real_ngspice_ac_envelope_and_base_sim_reuse() -> None:
    runner = NgspiceRunner()
    schematic = parse_eprj3_project(RC_DEMO_DIR)
    resolved = resolve_models(schematic)
    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0})],
        probe_nodes=["VIN", "VOUT"],
        ac_points_per_dec=40,
        ac_fstart=10.0,
        ac_fstop=1e5,
        mc_tolerance=0.05,
    )
    target = MetricTarget(
        name="cutoff_hz",
        node="VOUT",
        target_value=1000.0,
        unit="Hz",
        tolerance_pct=5.0,
    )

    base_sim = runner.run_schematic(schematic, resolved, ac_req)
    assert base_sim.ok
    sens = rank_sensitivity(schematic, resolved, ac_req, target, runner, base_sim=base_sim)
    assert len(sens) >= 2

    # Verify shared tolerance override construction matches hunt_worst_corners exactly
    passives, _ = _collect_passive_nominals(schematic, resolved)
    eva_ov = _build_eva_corner_overrides(passives, sensitivity=sens, tol=ac_req.mc_tolerance)
    corners = hunt_worst_corners(schematic, resolved, ac_req, [target], runner, sensitivity=sens)
    by_name = {c.corner_name: c for c in corners}
    assert by_name["EVA_Worst_Low"].params == eva_ov["EVA_Worst_Low"]
    assert by_name["EVA_Worst_High"].params == eva_ov["EVA_Worst_High"]

    # Spy on real runner.run_schematic to prove base_sim avoids re-running Nominal
    call_count = 0
    real_run_schematic = runner.run_schematic

    def _counting_run_schematic(*args: Any, **kwargs: Any) -> SimulationResult:
        nonlocal call_count
        call_count += 1
        return real_run_schematic(*args, **kwargs)

    runner.run_schematic = _counting_run_schematic  # type: ignore[method-assign]
    try:
        x_vals, eva_waves = capture_eva_waveforms(
            schematic,
            resolved,
            ac_req,
            runner,
            sensitivity=sens,
            target_nodes=["VOUT"],
            base_sim=base_sim,
        )
    finally:
        runner.run_schematic = real_run_schematic  # type: ignore[method-assign]

    assert call_count == 2  # Only EVA_Worst_Low and EVA_Worst_High ran; Nominal reused base_sim
    assert len(x_vals) > 50
    assert set(eva_waves.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}

    for label in ("Nominal", "EVA_Worst_Low", "EVA_Worst_High"):
        assert "v(vout)_mag_db" in eva_waves[label]
        assert len(eva_waves[label]["v(vout)_mag_db"]) == len(x_vals)

    # Near 1 kHz roll-off, EVA_Worst_Low has lower cutoff (lower gain dB) than Nominal < EVA_Worst_High
    mid_idx = min(range(len(x_vals)), key=lambda i: abs(x_vals[i] - 1000.0))
    low_db = eva_waves["EVA_Worst_Low"]["v(vout)_mag_db"][mid_idx]
    nom_db = eva_waves["Nominal"]["v(vout)_mag_db"][mid_idx]
    high_db = eva_waves["EVA_Worst_High"]["v(vout)_mag_db"][mid_idx]
    assert low_db < nom_db < high_db

    # Auto target node selection (without target_nodes or base_sim) skips VIN stimulus and selects VOUT
    x_auto, eva_auto = capture_eva_waveforms(
        schematic,
        resolved,
        ac_req,
        runner,
        sensitivity=sens,
    )
    assert len(x_auto) == len(x_vals)
    assert list(eva_auto["Nominal"].keys()) == ["v(vout)_mag_db"]


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
def test_capture_eva_waveforms_real_ngspice_tran_envelope() -> None:
    runner = NgspiceRunner()
    schematic = parse_eprj3_project(RC_DEMO_DIR)
    resolved = resolve_models(schematic)
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=[
            StimulusSpec(
                name="VIN",
                node_pos="VIN",
                node_neg="0",
                kind="pulse",
                params={
                    "v1": 0.0,
                    "v2": 3.3,
                    "td": "50u",
                    "tr": "5u",
                    "tf": "5u",
                    "pw": "2m",
                    "per": "4m",
                },
            )
        ],
        probe_nodes=["VIN", "VOUT"],
        tran_step="20u",
        tran_stop="1.5m",
        mc_tolerance=0.10,
    )

    x_vals, eva_waves = capture_eva_waveforms(
        schematic,
        resolved,
        tran_req,
        runner,
        target_nodes=["VOUT"],
    )
    assert len(x_vals) >= 20
    assert set(eva_waves.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}
    for label in ("Nominal", "EVA_Worst_Low", "EVA_Worst_High"):
        assert "v(vout)" in eva_waves[label]
        assert len(eva_waves[label]["v(vout)"]) == len(x_vals)

    # During RC step charging (~200 us, ~1 tau), smaller RC (EVA_Worst_Low) rises higher than larger RC
    t_idx = min(range(len(x_vals)), key=lambda i: abs(x_vals[i] - 2.0e-4))
    v_low_rc = eva_waves["EVA_Worst_Low"]["v(vout)"][t_idx]
    v_nom = eva_waves["Nominal"]["v(vout)"][t_idx]
    v_high_rc = eva_waves["EVA_Worst_High"]["v(vout)"][t_idx]
    assert v_low_rc > v_nom > v_high_rc


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
def test_capture_eva_waveforms_real_opamp_filter_and_graceful_degradation() -> None:
    runner = NgspiceRunner()
    schematic = parse_eprj3_project(CASE2_EPRJ3)
    resolved = resolve_models(schematic)

    # 1. .op request degrades cleanly to ([], {}) without raising
    op_req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 2.5}),
        ],
        probe_nodes=["VOUT"],
    )
    assert capture_eva_waveforms(schematic, resolved, op_req, runner) == ([], {})

    # 2. Failed base_sim degrades cleanly to ([], {}) without raising
    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"dc": 2.5, "mag": 1.0}),
        ],
        probe_nodes=["VOUT"],
        ac_points_per_dec=30,
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    failed_sim = SimulationResult(ok=False, sim_type="ac", error="singular matrix")
    assert capture_eva_waveforms(schematic, resolved, ac_req, runner, base_sim=failed_sim) == ([], {})

    # 3. Missing target node degrades cleanly to ([], {})
    assert (
        capture_eva_waveforms(
            schematic,
            resolved,
            ac_req,
            runner,
            target_nodes=["DOES_NOT_EXIST_NODE"],
        )
        == ([], {})
    )

    # 4. Real opamp filter AC EVA envelope produces 3 aligned curves
    target = MetricTarget(name="cutoff_hz", node="VOUT", target_value=1000.0, unit="Hz", tolerance_pct=10.0)
    sens = rank_sensitivity(schematic, resolved, ac_req, target, runner)
    x_vals, eva_waves = capture_eva_waveforms(
        schematic,
        resolved,
        ac_req,
        runner,
        sensitivity=sens,
        target_nodes=["VOUT"],
    )
    assert len(x_vals) > 30
    assert set(eva_waves.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}
    for label in ("Nominal", "EVA_Worst_Low", "EVA_Worst_High"):
        assert len(eva_waves[label]["v(vout)_mag_db"]) == len(x_vals)


def test_align_eva_corner_waveforms_min_len_and_adaptive_tran_resampling() -> None:
    # Matching x-grid with trailing length mismatch -> slices safely to min_len
    s_nom = SimulationResult(
        ok=True,
        sim_type="ac",
        x_values=[10.0, 100.0, 1000.0, 10000.0],
        waveforms={"v(vout)_mag_db": [0.0, -0.5, -3.0, -20.0]},
    )
    s_low = SimulationResult(
        ok=True,
        sim_type="ac",
        x_values=[10.0, 100.0, 1000.0],
        waveforms={"v(vout)_mag_db": [0.0, -0.7, -3.6]},
    )
    s_high = SimulationResult(
        ok=True,
        sim_type="ac",
        x_values=[10.0, 100.0, 1000.0, 10000.0, 100000.0],
        waveforms={"v(vout)_mag_db": [0.0, -0.3, -2.5, -18.0, -38.0]},
    )
    x_aligned, waves = _align_eva_corner_waveforms(
        {"Nominal": s_nom, "EVA_Worst_Low": s_low, "EVA_Worst_High": s_high},
        ["v(vout)_mag_db"],
    )
    assert x_aligned == [10.0, 100.0, 1000.0]
    assert waves["Nominal"]["v(vout)_mag_db"] == [0.0, -0.5, -3.0]
    assert waves["EVA_Worst_Low"]["v(vout)_mag_db"] == [0.0, -0.7, -3.6]
    assert waves["EVA_Worst_High"]["v(vout)_mag_db"] == [0.0, -0.3, -2.5]

    # Adaptive variable-timestep TRAN -> resamples onto overlapping Nominal x-grid
    t_nom = SimulationResult(
        ok=True,
        sim_type="tran",
        x_values=[0.0, 1.0, 2.0, 3.0, 4.0],
        waveforms={"v(vout)": [0.0, 1.0, 2.0, 3.0, 4.0]},
    )
    t_low = SimulationResult(
        ok=True,
        sim_type="tran",
        x_values=[0.0, 2.0, 4.0],
        waveforms={"v(vout)": [0.0, 1.6, 3.2]},
    )
    tx, tw = _align_eva_corner_waveforms(
        {"Nominal": t_nom, "EVA_Worst_Low": t_low},
        ["v(vout)"],
    )
    assert tx == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert tw["EVA_Worst_Low"]["v(vout)"] == pytest.approx([0.0, 0.8, 1.6, 2.4, 3.2])


# ---------------------------------------------------------------------------
# 2. JLCEDA .eext onStartupFinished & Silent Bridge Preflight Tests
# ---------------------------------------------------------------------------


def test_eext_manifest_on_startup_finished_and_lockstep_invariants(tmp_path: Path) -> None:
    manifest = json.loads((EXT_DIR / "extension.json").read_text(encoding="utf-8"))
    assert manifest["activationEvents"] == {"onStartupFinished": True}

    ts_code = (EXT_DIR / "src" / "index.ts").read_text(encoding="utf-8")
    build_mod = _load_build_eext_module()
    out_eext = tmp_path / "jlceda-qingpingdiao-startup-preflight.eext"
    build_mod.build_eext(ext_dir=EXT_DIR, output_path=out_eext)

    with zipfile.ZipFile(out_eext, "r") as zf:
        zip_manifest = json.loads(zf.read("extension.json").decode("utf-8"))
        assert zip_manifest["activationEvents"] == {"onStartupFinished": True}
        js_code = zf.read("dist/index.js").decode("utf-8")

    # Lockstep symbols in both TypeScript source and pure-Python bundled JS
    for sym in (
        "silentStartupPreflight",
        "startCrossProbeListener",
        "hasWarnedVersion",
        "warnIfVersionOlder",
        "STARTUP_PREFLIGHT_TIMEOUT_MS",
        "1.2.9",
        "open_in_browser: true",
        "sch_Drc",
        "doCrossProbeSelect",
        "setIntervalTimer",
    ):
        assert sym in ts_code, f"Missing {sym} in src/index.ts"
        assert sym in js_code, f"Missing {sym} in dist/index.js"

    # Strict invariants: zero window.open / sys_Window.open, zero startup ready toast
    for code_label, text in (("src/index.ts", ts_code), ("dist/index.js", js_code)):
        assert "window.open(" not in text, f"Forbidden window.open in {code_label}"
        assert "sys_Window.open(" not in text, f"Forbidden sys_Window.open in {code_label}"
        assert "清平调 AI 电路仿真插件已就绪" not in text, f"Startup toast must be silent in {code_label}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available")
def test_eext_bundled_js_silent_startup_preflight_runtime_scenarios(tmp_path: Path) -> None:
    """Execute the real built dist/index.js inside Node vm across all startup preflight states."""
    build_mod = _load_build_eext_module()
    out_eext = tmp_path / "jlceda-qingpingdiao-vm.eext"
    build_mod.build_eext(ext_dir=EXT_DIR, output_path=out_eext)
    with zipfile.ZipFile(out_eext, "r") as zf:
        js_code = zf.read("dist/index.js").decode("utf-8")

    bundle_path = tmp_path / "index.js"
    bundle_path.write_text(js_code, encoding="utf-8")

    # Spin up a real live ExtBridgeServer to test real HTTP /health + /api/cross-probe/pop
    report_dir = tmp_path / "reports"
    server = create_ext_server(host="127.0.0.1", port=0, report_dir=report_dir)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # Enqueue a real cross-probe item on the live bridge before Node runs
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            body = json.dumps({"designators": ["R1"], "nets": ["VOUT"]}).encode("utf-8")
            conn.request(
                "POST",
                "/api/cross-probe",
                body=body,
                headers={"Content-Type": "application/json", "Host": f"127.0.0.1:{port}"},
            )
            resp = conn.getresponse()
            assert resp.status == 200
            resp.read()
        finally:
            conn.close()

        driver_js = r"""
const fs = require('fs');
const vm = require('vm');

const bundleCode = fs.readFileSync(process.argv[2], 'utf8');
const livePort = Number(process.argv[3]);

function loadExt(edaObj, codeOverride) {
  const ctx = {
    eda: edaObj,
    exports: {},
    console,
    setTimeout,
    clearTimeout,
    URL,
    encodeURIComponent,
    AbortController,
    fetch: codeOverride ? globalThis.fetch : undefined,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
  };
  vm.createContext(ctx);
  vm.runInContext(codeOverride || bundleCode, ctx);
  return ctx.edaEsbuildExportName;
}

function flush() {
  return new Promise((resolve) => setTimeout(resolve, 60));
}

async function waitUntil(pred, timeoutMs = 4000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (pred()) return true;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  return pred();
}

(async () => {
  // Scenario 1: Bridge offline -> 100% silent (0 toasts, 0 dialogs, 0 timers, no throw)
  {
    const toasts = [];
    const dialogs = [];
    const timers = [];
    const ext = loadExt({
      sys_ClientUrl: { request: async () => { throw new Error('ECONNREFUSED'); } },
      sys_Message: { showToastMessage: (m, l) => toasts.push({ m, l }) },
      sys_Dialog: { showInputDialog: () => { dialogs.push('input'); return null; } },
      sys_Timer: {
        setIntervalTimer: (id, ms, fn) => { timers.push({ id, ms, fn }); return true; },
        clearIntervalTimer: () => true,
      },
    });
    ext.activate();
    await flush();
    if (toasts.length !== 0 || dialogs.length !== 0 || timers.length !== 0) {
      throw new Error('Scenario 1 failed: ' + JSON.stringify({ toasts, dialogs, timers: timers.length }));
    }
  }

  // Scenario 2: Bridge online, current version -> silently starts cross-probe timer, 0 toasts
  {
    const toasts = [];
    const timers = [];
    const ext = loadExt({
      sys_ClientUrl: {
        request: async () => ({
          ok: true,
          status: 200,
          json: async () => ({ ok: true, version: '1.2.9', ngspice_ready: true, auth_required: false }),
        }),
      },
      sys_Message: { showToastMessage: (m, l) => toasts.push({ m, l }) },
      sys_Timer: {
        setIntervalTimer: (id, ms, fn) => { timers.push({ id, ms, fn }); return true; },
        clearIntervalTimer: () => true,
      },
    });
    ext.activate();
    await flush();
    if (toasts.length !== 0 || timers.length !== 1 || timers[0].id !== 'qpd_cross_probe_poll') {
      throw new Error('Scenario 2 failed: ' + JSON.stringify({ toasts, timers: timers.map((t) => t.id) }));
    }
  }

  // Scenario 3: Bridge online, older version -> 1 warning toast on startup, ZERO duplicate on menu click
  {
    const toasts = [];
    const timers = [];
    const ext = loadExt({
      sys_ClientUrl: {
        request: async () => ({
          ok: true,
          status: 200,
          json: async () => ({ ok: true, version: '1.1.0', ngspice_ready: true, auth_required: false }),
        }),
      },
      sys_Message: { showToastMessage: (m, l) => toasts.push({ m, l }) },
      sys_Dialog: { showInputDialog: (_a, _b, _c, _d, _e, _f, cb) => { if (cb) cb(null); return null; } },
      sys_Timer: {
        setIntervalTimer: (id, ms, fn) => { timers.push({ id, ms, fn }); return true; },
        clearIntervalTimer: () => true,
      },
    });
    ext.activate();
    await flush();
    await ext.runBoardAudit(); // triggers ensureBridgeReady(), then cancels at project prompt
    const versionWarns = toasts.filter((t) => t.l === 'warn' && t.m.includes('1.1.0') && t.m.includes('1.2.9'));
    if (versionWarns.length !== 1 || timers.length !== 1) {
      throw new Error('Scenario 3 failed: ' + JSON.stringify({ versionWarns, toasts, timers: timers.length }));
    }
  }

  // Scenario 4: Bridge online with auth_required=true -> silent (0 dialogs, 0 toasts, no unauth polling)
  {
    const toasts = [];
    const dialogs = [];
    const timers = [];
    const ext = loadExt({
      sys_ClientUrl: {
        request: async () => ({
          ok: true,
          status: 200,
          json: async () => ({ ok: true, version: '1.2.9', ngspice_ready: true, auth_required: true }),
        }),
      },
      sys_Message: { showToastMessage: (m, l) => toasts.push({ m, l }) },
      sys_Dialog: { showInputDialog: () => { dialogs.push('input'); return null; } },
      sys_Timer: {
        setIntervalTimer: (id, ms, fn) => { timers.push({ id, ms, fn }); return true; },
        clearIntervalTimer: () => true,
      },
    });
    ext.activate();
    await flush();
    if (toasts.length !== 0 || dialogs.length !== 0 || timers.length !== 0) {
      throw new Error('Scenario 4 failed: ' + JSON.stringify({ toasts, dialogs, timers: timers.length }));
    }
  }

  // Scenario 5: Live ExtBridgeServer HTTP /health + automatic cross-probe pop & canvas select
  {
    const patchedCode = bundleCode.replace(
      "const BRIDGE_BASE_URL = 'http://127.0.0.1:49630';",
      `const BRIDGE_BASE_URL = 'http://127.0.0.1:${livePort}';`
    );
    const timers = [];
    const selected = [];
    const ext = loadExt({
      sys_Message: { showToastMessage: () => {} },
      sys_Timer: {
        setIntervalTimer: (id, ms, fn) => { timers.push({ id, ms, fn }); return true; },
        clearIntervalTimer: () => true,
      },
      sch_SelectControl: {
        doCrossProbeSelect: (des, pins, nets) => {
          selected.push({ des, pins, nets });
          return true;
        },
      },
    }, patchedCode);
    ext.activate();
    const timerStarted = await waitUntil(() => timers.length === 1, 6000);
    if (!timerStarted) {
      let probeInfo = '';
      try {
        const r = await globalThis.fetch(`http://127.0.0.1:${livePort}/health`);
        probeInfo = ` (direct health status=${r.status}, body=${await r.text()})`;
      } catch (e) {
        probeInfo = ` (direct health error=${String(e)})`;
      }
      throw new Error('Scenario 5 failed: timer not started on live bridge' + probeInfo);
    }
    // Trigger one poll tick manually to pull the queued cross-probe item from live ExtBridgeServer
    timers[0].fn();
    const probeDone = await waitUntil(() => selected.length === 1, 4000);
    if (!probeDone || selected[0].des[0] !== 'R1' || selected[0].nets[0] !== 'VOUT') {
      throw new Error('Scenario 5 failed: cross-probe select mismatch ' + JSON.stringify(selected));
    }
  }

  console.log('ALL_EEXT_RUNTIME_SCENARIOS_OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        driver_path = tmp_path / "run_eext_checks.js"
        driver_path.write_text(driver_js, encoding="utf-8")

        proc = subprocess.run(
            ["node", str(driver_path), str(bundle_path), str(port)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "ALL_EEXT_RUNTIME_SCENARIOS_OK" in proc.stdout
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)
