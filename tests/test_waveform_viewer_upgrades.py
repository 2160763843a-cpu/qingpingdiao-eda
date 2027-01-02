"""Tests for oscilloscope-grade Canvas2D waveform viewer, EVA overlay, and .cir export card."""
from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from qingpingdiao.analysis.report import render_html_report, write_html_report
from qingpingdiao.analysis.schemas import DiagnosticReportData, MetricEvaluation

_SAMPLE_CIR = (
    "* QingPingDiao Isolated Subcircuit\n"
    "V1 VIN 0 AC 1 DC 3.3\n"
    "R1 VIN VOUT 10k\n"
    "C1 VOUT 0 10n\n"
    ".tran 10u 10m\n"
    ".end\n"
)


def _extract_embedded_json(html_doc: str) -> dict[str, object]:
    m = re.search(
        r'<script id="qpd-report-data" type="application/json">(.*?)</script>',
        html_doc,
        re.DOTALL,
    )
    assert m is not None
    return json.loads(m.group(1))


def _extract_inline_js(html_doc: str) -> str:
    scripts = re.findall(r"<script(?![^>]*type=)>(.*?)</script>", html_doc, re.DOTALL)
    assert scripts, "Expected inline report JavaScript"
    return scripts[-1]


def _make_tran_eva_report() -> DiagnosticReportData:
    # 11 samples from 0 ms to 10 ms (1 ms step) for crisp deterministic cursor math
    t_vals = [i * 1e-3 for i in range(11)]
    return DiagnosticReportData(
        project_name="RC_Step_EVA_Board",
        goal_summary="验证瞬态阶跃响应与 EVA 极值容差包络",
        passed=True,
        before_waveform={"V(VOUT)": [0.0 + 0.25 * i for i in range(11)]},
        after_waveform={"V(VOUT)": [0.0 + 0.30 * i for i in range(11)]},
        eva_waveforms={
            "Nominal": {"V(VOUT)": [0.0 + 0.30 * i for i in range(11)]},
            "EVA_Worst_Low": {"V(VOUT)": [0.0 + 0.27 * i for i in range(11)]},
            "EVA_Worst_High": {"V(VOUT)": [0.0 + 0.33 * i for i in range(11)]},
        },
        x_name="time",
        x_values=t_vals,
        netlist_cir=_SAMPLE_CIR,
    )


def _make_ac_eva_only_report() -> DiagnosticReportData:
    freqs = [10.0, 100.0, 1000.0, 10000.0, 100000.0]
    return DiagnosticReportData(
        project_name="OpAmp_EVA_Only",
        goal_summary="仅包含 EVA 多角包络曲线的交流频响验证",
        passed=True,
        eva_waveforms={
            "Nominal": {"V(VOUT)": [0.0, -0.5, -3.0, -20.0, -40.0]},
            "EVA_Worst_Low": {"V(VOUT)": [-0.4, -1.1, -4.5, -22.5, -42.5]},
            "EVA_Worst_High": {"V(VOUT)": [0.3, -0.1, -1.8, -17.5, -37.5]},
        },
        x_name="freq",
        x_values=freqs,
        netlist_cir=_SAMPLE_CIR,
    )


def test_schema_backward_compatibility_and_new_fields() -> None:
    """New eva_waveforms and netlist_cir fields default cleanly without breaking existing callers."""
    legacy = DiagnosticReportData(
        project_name="Legacy_Case",
        goal_summary="Backward compatibility check",
        passed=True,
    )
    assert legacy.eva_waveforms == {}
    assert legacy.netlist_cir == ""

    rich = _make_tran_eva_report()
    dumped = rich.model_dump(mode="json")
    assert set(dumped["eva_waveforms"].keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}
    assert "V1 VIN 0" in dumped["netlist_cir"]
    restored = DiagnosticReportData.model_validate(dumped)
    assert restored.eva_waveforms == rich.eva_waveforms
    assert restored.netlist_cir == rich.netlist_cir


def test_waveform_viewer_controls_and_eva_payload() -> None:
    """Rendered HTML includes all oscilloscope toolbar controls, EVA payload, and zero external CDNs."""
    data = _make_tran_eva_report()
    html_out = render_html_report(data)

    assert not re.search(
        r"<(?:script|link)\b[^>]+(?:src|href)\s*=\s*['\"]https?://",
        html_out,
        re.IGNORECASE,
    )
    for elem_id in (
        "section-waveforms",
        "waveform-canvas",
        "waveform-tooltip",
        "series-toggles",
        "x-scale-linear",
        "x-scale-log",
        "wf-reset-zoom",
        "wf-cursor-toggle",
        "wf-cursor-clear",
        "waveform-cursor-bar",
        "wf-export-csv",
    ):
        assert f'id="{elem_id}"' in html_out

    payload = _extract_embedded_json(html_out)
    assert "eva_waveforms" in payload
    eva_wf = payload["eva_waveforms"]
    assert isinstance(eva_wf, dict)
    assert set(eva_wf.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}
    assert len(eva_wf["Nominal"]["V(VOUT)"]) == 11


