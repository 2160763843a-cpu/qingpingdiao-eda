"""JLCEDA Pro `.eext` extension workflows: Cross-Probe script, MCU digital control HTML, and AI goal auto-tuning."""
from __future__ import annotations

import html
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from qingpingdiao.analysis.mcu_control import (
    _build_bode_netlist,
    _parse_ac_wrdata,
    autotune_mcu_pid,
    simulate_mcu_closed_loop_control,
    simulate_mcu_control_bode,
    simulate_mcu_foc_current_loop,
)
from qingpingdiao.analysis.optimizer import optimize_parameters
from qingpingdiao.analysis.power_stage_extract import extract_power_stage_from_project
from qingpingdiao.analysis.report import write_html_report
from qingpingdiao.analysis.root_cause import rank_sensitivity
from qingpingdiao.analysis.schemas import DiagnosticReportData, MetricTarget
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.eda.lcsc_catalog import build_bom_eco_items
from qingpingdiao.pipelines import (
    build_report_netlist_cir,
    capture_report_eva_waveforms,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

_CROSS_PROBE_SCRIPT = """<script id="qpd-local-cross-probe">
(function(){
  if (location.hostname !== "127.0.0.1" && location.hostname !== "localhost") return;
  const qs = new URLSearchParams(location.search);
  const tok = qs.get("token") || "";
  const desRe = /^(?:R|C|L|U|Q|D|J|SW|K|Y|X|FB|TP|LED)\\d+[A-Z0-9_]*$/i;
  let toastEl = null;
  function toast(msg, ok){
    if (!toastEl){
      toastEl = document.createElement("div");
      toastEl.style.cssText = "position:fixed;bottom:20px;right:20px;z-index:99999;padding:10px 16px;border-radius:10px;font-size:13px;font-weight:600;box-shadow:0 8px 24px rgba(0,0,0,.45);transition:opacity .25s;pointer-events:none;";
      document.body.appendChild(toastEl);
    }
    toastEl.style.background = ok ? "#064e3b" : "#7f1d1d";
    toastEl.style.border = ok ? "1px solid #10b981" : "1px solid #ef4444";
    toastEl.style.color = ok ? "#a7f3d0" : "#fecaca";
    toastEl.textContent = msg;
    toastEl.style.opacity = "1";
    clearTimeout(toastEl._t);
    toastEl._t = setTimeout(function(){ toastEl.style.opacity = "0"; }, 2400);
  }
  async function sendProbe(designators, nets){
    let url = "/api/cross-probe";
    if (tok) url += "?token=" + encodeURIComponent(tok);
    const headers = {"Content-Type": "application/json"};
    if (tok) headers["X-QPD-Token"] = tok;
    try {
      const r = await fetch(url, {method:"POST", headers:headers, body:JSON.stringify({designators:designators||[], nets:nets||[]})});
      const d = await r.json();
      if (d && d.ok) {
        const label = (designators && designators.length) ? designators.join(", ") : (nets || []).join(", ");
        toast("🎯 已发送嘉立创EDA画布高亮定位：" + label, true);
      } else {
        toast("画布定位发送失败：" + ((d && d.error) || r.status), false);
      }
    } catch (e) {
      toast("未连接到本地清平调桥接服务", false);
    }
  }
  document.querySelectorAll("code").forEach(function(el){
    const txt = (el.textContent || "").trim();
    if (el.dataset.qpdDes || desRe.test(txt)) {
      const des = el.dataset.qpdDes || txt;
      el.dataset.qpdDes = des;
      el.style.cursor = "pointer";
      el.style.borderBottom = "1px dashed #38bdf8";
      el.title = "🎯 点击在嘉立创EDA画布高亮定位 " + des;
    }
  });
  document.querySelectorAll(".qpd-topo-comp[data-comp], .qpd-topo-net[data-net]").forEach(function(el){
    el.style.cursor = "pointer";
  });
  document.addEventListener("click", function(ev){
    const t = ev.target;
    if (!t || !t.closest) return;
    const desEl = t.closest("[data-qpd-des]");
    if (desEl) { sendProbe([desEl.dataset.qpdDes], []); return; }
    const svgComp = t.closest(".qpd-topo-comp[data-comp]");
    if (svgComp) { sendProbe([svgComp.getAttribute("data-comp")], []); return; }
    const svgNet = t.closest(".qpd-topo-net[data-net]");
    if (svgNet) { sendProbe([], [svgNet.getAttribute("data-net")]); return; }
  });
})();
</script>"""


def inject_local_cross_probe_script(html_bytes: bytes) -> bytes:
    """Inject localhost-only click-to-canvas cross-probe script into served HTML reports."""
    text = html_bytes.decode("utf-8", errors="replace")
    if 'id="qpd-local-cross-probe"' in text:
        return html_bytes
    if "</body>" in text:
        text = text.replace("</body>", f"{_CROSS_PROBE_SCRIPT}\n</body>", 1)
    else:
        text = text + "\n" + _CROSS_PROBE_SCRIPT
    return text.encode("utf-8")


def _polyline(
    xs: list[float],
    ys: list[float],
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    w: float,
    h: float,
    pl: float,
    pr: float,
    pt: float,
    pb: float,
) -> str:
    pw = w - pl - pr
    ph = h - pt - pb
    step = max(1, len(xs) // 240)
    pts: list[str] = []
    for xv, yv in zip(xs[::step], ys[::step]):
        xc = pl + (xv - x0) / max(x1 - x0, 1e-12) * pw
        yc = pt + (1.0 - (yv - y0) / max(y1 - y0, 1e-12)) * ph
        yc = min(max(yc, pt - 4.0), pt + ph + 4.0)
        pts.append(f"{xc:.1f},{yc:.1f}")
    return " ".join(pts)


def _run_raw_bode_curve(
    *,
    v_in_v: float,
    l_uh: float,
    c_uf: float,
    r_esr_ohm: float,
    r_dcr_ohm: float,
    kp: float,
    ki: float,
    kd: float,
    f_ctrl_hz: float,
    ng: NgspiceRunner,
) -> tuple[list[float], list[float], list[float]]:
    if not ng.ready or ng.executable is None:
        return [], [], []
    with tempfile.TemporaryDirectory(prefix="qpd_ext_bode_") as td:
        wr = Path(td) / "bode.dat"
        cir = Path(td) / "bode.cir"
        cir.write_text(
            _build_bode_netlist(
                v_in_v=v_in_v,
                l_uh=l_uh,
                c_uf=c_uf,
                r_esr_ohm=r_esr_ohm,
                r_dcr_ohm=r_dcr_ohm,
                r_load_ohm=5.0,
                kp=kp,
                ki=ki,
                kd=kd,
                f_ctrl_hz=f_ctrl_hz,
                wrdata_path=wr,
            ),
            encoding="utf-8",
        )
        subprocess.run([str(ng.executable), "-b", str(cir)], capture_output=True, check=False, timeout=20.0)
        freqs, reals, imags = _parse_ac_wrdata(wr)
    mags = [20.0 * math.log10(max(math.hypot(r, im), 1e-12)) for r, im in zip(reals, imags)]
    phases: list[float] = []
    prev: float | None = None
    for r, im in zip(reals, imags):
        ang = math.degrees(math.atan2(im, r))
        if prev is not None:
            while ang - prev > 180.0:
                ang -= 360.0
            while ang - prev < -180.0:
                ang += 360.0
        elif ang > 0.0:
            ang -= 360.0
        phases.append(ang)
        prev = ang
    return freqs, mags, phases


def run_mcu_control_report(
    project_path: Path,
    *,
    mode: str = "auto",
    f_ctrl_hz: float = 20_000.0,
    i_target_a: float = 20.0,
    v_ref_v: float | None = None,
) -> tuple[dict[str, Any], str]:
    """Extract Buck/FOC power stage from ``project_path``, run real ngspice-47 auto-tune, and render Chinese HTML."""
    stage = extract_power_stage_from_project(project_path)
    ng = NgspiceRunner()
    esc = html.escape
    eff_mode = mode.strip().lower()
    if eff_mode == "auto":
        eff_mode = "foc_current" if stage.stage_kind == "foc_current" else "pid"

    if eff_mode == "foc_current":
        eff_vref = v_ref_v if v_ref_v is not None else (stage.v_ref_v if stage.v_ref_v is not None else 0.0)
        foc = simulate_mcu_foc_current_loop(
            v_bus_v=stage.v_in_v if stage.detected else 24.0,
            r_shunt_ohm=stage.r_shunt_ohm if stage.r_shunt_ohm is not None else 0.005,
            csa_gain=stage.csa_gain if stage.csa_gain is not None else 20.0,
            v_ref_v=eff_vref,
            i_target_a=i_target_a,
            f_ctrl_hz=f_ctrl_hz,
            runner=ng,
        )
        c_esc = esc(foc.c_header)
        shunt_tag = f"<code>{esc(stage.shunt_designator)}</code>" if stage.shunt_designator else "默认分流器"
        html_doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"/>
<title>清平调 · MCU FOC 电流环整定与 C99 固件报告 — {esc(stage.project_name)}</title>
<style>
  body{{background:#0b1120;color:#f8fafc;font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif;padding:26px;line-height:1.6;margin:0;}}
  .wrap{{max-width:1120px;margin:0 auto;display:flex;flex-direction:column;gap:18px;}}
  .hdr,.box{{background:#111c33;border:1px solid #2a3a57;border-radius:12px;padding:18px 22px;}}
  .kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;}}
  .kpi{{background:#16223a;border:1px solid #2a3a57;border-radius:10px;padding:14px;}}
  .val{{font-size:20px;font-weight:750;color:#34d399;font-family:Consolas,monospace;}}
  code{{background:#09101f;padding:2px 6px;border-radius:4px;color:#7dd3fc;font-family:Consolas,monospace;}}
  pre{{background:#09101f;border:1px solid #1e293b;border-radius:10px;padding:14px;overflow-x:auto;color:#cbd5e1;font-size:12px;}}
  button{{background:#0ea5e9;color:#fff;border:none;border-radius:6px;padding:6px 12px;cursor:pointer;font-weight:600;}}
</style></head><body><div class="wrap">
  <div class="hdr">
    <div style="color:#38bdf8;font-size:12px;font-weight:700;">清平调 MCU 软硬协同 · 真实 ngspice-47 FOC 电流环</div>
    <h1 style="margin:6px 0;font-size:22px;">{esc(stage.project_name)} — FOC 数字 PI 电流环整定与 C99 导出</h1>
    <div style="color:#94a3b8;font-size:13px;">自动识别采样器件：{shunt_tag}（R_shunt={foc.r_shunt_ohm*1e3:g} mΩ · CSA={foc.csa_gain:g}x · V_ref={foc.v_ref_v:g} V · f_ctrl={foc.f_ctrl_hz:g} Hz）</div>
  </div>
  <div class="kpis">
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">仿真结论 / ADC 饱和</div><div class="val">{esc(foc.status)} / {'饱和' if foc.adc_saturated else '未饱和'}</div></div>
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">稳态相电流 / 误差</div><div class="val">{foc.i_final_a:.3f} A ({foc.steady_error_pct:.2f}%)</div></div>
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">过冲 / 采样端电压</div><div class="val">{foc.overshoot_pct:.2f}% / {foc.v_sense_final_v:.3f} V</div></div>
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">IMC PI 参数 (Kp_i / Ki_i)</div><div class="val" style="color:#38bdf8;">{foc.kp_i:g} / {foc.ki_i:g}</div></div>
  </div>
  <div class="box">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <strong>可直接编入 STM32 / GD32 / CW32 的 C99 固件头文件（<code>foc_pi_cfg.h</code>）</strong>
      <button type="button" onclick="navigator.clipboard.writeText(document.getElementById('c99').textContent);this.textContent='已复制 ✓';">复制 C99 代码</button>
    </div>
    <pre id="c99">{c_esc}</pre>
  </div>
</div></body></html>"""
        payload: dict[str, Any] = {
            "ok": True,
            "mode": "foc_current",
            "project_name": stage.project_name,
            "extracted_stage": asdict(stage),
            "status": foc.status,
            "kp_i": foc.kp_i,
            "ki_i": foc.ki_i,
            "i_final_a": foc.i_final_a,
            "overshoot_pct": foc.overshoot_pct,
            "adc_saturated": foc.adc_saturated,
            "c_header": foc.c_header,
        }
        return payload, html_doc

    # Default / Buck Digital PID Auto-Tune + Bode
    v_in = stage.v_in_v if stage.detected else 12.0
    v_tgt = stage.v_target_v if stage.detected else 5.0
    l_uh = stage.l_uh if stage.detected else 47.0
    c_uf = stage.c_uf if stage.detected else 100.0
    r_esr = stage.r_esr_ohm if stage.detected else 0.05
    r_dcr = stage.r_dcr_ohm if stage.detected else 0.08

    before_sim = simulate_mcu_closed_loop_control(
        mode="pid",
        v_in_v=v_in,
        v_target_v=v_tgt,
        l_uh=l_uh,
        c_uf=c_uf,
        r_esr_ohm=r_esr,
        r_dcr_ohm=r_dcr,
        load_step_a=0.5,
        load_step_ms=4.0,
        kp=0.03,
        ki=200.0,
        kd=0.0,
        f_ctrl_hz=f_ctrl_hz,
        runner=ng,
    )
    before_bode = simulate_mcu_control_bode(
        v_in_v=v_in,
        l_uh=l_uh,
        c_uf=c_uf,
        r_esr_ohm=r_esr,
        r_dcr_ohm=r_dcr,
        kp=0.03,
        ki=200.0,
        kd=0.0,
        f_ctrl_hz=f_ctrl_hz,
        runner=ng,
    )
    tuned = autotune_mcu_pid(
        v_in_v=v_in,
        v_target_v=v_tgt,
        l_uh=l_uh,
        c_uf=c_uf,
        r_esr_ohm=r_esr,
        r_dcr_ohm=r_dcr,
        load_step_a=0.5,
        load_step_ms=4.0,
        f_ctrl_hz=f_ctrl_hz,
        runner=ng,
    )
    raw_b = _run_raw_bode_curve(
        v_in_v=v_in, l_uh=l_uh, c_uf=c_uf, r_esr_ohm=r_esr, r_dcr_ohm=r_dcr,
        kp=0.03, ki=200.0, kd=0.0, f_ctrl_hz=f_ctrl_hz, ng=ng,
    )
    raw_a = _run_raw_bode_curve(
        v_in_v=v_in, l_uh=l_uh, c_uf=c_uf, r_esr_ohm=r_esr, r_dcr_ohm=r_dcr,
        kp=tuned.kp, ki=tuned.ki, kd=tuned.kd, f_ctrl_hz=f_ctrl_hz, ng=ng,
    )

    t_max = max(tuned.sim_result.time_ms[-1], 8.0)
    y_max = max(max(before_sim.vout_v), max(tuned.sim_result.vout_v), v_tgt * 1.25)
    p_tran_b = _polyline(before_sim.time_ms, before_sim.vout_v, 0.0, t_max, 0.0, y_max, 560, 220, 44, 16, 16, 28)
    p_tran_a = _polyline(tuned.sim_result.time_ms, tuned.sim_result.vout_v, 0.0, t_max, 0.0, y_max, 560, 220, 44, 16, 16, 28)
    p_bode_b = _polyline(
        [math.log10(max(f, 10.0)) for f in raw_b[0]], raw_b[1], 1.0, 5.3, -60.0, 60.0, 560, 220, 44, 16, 16, 28
    ) if raw_b[0] else ""
    p_bode_a = _polyline(
        [math.log10(max(f, 10.0)) for f in raw_a[0]], raw_a[1], 1.0, 5.3, -60.0, 60.0, 560, 220, 44, 16, 16, 28
    ) if raw_a[0] else ""

    b_pm = f"{before_bode.phase_margin_deg:.1f}°" if before_bode.phase_margin_deg is not None else "N/A"
    a_pm = f"{tuned.bode_result.phase_margin_deg:.1f}°" if tuned.bode_result.phase_margin_deg is not None else "N/A"
    a_gm = f"{tuned.bode_result.gain_margin_db:.1f} dB" if tuned.bode_result.gain_margin_db is not None else "N/A"
    stage_parts = ""
    if stage.inductor_designator:
        stage_parts += f"电感 <code>{esc(stage.inductor_designator)}</code> ({l_uh:g} µH) · "
    if stage.capacitor_designator:
        stage_parts += f"主滤波电容 <code>{esc(stage.capacitor_designator)}</code> (总计 {c_uf:g} µF, ESR={r_esr*1e3:g} mΩ) · "

    html_doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"/>
<title>清平调 · MCU 数字 PID 自动整定 + Bode + C99 报告 — {esc(stage.project_name)}</title>
<style>
  body{{background:#0b1120;color:#f8fafc;font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif;padding:24px;line-height:1.6;margin:0;}}
  .wrap{{max-width:1160px;margin:0 auto;display:flex;flex-direction:column;gap:16px;}}
  .hdr,.box{{background:#111c33;border:1px solid #2a3a57;border-radius:12px;padding:18px 20px;}}
  .kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;}}
  .kpi{{background:#16223a;border:1px solid #2a3a57;border-radius:10px;padding:14px;}}
  .val{{font-size:20px;font-weight:750;font-family:Consolas,monospace;color:#34d399;}}
  .grid2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px;}}
  code{{background:#09101f;padding:2px 6px;border-radius:4px;color:#7dd3fc;font-family:Consolas,monospace;}}
  pre{{background:#09101f;border:1px solid #1e293b;border-radius:10px;padding:14px;overflow-x:auto;color:#cbd5e1;font-size:12px;max-height:360px;}}
  button{{background:#0ea5e9;color:#fff;border:none;border-radius:6px;padding:6px 12px;cursor:pointer;font-weight:600;}}
</style></head><body><div class="wrap">
  <div class="hdr">
    <div style="color:#38bdf8;font-size:12px;font-weight:700;">清平调 MCU 软硬协同 · 真实 ngspice-47 数字 PID + Bode 联合自动整定</div>
    <h1 style="margin:6px 0;font-size:22px;">{esc(stage.project_name)} — {v_in:g}V → {v_tgt:g}V 数字控制闭环报告</h1>
    <div style="color:#94a3b8;font-size:13px;">{stage_parts}f_ctrl = {f_ctrl_hz:g} Hz · 1.5·Ts 计算+ZOH 延迟 · 12-bit PWM 量化（点击位号可在嘉立创画布高亮定位）</div>
  </div>
  <div class="kpis">
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">开环相位裕度 PM（整定前 → 后）</div><div class="val"><span style="color:#f87171;">{b_pm}</span> → {a_pm}</div></div>
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">增益裕度 GM / Bode 状态</div><div class="val">{a_gm} ({esc(tuned.bode_result.status)})</div></div>
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">稳态电压 / 动态过冲</div><div class="val">{tuned.sim_result.v_final_v:.4f} V / {tuned.sim_result.overshoot_pct:.2f}%</div></div>
    <div class="kpi"><div style="color:#94a3b8;font-size:12px;">最优数字 PID (Kp / Ki / Kd)</div><div class="val" style="color:#38bdf8;font-size:16px;">{tuned.kp:g} / {tuned.ki:g} / {tuned.kd:g}</div></div>
  </div>
  <div class="grid2">
    <div class="box">
      <strong>瞬态闭环响应 (.tran · 含 0.5A 负载阶跃，红虚线=整定前，绿实线=整定后)</strong>
      <svg viewBox="0 0 560 220" width="100%" style="margin-top:8px;background:#09101f;border-radius:8px;">
        <polyline fill="none" stroke="#f87171" stroke-width="1.6" stroke-dasharray="4,2" points="{p_tran_b}"/>
        <polyline fill="none" stroke="#34d399" stroke-width="2.3" points="{p_tran_a}"/>
      </svg>
    </div>
    <div class="box">
      <strong>开环幅频 Bode (.ac · 10 Hz – 200 kHz，红虚线=整定前，绿实线=整定后)</strong>
      <svg viewBox="0 0 560 220" width="100%" style="margin-top:8px;background:#09101f;border-radius:8px;">
        <line x1="44" y1="104" x2="544" y2="104" stroke="#475569" stroke-dasharray="3,3"/>
        <polyline fill="none" stroke="#f87171" stroke-width="1.6" stroke-dasharray="4,2" points="{p_bode_b}"/>
        <polyline fill="none" stroke="#34d399" stroke-width="2.3" points="{p_bode_a}"/>
      </svg>
    </div>
  </div>
  <div class="box">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <strong>可直接编入 STM32 / GD32 / CW32 的 Tustin C99 头文件（<code>pid_cfg.h</code>）</strong>
      <button type="button" onclick="navigator.clipboard.writeText(document.getElementById('c99').textContent);this.textContent='已复制 ✓';">复制 C99 代码</button>
    </div>
    <pre id="c99">{esc(tuned.c_header)}</pre>
  </div>
</div></body></html>"""

    payload = {
        "ok": True,
        "mode": "pid",
        "project_name": stage.project_name,
        "extracted_stage": asdict(stage),
        "status": tuned.sim_result.status,
        "bode_status": tuned.bode_result.status,
        "kp": tuned.kp,
        "ki": tuned.ki,
        "kd": tuned.kd,
        "phase_margin_deg": tuned.bode_result.phase_margin_deg,
        "gain_margin_db": tuned.bode_result.gain_margin_db,
        "v_final_v": tuned.sim_result.v_final_v,
        "overshoot_pct": tuned.sim_result.overshoot_pct,
        "c_header": tuned.c_header,
    }
    return payload, html_doc


_FREQ_GOAL_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(k|m)?\s*hz", re.IGNORECASE)
_VOLT_GOAL_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*v(?![a-z])", re.IGNORECASE)
_DES_GOAL_RE = re.compile(r"\b([RCL]\d{1,4})\b", re.IGNORECASE)
_MCU_GOAL_RE = re.compile(r"(?:\bmcu\b|\bpid\b|\bfoc\b|电流环|数字控制|c99)", re.IGNORECASE)


def _discover_available_llm_provider(
    explicit_provider: str | None = None,
    models_path: Path | None = None,
) -> Any | None:
    """Return an enabled ``ProviderConfig`` with a configured API key in env/.env, or ``None``."""
    from qingpingdiao.agent.benchmark import load_provider_configs
    from qingpingdiao.agent.schemas import ProviderConfig
    from qingpingdiao.cli.common import _load_dotenv_if_present

    _load_dotenv_if_present()
    candidates_yaml = [
        p
        for p in [models_path, Path("benchmarks/models.yaml"), Path("benchmarks/models.example.yaml")]
        if p is not None and p.is_file()
    ]
    for yml in candidates_yaml:
        try:
            cfgs = load_provider_configs(yml, only_enabled=False)
        except (OSError, TypeError, ValueError):
            continue
        if explicit_provider:
            for c in cfgs:
                if c.name == explicit_provider and os.environ.get(c.api_key_env, "").strip():
                    return c
        # Prefer deepseek first when multiple keys exist in .env
        for c in sorted(cfgs, key=lambda item: (0 if item.name == "deepseek" else 1)):
            if os.environ.get(c.api_key_env, "").strip():
                return c

    env_fallbacks: list[tuple[str, str, str, Literal["openai", "anthropic"]]] = [
        ("deepseek", "deepseek-chat", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),  # type: ignore[list-item]
        ("openai", "gpt-4o", "https://api.openai.com/v1", "OPENAI_API_KEY"),  # type: ignore[list-item]
        ("qwen", "qwen-plus", "https://dashscope.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY"),  # type: ignore[list-item]
    ]
    for name, mod, url, env_key in env_fallbacks:
        if explicit_provider and explicit_provider != name:
            continue
        if os.environ.get(env_key, "").strip():
            return ProviderConfig(name=name, model=mod, base_url=url, api_key_env=env_key, protocol="openai")
    return None


def _copy_project_to_sandbox(src: Path, sandbox_dir: Path) -> Path:
    if src.is_dir():
        dst = sandbox_dir / src.name
        shutil.copytree(src, dst)
        return dst
    if src.suffix.lower() == ".eprj3":
        dst_dir = sandbox_dir / src.parent.name
        shutil.copytree(src.parent, dst_dir)
        return dst_dir / src.name
    dst_file = sandbox_dir / src.name
    shutil.copy2(src, dst_file)
    return dst_file


def run_ai_goal_tune(
    project_path: Path,
    goal: str,
    *,
    html_out: Path,
    active_project_name: str = "",
    provider: str | None = None,
    models_path: Path | None = None,
) -> dict[str, Any]:
    """Run AI natural-language goal tuning from JLCEDA Pro `.eext` (LLM Agent or local ngspice goal solver)."""
    clean_goal = goal.strip()
    if not clean_goal:
        raise ValueError("调优目标 goal 不能为空")

    # 0. Direct MCU PID / FOC goal shortcut (zero LLM key required, 100% real ngspice)
    if _MCU_GOAL_RE.search(clean_goal):
        foc_hint = "foc" in clean_goal.lower() or "电流环" in clean_goal
        mcu_payload, mcu_html = run_mcu_control_report(
            project_path,
            mode="foc_current" if foc_hint else "auto",
        )
        html_out.write_text(mcu_html, encoding="utf-8")
        return {
            **mcu_payload,
            "engine_mode": "local_mcu_autotune",
            "goal": clean_goal,
            "changes": [],
            "summary": f"已完成 MCU 数字控制闭环自动整定与 C99 头文件生成（目标：{clean_goal}）",
        }

    model = parse_esch2_sheet(project_path) if project_path.suffix.lower() == ".esch2" else parse_eprj3_project(project_path)
    proj_title = active_project_name.strip() or model.project_name or project_path.stem

    # 1. Try configured LLM Agent Orchestrator in an isolated sandbox copy first
    cfg = _discover_available_llm_provider(provider, models_path)
    if cfg is not None:
        from qingpingdiao.agent.orchestrator import AgentOrchestrator

        with tempfile.TemporaryDirectory(prefix="qpd_ext_agent_") as td:
            sandbox_proj = _copy_project_to_sandbox(project_path, Path(td))
            orch = AgentOrchestrator(cfg)
            agent_res = orch.run(
                project_path=sandbox_proj.as_posix(),
                goal=clean_goal,
                report_output_path=html_out.as_posix(),
            )
            tuned_map: dict[str, str] = {}
            for tc in agent_res.tool_calls:
                if tc.tool_name == "apply_eco_and_verify" and tc.ok:
                    upd = tc.arguments.get("updates")
                    if isinstance(upd, dict):
                        for k, v in upd.items():
                            if str(k).strip() and str(v).strip():
                                tuned_map[str(k).strip()] = str(v).strip()
            if agent_res.passed and (tuned_map or html_out.is_file()):
                if not html_out.is_file():
                    html_out.write_text(
                        f"<!DOCTYPE html><html lang='zh-CN'><meta charset='utf-8'/><body style='background:#0f172a;color:#f8fafc;font-family:sans-serif;padding:28px;'><h1>清平调 AI Agent 调优结论 — {html.escape(proj_title)}</h1><pre style='white-space:pre-wrap;background:#1e293b;padding:18px;border-radius:10px;'>{html.escape(agent_res.final_answer)}</pre></body></html>",
                        encoding="utf-8",
                    )
                raw_eco_list: list[dict[str, Any]] = []
                for des, val in tuned_map.items():
                    comp_obj = model.get_component(des)
                    raw_eco_list.append(
                        {
                            "designator": des,
                            "old_value": comp_obj.value if comp_obj is not None else "",
                            "new_value": val,
                            "footprint": comp_obj.footprint if comp_obj is not None else "",
                        }
                    )
                bom_items = build_bom_eco_items(raw_eco_list) if raw_eco_list else []
                lcsc_by_des = {b.designator.upper(): b.lcsc_part for b in bom_items if b.lcsc_part}
                changes = [
                    {
                        "designator": item["designator"],
                        "old_value": item["old_value"],
                        "new_value": item["new_value"],
                        "lcsc_part": lcsc_by_des.get(str(item["designator"]).upper(), ""),
                        "reason": f"AI Agent ({agent_res.provider}/{agent_res.model}) 真实 ngspice 验证通过",
                    }
                    for item in raw_eco_list
                ]
                return {
                    "ok": True,
                    "engine_mode": f"llm_agent ({agent_res.provider}/{agent_res.model})",
                    "project_name": proj_title,
                    "goal": clean_goal,
                    "verified_pass": bool(changes),
                    "tuned_values": tuned_map,
                    "changes": changes,
                    "turns": agent_res.turns,
                    "summary": f"AI Agent ({agent_res.provider}) 已完成目标寻优：{clean_goal}",
                }

    # 2. Deterministic Local Physics Goal Solver (works 100% offline with zero API keys!)
    from qingpingdiao.cli.common import _build_default_ac_stimuli

    resolved = resolve_models(model)
    ng = NgspiceRunner()

    explicit_des = [m.group(1).upper() for m in _DES_GOAL_RE.finditer(clean_goal)]
    tunables = [c.designator for c in model.components if c.designator.upper() in explicit_des]
    if not tunables:
        tunables = [c.designator for c in model.components if c.designator.upper().startswith("R")][:2]
    if not tunables:
        raise ValueError("当前工程中未找到可调优的电阻/电容被动器件")

    in_node = next(
        (n.spice_node for name, n in model.nets.items() if not n.is_ground and name.upper() in {"VIN", "IN", "VCC", "VBUS", "+5V", "+12V"}),
        next((n.spice_node for n in model.nets.values() if not n.is_ground), "vin"),
    )
    out_node = next(
        (n.spice_node for name, n in model.nets.items() if not n.is_ground and name.upper() in {"VOUT", "OUT", "VO", "IA", "ADC_SENSE"}),
        next((n.spice_node for n in reversed(list(model.nets.values())) if not n.is_ground and n.spice_node != in_node), "vout"),
    )

    m_freq = _FREQ_GOAL_RE.search(clean_goal)
    m_volt = _VOLT_GOAL_RE.search(clean_goal)
    if m_freq is not None or m_volt is None:
        raw_f = float(m_freq.group(1)) if m_freq else 1000.0
        mult = {"k": 1e3, "m": 1e6}.get((m_freq.group(2) or "").lower(), 1.0) if m_freq else 1.0
        fc_hz = raw_f * mult
        req = SimulationRequest(
            sim_type="ac",
            stimuli=_build_default_ac_stimuli(model, resolved, in_node, None),
            probe_nodes=sorted({in_node, out_node}),
            ac_points_per_dec=50,
        )
        targets = [MetricTarget(name="cutoff_hz", node=out_node, target_value=fc_hz, unit="Hz", tolerance_pct=5.0)]
    else:
        v_goal = float(m_volt.group(1))
        v_sup = max(v_goal * 2.0, 5.0)
        req = SimulationRequest(
            sim_type="op",
            stimuli=[StimulusSpec(name="VIN_SRC", node_pos=in_node, node_neg="0", kind="dc", params={"dc": v_sup})],
            probe_nodes=sorted({in_node, out_node}),
        )
        targets = [MetricTarget(name="v_out_dc", node=out_node, target_value=v_goal, unit="V", tolerance_pct=5.0)]

    before_sim = ng.run_schematic(model, resolved, req)
    sens = rank_sensitivity(model, resolved, req, targets[0], ng)
    opt = optimize_parameters(
        schematic=model,
        resolved=resolved,
        request=req,
        targets=targets,
        tunable_designators=tunables,
        runner=ng,
        series="E24",
    )
    after_sim = ng.run_schematic(model, resolved, req, param_overrides=opt.tuned_values)
    raw_eco_list = []
    for des, val in opt.tuned_values.items():
        comp_obj = model.get_component(des)
        raw_eco_list.append(
            {
                "designator": des,
                "old_value": comp_obj.value if comp_obj is not None else "",
                "new_value": val,
                "footprint": comp_obj.footprint if comp_obj is not None else "",
            }
        )
    bom_items = build_bom_eco_items(raw_eco_list) if raw_eco_list else []
    lcsc_by_des = {b.designator.upper(): b.lcsc_part for b in bom_items if b.lcsc_part}

    report_x, eva_waveforms = capture_report_eva_waveforms(
        model,
        resolved,
        req,
        ng,
        sensitivity=sens,
        target_nodes=[out_node],
        param_overrides=opt.tuned_values or None,
        base_sim=after_sim,
        reference_x=after_sim.x_values,
    )
    netlist_cir = build_report_netlist_cir(
        model,
        req,
        resolved=resolved,
        module_name=proj_title,
        param_overrides=opt.tuned_values or None,
        runner=ng,
    )
    rep_data = DiagnosticReportData(
        project_name=proj_title,
        goal_summary=clean_goal,
        passed=opt.ok,
        before_metrics=opt.before_metrics,
        after_metrics=opt.after_metrics,
        before_waveform=before_sim.waveforms,
        after_waveform=after_sim.waveforms,
        eva_waveforms=eva_waveforms,
        x_name=after_sim.x_name or ("freq" if req.sim_type == "ac" else "time"),
        x_values=report_x,
        netlist_cir=netlist_cir,
        sensitivity=sens,
        soa_checks=opt.soa_checks,
        eco_changes=raw_eco_list,
    )
    write_html_report(rep_data, html_out)

    changes = [
        {
            "designator": item["designator"],
            "old_value": item["old_value"],
            "new_value": item["new_value"],
            "lcsc_part": lcsc_by_des.get(str(item["designator"]).upper(), ""),
            "reason": f"本地物理目标寻优（{clean_goal}）真实 ngspice 验证",
        }
        for item in raw_eco_list
    ]
    return {
        "ok": True,
        "engine_mode": "local_physics_solver",
        "project_name": proj_title,
        "goal": clean_goal,
        "verified_pass": bool(opt.ok and changes),
        "tuned_values": opt.tuned_values,
        "changes": changes,
        "before_metrics": [m.model_dump(mode="json") for m in opt.before_metrics],
        "after_metrics": [m.model_dump(mode="json") for m in opt.after_metrics],
        "summary": f"本地真实 ngspice E24 自动寻优完成：{clean_goal}",
    }
