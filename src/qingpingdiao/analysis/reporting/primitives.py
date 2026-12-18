"""HTML/JSON escaping, formatting, status pills, and report CSS stylesheet."""
from __future__ import annotations

import html
import json
from typing import Any


def _esc(value: Any) -> str:
    """HTML-escape any value safely for text and attribute contexts."""
    return html.escape(str(value), quote=True)


def _safe_json_for_script(payload: Any) -> str:
    """Serialize JSON safely for embedding inside a <script type='application/json'> tag."""
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    return (
        raw.replace("</", r"<\/")
        .replace("<!--", r"<\!--")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
    )


def _fmt_num(value: float | None, digits: int = 4) -> str:
    """Format a floating-point number concisely for engineering tables."""
    if value is None:
        return "—"
    abs_v = abs(value)
    if abs_v == 0:
        return "0"
    if abs_v >= 1e5 or abs_v < 1e-3:
        return f"{value:.3e}"
    return f"{value:.{digits}g}"


def _fmt_pct(value: float | None) -> str:
    """Format a percentage value with sign."""
    if value is None:
        return "—"
    return f"{value:+.2f}%"


def _status_pill(passed: bool, pass_text: str = "PASS", fail_text: str = "FAIL") -> str:
    cls = "pill-pass" if passed else "pill-fail"
    label = pass_text if passed else fail_text
    return f'<span class="pill {cls}">{_esc(label)}</span>'


def _soa_pill(status: str) -> str:
    mapping = {
        "PASS": "pill-pass",
        "WARN": "pill-warn",
        "FAIL": "pill-fail",
    }
    cls = mapping.get(status.upper(), "pill-info")
    return f'<span class="pill {cls}">{_esc(status.upper())}</span>'


def _severity_pill(severity: str) -> str:
    mapping = {
        "fatal": ("pill-fatal", "FATAL"),
        "error": ("pill-fail", "ERROR"),
        "warning": ("pill-warn", "WARNING"),
        "info": ("pill-info", "INFO"),
    }
    cls, label = mapping.get(severity.lower(), ("pill-info", severity.upper()))
    return f'<span class="pill {cls}">{_esc(label)}</span>'


def _confidence_badge(designator: str, confidence: str) -> str:
    tier_map = {
        "passive_native": ("pill-pass", "Native"),
        "tier1_library": ("pill-pass", "Tier-1 Lib"),
        "tier2_behavioral_macro": ("pill-warn", "Tier-2 Macro"),
        "tier3_missing": ("pill-fail", "Tier-3 Missing"),
    }
    cls, label = tier_map.get(confidence, ("pill-info", confidence))
    return (
        f'<span class="conf-chip">'
        f'<strong>{_esc(designator)}</strong>'
        f'<span class="pill {cls}">{_esc(label)}</span>'
        f"</span>"
    )