def test_eva_only_waveform_renders_canvas_without_before_after() -> None:
    """Waveform viewer renders when x_values + eva_waveforms exist even if before/after are empty."""
    data = _make_ac_eva_only_report()
    assert data.before_waveform == {}
    assert data.after_waveform == {}

    html_out = render_html_report(data)
    assert 'id="waveform-canvas"' in html_out
    assert 'id="wf-export-csv"' in html_out
    assert ".OP DC ANALYSIS" not in html_out

    # Empty nested EVA dict without before/after must still fall back to DC OP bar chart
    op_fallback = DiagnosticReportData(
        project_name="DC_Fallback",
        goal_summary="OP fallback test",
        passed=True,
        x_name="freq",
        x_values=[10.0, 100.0],
        eva_waveforms={"Nominal": {}},
        before_metrics=[MetricEvaluation(name="vout_dc", measured=3.3, unit="V", passed=True)],
    )
    op_html = render_html_report(op_fallback)
    assert 'id="waveform-canvas"' not in op_html
    assert ".OP DC ANALYSIS" in op_html


def test_cir_netlist_card_rendering_escaping_and_file_export(tmp_path: Path) -> None:
    """Collapsible .cir card appears iff netlist_cir is non-empty, escapes XSS, and writes .cir file."""
    no_cir = DiagnosticReportData(
        project_name="No_Cir",
        goal_summary="No netlist test",
        passed=True,
        netlist_cir="   \n\t  ",
    )
    html_no_cir = render_html_report(no_cir)
    assert 'id="section-netlist-cir"' not in html_no_cir
    assert 'id="copy-cir-btn"' not in html_no_cir
    assert 'id="download-cir-btn"' not in html_no_cir
    assert "子电路 SPICE 网表导出（可直接导入嘉立创官方 NGspice 仿真）" not in html_no_cir

    xss_cir = "* XSS test\nR1 IN OUT 1k ; </pre><script>alert(1)</script>\n.end\n"
    with_cir = DiagnosticReportData(
        project_name="Buck_5V_Stage",
        goal_summary="CIR export test",
        passed=True,
        netlist_cir=xss_cir,
    )
    html_with_cir = render_html_report(with_cir)
    assert 'id="section-netlist-cir"' in html_with_cir
    assert "<details>" in html_with_cir
    assert "子电路 SPICE 网表导出（可直接导入嘉立创官方 NGspice 仿真）" in html_with_cir
    assert 'id="copy-cir-btn"' in html_with_cir
    assert 'id="download-cir-btn"' in html_with_cir
    assert 'data-filename="Buck_5V_Stage_subcircuit.cir"' in html_with_cir
    assert "<script>alert(1)</script>" not in html_with_cir
    assert "&lt;/pre&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in html_with_cir

    # write_html_report also exports companion .cir from data.netlist_cir when netlist_text is omitted
    out_html = tmp_path / "buck_report.html"
    write_html_report(with_cir, out_html)
    cir_file = out_html.with_suffix(".cir")
    assert cir_file.is_file()
    assert cir_file.read_text(encoding="utf-8") == xss_cir


def test_embedded_js_passes_node_syntax_and_interactive_runtime_harness(tmp_path: Path) -> None:
    """Validate JS syntax and run interactive zoom, pan, dual cursors, EVA band, CSV & .cir in Node."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    tran_html = render_html_report(_make_tran_eva_report())
    ac_html = render_html_report(_make_ac_eva_only_report())
    op_html = render_html_report(
        DiagnosticReportData(
            project_name="OP_With_Cir",
            goal_summary="DC OP with CIR card",
            passed=True,
            before_metrics=[MetricEvaluation(name="vout_dc", measured=3.3, unit="V", passed=True)],
            netlist_cir=_SAMPLE_CIR,
        )
    )

    js_source = _extract_inline_js(tran_html)
    js_file = tmp_path / "report_script.js"
    js_file.write_text(js_source, encoding="utf-8")

    # 1. Strict JS syntax check
    chk = subprocess.run(
        [node_bin, "--check", str(js_file)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert chk.returncode == 0, f"JS syntax error: {chk.stderr}"

    # 2. Headless Canvas2D + DOM behavioral harness executing the exact generated script
    harness_js = r"""
const fs = require("fs");
const vm = require("vm");

