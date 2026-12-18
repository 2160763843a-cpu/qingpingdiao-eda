"""开关节点发现、瞬态激励构建与 EMI FFT 离线中文 SVG 渲染辅助。"""
from __future__ import annotations

import html
import math
import re

from qingpingdiao.eda.eprj3_parser import is_ground_net
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.schemas import StimulusSpec

from .common import (
    _CORE_RAIL_RE,
    _GATE_DRIVE_NET_RE,
    _MOSFET_RE,
    _SWITCH_NODE_RE,
    _SWITCH_PIN_NAMES,
    _SWITCHING_IC_RE,
    _comp_haystack,
    _format_freq_zh,
    _sanitize_node_name,
)
from .schemas import EmiPeak


def _render_emi_svg(
    node_name: str,
    freqs_hz: list[float],
    dbuv: list[float],
    peaks: list[EmiPeak],
) -> str:
    """Render an offline dark-theme Chinese SVG EMI FFT spectrum chart."""
    w, h = 760, 360
    pad_l, pad_r, pad_t, pad_b = 76, 36, 46, 56
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    if not freqs_hz or not dbuv:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
            f'<text x="{w // 2}" y="{h // 2}" fill="#94a3b8" font-size="14" text-anchor="middle">'
            f"节点 {html.escape(node_name)} 无有效瞬态频谱数据</text></svg>"
        )

    f_min = max(min(freqs_hz), 1.0)
    f_max = max(max(freqs_hz), f_min * 10.0)
    log_f_min = math.log10(f_min)
    log_f_max = math.log10(f_max)

    y_max = max(max(dbuv) + 10.0, 100.0)
    y_min = max(min(dbuv) - 5.0, 0.0)
    if y_max - y_min < 40.0:
        y_min = max(0.0, y_max - 60.0)

    def x_px(f: float) -> float:
        lf = math.log10(max(f, 1.0))
        return pad_l + (lf - log_f_min) / max(log_f_max - log_f_min, 1e-9) * plot_w

    def y_px(val: float) -> float:
        return pad_t + (y_max - val) / max(y_max - y_min, 1e-9) * plot_h

    # Downsample SVG polyline to <= 400 points (preserving local max per bin) for crisp rendering
    n = len(freqs_hz)
    if n > 400:
        step = n / 400.0
        svg_pts_list: list[tuple[float, float]] = []
        for i in range(400):
            s = int(i * step)
            e = max(s + 1, min(n, int((i + 1) * step)))
            best_j = max(range(s, e), key=lambda j: dbuv[j])
            svg_pts_list.append((freqs_hz[best_j], dbuv[best_j]))
    else:
        svg_pts_list = list(zip(freqs_hz, dbuv))

    # Shade >1 MHz high-frequency EMI zone
    hf_zone = ""
    if f_max > 1e6:
        x_1m = x_px(max(1e6, f_min))
        hf_zone = (
            f'<rect x="{x_1m:.1f}" y="{pad_t}" width="{pad_l + plot_w - x_1m:.1f}" height="{plot_h}" '
            f'fill="#7f1d1d" fill-opacity="0.18"/>'
            f'<text x="{x_1m + 6:.1f}" y="{pad_t + 16}" fill="#fca5a5" font-size="11">'
            f"高频振铃敏感区 (&gt;1 MHz)</text>"
        )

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
                f'<text x="{xp:.1f}" y="{pad_t + plot_h + 18}" fill="#94a3b8" font-size="11" '
                f'text-anchor="middle">{html.escape(_format_freq_zh(fv))}</text>'
            )

    y_step = 20.0
    y_tick = math.ceil(y_min / y_step) * y_step
    while y_tick <= y_max:
        yp = y_px(y_tick)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yp:.1f}" x2="{pad_l + plot_w}" y2="{yp:.1f}" '
            f'stroke="#1e293b" stroke-width="1"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 8}" y="{yp + 4:.1f}" fill="#94a3b8" font-size="11" '
            f'text-anchor="end">{y_tick:.0f}</text>'
        )
        y_tick += y_step

    # Reference 86 dBuV warning line if inside y range
    ref_line = ""
    if y_min <= 86.0 <= y_max:
        yr = y_px(86.0)
        ref_line = (
            f'<line x1="{pad_l}" y1="{yr:.1f}" x2="{pad_l + plot_w}" y2="{yr:.1f}" '
            f'stroke="#fb923c" stroke-width="1.3" stroke-dasharray="5,4"/>'
            f'<text x="{pad_l + plot_w - 4}" y="{yr - 5:.1f}" fill="#fdba74" font-size="10" '
            f'text-anchor="end">高频振铃高危参考线 (86 dBμV)</text>'
        )

    pts = " ".join(f"{x_px(f):.1f},{y_px(v):.1f}" for f, v in svg_pts_list)
    curve = f'<polyline fill="none" stroke="#a78bfa" stroke-width="1.8" points="{pts}"/>'

    # Annotate top 3 peaks (prioritizing HF ringing peak)
    markers: list[str] = []
    annotated = sorted(peaks, key=lambda p: (not p.is_hf_ringing, -p.amplitude_dbuv))[:3]
    for idx, pk in enumerate(annotated):
        px = x_px(pk.frequency_hz)
        py = y_px(pk.amplitude_dbuv)
        col = "#f87171" if pk.is_hf_ringing else "#38bdf8"
        anchor = "end" if px > pad_l + plot_w * 0.65 else "start"
        dx = -8 if anchor == "end" else 8
        ly = max(pad_t + 16 + idx * 14, py - 8)
        markers.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.5" fill="{col}" stroke="#0f172a" stroke-width="1.2"/>'
            f'<text x="{px + dx:.1f}" y="{ly:.1f}" fill="{col}" font-size="11" font-weight="bold" '
            f'text-anchor="{anchor}">{html.escape(pk.classification)} '
            f"{_format_freq_zh(pk.frequency_hz)} ({pk.amplitude_dbuv:.1f} dBμV)</text>"
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'role="img" aria-label="开关节点 EMI FFT 频谱图">'
        f'<rect width="{w}" height="{h}" fill="#0b1220" rx="8"/>'
        f'<text x="{pad_l}" y="26" fill="#f8fafc" font-size="14" font-weight="bold">'
        f"EMI 频谱分析 (Hann 窗 FFT) — 节点 {html.escape(node_name)}</text>"
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#0f172a" stroke="#334155" stroke-width="1"/>'
        f"{hf_zone}"
        f"{''.join(grid_lines)}"
        f"{ref_line}"
        f"{curve}"
        f"{''.join(markers)}"
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{h - 14}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle">频率 (Hz，对数坐标)</text>'
        f'<text x="18" y="{pad_t + plot_h / 2:.1f}" fill="#cbd5e1" font-size="12" '
        f'text-anchor="middle" transform="rotate(-90 18 {pad_t + plot_h / 2:.1f})">幅值 (dBμV)</text>'
        f"</svg>"
    )


