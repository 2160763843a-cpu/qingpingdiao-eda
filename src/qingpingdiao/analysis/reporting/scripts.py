"""Embedded zero-CDN client-side JavaScript for interactive HTML diagnostic reports."""
from __future__ import annotations

_JS = r"""
(function () {
  "use strict";

  const root = document.documentElement;
  let redrawWaveform = function () {};

  const themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      const next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
      root.setAttribute("data-theme", next);
      themeBtn.textContent = next === "light" ? "🌙 暗色主题" : "☀️ 亮色主题";
      redrawWaveform();
    });
  }

  function sanitizeFilename(name, fallback) {
    const clean = String(name || "")
      .trim()
      .replace(/[^a-zA-Z0-9_\-\u4e00-\u9fff]+/g, "_")
      .replace(/^_+|_+$/g, "");
    return clean || fallback;
  }

  function flashButtonLabel(btn, doneLabel) {
    if (!btn) return;
    if (!btn.getAttribute("data-orig-label")) {
      btn.setAttribute("data-orig-label", btn.textContent || "");
    }
    btn.textContent = doneLabel;
    if (btn._fbTimer) clearTimeout(btn._fbTimer);
    btn._fbTimer = setTimeout(function () {
      btn.textContent = btn.getAttribute("data-orig-label") || "";
      btn._fbTimer = null;
    }, 1600);
  }

  function copyTextWithFeedback(btn, txt, doneLabel) {
    const done = function () {
      flashButtonLabel(btn, doneLabel || "已复制 / Copied ✓");
    };
    function fallbackCopy() {
      const ta = document.createElement("textarea");
      ta.value = txt;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); done(); } catch (e) {}
      document.body.removeChild(ta);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done, fallbackCopy);
    } else {
      fallbackCopy();
    }
  }

  function downloadBlob(filename, content, mimeType) {
    const blob = new Blob([content], { type: mimeType || "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  const copyBtn = document.getElementById("copy-c-btn");
  const codeEl = document.getElementById("embedded-c-code");
  if (copyBtn && codeEl) {
    copyBtn.addEventListener("click", function () {
      copyTextWithFeedback(copyBtn, codeEl.textContent || "", "已复制 / Copied ✓");
    });
  }

  const dataNode = document.getElementById("qpd-report-data");
  let reportData = {};
  if (dataNode) {
    try {
      reportData = JSON.parse(dataNode.textContent || "{}");
    } catch (err) {
      reportData = {};
    }
  }

  const copyCirBtn = document.getElementById("copy-cir-btn");
  const downloadCirBtn = document.getElementById("download-cir-btn");
  const cirCodeEl = document.getElementById("subcircuit-cir-code");
  if (copyCirBtn && cirCodeEl) {
    copyCirBtn.addEventListener("click", function () {
      copyTextWithFeedback(copyCirBtn, cirCodeEl.textContent || "", "已复制 .cir ✓");
    });
  }
  if (downloadCirBtn && cirCodeEl) {
    downloadCirBtn.addEventListener("click", function () {
      const fname =
        downloadCirBtn.getAttribute("data-filename") ||
        (sanitizeFilename(reportData.project_name, "project") + "_subcircuit.cir");
      downloadBlob(fname, cirCodeEl.textContent || "", "text/plain;charset=utf-8");
      flashButtonLabel(downloadCirBtn, "已下载 ✓");
    });
  }

  const canvas = document.getElementById("waveform-canvas");
  const tooltip = document.getElementById("waveform-tooltip");
  const togglesEl = document.getElementById("series-toggles");
  const btnLin = document.getElementById("x-scale-linear");
  const btnLog = document.getElementById("x-scale-log");
  const btnResetZoom = document.getElementById("wf-reset-zoom");
  const btnCursorToggle = document.getElementById("wf-cursor-toggle");
  const btnCursorClear = document.getElementById("wf-cursor-clear");
  const btnExportCsv = document.getElementById("wf-export-csv");
  const cursorBar = document.getElementById("waveform-cursor-bar");
  if (!canvas || !tooltip) return;

  const xValues = Array.isArray(reportData.x_values) ? reportData.x_values : [];
  const xName = String(reportData.x_name || "x");
  const palette = ["#38bdf8", "#22c55e", "#f59e0b", "#c084fc", "#fb7185", "#2dd4bf"];
  const evaPalettes = {
    nominal: ["#10b981", "#2dd4bf", "#22c55e", "#14b8a6"],
    high: ["#f97316", "#fb7185", "#f59e0b", "#ef4444"],
    low: ["#a855f7", "#60a5fa", "#818cf8", "#38bdf8"],
    other: ["#e879f9", "#facc15", "#94a3b8", "#fb923c"]
  };

  function classifyEvaRole(cornerName) {
    const low = String(cornerName || "").toLowerCase();
    if (/nominal|nom|typ/.test(low)) return "nominal";
    if (/high|max|upper/.test(low)) return "high";
    if (/low|min|lower/.test(low)) return "low";
    return "other";
  }

  const seriesList = [];
  const beforeWf = reportData.before_waveform || {};
  const afterWf = reportData.after_waveform || {};
  const evaWf = reportData.eva_waveforms || {};

  let colorIdx = 0;
  Object.keys(beforeWf).forEach(function (k) {
    seriesList.push({
      id: "before:" + k,
      label: "Before · " + k,
      values: Array.isArray(beforeWf[k]) ? beforeWf[k] : [],
      color: palette[colorIdx % palette.length],
      dashed: true,
      dashPattern: [6, 4],
      lineWidth: 1.8,
      visible: true,
      evaCorner: null,
      evaNode: null,
      evaRole: null
    });
    colorIdx++;
  });

  colorIdx = 0;
  Object.keys(afterWf).forEach(function (k) {
    seriesList.push({
      id: "after:" + k,
      label: "After · " + k,
      values: Array.isArray(afterWf[k]) ? afterWf[k] : [],
      color: palette[colorIdx % palette.length],
      dashed: false,
      dashPattern: [],
      lineWidth: 2.4,
      visible: true,
      evaCorner: null,
      evaNode: null,
      evaRole: null
    });
    colorIdx++;
  });

  const preferredCorners = ["Nominal", "EVA_Worst_Low", "EVA_Worst_High"];
  const evaCornerOrder = preferredCorners.filter(function (c) {
    return Object.prototype.hasOwnProperty.call(evaWf, c);
  });
  Object.keys(evaWf).forEach(function (c) {
    if (evaCornerOrder.indexOf(c) === -1) evaCornerOrder.push(c);
  });

  const evaNodeIndexMap = {};
  let evaNodeCount = 0;
  evaCornerOrder.forEach(function (cName) {
    const curves = evaWf[cName];
    if (!curves || typeof curves !== "object") return;
    const role = classifyEvaRole(cName);
    const rolePalette = evaPalettes[role] || evaPalettes.other;
    Object.keys(curves).forEach(function (nodeKey) {
      if (!Object.prototype.hasOwnProperty.call(evaNodeIndexMap, nodeKey)) {
        evaNodeIndexMap[nodeKey] = evaNodeCount++;
      }
      const nIdx = evaNodeIndexMap[nodeKey];
      const isSolid = role === "nominal";
      seriesList.push({
        id: "eva:" + cName + ":" + nodeKey,
        label: cName + " · " + nodeKey,
        values: Array.isArray(curves[nodeKey]) ? curves[nodeKey] : [],
        color: rolePalette[nIdx % rolePalette.length],
        dashed: !isSolid,
        dashPattern: isSolid ? [] : (role === "high" ? [7, 4] : [4, 4]),
        lineWidth: isSolid ? 2.3 : 1.9,
        visible: true,
        evaCorner: cName,
        evaNode: nodeKey,
        evaRole: role
      });
    });
  });

  const canLogX = xValues.length > 1 && xValues.every(function (v) { return isFinite(v) && v > 0; });
  let useLogX = canLogX && /freq|hz/i.test(xName);
  let hoverIdx = -1;
  let viewXMin = null;
  let viewXMax = null;
  let cursorMode = false;
  let cursorAIdx = -1;
  let cursorBIdx = -1;
  let isPointerDown = false;
  let dragMoved = false;
  let dragStartX = 0;
  let dragStartY = 0;
  let dragStartViewMin = 0;
  let dragStartViewMax = 0;

  function tx(x) {
    return useLogX ? Math.log10(x) : x;
  }

  function getFullXBounds() {
    let lo = Infinity;
    let hi = -Infinity;
    for (let i = 0; i < xValues.length; i++) {
      const v = tx(xValues[i]);
      if (isFinite(v)) {
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
    }
    if (!isFinite(lo) || !isFinite(hi)) return { min: 0, max: 1 };
    if (hi === lo) return { min: lo - 0.5, max: hi + 0.5 };
    return { min: lo, max: hi };
  }

  function clampView(newMin, newMax, full) {
    const fullSpan = full.max - full.min;
    const minSpan = Math.max(fullSpan * 1e-4, 1e-12);
    let span = newMax - newMin;
    if (!isFinite(span) || span <= 0) span = fullSpan;
    if (span < minSpan) {
      const mid = (newMin + newMax) * 0.5;
      newMin = mid - minSpan * 0.5;
      newMax = mid + minSpan * 0.5;
      span = minSpan;
    }
    if (span >= fullSpan * (1 - 1e-9)) {
      return { min: full.min, max: full.max, zoomed: false };
    }
    if (newMin < full.min) {
      newMin = full.min;
      newMax = full.min + span;
    }
    if (newMax > full.max) {
      newMax = full.max;
      newMin = full.max - span;
    }
    return { min: newMin, max: newMax, zoomed: true };
  }

  function isTimeAxis(axisName) {
    return /time|sec|^t$/i.test(axisName || "");
  }

  function fmtEng(v, axisName) {
    if (!isFinite(v)) return "NaN";
    const av = Math.abs(v);
    if (/freq|hz/i.test(axisName || "")) {
      if (av === 0) return "0 Hz";
      if (av >= 1e6) return (v / 1e6).toPrecision(4) + " MHz";
      if (av >= 1e3) return (v / 1e3).toPrecision(4) + " kHz";
      return v.toPrecision(4) + " Hz";
    }
    if (isTimeAxis(axisName)) {
      if (av === 0) return "0 s";
      if (av < 1e-6) return (v * 1e9).toPrecision(4) + " ns";
      if (av < 1e-3) return (v * 1e6).toPrecision(4) + " µs";
      if (av < 1) return (v * 1e3).toPrecision(4) + " ms";
      return v.toPrecision(4) + " s";
    }
    if (av === 0) return "0";
    if (av >= 1e4 || av < 1e-3) return v.toExponential(3);
    return Number(v.toPrecision(5)).toString();
  }

  function fmtSignedEng(v, axisName) {
    if (!isFinite(v)) return "NaN";
    return (v > 0 ? "+" : "") + fmtEng(v, axisName);
  }

  function syncToolbarState() {
    if (btnLin) btnLin.classList.toggle("active", !useLogX);
    if (btnLog) {
      btnLog.classList.toggle("active", useLogX);
      btnLog.disabled = !canLogX;
      btnLog.title = canLogX ? "对数 X 轴" : "存在 <=0 的采样点，无法使用对数坐标";
    }
    if (btnResetZoom) {
      const zoomed = viewXMin !== null && viewXMax !== null;
      btnResetZoom.classList.toggle("active", zoomed);
    }
    if (btnCursorToggle) {
      btnCursorToggle.classList.toggle("active", cursorMode);
    }
    if (btnCursorClear) {
      btnCursorClear.disabled = cursorAIdx < 0 && cursorBIdx < 0;
    }
  }

  function updateCursorBar() {
    if (!cursorBar) return;
    const hasA = cursorAIdx >= 0 && cursorAIdx < xValues.length;
    const hasB = cursorBIdx >= 0 && cursorBIdx < xValues.length;
    if (!hasA && !hasB) {
      if (cursorMode) {
        cursorBar.textContent = "游标模式已开启：在波形画布内单击固定游标 A，再次单击固定游标 B（继续单击更新 B）。";
        cursorBar.style.display = "block";
      } else {
        cursorBar.textContent = "";
        cursorBar.style.display = "none";
      }
      return;
    }

    cursorBar.textContent = "";
    cursorBar.style.display = "block";

    const headRow = document.createElement("div");
    headRow.style.display = "flex";
    headRow.style.flexWrap = "wrap";
    headRow.style.gap = "14px";
    headRow.style.alignItems = "center";

    const spanA = document.createElement("span");
    spanA.style.color = "#f59e0b";
    spanA.style.fontWeight = "700";
    spanA.textContent = "A (" + xName + "): " + fmtEng(xValues[cursorAIdx], xName);
    headRow.appendChild(spanA);

    if (hasB) {
      const spanB = document.createElement("span");
      spanB.style.color = "#ec4899";
      spanB.style.fontWeight = "700";
      spanB.textContent = "B (" + xName + "): " + fmtEng(xValues[cursorBIdx], xName);
      headRow.appendChild(spanB);

      const dx = xValues[cursorBIdx] - xValues[cursorAIdx];
      const spanDx = document.createElement("span");
      spanDx.style.fontWeight = "700";
      spanDx.textContent = "ΔX = " + fmtSignedEng(dx, xName);
      headRow.appendChild(spanDx);

      if (isTimeAxis(xName) && isFinite(dx) && Math.abs(dx) > 0) {
        const spanFreq = document.createElement("span");
        spanFreq.style.color = "var(--accent)";
        spanFreq.style.fontWeight = "700";
        spanFreq.textContent = "1/|Δt| = " + fmtEng(1 / Math.abs(dx), "freq");
        headRow.appendChild(spanFreq);
      }
    } else {
      const hint = document.createElement("span");
      hint.className = "muted";
      hint.textContent = "再次单击波形图以固定游标 B 计算 ΔX / ΔY";
      headRow.appendChild(hint);
    }
    cursorBar.appendChild(headRow);

    const activeSeries = seriesList.filter(function (s) { return s.visible && s.values.length > 0; });
    if (activeSeries.length > 0) {
      const seriesWrap = document.createElement("div");
      seriesWrap.style.display = "flex";
      seriesWrap.style.flexWrap = "wrap";
      seriesWrap.style.gap = "8px 16px";
      seriesWrap.style.marginTop = "4px";
      activeSeries.forEach(function (s) {
        const item = document.createElement("span");
        item.style.display = "inline-flex";
        item.style.alignItems = "center";
        item.style.gap = "5px";

        const dot = document.createElement("span");
        dot.style.width = "8px";
        dot.style.height = "8px";
        dot.style.borderRadius = "999px";
        dot.style.backgroundColor = s.color;
        dot.style.display = "inline-block";
        item.appendChild(dot);

        const yA = cursorAIdx < s.values.length ? s.values[cursorAIdx] : NaN;
        const txt = document.createElement("span");
        if (hasB) {
          const yB = cursorBIdx < s.values.length ? s.values[cursorBIdx] : NaN;
          const dy = isFinite(yA) && isFinite(yB) ? (yB - yA) : NaN;
          txt.textContent =
            s.label +
            ": Y_A=" + fmtEng(yA, "") +
            " · Y_B=" + fmtEng(yB, "") +
            " · ΔY=" + fmtSignedEng(dy, "");
        } else {
          txt.textContent = s.label + ": Y_A=" + fmtEng(yA, "");
        }
        item.appendChild(txt);
        seriesWrap.appendChild(item);
      });
      cursorBar.appendChild(seriesWrap);
    }
  }

  function switchScale(nextLog) {
    if (nextLog && !canLogX) return;
    if (nextLog === useLogX) return;
    const prevMin = viewXMin;
    const prevMax = viewXMax;
    const wasLog = useLogX;
    useLogX = nextLog;
    if (prevMin !== null && prevMax !== null) {
      let mappedMin = null;
      let mappedMax = null;
      if (!wasLog && nextLog) {
        if (prevMin > 0 && prevMax > prevMin) {
          mappedMin = Math.log10(prevMin);
          mappedMax = Math.log10(prevMax);
        }
      } else if (wasLog && !nextLog) {
        mappedMin = Math.pow(10, prevMin);
        mappedMax = Math.pow(10, prevMax);
      }
      if (mappedMin !== null && mappedMax !== null) {
        const clamped = clampView(mappedMin, mappedMax, getFullXBounds());
        viewXMin = clamped.zoomed ? clamped.min : null;
        viewXMax = clamped.zoomed ? clamped.max : null;
      } else {
        viewXMin = null;
        viewXMax = null;
      }
    }
    syncToolbarState();
    drawWaveform();
  }

  if (btnLin) btnLin.addEventListener("click", function () { switchScale(false); });
  if (btnLog) btnLog.addEventListener("click", function () { switchScale(true); });
  if (btnResetZoom) {
    btnResetZoom.addEventListener("click", function () {
      viewXMin = null;
      viewXMax = null;
      syncToolbarState();
      drawWaveform();
    });
  }
  if (btnCursorToggle) {
    btnCursorToggle.addEventListener("click", function () {
      cursorMode = !cursorMode;
      syncToolbarState();
      updateCursorBar();
    });
  }
  if (btnCursorClear) {
    btnCursorClear.addEventListener("click", function () {
      cursorAIdx = -1;
      cursorBIdx = -1;
      syncToolbarState();
      updateCursorBar();
      drawWaveform();
    });
  }

  function csvEscape(cell) {
    const s = String(cell == null ? "" : cell);
    if (/[",\r\n]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  if (btnExportCsv) {
    btnExportCsv.addEventListener("click", function () {
      const activeSeries = seriesList.filter(function (s) { return s.visible && s.values.length > 0; });
      if (xValues.length === 0 || activeSeries.length === 0) return;
      const lines = [];
      const header = [xName].concat(activeSeries.map(function (s) { return s.label; }));
      lines.push(header.map(csvEscape).join(","));
      for (let i = 0; i < xValues.length; i++) {
        const row = [isFinite(xValues[i]) ? String(xValues[i]) : ""];
        for (let j = 0; j < activeSeries.length; j++) {
          const vals = activeSeries[j].values;
          row.push(i < vals.length && isFinite(vals[i]) ? String(vals[i]) : "");
        }
        lines.push(row.map(csvEscape).join(","));
      }
      const csvText = lines.join("\n") + "\n";
      const fname = sanitizeFilename(reportData.project_name, "waveform") + "_waveforms.csv";
      downloadBlob(fname, csvText, "text/csv;charset=utf-8");
      flashButtonLabel(btnExportCsv, "已导出 CSV ✓");
    });
  }

  syncToolbarState();

  if (togglesEl) {
    seriesList.forEach(function (s) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "series-chip";
      chip.setAttribute("data-series-id", s.id);
      const sw = document.createElement("span");
      sw.className = "swatch" + (s.dashed ? " dashed" : "");
      sw.style.backgroundColor = s.dashed ? "transparent" : s.color;
      sw.style.color = s.color;
      const lbl = document.createElement("span");
      lbl.textContent = s.label;
      chip.appendChild(sw);
      chip.appendChild(lbl);
      chip.addEventListener("click", function () {
        s.visible = !s.visible;
        chip.classList.toggle("off", !s.visible);
        updateCursorBar();
        drawWaveform();
      });
      togglesEl.appendChild(chip);
    });
  }

  function getBounds() {
    const pad = { l: 64, r: 22, t: 20, b: 40 };
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(300, rect.width);
    const h = Math.max(220, rect.height);
    return { pad: pad, w: w, h: h, pw: w - pad.l - pad.r, ph: h - pad.t - pad.b };
  }

  let lastPlotState = null;

  function drawEvaEnvelopeBands(ctx, activeSeries, xT, mapX, mapY) {
    const byNode = {};
    activeSeries.forEach(function (s) {
      if (!s.evaNode) return;
      if (!byNode[s.evaNode]) byNode[s.evaNode] = {};
      if (s.evaRole === "low") byNode[s.evaNode].low = s;
      if (s.evaRole === "high") byNode[s.evaNode].high = s;
    });

    Object.keys(byNode).forEach(function (nodeKey) {
      const pair = byNode[nodeKey];
      if (!pair.low || !pair.high) return;
      const lowVals = pair.low.values;
      const highVals = pair.high.values;
      const n = Math.min(xValues.length, lowVals.length, highVals.length);
      if (n < 2) return;

      let seg = [];
      function flushSegment() {
        if (seg.length < 2) { seg = []; return; }
        ctx.save();
        ctx.fillStyle = pair.high.color;
        ctx.globalAlpha = 0.13;
        ctx.beginPath();
        for (let k = 0; k < seg.length; k++) {
          const px = mapX(seg[k].x);
          const pyTop = mapY(seg[k].yTop);
          if (k === 0) ctx.moveTo(px, pyTop);
          else ctx.lineTo(px, pyTop);
        }
        for (let k = seg.length - 1; k >= 0; k--) {
          const px = mapX(seg[k].x);
          const pyBot = mapY(seg[k].yBot);
          ctx.lineTo(px, pyBot);
        }
        ctx.closePath();
        ctx.fill();
        ctx.restore();
        seg = [];
      }

      for (let i = 0; i < n; i++) {
        const yL = lowVals[i];
        const yH = highVals[i];
        if (isFinite(xT[i]) && isFinite(yL) && isFinite(yH)) {
          seg.push({ x: xValues[i], yTop: Math.max(yL, yH), yBot: Math.min(yL, yH) });
        } else {
          flushSegment();
        }
      }
      flushSegment();
    });
  }

  function drawFixedCursor(ctx, idx, tag, color, dash, b, mapX, mapY, activeSeries) {
    if (idx < 0 || idx >= xValues.length) return;
    const cx = mapX(xValues[idx]);
    if (!isFinite(cx) || cx < b.pad.l - 1 || cx > b.pad.l + b.pw + 1) return;

    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.setLineDash(dash);
    ctx.beginPath();
    ctx.moveTo(cx, b.pad.t);
    ctx.lineTo(cx, b.pad.t + b.ph);
    ctx.stroke();

    ctx.setLineDash([]);
    ctx.fillStyle = color;
    const badgeW = 16;
    const badgeH = 15;
    const bx = Math.max(b.pad.l, Math.min(b.pad.l + b.pw - badgeW, cx - badgeW / 2));
    ctx.fillRect(bx, b.pad.t + 2, badgeW, badgeH);
    ctx.fillStyle = "#ffffff";
    ctx.font = "bold 10px ui-monospace, Consolas, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(tag, bx + badgeW / 2, b.pad.t + 2 + badgeH / 2);

    activeSeries.forEach(function (s) {
      if (idx < s.values.length && isFinite(s.values[idx])) {
        const cy = mapY(s.values[idx]);
        if (cy >= b.pad.t - 2 && cy <= b.pad.t + b.ph + 2) {
          ctx.fillStyle = s.color;
          ctx.strokeStyle = color;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(cx, cy, 4.5, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
      }
    });
    ctx.restore();
  }

  function drawWaveform() {
    if (!canvas) return;
    const b = getBounds();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(b.w * dpr);
    canvas.height = Math.round(b.h * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const styles = getComputedStyle(root);
    const gridColor = styles.getPropertyValue("--border").trim() || "#263455";
    const textColor = styles.getPropertyValue("--muted").trim() || "#93a4c3";
    const fgColor = styles.getPropertyValue("--text").trim() || "#e6edf7";

    ctx.clearRect(0, 0, b.w, b.h);

    const activeSeries = seriesList.filter(function (s) { return s.visible && s.values.length > 0; });
    if (xValues.length < 2 || activeSeries.length === 0) {
      ctx.fillStyle = textColor;
      ctx.font = "13px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("暂无可绘制的波形曲线 (No waveform series visible)", b.w / 2, b.h / 2);
      lastPlotState = null;
      return;
    }

    const xT = xValues.map(tx);
    const full = getFullXBounds();
    const xMin = viewXMin !== null ? viewXMin : full.min;
    const xMax = viewXMax !== null ? viewXMax : full.max;
    const xSpan = (xMax - xMin) || 1;

    let yMin = Infinity;
    let yMax = -Infinity;
    const scanY = function (restrictWindow) {
      yMin = Infinity;
      yMax = -Infinity;
      activeSeries.forEach(function (s) {
        const n = Math.min(xValues.length, s.values.length);
        for (let i = 0; i < n; i++) {
          const y = s.values[i];
          if (!isFinite(y)) continue;
          if (restrictWindow) {
            const inWin =
              (xT[i] >= xMin && xT[i] <= xMax) ||
              (i > 0 && xT[i - 1] >= xMin && xT[i - 1] <= xMax) ||
              (i + 1 < n && xT[i + 1] >= xMin && xT[i + 1] <= xMax);
            if (!inWin) continue;
          }
          if (y < yMin) yMin = y;
          if (y > yMax) yMax = y;
        }
      });
    };
    scanY(viewXMin !== null && viewXMax !== null);
    if (!isFinite(yMin) || !isFinite(yMax)) scanY(false);
    if (!isFinite(yMin) || !isFinite(yMax)) return;
    if (yMax === yMin) { yMin -= 1; yMax += 1; }
    const yMargin = (yMax - yMin) * 0.08;
    yMin -= yMargin;
    yMax += yMargin;
    const ySpan = yMax - yMin;

    const mapX = function (v) { return b.pad.l + ((tx(v) - xMin) / xSpan) * b.pw; };
    const mapY = function (v) { return b.pad.t + (1 - (v - yMin) / ySpan) * b.ph; };
    lastPlotState = {
      b: b,
      xT: xT,
      full: full,
      xMin: xMin,
      xMax: xMax,
      xSpan: xSpan,
      mapX: mapX,
      mapY: mapY,
      activeSeries: activeSeries
    };

    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.font = "11px ui-monospace, Consolas, monospace";
    ctx.fillStyle = textColor;

    const yTicks = 5;
    for (let i = 0; i <= yTicks; i++) {
      const frac = i / yTicks;
      const yVal = yMax - frac * ySpan;
      const py = b.pad.t + frac * b.ph;
      ctx.beginPath();
      ctx.moveTo(b.pad.l, py);
      ctx.lineTo(b.pad.l + b.pw, py);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(fmtEng(yVal, ""), b.pad.l - 8, py);
    }

    const xTicks = 5;
    for (let i = 0; i <= xTicks; i++) {
      const frac = i / xTicks;
      const rawT = xMin + frac * xSpan;
      const xVal = useLogX ? Math.pow(10, rawT) : rawT;
      const px = b.pad.l + frac * b.pw;
      ctx.beginPath();
      ctx.moveTo(px, b.pad.t);
      ctx.lineTo(px, b.pad.t + b.ph);
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText(fmtEng(xVal, xName), px, b.pad.t + b.ph + 8);
    }

    ctx.fillStyle = fgColor;
    ctx.textAlign = "right";
    ctx.textBaseline = "bottom";
    const zoomTag = (viewXMin !== null && viewXMax !== null) ? " · zoomed" : "";
    ctx.fillText(xName + (useLogX ? " (log)" : " (lin)") + zoomTag, b.pad.l + b.pw, b.h - 4);

    ctx.save();
    ctx.beginPath();
    ctx.rect(b.pad.l, b.pad.t, b.pw, b.ph);
    ctx.clip();

    drawEvaEnvelopeBands(ctx, activeSeries, xT, mapX, mapY);

    activeSeries.forEach(function (s) {
      const n = Math.min(xValues.length, s.values.length);
      ctx.save();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.lineWidth || (s.dashed ? 1.8 : 2.4);
      if (s.dashed && s.dashPattern && s.dashPattern.length) {
        ctx.setLineDash(s.dashPattern);
      } else if (s.dashed) {
        ctx.setLineDash([6, 4]);
      }
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < n; i++) {
        const y = s.values[i];
        if (!isFinite(y) || !isFinite(xT[i])) { started = false; continue; }
        const px = mapX(xValues[i]);
        const py = mapY(y);
        if (!started) { ctx.moveTo(px, py); started = true; }
        else { ctx.lineTo(px, py); }
      }
      ctx.stroke();
      ctx.restore();
    });

    ctx.restore();

    drawFixedCursor(ctx, cursorAIdx, "A", "#f59e0b", [6, 3], b, mapX, mapY, activeSeries);
    drawFixedCursor(ctx, cursorBIdx, "B", "#ec4899", [3, 3], b, mapX, mapY, activeSeries);

    if (hoverIdx >= 0 && hoverIdx < xValues.length) {
      const hx = mapX(xValues[hoverIdx]);
      if (hx >= b.pad.l - 1 && hx <= b.pad.l + b.pw + 1) {
        ctx.save();
        ctx.strokeStyle = fgColor;
        ctx.globalAlpha = 0.55;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        ctx.moveTo(hx, b.pad.t);
        ctx.lineTo(hx, b.pad.t + b.ph);
        ctx.stroke();
        ctx.restore();

        activeSeries.forEach(function (s) {
          if (hoverIdx < s.values.length && isFinite(s.values[hoverIdx])) {
            const hy = mapY(s.values[hoverIdx]);
            if (hy >= b.pad.t - 2 && hy <= b.pad.t + b.ph + 2) {
              ctx.fillStyle = s.color;
              ctx.beginPath();
              ctx.arc(hx, hy, 4, 0, Math.PI * 2);
              ctx.fill();
            }
          }
        });
      }
    }
  }

  redrawWaveform = drawWaveform;

  function findNearestIndex(mx) {
    if (!lastPlotState) return -1;
    const b = lastPlotState.b;
    const targetT = lastPlotState.xMin + ((mx - b.pad.l) / b.pw) * lastPlotState.xSpan;
    let best = -1;
    let bestDist = Infinity;
    for (let i = 0; i < lastPlotState.xT.length; i++) {
      const d = Math.abs(lastPlotState.xT[i] - targetT);
      if (d < bestDist) { bestDist = d; best = i; }
    }
    return best;
  }

  function inPlotBox(mx, my, b) {
    return mx >= b.pad.l && mx <= b.pad.l + b.pw && my >= b.pad.t && my <= b.pad.t + b.ph;
  }

  canvas.addEventListener("wheel", function (ev) {
    if (!lastPlotState) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const b = lastPlotState.b;
    if (!inPlotBox(mx, my, b)) return;
    ev.preventDefault();

    const full = lastPlotState.full;
    const fullSpan = full.max - full.min;
    const minSpan = Math.max(fullSpan * 1e-4, 1e-12);
    const anchorFrac = Math.max(0, Math.min(1, (mx - b.pad.l) / b.pw));
    const curMin = lastPlotState.xMin;
    const curSpan = lastPlotState.xSpan;
    const anchorT = curMin + anchorFrac * curSpan;
    const normDelta = Math.max(-1.5, Math.min(1.5, (ev.deltaY || 0) / 100));
    if (normDelta === 0) return;
    const factor = Math.pow(1.25, normDelta);
    const newSpan = Math.max(minSpan, Math.min(fullSpan, curSpan * factor));
    const newMin = anchorT - anchorFrac * newSpan;
    const newMax = newMin + newSpan;
    const clamped = clampView(newMin, newMax, full);
    viewXMin = clamped.zoomed ? clamped.min : null;
    viewXMax = clamped.zoomed ? clamped.max : null;
    syncToolbarState();
    drawWaveform();
  }, { passive: false });

  canvas.addEventListener("mousedown", function (ev) {
    if (ev.button !== 0 || !lastPlotState) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    if (!inPlotBox(mx, my, lastPlotState.b)) return;
    isPointerDown = true;
    dragMoved = false;
    dragStartX = mx;
    dragStartY = my;
    dragStartViewMin = lastPlotState.xMin;
    dragStartViewMax = lastPlotState.xMax;
  });

  window.addEventListener("mousemove", function (ev) {
    if (!isPointerDown || !lastPlotState) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const dx = mx - dragStartX;
    const dy = my - dragStartY;
    if (!dragMoved && Math.hypot(dx, dy) > 4) {
      dragMoved = true;
      canvas.style.cursor = "grabbing";
      hoverIdx = -1;
      tooltip.style.display = "none";
    }
    if (dragMoved) {
      const span = dragStartViewMax - dragStartViewMin;
      const dt = -(dx / lastPlotState.b.pw) * span;
      const clamped = clampView(dragStartViewMin + dt, dragStartViewMax + dt, lastPlotState.full);
      viewXMin = clamped.zoomed ? clamped.min : null;
      viewXMax = clamped.zoomed ? clamped.max : null;
      syncToolbarState();
      drawWaveform();
    }
  });

  window.addEventListener("mouseup", function (ev) {
    if (!isPointerDown) return;
    const wasDrag = dragMoved;
    isPointerDown = false;
    dragMoved = false;
    canvas.style.cursor = "crosshair";
    if (!wasDrag && lastPlotState) {
      const rect = canvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      const my = ev.clientY - rect.top;
      if (inPlotBox(mx, my, lastPlotState.b)) {
        const idx = findNearestIndex(mx);
        if (idx >= 0) {
          if (cursorAIdx < 0) cursorAIdx = idx;
          else cursorBIdx = idx;
          syncToolbarState();
          updateCursorBar();
          drawWaveform();
        }
      }
    }
  });

  canvas.addEventListener("mousemove", function (ev) {
    if (isPointerDown || !lastPlotState) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const b = lastPlotState.b;
    if (!inPlotBox(mx, my, b)) {
      hoverIdx = -1;
      tooltip.style.display = "none";
      drawWaveform();
      return;
    }
    const best = findNearestIndex(mx);
    if (best < 0) return;
    hoverIdx = best;
    drawWaveform();

    tooltip.textContent = "";
    const head = document.createElement("div");
    head.className = "mono strong";
    head.style.marginBottom = "4px";
    head.textContent = xName + " = " + fmtEng(xValues[best], xName);
    tooltip.appendChild(head);

    lastPlotState.activeSeries.forEach(function (s) {
      if (best >= s.values.length) return;
      const row = document.createElement("div");
      row.style.display = "flex";
      row.style.justifyContent = "space-between";
      row.style.gap = "12px";
      const k = document.createElement("span");
      k.style.color = s.color;
      k.textContent = s.label;
      const v = document.createElement("span");
      v.className = "mono";
      v.textContent = fmtEng(s.values[best], "");
      row.appendChild(k);
      row.appendChild(v);
      tooltip.appendChild(row);
    });

    tooltip.style.display = "block";
    const txPos = mx + 14 + tooltip.offsetWidth > b.w ? mx - tooltip.offsetWidth - 14 : mx + 14;
    const tyPos = Math.max(8, Math.min(b.h - tooltip.offsetHeight - 8, my - 12));
    tooltip.style.left = txPos + "px";
    tooltip.style.top = tyPos + "px";
  });

  canvas.addEventListener("mouseleave", function () {
    if (isPointerDown) return;
    hoverIdx = -1;
    tooltip.style.display = "none";
    drawWaveform();
  });

  window.addEventListener("resize", drawWaveform);
  updateCursorBar();
  drawWaveform();
})();
"""