function runScenario(payload, opts) {
  const listeners = new Map();
  const winListeners = new Map();
  const createdDownloads = [];
  const copiedTexts = [];
  const drawOps = [];
  let activeDash = [];
  let lastFillAlpha = 1;
  let clipboardMode = opts.clipboardMode || "api";

  function makeEl(tag, id) {
    const elListeners = new Map();
    const attrs = new Map();
    const classes = new Set();
    const children = [];
    let _text = "";
    const el = {
      tagName: tag.toUpperCase(),
      id: id || "",
      get textContent() { return _text; },
      set textContent(v) { _text = String(v == null ? "" : v); children.length = 0; },
      value: "",
      disabled: false,
      style: {},
      width: 0,
      height: 0,
      offsetWidth: 160,
      offsetHeight: 80,
      children,
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle: (c, force) => {
          if (force === undefined) {
            if (classes.has(c)) { classes.delete(c); return false; }
            classes.add(c); return true;
          }
          if (force) classes.add(c); else classes.delete(c);
          return !!force;
        }
      },
      setAttribute: (k, v) => attrs.set(k, String(v)),
      getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
      appendChild: (ch) => { children.push(ch); return ch; },
      removeChild: (ch) => {
        const i = children.indexOf(ch);
        if (i >= 0) children.splice(i, 1);
        return ch;
      },
      addEventListener: (ev, fn) => {
        if (!elListeners.has(ev)) elListeners.set(ev, []);
        elListeners.get(ev).push(fn);
      },
      dispatch: (ev, evtObj) => {
        const fns = elListeners.get(ev) || [];
        fns.forEach((fn) => fn(evtObj || {}));
      },
      click: () => {
        if (el.tagName === "A" && el.download) {
          createdDownloads.push({ filename: el.download, href: el.href });
        }
        el.dispatch("click", { preventDefault() {} });
      },
      select: () => {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 700, height: 360 }),
      getContext: () => ({
        strokeStyle: "",
        fillStyle: "",
        lineWidth: 1,
        font: "",
        textAlign: "",
        textBaseline: "",
        globalAlpha: 1,
        setTransform() {},
        clearRect() { drawOps.length = 0; },
        save() {},
        restore() { activeDash = []; this.globalAlpha = 1; },
        beginPath() {},
        closePath() {},
        rect() {},
        clip() {},
        moveTo() {},
        lineTo() {},
        arc(x, y, r) { drawOps.push({ op: "arc", x, y, r, stroke: this.strokeStyle, fill: this.fillStyle }); },
        fillRect(x, y, w, h) { drawOps.push({ op: "fillRect", x, y, w, h, fill: this.fillStyle }); },
        setLineDash(d) { activeDash = d.slice(); },
        stroke() {
          drawOps.push({
            op: "stroke",
            stroke: this.strokeStyle,
            dash: activeDash.slice(),
            lineWidth: this.lineWidth
          });
        },
        fill() {
          lastFillAlpha = this.globalAlpha;
          drawOps.push({ op: "fill", fill: this.fillStyle, alpha: this.globalAlpha });
        },
        fillText(text, x, y) {
          drawOps.push({ op: "fillText", text: String(text), x, y });
        }
      })
    };
    return el;
  }

  function collectText(el) {
    if (!el) return "";
    if (!el.children.length) return el.textContent || "";
    return (el.textContent || "") + el.children.map(collectText).join(" | ");
  }

  const byId = new Map();
  function reg(tag, id, text) {
    const el = makeEl(tag, id);
    if (text !== undefined) el.textContent = text;
    byId.set(id, el);
    return el;
  }

  const docEl = makeEl("html", "root");
  docEl.setAttribute("data-theme", "dark");
  reg("button", "theme-toggle", "☀️ 亮色主题");
  reg("script", "qpd-report-data", JSON.stringify(payload));

  if (opts.hasWaveform) {
    reg("canvas", "waveform-canvas");
    reg("div", "waveform-tooltip");
    reg("div", "series-toggles");
    reg("button", "x-scale-linear", "Linear X");
    reg("button", "x-scale-log", "Log X");
    reg("button", "wf-reset-zoom", "重置视图");
    reg("button", "wf-cursor-toggle", "游标 A/B");
    reg("button", "wf-cursor-clear", "清除游标");
    reg("button", "wf-export-csv", "导出 CSV");
    reg("div", "waveform-cursor-bar");
  }
  if (opts.cirText) {
    reg("button", "copy-cir-btn", "复制网表 / Copy .cir");
    const dl = reg("button", "download-cir-btn", "下载 .cir");
    dl.setAttribute("data-filename", opts.cirFilename);
    reg("pre", "subcircuit-cir-code", opts.cirText);
  }

  const blobs = new Map();
  let blobSeq = 0;
  let lastExecCopyValue = "";
  const body = makeEl("body", "body");

  const sandbox = {
    Math, Number, String, Array, Object, JSON, isFinite, Date,
    setTimeout: () => 1,
    clearTimeout: () => {},
    Blob: function (parts, bopts) {
      this.content = parts.join("");
      this.type = (bopts && bopts.type) || "";
    },
    URL: {
      createObjectURL: (blob) => {
        const u = "blob:test-" + (++blobSeq);
        blobs.set(u, blob);
        return u;
      },
      revokeObjectURL: () => {}
    },
    navigator: clipboardMode === "api" ? {
      clipboard: {
        writeText: (txt) => {
          copiedTexts.push(txt);
          return { then: (ok) => { ok(); } };
        }
      }
    } : {},
    getComputedStyle: () => ({
      getPropertyValue: (k) => ({ "--border": "#263455", "--muted": "#93a4c3", "--text": "#e6edf7" }[k] || "")
    }),
    window: {
      devicePixelRatio: 1,
      addEventListener: (ev, fn) => {
        if (!winListeners.has(ev)) winListeners.set(ev, []);
        winListeners.get(ev).push(fn);
      },
      dispatch: (ev, evtObj) => {
        (winListeners.get(ev) || []).forEach((fn) => fn(evtObj || {}));
      }
    },
    document: {
      documentElement: docEl,
      body,
      getElementById: (id) => byId.get(id) || null,
      createElement: (tag) => makeEl(tag),
      execCommand: (cmd) => {
        if (cmd === "copy") {
          const ta = body.children.find((c) => c.tagName === "TEXTAREA");
          if (ta) {
            lastExecCopyValue = ta.value;
            copiedTexts.push(ta.value);
          }
          return true;
        }
        return false;
      }
    }
  };
  sandbox.window.window = sandbox.window;
  const code = fs.readFileSync(process.argv[2], "utf-8");
  vm.runInNewContext(code, sandbox);

  return {
    byId,
    drawOps,
    blobs,
    createdDownloads,
    copiedTexts,
    collectText,
    window: sandbox.window,
    docEl
  };
}