def _is_inductor(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    return des_up.startswith("L") and not des_up.startswith(("LED", "LD", "LCD")) and len(comp.pins) >= 2


def _is_mosfet_component(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if des_up.startswith(("Q", "M")):
        return len(comp.pins) >= 3
    return bool(_MOSFET_RE.search(_comp_haystack(comp)))


def _is_switching_ic(comp: SchematicComponent) -> bool:
    des_up = comp.designator.strip().upper()
    if not des_up.startswith(("U", "IC", "VR", "REG")):
        return False
    if _SWITCHING_IC_RE.search(_comp_haystack(comp)):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    return bool(pin_names & {"SW", "LX", "PH", "PHASE", "HO", "LO", "BST", "BOOT"})


def _infer_supply_voltage(rail_name: str) -> float:
    upper = rail_name.upper()
    for pat, volt in (
        (r"48V", 48.0),
        (r"36V", 36.0),
        (r"24V", 24.0),
        (r"15V", 15.0),
        (r"12V", 12.0),
        (r"9V", 9.0),
        (r"5V", 5.0),
        (r"3V3|3\.3V", 3.3),
        (r"2V5|2\.5V", 2.5),
        (r"1V8|1\.8V", 1.8),
        (r"1V2|1\.2V", 1.2),
        (r"VBUS", 5.0),
        (r"VBAT|DCBUS|VMOT", 12.0),
    ):
        if re.search(pat, upper):
            return volt
    return 12.0


def _discover_switching_nodes(
    schematic: SchematicModel,
    *,
    max_nodes: int = 2,
) -> list[tuple[str, str]]:
    """Return up to ``max_nodes`` real switching nodes as ``(net_name, spice_node)``."""
    if max_nodes <= 0:
        return []

    net_inductors: dict[str, int] = {}
    net_mosfets: dict[str, int] = {}
    net_sw_ics: dict[str, int] = {}
    net_sw_pin_hits: dict[str, int] = {}
    canonical: dict[str, tuple[str, str]] = {}

    for net_name, net_obj in schematic.nets.items():
        clean = net_name.strip()
        if not clean or net_obj.is_ground or net_obj.spice_node == "0" or is_ground_net(clean):
            continue
        key = _sanitize_node_name(clean).upper()
        if key != "0":
            canonical[key] = (clean, _sanitize_node_name(net_obj.spice_node or clean))

    for comp in schematic.components:
        is_ind = _is_inductor(comp)
        is_mos = _is_mosfet_component(comp)
        is_sw_ic = _is_switching_ic(comp)
        if not (is_ind or is_mos or is_sw_ic):
            continue

        for pin in comp.pins:
            if not pin.connected:
                continue
            raw_net = (pin.net_name or "").strip()
            if not raw_net or is_ground_net(raw_net) or pin.spice_node == "0":
                continue
            key = _sanitize_node_name(raw_net).upper()
            if key == "0":
                continue
            canonical.setdefault(key, (raw_net, _sanitize_node_name(pin.spice_node or raw_net)))
            if is_ind:
                net_inductors[key] = net_inductors.get(key, 0) + 1
            if is_mos:
                net_mosfets[key] = net_mosfets.get(key, 0) + 1
            if is_sw_ic:
                net_sw_ics[key] = net_sw_ics.get(key, 0) + 1
            if pin.pin_name.strip().upper() in _SWITCH_PIN_NAMES:
                net_sw_pin_hits[key] = net_sw_pin_hits.get(key, 0) + 1

    candidates: list[tuple[int, int, int, str, str]] = []
    for key, (net_name, spice_node) in canonical.items():
        n_ind = net_inductors.get(key, 0)
        n_mos = net_mosfets.get(key, 0)
        n_ic = net_sw_ics.get(key, 0)
        if (n_ind + n_mos + n_ic) == 0:
            continue

        name_matches = bool(_SWITCH_NODE_RE.search(net_name))
        sw_pin_with_ind = n_ind > 0 and net_sw_pin_hits.get(key, 0) > 0
        if not (name_matches or sw_pin_with_ind):
            continue

        # Exclude pure DC power rails unless explicitly named as a switching node
        net_obj = schematic.nets.get(net_name)
        if (net_obj and net_obj.is_power) and not name_matches:
            continue

        is_gate_only = bool(_GATE_DRIVE_NET_RE.search(net_name)) and n_ind == 0
        # Priority: power SW node with inductor + active switch > inductor/MOSFET SW > gate drive
        tier = 3 if (n_ind > 0 and (n_mos > 0 or n_ic > 0)) else (2 if not is_gate_only else 1)
        candidates.append((tier, n_ind, n_mos + n_ic, net_name, spice_node))

    candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3]))
    return [(item[3], item[4]) for item in candidates[:max_nodes]]


