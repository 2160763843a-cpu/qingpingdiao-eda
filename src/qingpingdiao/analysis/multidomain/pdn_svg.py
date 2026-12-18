"""PDN 单轨与多轨对数阻抗曲线离线中文 SVG 渲染。"""
from __future__ import annotations

import html
import math

from .common import _MULTIRAIL_PALETTE, _format_freq_zh, _format_ohm_zh
from .schemas import PdnImpedanceResult


def _render_pdn_svg(
    rail_net: str,
    freqs_hz: list[float],
    z_ohm: list[float],
    target_z_ohm: float,
    f_peak_hz: float,
    z_peak_ohm: float,
    has_anti_resonance: bool,
) -> str:
    """Render an offline dark-theme Chinese SVG log-log PDN impedance chart."""
    w, h = 784, 360
    pad_l, pad_r, pad_t, pad_b = 100, 36, 46, 56
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    if not freqs_hz or not z_ohm:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
            f'<text x="{w // 2}" y="{h // 2}" fill="#94a3b8" font-size="14" text-anchor="middle">'
            f"电源轨 {html.escape(rail_net)} 无有效阻抗曲线数据</text></svg>"
        )

    f_min = max(min(freqs_hz), 1.0)
    f_max = max(max(freqs_hz), f_min * 10.0)
    log_f_min = math.log10(f_min)
    log_f_max = math.log10(f_max)

    z_pos = [max(z, 1e-4) for z in z_ohm]
    z_lo = min(min(z_pos), target_z_ohm * 0.2, 1e-2)
    z_hi = max(max(z_pos), target_z_ohm * 3.0, 1.0)
    log_z_min = math.floor(math.log10(z_lo))
    log_z_max = math.ceil(math.log10(z_hi))
    if log_z_max <= log_z_min:
        log_z_max = log_z_min + 2

    def x_px(f: float) -> float:
        lf = math.log10(max(f, 1.0))
        return pad_l + (lf - log_f_min) / max(log_f_max - log_f_min, 1e-9) * plot_w

    def y_px(z: float) -> float:
        lz = math.log10(max(z, 1e-5))
        return pad_t + (log_z_max - lz) / max(log_z_max - log_z_min, 1e-9) * plot_h

    grid_lines: list[str] = []
    # Vertical decade grid lines
    for exp in range(math.floor(log_f_min), math.ceil(log_f_max) + 1):
        fv = 10.0 ** exp
        if f_min * 0.99 <= fv <= f_max * 1.01:
            xp = x_px(fv)
            grid_lines.append(
                f'<line x1="{xp:.1f}" y1="{pad_t}" x2="{xp:.1f}" y2="{pad_t + plot_h}" '
                f'stroke="#1e293b" stroke-width="1"/>'
            )
            grid_lines.append(
                f'<text x="{xp:.1f}" y="{pad_t + plot_h + 18}" fill="#94a3b8" font-size="11" '
                f'text-anchor="middle">{html.escape(_format_freq_zh(fv))}</text>'
            )

    # Horizontal decade grid lines
    for exp in range(log_z_min, log_z_max + 1):
        zv = 10.0 ** exp
        yp = y_px(zv)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" '
            f'stroke="#1e293b" stroke-width="1"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{yp + 4:.1f}" fill="#94a3b8" font-size="11" '
            f'text-anchor="end">{html.escape(_format_ohm_zh(zv))}</text>'
        )

    # Target Z horizontal dashed line
    yt = y_px(target_z_ohm)
    target_line = (
        f'<line x1="{pad_l}" y1="{yt:.1f}" x2="{pad_l + plot_w}" y2="{yt:.1f}" '
        f'stroke="#f87171" stroke-width="1.5" stroke-dasharray="6,4"/>'
        f'<text x="{pad_l + plot_w - 4}" y="{yt - 6:.1f}" fill="#fca5a5" font-size="11" '
        f'text-anchor="end">目标阻抗限值 {_format_ohm_zh(target_z_ohm)}</text>'
    )

    # Impedance polyline
    pts = " ".join(f"{x_px(f):.1f},{y_px(z):.1f}" for f, z in zip(freqs_hz, z_pos))
    curve = f'<polyline fill="none" stroke="#38bdf8" stroke-width="2.4" points="{pts}"/>'

    # Peak marker
    px = x_px(f_peak_hz)
    py = y_px(z_peak_ohm)
    peak_color = "#f87171" if z_peak_ohm > target_z_ohm else "#34d399"
    peak_label = "反谐振峰" if has_anti_resonance else "最大阻抗点"
    anchor = "end" if px > pad_l + plot_w * 0.62 else "start"
    dx = -10 if anchor == "end" else 10
    label_y = max(pad_t + 14, py - 10)
    peak_marker = (
        f'<circle cx="{px:.1f}" cy="{py:.1f}" r="5" fill="{peak_color}" stroke="#0f172a" stroke-width="1.5"/>'
        f'<text x="{px + dx:.1f}" y="{label_y:.1f}" fill="{peak_color}" font-size="11" font-weight="bold" '
        f'text-anchor="{anchor}">{peak_label}: {_format_ohm_zh(z_peak_ohm)} @ {_format_freq_zh(f_peak_hz)}</text>'
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'role="img" aria-label="PDN 电源阻抗频响曲线">'
        f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
        f'<text x="{pad_l}" y="26" fill="#f8fafc" font-size="14" font-weight="bold">'
        f"PDN 电源阻抗曲线 |Z(f)| — 电源轨 {html.escape(rail_net)}</text>"
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        f"{''.join(grid_lines)}"
        f"{target_line}"
        f"{curve}"
        f"{peak_marker}"
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{h - 14}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle">频率 (Hz，对数坐标)</text>'
        f'<text x="18" y="{pad_t + plot_h / 2:.1f}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle" transform="rotate(-90 18 {pad_t + plot_h / 2:.1f})">阻抗 |Z(f)| (Ω，对数坐标)</text>'
        f"</svg>"
    )