// --- Scenario 1: TRAN + Before/After + EVA Envelope + Zoom/Pan/Reset + Dual Cursors + CSV + CIR ---
const tranPayload = JSON.parse(process.argv[3]);
const cirText = process.argv[4];
const s1 = runScenario(tranPayload, {
  hasWaveform: true,
  cirText,
  cirFilename: "RC_Step_EVA_Board_subcircuit.cir",
  clipboardMode: "api"
});

const chips = s1.byId.get("series-toggles").children;
const chipIds = chips.map((c) => c.getAttribute("data-series-id"));
const initialEnvelopeFills = s1.drawOps.filter((o) => o.op === "fill" && o.alpha > 0.05 && o.alpha < 0.3);
const getXTicks = (sc) => sc.drawOps.filter((o) => o.op === "fillText" && o.y > 320 && o.y < 345).map((o) => o.text);
const getXAxisLabel = (sc) => (sc.drawOps.find((o) => o.op === "fillText" && o.y >= 350) || {}).text || "";
const initialTicks = getXTicks(s1);

// Wheel zoom in anchored at plot center (pad.l=64, pw=614 -> x=371 is frac=0.5)
const canvas = s1.byId.get("waveform-canvas");
canvas.dispatch("wheel", { clientX: 371, clientY: 180, deltaY: -100, preventDefault() {} });
const zoomedTicks = getXTicks(s1);
const zoomedAxisLabel = getXAxisLabel(s1);
const resetActiveAfterZoom = s1.byId.get("wf-reset-zoom").classList.contains("active");

// Off-center cursor-anchored zoom: reset, then zoom at frac=0.2 (x=64 + 0.2*614 = 186.8, t=2.000 ms)
// After 0.8x zoom: newSpan = 8 ms, newMin = 2 - 0.2*8 = 0.4 ms, newMax = 8.4 ms (anchor at frac=0.2 stays 2.000 ms!)
s1.byId.get("wf-reset-zoom").click();
canvas.dispatch("wheel", { clientX: 186.8, clientY: 180, deltaY: -100, preventDefault() {} });
const offCenterTicks = getXTicks(s1);

// Extreme zoom-in clamping test (80 consecutive wheel-ins must not yield NaN/Infinity)
for (let i = 0; i < 80; i++) {
  canvas.dispatch("wheel", { clientX: 200, clientY: 180, deltaY: -100, preventDefault() {} });
}
const extremeZoomTicks = getXTicks(s1);

// Reset View restores full X range
s1.byId.get("wf-reset-zoom").click();
const resetTicks = getXTicks(s1);

// Zoom in once, then drag pan (> 4px) — must shift view and NOT place cursors
canvas.dispatch("wheel", { clientX: 371, clientY: 180, deltaY: -100, preventDefault() {} });
const prePanTicks = getXTicks(s1);
canvas.dispatch("mousedown", { button: 0, clientX: 350, clientY: 180 });
s1.window.dispatch("mousemove", { clientX: 430, clientY: 182 });
s1.window.dispatch("mouseup", { clientX: 430, clientY: 182 });
const postPanTicks = getXTicks(s1);
const cursorBarAfterPan = s1.byId.get("waveform-cursor-bar").style.display;

