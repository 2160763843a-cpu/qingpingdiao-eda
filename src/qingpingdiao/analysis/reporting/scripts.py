"""Embedded zero-CDN client-side JavaScript for interactive HTML diagnostic reports."""
from __future__ import annotations

_JS = r"""
(function () {
  "use strict";

  const root = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      const next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
      root.setAttribute("data-theme", next);
      themeBtn.textContent = next === "light" ? "🌙 暗色主题" : "☀️ 亮色主题";
      drawWaveform();
    });
  }

  const copyBtn = document.getElementById("copy-c-btn");
  const codeEl = document.getElementById("embedded-c-code");
  if (copyBtn && codeEl) {
    copyBtn.addEventListener("click", function () {
      const txt = codeEl.textContent || "";
      const done = function () {
        const orig = copyBtn.textContent;
        copyBtn.textContent = "已复制 / Copied ✓";
        setTimeout(function () { copyBtn.textContent = orig; }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(done, fallbackCopy);
      } else {
        fallbackCopy();
      }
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
    });
  }

  const dataNode = document.getElementById("qpd-report-data");
  if (!dataNode) return;
  let reportData = {};
  try {
    reportData = JSON.parse(dataNode.textContent || "{}");
  } catch (err) {
    return;
  }

  const canvas = document.getElementById("waveform-canvas");
  const tooltip = document.getElementById("waveform-tooltip");
  const togglesEl = document.getElementById("series-toggles");
  const btnLin = document.getElementById("x-scale-linear");
  const btnLog = document.getElementById("x-scale-log");
  if (!canvas || !tooltip) return;

  const xValues = Array.isArray(reportData.x_values) ? reportData.x_values : [];
  const xName = String(reportData.x_name || "x");
  const palette = ["#38bdf8", "#22c55e", "#f59e0b", "#c084fc", "#fb7185", "#2dd4bf"];

  const seriesList = [];
  const beforeWf = reportData.before_waveform || {};
  const afterWf = reportData.after_waveform || {};
  let colorIdx = 0;
  Object.keys(beforeWf).forEach(function (k) {
    seriesList.push({
      id: "before:" + k,
      label: "Before · " + k,
      values: beforeWf[k] || [],
      color: palette[colorIdx % palette.length],
      dashed: true,
      visible: true
    });
    colorIdx++;
  });
  colorIdx = 0;
  Object.keys(afterWf).forEach(function (k) {
    seriesList.push({
      id: "after:" + k,
      label: "After · " + k,
      values: afterWf[k] || [],
      color: palette[colorIdx % palette.length],
      dashed: false,
      visible: true
    });
    colorIdx++;
  });

  const canLogX = xValues.length > 1 && xValues.every(function (v) { return v > 0; });
  let useLogX = canLogX && /freq|hz/i.test(xName);
  let hoverIdx = -1;

  function syncScaleButtons() {
    if (btnLin) btnLin.classList.toggle("active", !useLogX);
    if (btnLog) {
      btnLog.classList.toggle("active", useLogX);
      btnLog.disabled = !canLogX;
      btnLog.title = canLogX ? "对数 X 轴" : "存在 <=0 的采样点，无法使用对数坐标";
    }
  }
  if (btnLin) btnLin.addEventListener("click", function () { useLogX = false; syncScaleButtons(); drawWaveform(); });
  if (btnLog) btnLog.addEventListener("click", function () { if (canLogX) { useLogX = true; syncScaleButtons(); drawWaveform(); } });
  syncScaleButtons();

  if (togglesEl) {
    seriesList.forEach(function (s) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "series-chip";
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
        drawWaveform();
      });
      togglesEl.appendChild(chip);
    });
  }

  function fmtEng(v, axisName) {
    if (!isFinite(v)) return "NaN";
    const av = Math.abs(v);
    if (/freq|hz/i.test(axisName || "")) {
      if (av >= 1e6) return (v / 1e6).toPrecision(4) + " MHz";
      if (av >= 1e3) return (v / 1e3).toPrecision(4) + " kHz";
      return v.toPrecision(4) + " Hz";
    }
    if (/time|sec|^t$/i.test(axisName || "")) {
      if (av < 1e-6) return (v * 1e9).toPrecision(4) + " ns";
      if (av < 1e-3) return (v * 1e6).toPrecision(4) + " µs";
      if (av < 1) return (v * 1e3).toPrecision(4) + " ms";
      return v.toPrecision(4) + " s";
    }
    if (av === 0) return "0";
    if (av >= 1e4 || av < 1e-3) return v.toExponential(3);
    return Number(v.toPrecision(5)).toString();
  }

  function getBounds() {
    const pad = { l: 64, r: 22, t: 20, b: 40 };
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(300, rect.width);
    const h = Math.max(220, rect.height);
    return { pad: pad, w: w, h: h, pw: w - pad.l - pad.r, ph: h - pad.t - pad.b };
  }

  let lastPlotState = null;

  function drawWaveform() {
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

    const tx = function (x) { return useLogX ? Math.log10(x) : x; };
    const xT = xValues.map(tx);
    const xMin = Math.min.apply(null, xT);
    const xMax = Math.max.apply(null, xT);
    const xSpan = (xMax - xMin) || 1;

    let yMin = Infinity;
    let yMax = -Infinity;
    activeSeries.forEach(function (s) {
      const n = Math.min(xValues.length, s.values.length);
      for (let i = 0; i < n; i++) {
        const y = s.values[i];
        if (isFinite(y)) {
          if (y < yMin) yMin = y;
          if (y > yMax) yMax = y;
        }
      }
    });
    if (!isFinite(yMin) || !isFinite(yMax)) return;
    if (yMax === yMin) { yMin -= 1; yMax += 1; }
    const yMargin = (yMax - yMin) * 0.08;
    yMin -= yMargin;
    yMax += yMargin;
    const ySpan = yMax - yMin;

    const mapX = function (v) { return b.pad.l + ((tx(v) - xMin) / xSpan) * b.pw; };
    const mapY = function (v) { return b.pad.t + (1 - (v - yMin) / ySpan) * b.ph; };
    lastPlotState = { b: b, xT: xT, xMin: xMin, xSpan: xSpan, mapX: mapX, mapY: mapY, activeSeries: activeSeries };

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
    ctx.fillText(xName + (useLogX ? " (log)" : " (lin)"), b.pad.l + b.pw, b.h - 4);

    activeSeries.forEach(function (s) {
      const n = Math.min(xValues.length, s.values.length);
      ctx.save();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.dashed ? 1.8 : 2.4;
      if (s.dashed) ctx.setLineDash([6, 4]);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < n; i++) {
        const y = s.values[i];
        if (!isFinite(y)) { started = false; continue; }
        const px = mapX(xValues[i]);
        const py = mapY(y);
        if (!started) { ctx.moveTo(px, py); started = true; }
        else { ctx.lineTo(px, py); }
      }
      ctx.stroke();
      ctx.restore();
    });

    if (hoverIdx >= 0 && hoverIdx < xValues.length) {
      const hx = mapX(xValues[hoverIdx]);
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
          ctx.fillStyle = s.color;
          ctx.beginPath();
          ctx.arc(hx, hy, 4, 0, Math.PI * 2);
          ctx.fill();
        }
      });
    }
  }

  canvas.addEventListener("mousemove", function (ev) {
    if (!lastPlotState) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const b = lastPlotState.b;
    if (mx < b.pad.l || mx > b.pad.l + b.pw || my < b.pad.t || my > b.pad.t + b.ph) {
      hoverIdx = -1;
      tooltip.style.display = "none";
      drawWaveform();
      return;
    }
    const targetT = lastPlotState.xMin + ((mx - b.pad.l) / b.pw) * lastPlotState.xSpan;
    let best = 0;
    let bestDist = Infinity;
    for (let i = 0; i < lastPlotState.xT.length; i++) {
      const d = Math.abs(lastPlotState.xT[i] - targetT);
      if (d < bestDist) { bestDist = d; best = i; }
    }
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
    hoverIdx = -1;
    tooltip.style.display = "none";
    drawWaveform();
  });

  window.addEventListener("resize", drawWaveform);
  drawWaveform();
})();
"""