_CSS = """
:root, [data-theme="dark"] {
  --bg: #0b1020;
  --bg-elev: #121a2f;
  --bg-soft: #18233d;
  --border: #263455;
  --text: #e6edf7;
  --muted: #93a4c3;
  --accent: #38bdf8;
  --accent-2: #818cf8;
  --pass: #22c55e;
  --pass-bg: rgba(34, 197, 94, 0.14);
  --warn: #f59e0b;
  --warn-bg: rgba(245, 158, 11, 0.16);
  --fail: #ef4444;
  --fail-bg: rgba(239, 68, 68, 0.16);
  --fatal: #dc2626;
  --fatal-bg: rgba(220, 38, 38, 0.24);
  --info: #38bdf8;
  --info-bg: rgba(56, 189, 248, 0.15);
  --code-bg: #080c18;
  --shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
}
[data-theme="light"] {
  --bg: #f4f7fb;
  --bg-elev: #ffffff;
  --bg-soft: #eef2f8;
  --border: #d5dfec;
  --text: #0f172a;
  --muted: #52627a;
  --accent: #0284c7;
  --accent-2: #4f46e5;
  --pass: #15803d;
  --pass-bg: rgba(21, 128, 61, 0.12);
  --warn: #b45309;
  --warn-bg: rgba(180, 83, 9, 0.13);
  --fail: #b91c1c;
  --fail-bg: rgba(185, 28, 28, 0.12);
  --fatal: #991b1b;
  --fatal-bg: rgba(153, 27, 27, 0.18);
  --info: #0369a1;
  --info-bg: rgba(3, 105, 161, 0.12);
  --code-bg: #f1f5f9;
  --shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Microsoft YaHei", Roboto, Helvetica, Arial, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.55;
}
.mono, code, pre {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas,
    "Liberation Mono", "Courier New", monospace;
}
.container {
  max-width: 1280px;
  margin: 0 auto;
  padding: 24px 20px 56px;
}
.hero {
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 24px 28px;
  box-shadow: var(--shadow);
  margin-bottom: 20px;
}
.hero-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}
.brand-kicker {
  font-size: 12px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--accent);
  font-weight: 700;
}
h1 {
  margin: 4px 0 6px;
  font-size: 24px;
  line-height: 1.25;
}
h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
}
.goal-text {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 14px;
}
.plain-summary {
  margin-top: 16px;
  padding: 14px 16px;
  border-radius: 12px;
  background: var(--bg-soft);
  border-left: 4px solid var(--accent);
  font-size: 14px;
  line-height: 1.7;
}
.plain-summary-title {
  font-weight: 700;
  margin-bottom: 4px;
  color: var(--accent);
}
.section-desc {
  margin: -6px 0 14px;
  color: var(--muted);
  font-size: 13px;
}
.hero-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.btn {
  background: var(--bg-soft);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 12px;
  font-size: 13px;
  cursor: pointer;
  font-weight: 600;
  transition: border-color 0.15s, background 0.15s;
}
.btn:hover { border-color: var(--accent); }
.btn.active {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
}
.btn-sm { padding: 4px 10px; font-size: 12px; }
.pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.03em;
  white-space: nowrap;
}
.pill-lg { padding: 6px 14px; font-size: 13px; }
.pill-pass { color: var(--pass); background: var(--pass-bg); border: 1px solid var(--pass); }
.pill-warn { color: var(--warn); background: var(--warn-bg); border: 1px solid var(--warn); }
.pill-fail { color: var(--fail); background: var(--fail-bg); border: 1px solid var(--fail); }
.pill-fatal { color: var(--fatal); background: var(--fatal-bg); border: 1px solid var(--fatal); }
.pill-info { color: var(--info); background: var(--info-bg); border: 1px solid var(--info); }
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin-top: 18px;
}
.kpi-compact { margin-top: 0; margin-bottom: 14px; }
.kpi-card {
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 13px 15px;
}
.kpi-label { font-size: 12px; color: var(--muted); }
.kpi-value { font-size: 18px; font-weight: 700; margin-top: 4px; }
.kpi-sub { font-size: 12px; color: var(--muted); margin-top: 3px; }
.accent { color: var(--accent); }
.meta-strip {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 13px;
}
.conf-list { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.conf-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 3px 8px 3px 10px;
  font-size: 12px;
}
.card {
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 20px 24px;
  margin-bottom: 18px;
  box-shadow: var(--shadow);
}
.section-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}
.subhead {
  margin: 18px 0 10px;
  font-size: 14px;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td {
  text-align: left;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
th {
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
  background: var(--bg-soft);
}
tr:last-child td { border-bottom: none; }
.strong { font-weight: 700; }
.muted { color: var(--muted); font-size: 12px; }
.arrow { color: var(--muted); margin: 0 4px; }
.empty-state {
  padding: 20px;
  text-align: center;
  color: var(--muted);
  background: var(--bg-soft);
  border-radius: 10px;
  border: 1px dashed var(--border);
  font-size: 13px;
}
.chart-controls {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.series-toggles { display: flex; flex-wrap: wrap; gap: 8px; }
.series-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-soft);
  font-size: 12px;
  cursor: pointer;
  user-select: none;
}
.series-chip.off { opacity: 0.45; }
.swatch { width: 14px; height: 3px; border-radius: 2px; display: inline-block; }
.swatch.dashed {
  background: repeating-linear-gradient(
    90deg, currentColor 0, currentColor 4px, transparent 4px, transparent 7px
  );
}
.chart-stage {
  position: relative;
  width: 100%;
  height: 360px;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
}
#waveform-canvas { width: 100%; height: 100%; display: block; cursor: crosshair; }
.chart-tooltip {
  position: absolute;
  pointer-events: none;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px 11px;
  font-size: 12px;
  box-shadow: var(--shadow);
  min-width: 170px;
  display: none;
  z-index: 5;
}
.culprit-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  background: var(--warn-bg);
  border: 1px solid var(--warn);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
  font-size: 13px;
}
.tornado-chart { display: flex; flex-direction: column; gap: 9px; }
.tornado-row {
  display: grid;
  grid-template-columns: minmax(170px, 240px) 1fr minmax(120px, 160px);
  align-items: center;
  gap: 12px;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--bg-soft);
}
.tornado-top { border: 1px solid var(--warn); }
.tornado-label { display: flex; flex-direction: column; gap: 2px; font-size: 13px; }
.tornado-track {
  height: 14px;
  background: var(--code-bg);
  border-radius: 999px;
  overflow: hidden;
  border: 1px solid var(--border);
}
.tornado-bar { height: 100%; border-radius: 999px; }
.tornado-pos { background: linear-gradient(90deg, #38bdf8, #818cf8); }
.tornado-neg { background: linear-gradient(90deg, #f59e0b, #ef4444); }
.tornado-val { text-align: right; font-size: 12px; }
.metric-chip {
  display: inline-block;
  margin: 2px 4px 2px 0;
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 12px;
  font-family: ui-monospace, Consolas, monospace;
}
.metric-chip.ok { background: var(--pass-bg); color: var(--pass); }
.metric-chip.bad { background: var(--fail-bg); color: var(--fail); }
.findings-list { display: flex; flex-direction: column; gap: 12px; }
.finding-card {
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-left: 4px solid var(--info);
  border-radius: 10px;
  padding: 14px 16px;
}
.finding-card.severity-fatal { border-left-color: var(--fatal); }
.finding-card.severity-error { border-left-color: var(--fail); }
.finding-card.severity-warning { border-left-color: var(--warn); }
.finding-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.finding-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 14px; }
.finding-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--muted);
}
.finding-cause { margin: 8px 0 0; font-size: 13px; }
.finding-patch {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
  font-size: 13px;
}
.code-mini {
  margin: 8px 0 0;
  padding: 10px 12px;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 12px;
  overflow-x: auto;
}
.diff-old { color: var(--fail); text-decoration: line-through; }
.diff-new { color: var(--pass); font-weight: 700; }
.emb-notes { margin: 0 0 14px; padding-left: 20px; font-size: 13px; color: var(--muted); }
.code-box {
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
}
.code-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 14px;
  background: var(--bg-soft);
  border-bottom: 1px solid var(--border);
  font-size: 12px;
}
.code-box pre {
  margin: 0;
  padding: 14px 16px;
  overflow-x: auto;
  font-size: 12.5px;
  line-height: 1.5;
}
.footer {
  text-align: center;
  color: var(--muted);
  font-size: 12px;
  margin-top: 28px;
}
@media (max-width: 720px) {
  .tornado-row { grid-template-columns: 1fr; gap: 6px; }
  .tornado-val { text-align: left; }
}
"""