// Reset View, then test Dual Cursors A & B (direct clicks with <= 4px jitter)
s1.byId.get("wf-reset-zoom").click();
s1.byId.get("wf-cursor-toggle").click();
const cursorToggleActive = s1.byId.get("wf-cursor-toggle").classList.contains("active");

// x=64 + 0.1*614 = 125.4 -> t = 1 ms (index 1); x=64 + 0.3*614 = 248.2 -> t = 3 ms (index 3); x=64 + 0.5*614 = 371 -> t = 5 ms (index 5)
canvas.dispatch("mousedown", { button: 0, clientX: 125.4, clientY: 180 });
s1.window.dispatch("mousemove", { clientX: 127.0, clientY: 181.0 }); // 1.9px jitter <= 4px -> still click!
s1.window.dispatch("mouseup", { clientX: 127.0, clientY: 181.0 });
const cursorBarAfterA = s1.collectText(s1.byId.get("waveform-cursor-bar"));

canvas.dispatch("mousedown", { button: 0, clientX: 248.2, clientY: 180 });
s1.window.dispatch("mouseup", { clientX: 248.2, clientY: 180 });
const cursorBarAfterAB = s1.collectText(s1.byId.get("waveform-cursor-bar"));
const cursorTagsDrawn = s1.drawOps.filter((o) => o.op === "fillText" && (o.text === "A" || o.text === "B")).map((o) => o.text);

// Third click updates Cursor B to t = 5 ms (Δt = +4 ms -> 1/|Δt| = 250 Hz)
canvas.dispatch("mousedown", { button: 0, clientX: 371.0, clientY: 180 });
s1.window.dispatch("mouseup", { clientX: 371.0, clientY: 180 });
const cursorBarAfterB2 = s1.collectText(s1.byId.get("waveform-cursor-bar"));

// Hide EVA_Worst_Low chip -> envelope band must disappear & CSV must omit it
const lowChip = chips.find((c) => c.getAttribute("data-series-id") === "eva:EVA_Worst_Low:V(VOUT)");
lowChip.click();
const fillsAfterHidingLow = s1.drawOps.filter((o) => o.op === "fill" && o.alpha > 0.05 && o.alpha < 0.3);
const cursorBarAfterHideLow = s1.collectText(s1.byId.get("waveform-cursor-bar"));

// Export CSV with EVA_Worst_Low hidden
s1.byId.get("wf-export-csv").click();
const csvDl = s1.createdDownloads[s1.createdDownloads.length - 1];
const csvBlob = s1.blobs.get(csvDl.href);

// Clear cursors
s1.byId.get("wf-cursor-clear").click();
const clearDisabledAfterClear = s1.byId.get("wf-cursor-clear").disabled;

// Copy & download .cir
s1.byId.get("copy-cir-btn").click();
s1.byId.get("download-cir-btn").click();
const cirDl = s1.createdDownloads[s1.createdDownloads.length - 1];
const cirBlob = s1.blobs.get(cirDl.href);

// --- Scenario 2: AC Log-X EVA-only ---
const acPayload = JSON.parse(process.argv[5]);
const s2 = runScenario(acPayload, { hasWaveform: true });
const acLogActive = s2.byId.get("x-scale-log").classList.contains("active");
s2.byId.get("waveform-canvas").dispatch("wheel", { clientX: 371, clientY: 180, deltaY: -100, preventDefault() {} });
const acZoomedTicks = getXTicks(s2);

// --- Scenario 3: DC OP (no canvas) with CIR fallback clipboard copy & theme toggle ---
const opPayload = JSON.parse(process.argv[6]);
const s3 = runScenario(opPayload, {
  hasWaveform: false,
  cirText,
  cirFilename: "OP_With_Cir_subcircuit.cir",
  clipboardMode: "fallback"
});
s3.byId.get("theme-toggle").click();
s3.byId.get("copy-cir-btn").click();
s3.byId.get("download-cir-btn").click();
const opCirDl = s3.createdDownloads[0];
const opCirBlob = s3.blobs.get(opCirDl.href);

