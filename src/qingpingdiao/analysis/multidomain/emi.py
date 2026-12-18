"""开关节点瞬态波形 Hann 窗 NumPy FFT 频谱与高频振铃 EMI 诊断。"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
)

from .common import _format_freq_zh, _sanitize_node_name
from .emi_helpers import (
    _build_switching_tran_stimuli,
    _discover_switching_nodes,
    _infer_supply_voltage,
    _is_inductor,
    _is_mosfet_component,
    _is_switching_ic,
    _render_emi_svg,
)
from .schemas import DomainStatus, EmiPeak, EmiSpectrumResult

if TYPE_CHECKING:
    from qingpingdiao.spice.runner import NgspiceRunner


def _find_waveform_key(waveforms: dict[str, list[float]], node_name: str) -> str | None:
    if node_name in waveforms:
        return node_name
    low_map = {k.strip().lower(): k for k in waveforms}
    san = _sanitize_node_name(node_name).lower()
    raw_low = node_name.strip().lower()
    for cand in (raw_low, f"v({raw_low})", san, f"v({san})"):
        if cand in low_map:
            return low_map[cand]
    return None


def analyze_emi_fft(
    sim_result: SimulationResult,
    node_name: str,
    *,
    fundamental_hz: float | None = None,
) -> EmiSpectrumResult:
    """对真实瞬态仿真波形进行等间隔重采样 + Hann 窗 NumPy FFT，输出 dBμV 频谱与高频振铃诊断。"""
    wf_key = _find_waveform_key(sim_result.waveforms, node_name)
    if wf_key is None:
        raise ValueError(f"在仿真波形中未找到节点 '{node_name}'，可用节点：{list(sim_result.waveforms.keys())}")

    t_raw = np.asarray(sim_result.x_values, dtype=float)
    v_raw = np.asarray(sim_result.waveforms[wf_key], dtype=float)
    n_raw = min(len(t_raw), len(v_raw))
    if n_raw < 8:
        raise ValueError(f"节点 '{node_name}' 瞬态采样点数不足（{n_raw} < 8），无法执行 FFT 频谱分析。")

    t_raw = t_raw[:n_raw]
    v_raw = v_raw[:n_raw]

    # Ensure strictly increasing timestamps for uniform interpolation
    order = np.argsort(t_raw)
    t_sorted = t_raw[order]
    v_sorted = v_raw[order]
    t_unique, unique_idx = np.unique(t_sorted, return_index=True)
    v_unique = v_sorted[unique_idx]
    if len(t_unique) < 8 or t_unique[-1] <= t_unique[0]:
        raise ValueError(f"节点 '{node_name}' 时间轴无效，无法执行 FFT。")

    span_s = float(t_unique[-1] - t_unique[0])
    diffs = np.diff(t_unique)
    median_dt = float(np.median(diffs[diffs > 0])) if np.any(diffs > 0) else span_s / len(t_unique)
    est_n = round(span_s / max(median_dt, 1e-12)) + 1
    # Pick a clean power-of-2 length bounded between 1024 and 65536
    target_n = 1024
    while target_n < est_n and target_n < 65536:
        target_n *= 2
    n_samples = min(max(target_n, 1024), 65536)

    t_uniform = np.linspace(t_unique[0], t_unique[-1], n_samples)
    dt = float(t_uniform[1] - t_uniform[0])
    fs = 1.0 / dt
    v_uniform = np.interp(t_uniform, t_unique, v_unique)

    # Remove DC offset and apply Hann window
    v_ac = v_uniform - float(np.mean(v_uniform))
    window = np.hanning(n_samples)
    coherent_gain = float(np.mean(window))
    spectrum = np.fft.rfft(v_ac * window)

    amp_v = (2.0 / (n_samples * coherent_gain)) * np.abs(spectrum)
    amp_v[0] *= 0.5
    if n_samples % 2 == 0:
        amp_v[-1] *= 0.5

    freqs = np.fft.rfftfreq(n_samples, d=dt)
    # Exclude DC bin (index 0)
    freqs_ac = freqs[1:]
    amp_v_ac = amp_v[1:]
    dbuv_ac = 20.0 * np.log10(np.maximum(amp_v_ac, 1e-12) * 1e6)

    # Peak detection with Hann main-lobe guard radius (3 bins)
    min_sep = 4
    cand_indices: list[int] = []
    n_bins = len(dbuv_ac)
    for i in range(1, n_bins - 1):
        if dbuv_ac[i] > dbuv_ac[i - 1] and dbuv_ac[i] >= dbuv_ac[i + 1]:
            lo = max(0, i - min_sep)
            hi = min(n_bins, i + min_sep + 1)
            if dbuv_ac[i] >= float(np.max(dbuv_ac[lo:hi])):
                cand_indices.append(i)

    cand_indices.sort(key=lambda idx: float(dbuv_ac[idx]), reverse=True)
    # Suppress adjacent duplicates within min_sep
    selected: list[int] = []
    for idx in cand_indices:
        if all(abs(idx - prev) >= min_sep for prev in selected):
            selected.append(idx)
        if len(selected) >= 8:
            break

    inferred_fund = fundamental_hz
    if inferred_fund is None:
        # Infer fundamental as strongest peak below 1 MHz (if any)
        lf_cands = [i for i in selected if freqs_ac[i] < 1e6]
        if lf_cands:
            inferred_fund = float(freqs_ac[lf_cands[0]])

    max_dbuv = float(np.max(dbuv_ac)) if len(dbuv_ac) else 0.0
    peaks: list[EmiPeak] = []
    for idx in selected:
        f_val = float(freqs_ac[idx])
        db_val = float(dbuv_ac[idx])
        v_val = float(amp_v_ac[idx])

        is_hf = f_val >= 1e6 and db_val >= 66.0 and db_val >= (max_dbuv - 45.0)
        label = "中低频分量"
        if inferred_fund is not None and inferred_fund > 0:
            ratio = f_val / inferred_fund
            nearest_k = round(ratio)
            if nearest_k == 1 and abs(ratio - 1.0) <= 0.08:
                label = "基波"
            elif 2 <= nearest_k <= 9 and abs(ratio - nearest_k) / nearest_k <= 0.06:
                label = f"{nearest_k}次谐波"
            elif f_val >= 1e6:
                label = "高频振铃"
        elif f_val >= 1e6:
            label = "高频振铃"

        peaks.append(
            EmiPeak(
                frequency_hz=round(f_val, 2),
                amplitude_dbuv=round(db_val, 2),
                amplitude_v=round(v_val, 6),
                classification=label,
                is_hf_ringing=is_hf,
            )
        )

    hf_peaks = [p for p in peaks if p.is_hf_ringing]
    has_hf_ringing = len(hf_peaks) > 0
    worst_hf = max(hf_peaks, key=lambda p: p.amplitude_dbuv) if hf_peaks else None

    recs: list[str] = []
    if worst_hf is not None and worst_hf.amplitude_dbuv >= 86.0:
        status: DomainStatus = "FAIL"
        f_ring = worst_hf.frequency_hz
        # Reference RC snubber sizing assuming typical ~100 pF switch-node parasitic capacitance
        c_snub_pf = 330.0
        r_snub_ohm = max(4.7, min(100.0, 1.0 / (2.0 * math.pi * f_ring * (c_snub_pf * 1e-12))))
        recs.append(
            f"在 {_format_freq_zh(f_ring)} 处检测到严重高频振铃（{worst_hf.amplitude_dbuv:.1f} dBμV，约 {worst_hf.amplitude_v * 1e3:.1f} mV 峰值），"
            f"存在较高辐射/传导 EMI 超标风险。"
        )
        recs.append(
            f"建议在开关节点对地（或续流二极管两端）并联 RC 吸收电路（RC Snubber）："
            f"推荐初始值 R_snub ≈ {r_snub_ohm:.1f} Ω（0805/1206 功率裕量）串联 C_snub ≈ {c_snub_pf:.0f} pF（C0G/NP0 耐压电容），"
            "并适当增大 MOSFET 栅极驱动电阻 Rg（如 4.7~22 Ω）同时缩短功率环路走线面积。"
        )
    elif worst_hf is not None:
        status = "WARN"
        recs.append(
            f"在 {_format_freq_zh(worst_hf.frequency_hz)} 处检测到中等高频振铃（{worst_hf.amplitude_dbuv:.1f} dBμV）。"
            "建议预留 RC Snubber（典型 10~33 Ω + 220~470 pF）焊盘并优化高频回流路径。"
        )
    else:
        status = "PASS"
        recs.append(
            f"节点 {node_name} 频谱干净，1 MHz 以上未检测到显著高频振铃能量，满足基础 EMI 裕量预期。"
        )

    # Store compact frequency/spectrum arrays (max 512 points preserving peaks) for clean JSON
    if len(freqs_ac) > 512:
        step = len(freqs_ac) / 512.0
        out_f: list[float] = []
        out_db: list[float] = []
        for i in range(512):
            s = int(i * step)
            e = max(s + 1, min(len(freqs_ac), int((i + 1) * step)))
            best_j = max(range(s, e), key=lambda j: float(dbuv_ac[j]))
            out_f.append(round(float(freqs_ac[best_j]), 2))
            out_db.append(round(float(dbuv_ac[best_j]), 2))
    else:
        out_f = [round(float(f), 2) for f in freqs_ac]
        out_db = [round(float(d), 2) for d in dbuv_ac]

    svg_chart = _render_emi_svg(node_name, out_f, out_db, peaks)

    if worst_hf is not None:
        summary = (
            f"节点 {node_name}（{n_samples} 点 Hann 窗 FFT，采样率 {_format_freq_zh(fs)}）"
            f"检测到高频振铃峰值 {worst_hf.amplitude_dbuv:.1f} dBμV @ {_format_freq_zh(worst_hf.frequency_hz)}，"
            f"判定：{status}。"
        )
    else:
        top_desc = (
            f"主峰 {peaks[0].amplitude_dbuv:.1f} dBμV @ {_format_freq_zh(peaks[0].frequency_hz)}"
            if peaks
            else "无显著交流分量"
        )
        summary = (
            f"节点 {node_name}（{n_samples} 点 Hann 窗 FFT，采样率 {_format_freq_zh(fs)}）"
            f"{top_desc}，1 MHz 以上无显著振铃，判定：{status}。"
        )

    return EmiSpectrumResult(
        node_name=node_name,
        fundamental_hz=round(inferred_fund, 2) if inferred_fund is not None else None,
        sample_count=n_samples,
        sample_rate_hz=round(fs, 2),
        frequencies_hz=out_f,
        spectrum_dbuv=out_db,
        peaks=peaks,
        has_hf_ringing=has_hf_ringing,
        worst_hf_freq_hz=worst_hf.frequency_hz if worst_hf is not None else None,
        worst_hf_dbuv=worst_hf.amplitude_dbuv if worst_hf is not None else None,
        status=status,
        svg_chart=svg_chart,
        summary=summary,
        recommendations=recs,
    )


def auto_analyze_switching_emi(
    schematic: SchematicModel,
    runner: NgspiceRunner,
    resolved: ModelResolutionReport | None = None,
    *,
    max_nodes: int = 2,
) -> EmiSpectrumResult | None:
    """自动识别真实开关节点（挂载电感/MOSFET/开关 IC 的 SW/PWM/GATE/PHASE 等），运行真实 ngspice `.tran` 并执行 EMI FFT。

    若原理图不存在开关节点或瞬态仿真未收敛，则安全返回 ``None``，绝不伪造波形或频谱。
    """
    sw_nodes = _discover_switching_nodes(schematic, max_nodes=max_nodes)
    if not sw_nodes:
        return None

    stimuli = _build_switching_tran_stimuli(schematic, sw_nodes)
    if not stimuli:
        return None

    model_report = resolved if resolved is not None else resolve_models(schematic)
    probe_nodes = [sp for _, sp in sw_nodes]

    req = SimulationRequest(
        sim_type="tran",
        stimuli=stimuli,
        probe_nodes=probe_nodes,
        tran_step="20n",
        tran_stop="20u",
        timeout_s=20,
        include_parasitics=False,
    )

    try:
        sim = runner.run_schematic(schematic, model_report, req)
    except (RuntimeError, ValueError, OSError):
        return None

    if not sim.ok or not sim.x_values or not sim.waveforms:
        return None

    emi_results: list[EmiSpectrumResult] = []
    for net_name, spice_node in sw_nodes:
        target_key = spice_node if _find_waveform_key(sim.waveforms, spice_node) is not None else net_name
        if _find_waveform_key(sim.waveforms, target_key) is None:
            continue
        try:
            res = analyze_emi_fft(sim, target_key)
        except ValueError:
            continue
        # Preserve original readable net name
        if res.node_name != net_name:
            res = res.model_copy(update={"node_name": net_name})
        emi_results.append(res)

    if not emi_results:
        return None

    severity_rank = {"FAIL": 2, "WARN": 1, "PASS": 0}
    emi_results.sort(
        key=lambda r: (
            -severity_rank[r.status],
            -(r.worst_hf_dbuv if r.worst_hf_dbuv is not None else -1e9),
            -(r.peaks[0].amplitude_dbuv if r.peaks else -1e9),
        )
    )
    return emi_results[0]

__all__ = [
    "_build_switching_tran_stimuli",
    "_discover_switching_nodes",
    "_find_waveform_key",
    "_infer_supply_voltage",
    "_is_inductor",
    "_is_mosfet_component",
    "_is_switching_ic",
    "_render_emi_svg",
    "analyze_emi_fft",
    "auto_analyze_switching_emi",
]