def _build_switching_tran_stimuli(
    schematic: SchematicModel,
    sw_nodes: list[tuple[str, str]],
) -> list[StimulusSpec]:
    """Construct realistic DC supply + switching pulse stimuli for real ngspice `.tran` EMI probing."""
    sw_spice_set = {sp.upper() for _, sp in sw_nodes}
    driven_nodes: set[str] = set()
    stimuli: list[StimulusSpec] = []

    # 1. Identify gate/PWM drive nets connected to MOSFETs or switching ICs (if any)
    gate_candidates: list[tuple[str, str]] = []
    for comp in schematic.components:
        if not (_is_mosfet_component(comp) or _is_switching_ic(comp)):
            continue
        for pin in comp.pins:
            if not pin.connected:
                continue
            raw_net = (pin.net_name or "").strip()
            if not raw_net or is_ground_net(raw_net) or pin.spice_node == "0":
                continue
            pin_up = pin.pin_name.strip().upper()
            if pin_up in ("G", "GATE", "PWM", "HIN", "LIN", "IN") or _GATE_DRIVE_NET_RE.search(raw_net):
                sp = _sanitize_node_name(pin.spice_node or raw_net)
                if sp != "0" and sp.upper() not in driven_nodes:
                    gate_candidates.append((raw_net, sp))

    # 2. Identify primary input power rails (VIN / 12V / 24V / VBUS / VCC)
    supply_candidates: list[tuple[int, str, str]] = []
    for net_name, net_obj in schematic.nets.items():
        if net_obj.is_ground or net_obj.spice_node == "0" or is_ground_net(net_name):
            continue
        sp = _sanitize_node_name(net_obj.spice_node or net_name)
        if sp == "0" or sp.upper() in sw_spice_set:
            continue
        up = net_name.upper()
        if up in ("VIN", "VIN_12V", "V12_IN", "VBUS", "12V", "24V", "+12V", "+24V", "DCBUS", "PVDD"):
            supply_candidates.append((3, net_name, sp))
        elif net_obj.is_power or _CORE_RAIL_RE.search(net_name):
            supply_candidates.append((2, net_name, sp))

    supply_candidates.sort(key=lambda item: (-item[0], item[1]))

    if gate_candidates:
        # Power rails stay DC; gate/PWM net receives a realistic 200 kHz switching pulse
        if supply_candidates:
            _, rail_name, sp_node = supply_candidates[0]
            stimuli.append(
                StimulusSpec(
                    name="VSUP_EMI",
                    node_pos=sp_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": _infer_supply_voltage(rail_name)},
                )
            )
            driven_nodes.add(sp_node.upper())

        for idx, (_, g_sp) in enumerate(gate_candidates[:2], start=1):
            if g_sp.upper() in driven_nodes:
                continue
            stimuli.append(
                StimulusSpec(
                    name=f"VPWM_EMI{idx}",
                    node_pos=g_sp,
                    node_neg="0",
                    kind="pulse",
                    params={
                        "v1": 0.0,
                        "v2": 10.0,
                        "td": "100n",
                        "tr": "10n",
                        "tf": "10n",
                        "pw": "2.5u",
                        "per": "5u",
                    },
                )
            )
            driven_nodes.add(g_sp.upper())
    elif supply_candidates:
        # Passive LC/RLC switching stage (no separate gate pin): excite input rail with a switching pulse
        _, rail_name, sp_node = supply_candidates[0]
        v_hi = _infer_supply_voltage(rail_name)
        stimuli.append(
            StimulusSpec(
                name="VSW_EMI",
                node_pos=sp_node,
                node_neg="0",
                kind="pulse",
                params={
                    "v1": 0.0,
                    "v2": v_hi,
                    "td": "50n",
                    "tr": "5n",
                    "tf": "5n",
                    "pw": "500n",
                    "per": "2u",
                },
            )
        )
        driven_nodes.add(sp_node.upper())

    return stimuli