console.log(JSON.stringify({
  chipIds,
  initialEnvelopeFillCount: initialEnvelopeFills.length,
  fillsAfterHidingLowCount: fillsAfterHidingLow.length,
  initialTicks,
  zoomedTicks,
  zoomedAxisLabel,
  offCenterTicks,
  resetActiveAfterZoom,
  extremeZoomTicks,
  resetTicks,
  prePanTicks,
  postPanTicks,
  cursorBarAfterPan,
  cursorToggleActive,
  cursorBarAfterA,
  cursorBarAfterAB,
  cursorTagsDrawn,
  cursorBarAfterB2,
  cursorBarAfterHideLow,
  clearDisabledAfterClear,
  csvFilename: csvDl.filename,
  csvMime: csvBlob.type,
  csvContent: csvBlob.content,
  copiedCirApi: s1.copiedTexts[0],
  cirFilename: cirDl.filename,
  cirContent: cirBlob.content,
  acLogActive,
  acZoomedTicks,
  opThemeAfterClick: s3.docEl.getAttribute("data-theme"),
  opCopiedCirFallback: s3.copiedTexts[0],
  opCirFilename: opCirDl.filename,
  opCirContent: opCirBlob.content
}));
"""
    harness_file = tmp_path / "harness.js"
    harness_file.write_text(harness_js, encoding="utf-8")

    proc = subprocess.run(
        [
            node_bin,
            str(harness_file),
            str(js_file),
            json.dumps(_extract_embedded_json(tran_html)),
            _SAMPLE_CIR,
            json.dumps(_extract_embedded_json(ac_html)),
            json.dumps(_extract_embedded_json(op_html)),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    res = json.loads(proc.stdout)

    # EVA + Before/After series chips & envelope band
    assert res["chipIds"] == [
        "before:V(VOUT)",
        "after:V(VOUT)",
        "eva:Nominal:V(VOUT)",
        "eva:EVA_Worst_Low:V(VOUT)",
        "eva:EVA_Worst_High:V(VOUT)",
    ]
    assert res["initialEnvelopeFillCount"] >= 1
    assert res["fillsAfterHidingLowCount"] == 0

    # Wheel zoom, off-center anchoring, clamping, reset, and drag pan
    assert res["resetActiveAfterZoom"] is True
    assert "zoomed" in res["zoomedAxisLabel"]
    assert res["zoomedTicks"] != res["initialTicks"]
    assert res["zoomedTicks"][0] == "1.000 ms" and res["zoomedTicks"][-1] == "9.000 ms"
    # Off-center anchor at frac=0.2 (2 ms): 0.8x zoom yields [0.4 ms .. 8.4 ms], tick[1] at frac=0.2 is 2.000 ms!
    assert res["offCenterTicks"][0] == "400.0 µs"
    assert res["offCenterTicks"][1] == "2.000 ms"
    assert res["offCenterTicks"][-1] == "8.400 ms"
    assert all("NaN" not in t and "Infinity" not in t for t in res["extremeZoomTicks"])
    assert res["resetTicks"] == res["initialTicks"]
    assert res["postPanTicks"] != res["prePanTicks"]
    assert res["cursorBarAfterPan"] == "none"

    # Dual cursors A/B + ΔX + 1/|Δt| + Y_A/Y_B/ΔY
    assert res["cursorToggleActive"] is True
    assert "A (time): 1.000 ms" in res["cursorBarAfterA"]
    assert "A (time): 1.000 ms" in res["cursorBarAfterAB"]
    assert "B (time): 3.000 ms" in res["cursorBarAfterAB"]
    assert "ΔX = +2.000 ms" in res["cursorBarAfterAB"]
    assert "1/|Δt| = 500.0 Hz" in res["cursorBarAfterAB"]
    assert "Nominal · V(VOUT): Y_A=0.3 · Y_B=0.9 · ΔY=+0.6" in res["cursorBarAfterAB"]
    assert set(res["cursorTagsDrawn"]) == {"A", "B"}
    assert "B (time): 5.000 ms" in res["cursorBarAfterB2"]
    assert "ΔX = +4.000 ms" in res["cursorBarAfterB2"]
    assert "1/|Δt| = 250.0 Hz" in res["cursorBarAfterB2"]
    assert "EVA_Worst_Low" not in res["cursorBarAfterHideLow"]
    assert res["clearDisabledAfterClear"] is True

    # CSV Blob export contains only visible series and exact numeric rows
    assert res["csvFilename"] == "RC_Step_EVA_Board_waveforms.csv"
    assert res["csvMime"] == "text/csv;charset=utf-8"
    rows = list(csv.reader(io.StringIO(res["csvContent"])))
    assert rows[0] == [
        "time",
        "Before · V(VOUT)",
        "After · V(VOUT)",
        "Nominal · V(VOUT)",
        "EVA_Worst_High · V(VOUT)",
    ]
    assert len(rows) == 12  # header + 11 samples
    assert float(rows[2][0]) == pytest.approx(1e-3)
    assert float(rows[2][3]) == pytest.approx(0.30)
    assert float(rows[2][4]) == pytest.approx(0.33)

    # AC log-X zoom works in log10 space
    assert res["acLogActive"] is True
    assert all("NaN" not in t and "Infinity" not in t for t in res["acZoomedTicks"])
    assert res["acZoomedTicks"][0] != "10.00 Hz"

    # .cir copy & download (both Clipboard API and fallback on DC OP report without canvas)
    assert res["copiedCirApi"] == _SAMPLE_CIR
    assert res["cirFilename"] == "RC_Step_EVA_Board_subcircuit.cir"
    assert res["cirContent"] == _SAMPLE_CIR
    assert res["opThemeAfterClick"] == "light"
    assert res["opCopiedCirFallback"] == _SAMPLE_CIR
    assert res["opCirFilename"] == "OP_With_Cir_subcircuit.cir"
    assert res["opCirContent"] == _SAMPLE_CIR


def _assert_clean_standalone_cir_text(cir_text: str) -> None:
    low = cir_text.lower()
    assert cir_text.strip()
    assert ".control" not in low
    assert ".endc" not in low
    assert "wrdata" not in low
    assert "qpd_out.dat" not in low
    assert re.search(r"^\.end\s*$", cir_text, flags=re.IGNORECASE | re.MULTILINE)


def _extract_cir_code_from_html(html_doc: str) -> str:
    import html as html_lib

    m = re.search(
        r'<pre id="subcircuit-cir-code"[^>]*><code>(.*?)</code></pre>',
        html_doc,
        re.DOTALL,
    )
    assert m is not None, "Expected #subcircuit-cir-code block in rendered HTML"
    return html_lib.unescape(m.group(1))


def test_report_eva_alignment_and_op_safe_fallback() -> None:
    """Variable-timestep EVA curves resample onto reference_x; .op safely skips EVA while keeping .cir."""
    from qingpingdiao.analysis.schemas import SensitivityItem
    from qingpingdiao.eda import parse_eprj3_project
    from qingpingdiao.pipelines import (
        align_eva_waveforms_to_x,
        build_report_netlist_cir,
        capture_report_eva_waveforms,
    )
    from qingpingdiao.spice import NgspiceRunner, SimulationRequest, StimulusSpec, resolve_models

    # 1. Monotonic resampling aligns variable-timestep EVA curves onto reference_x
    ref_x = [0.0, 1e-3, 2e-3, 3e-3, 4e-3]
    eva_x = [0.0, 2e-3, 4e-3]
    eva_raw = {
        "Nominal": {"v(vout)": [0.0, 2.0, 4.0]},
        "EVA_Worst_Low": {"v(vout)": [0.0, 1.8, 3.6]},
        "EVA_Worst_High": {"v(vout)": [0.0, 2.2, 4.4]},
    }
    aligned_x, aligned_eva = align_eva_waveforms_to_x(eva_x, eva_raw, ref_x)
    assert aligned_x == ref_x
    assert set(aligned_eva.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}
    assert aligned_eva["Nominal"]["v(vout)"] == pytest.approx([0.0, 1.0, 2.0, 3.0, 4.0])
    assert aligned_eva["EVA_Worst_Low"]["v(vout)"] == pytest.approx([0.0, 0.9, 1.8, 2.7, 3.6])
    assert aligned_eva["EVA_Worst_High"]["v(vout)"] == pytest.approx([0.0, 1.1, 2.2, 3.3, 4.4])

    # 2. .op safely returns empty eva_waveforms without raising while still building clean .cir
    repo_root = Path(__file__).resolve().parents[1]
    rc_eprj = repo_root / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"
    schematic = parse_eprj3_project(rc_eprj)
    resolved = resolve_models(schematic)
    op_req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 3.3})],
        probe_nodes=["VIN", "VOUT"],
    )
    dummy_sens = [
        SensitivityItem(
            designator="R1",
            nominal_value="10k",
            metric_name="v_out_dc",
            sensitivity_pct=1.0,
            impact_delta=0.1,
        )
    ]
    out_x, out_eva = capture_report_eva_waveforms(
        schematic,
        resolved,
        op_req,
        NgspiceRunner(),
        sensitivity=dummy_sens,
        reference_x=[],
    )
    assert out_x == []
    assert out_eva == {}

    op_cir = build_report_netlist_cir(schematic, op_req, resolved=resolved)
    _assert_clean_standalone_cir_text(op_cir)
    assert ".op" in op_cir.lower()


def test_e2e_tune_case2_populates_eva_waveforms_and_clean_cir(tmp_path: Path) -> None:
    """Real `qpd tune --report` on case2_opamp_filter populates EVA 3-curve overlay & standalone .cir."""
    from typer.testing import CliRunner

    from qingpingdiao.cli import app
    from qingpingdiao.spice import NgspiceRunner

    runner = NgspiceRunner()
    if not runner.ready or runner.executable is None:
        pytest.skip("ngspice not installed")

    repo_root = Path(__file__).resolve().parents[1]
    case2_eprj = repo_root / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
    out_html = tmp_path / "case2_diag_report.html"

    cli_res = CliRunner().invoke(
        app,
        [
            "tune",
            str(case2_eprj),
            "--target-fc",
            "1000",
            "--tunable",
            "R1",
            "--tunable",
            "R2",
            "--series",
            "E24",
            "--report",
            str(out_html),
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert out_html.is_file()
    out_cir = out_html.with_suffix(".cir")
    assert out_cir.is_file()

    html_doc = out_html.read_text(encoding="utf-8")
    payload = _extract_embedded_json(html_doc)

    # Interactive controls + EVA 3-curve envelope aligned with x_values & before/after waveforms
    assert 'id="waveform-canvas"' in html_doc
    assert 'id="wf-cursor-toggle"' in html_doc
    assert 'id="wf-export-csv"' in html_doc
    assert 'id="section-netlist-cir"' in html_doc
    assert 'id="copy-cir-btn"' in html_doc
    assert 'id="download-cir-btn"' in html_doc

    x_vals = payload["x_values"]
    assert isinstance(x_vals, list) and len(x_vals) > 50
    assert "freq" in str(payload["x_name"]).lower()

    eva = payload["eva_waveforms"]
    assert isinstance(eva, dict)
    assert set(eva.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}

    after_wf = payload["after_waveform"]
    assert isinstance(after_wf, dict)
    assert "v(vout)_mag_db" in after_wf
    for corner_name in ("Nominal", "EVA_Worst_Low", "EVA_Worst_High"):
        curves = eva[corner_name]
        assert "v(vout)_mag_db" in curves
        assert len(curves["v(vout)_mag_db"]) == len(x_vals)

    assert eva["Nominal"]["v(vout)_mag_db"] == pytest.approx(after_wf["v(vout)_mag_db"], rel=1e-6)
    max_env_spread = max(
        abs(hi - lo)
        for lo, hi in zip(
            eva["EVA_Worst_Low"]["v(vout)_mag_db"],
            eva["EVA_Worst_High"]["v(vout)_mag_db"],
            strict=True,
        )
    )
    assert max_env_spread > 0.05

    # Clean standalone .cir rendered in HTML card AND written to sidecar .cir, executable in ngspice
    html_cir = _extract_cir_code_from_html(html_doc)
    disk_cir = out_cir.read_text(encoding="utf-8")
    assert html_cir == disk_cir
    _assert_clean_standalone_cir_text(disk_cir)
    assert ".ac dec " in disk_cir.lower()
    assert "1Meg" in disk_cir

    raw_out = tmp_path / "case2_standalone.raw"
    proc = subprocess.run(
        [str(runner.executable), "-b", "-r", str(raw_out), str(out_cir)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert raw_out.is_file() and raw_out.stat().st_size > 0


def test_e2e_mcp_rc_filter_hydrates_eva_waveforms_and_clean_cir(tmp_path: Path) -> None:
    """Real MCP diagnose -> apply_eco -> generate_diagnostic_report hydrates EVA & standalone .cir."""
    from qingpingdiao import mcp_server
    from qingpingdiao.spice import NgspiceRunner

    if not NgspiceRunner().ready:
        pytest.skip("ngspice not installed")

    repo_root = Path(__file__).resolve().parents[1]
    sandbox = tmp_path / "rc_filter_demo"
    shutil.copytree(repo_root / "samples" / "rc_filter_demo", sandbox)
    eprj = sandbox / "rc_filter_demo.eprj3"

    targets = [{"name": "cutoff_hz", "node": "VOUT", "target_value": 1000.0, "unit": "Hz", "tolerance_pct": 5.0}]
    diag = mcp_server.diagnose_root_cause(str(eprj), targets=targets, sim_type="ac")
    assert diag["ok"] is True

    eco = mcp_server.apply_eco_and_verify(
        str(eprj),
        updates={"R1": "1.6k"},
        targets=targets,
        sim_type="ac",
        backup=True,
    )
    assert eco["verified"] is True

    out_html = tmp_path / "mcp_rc_report.html"
    rep = mcp_server.generate_diagnostic_report(
        report_data={
            "project_name": "rc_filter_demo",
            "goal_summary": "Tune RC filter to 1kHz with EVA envelope and standalone .cir",
            "passed": True,
        },
        output_path=str(out_html),
        project_path=str(eprj),
    )
    assert rep["ok"] is True
    assert out_html.is_file()
    cir_path = out_html.with_suffix(".cir")
    assert cir_path.is_file()

    html_doc = out_html.read_text(encoding="utf-8")
    payload = _extract_embedded_json(html_doc)
    x_vals = payload["x_values"]
    eva = payload["eva_waveforms"]
    assert isinstance(x_vals, list) and len(x_vals) > 50
    assert isinstance(eva, dict)
    assert set(eva.keys()) == {"Nominal", "EVA_Worst_Low", "EVA_Worst_High"}
    for corner_name in ("Nominal", "EVA_Worst_Low", "EVA_Worst_High"):
        assert len(eva[corner_name]["v(vout)_mag_db"]) == len(x_vals)

    html_cir = _extract_cir_code_from_html(html_doc)
    disk_cir = cir_path.read_text(encoding="utf-8")
    assert html_cir == disk_cir
    _assert_clean_standalone_cir_text(disk_cir)
    assert "1.6k" in disk_cir
    assert ".ac dec " in disk_cir.lower()