def _render_multirail_pdn_svg(
    results: list[PdnImpedanceResult],
    target_z_ohm: float,
) -> str:
    """Render an offline dark-theme Chinese SVG log-log overlay chart comparing multiple PDN rails."""
    w = 804
    valid = [r for r in results if r.frequencies_hz and r.impedance_ohm]
    if not valid:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} 320" width="100%" height="320">'
            f'<rect width="{w}" height="320" fill="#0b1220" rx="8"/>'
            f'<text x="{w // 2}" y="160" fill="#94a3b8" font-size="14" text-anchor="middle">'
            f"未检测到可绘制的多轨 PDN 电源阻抗数据</text></svg>"
        )

    legend_rows = max(1, math.ceil(len(valid) / 2))
    legend_row_h = 24
    pad_l, pad_r, pad_t = 100, 36, 46
    plot_w = w - pad_l - pad_r
    plot_h = 242
    x_tick_y = pad_t + plot_h + 18
    x_label_y = pad_t + plot_h + 36
    legend_y0 = pad_t + plot_h + 62
    pad_b = (legend_y0 - (pad_t + plot_h)) + (legend_rows - 1) * legend_row_h + 20
    h = pad_t + plot_h + pad_b

    f_min = max(min(min(r.frequencies_hz) for r in valid), 1.0)
    f_max = max(max(max(r.frequencies_hz) for r in valid), f_min * 10.0)
    log_f_min = math.log10(f_min)
    log_f_max = math.log10(f_max)

    all_z = [max(z, 1e-4) for r in valid for z in r.impedance_ohm]
    z_lo = min(min(all_z), target_z_ohm * 0.2, 1e-2)
    z_hi = max(max(all_z), target_z_ohm * 3.0, 1.0)
    log_z_min = math.floor(math.log10(z_lo))
    log_z_max = math.ceil(math.log10(z_hi))
    if log_z_max <= log_z_min:
        log_z_max = log_z_min + 2

    def x_px(f: float) -> float:
        lf = math.log10(max(f, 1.0))
        return pad_l + (lf - log_f_min) / max(log_f_max - log_f_min, 1e-9) * plot_w

    def y_px(z: float) -> float:
        lz = math.log10(max(z, 1e-5))
        return pad_t + (log_z_max - lz) / max(log_z_max - log_z_min, 1e-9) * plot_h

    grid_lines: list[str] = []
    for exp in range(math.floor(log_f_min), math.ceil(log_f_max) + 1):
        fv = 10.0 ** exp
        if f_min * 0.99 <= fv <= f_max * 1.01:
            xp = x_px(fv)
            grid_lines.append(
                f'<line x1="{xp:.1f}" y1="{pad_t}" x2="{xp:.1f}" y2="{pad_t + plot_h}" '
                f'stroke="#1e293b" stroke-width="1"/>'
            )
            grid_lines.append(
                f'<text x="{xp:.1f}" y="{x_tick_y}" fill="#94a3b8" font-size="11" '
                f'text-anchor="middle">{html.escape(_format_freq_zh(fv))}</text>'
            )

    for exp in range(log_z_min, log_z_max + 1):
        zv = 10.0 ** exp
        yp = y_px(zv)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" '
            f'stroke="#1e293b" stroke-width="1"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{yp + 4:.1f}" fill="#94a3b8" font-size="11" '
            f'text-anchor="end">{html.escape(_format_ohm_zh(zv))}</text>'
        )

    yt = y_px(target_z_ohm)
    target_line = (
        f'<line x1="{pad_l}" y1="{yt:.1f}" x2="{pad_l + plot_w}" y2="{yt:.1f}" '
        f'stroke="#f87171" stroke-width="1.5" stroke-dasharray="6,4"/>'
        f'<text x="{pad_l + plot_w - 4}" y="{yt - 6:.1f}" fill="#fca5a5" font-size="11" '
        f'text-anchor="end">目标阻抗限值 {_format_ohm_zh(target_z_ohm)}</text>'
    )

    curves: list[str] = []
    markers: list[str] = []
    legends: list[str] = []
    col_w = plot_w / 2.0

    for idx, res in enumerate(valid):
        color = _MULTIRAIL_PALETTE[idx % len(_MULTIRAIL_PALETTE)]
        pts = " ".join(
            f"{x_px(f):.1f},{y_px(max(z, 1e-4)):.1f}"
            for f, z in zip(res.frequencies_hz, res.impedance_ohm)
        )
        curves.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="2.1" points="{pts}"/>'
        )
        px = x_px(res.f_peak_hz)
        py = y_px(max(res.z_peak_ohm, 1e-4))
        markers.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.2" fill="{color}" '
            f'stroke="#0f172a" stroke-width="1.2"/>'
        )

        lx = pad_l + (idx % 2) * col_w
        ly = legend_y0 + (idx // 2) * legend_row_h
        legends.append(
            f'<line x1="{lx:.1f}" y1="{ly - 4:.1f}" x2="{lx + 18:.1f}" y2="{ly - 4:.1f}" '
            f'stroke="{color}" stroke-width="2.5"/>'
            f'<text x="{lx + 24:.1f}" y="{ly:.1f}" fill="#e2e8f0" font-size="11">'
            f"{html.escape(res.rail_net)}: 峰值 {_format_ohm_zh(res.z_peak_ohm)} "
            f"@ {_format_freq_zh(res.f_peak_hz)} [{res.status}]</text>"
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'role="img" aria-label="多轨 PDN 电源阻抗对比曲线">'
        f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
        f'<text x="{pad_l}" y="26" fill="#f8fafc" font-size="14" font-weight="bold">'
        f"多轨 PDN 电源阻抗对比曲线 |Z(f)|（共 {len(valid)} 条电源轨）</text>"
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        f"{''.join(grid_lines)}"
        f"{target_line}"
        f"{''.join(curves)}"
        f"{''.join(markers)}"
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{x_label_y}" fill="#cbd5e1" font-size="11" '
        f'text-anchor="middle">频率 (Hz，对数坐标)</text>'
        f'<text x="18" y="{pad_t + plot_h / 2:.1f}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle" transform="rotate(-90 18 {pad_t + plot_h / 2:.1f})">阻抗 |Z(f)| (Ω，对数坐标)</text>'
        f"{''.join(legends)}"
        f"</svg>"
    )
