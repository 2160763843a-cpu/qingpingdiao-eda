"""电源分配网络 (PDN) 频域阻抗 Z(f) 计算、电源轨发现与多轨联合扫描。"""
from __future__ import annotations

import math
import re

import numpy as np

from qingpingdiao.analysis.topology import (
    _is_explicit_power_rail_name,
    has_power_ic_connection,
    is_power_control_signal_name,
    is_signal_net_by_topology,
)
from qingpingdiao.eda.epcb2_parser import PcbParasiticModel
from qingpingdiao.eda.eprj3_parser import is_ground_net
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.parasitics import estimate_cap_esr

from .common import (
    _AUTO_NET_RE,
    _CORE_RAIL_RE,
    _ELECTROLYTIC_RE,
    _NON_RAIL_SIGNAL_RE,
    _UUID_HEX_RE,
    _format_cap_zh,
    _format_freq_zh,
    _format_ohm_zh,
    _get_capacitance_f,
    _is_capacitor,
    _sanitize_node_name,
)
from .pdn_svg import _render_multirail_pdn_svg, _render_pdn_svg
from .schemas import DecouplingCapInfo, DomainStatus, MultiRailPdnResult, PdnImpedanceResult

_GROUND_LIKE_NET_RE = re.compile(
    r"(?:^|[_\-\s])(?:[ADP]?GND|GROUND|VSS|EARTH|SHIELD)(?:[_\-\s]|$)",
    re.IGNORECASE,
)


def _build_pdn_cap_advice(c_ideal: float, *, has_anti_res: bool = True) -> str:
    """Return realistic tiered decoupling capacitor engineering guidance for ``c_ideal`` (Farads)."""
    peak_lbl = "反谐振峰" if has_anti_res else "阻抗峰"
    if c_ideal <= 10e-6:
        return (
            f"建议在该频段附近并联约 {_format_cap_zh(c_ideal)}（0402/0603 低 ESL MLCC）"
            f"以压低{peak_lbl}。"
        )
    if c_ideal <= 47e-6:
        return (
            f"建议在该频段附近并联约 {_format_cap_zh(c_ideal)}（0805/1206 X5R/X7R MLCC）"
            f"并配合 100 nF（0402/0603）高频去耦电容以压低{peak_lbl}。"
        )
    if c_ideal <= 470e-6:
        return (
            f"建议在该频段附近并联约 {_format_cap_zh(c_ideal)} 低 ESR 固态/钽/铝电解储能电容 + "
            f"10 µF（0805/1206）+ 100 nF（0402/0603）多级低 ESL 去耦组合以压低{peak_lbl}。"
        )
    return (
        "建议配置 100–470 µF 低 ESR 铝电解/固态聚合物储能电容 + "
        "10 µF（0805/1206）+ 100 nF（0402/0603）多级去耦组合"
        f"（并缩短电源铜箔回路以降低寄生电感 L）以压低{peak_lbl}。"
    )


def _estimate_cap_package_and_esl(comp: SchematicComponent, cap_f: float) -> tuple[str, float]:
    """Return ``(package_label, esl_nh)`` for a decoupling capacitor."""
    candidates: list[str] = []
    fp = (comp.footprint or comp.attributes.get("Footprint", "")).strip()
    if fp and not _UUID_HEX_RE.fullmatch(fp):
        candidates.append(fp)
    for fb in (
        comp.attributes.get("Package", ""),
        comp.manufacturer_part,
        comp.attributes.get("Manufacturer Part", ""),
        comp.value,
    ):
        txt = (fb or "").strip()
        if txt and not _UUID_HEX_RE.fullmatch(txt):
            candidates.append(txt)

    joined = " ".join(candidates)
    if _ELECTROLYTIC_RE.search(joined) or cap_f >= 47e-6:
        return "电解/钽电容", 3.0
    if re.search(r"0402", joined):
        return "0402", 0.4
    if re.search(r"0603", joined):
        return "0603", 0.6
    if re.search(r"0805", joined):
        return "0805", 0.8
    if re.search(r"1206", joined):
        return "1206", 1.0
    if re.search(r"1210", joined):
        return "1210", 1.2
    if re.search(r"0201", joined):
        return "0201", 0.3
    return (fp if (fp and not _UUID_HEX_RE.fullmatch(fp)) else "SMD(默认0603)"), 0.6


def analyze_pdn_impedance(
    schematic: SchematicModel,
    rail_net: str,
    *,
    pcb_model: PcbParasiticModel | None = None,
    target_z_ohm: float = 0.5,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 1e8,
) -> PdnImpedanceResult:
    """提取电源轨真实去耦电容与 PCB 走线寄生参数，计算对数频域 PDN 阻抗 |Z(f)|。"""
    rail_clean = rail_net.strip()
    rail_up = rail_clean.upper()
    rail_san = _sanitize_node_name(rail_clean).upper()

    caps: list[DecouplingCapInfo] = []
    for comp in schematic.components:
        if not _is_capacitor(comp):
            continue
        p0, p1 = comp.pins[0], comp.pins[1]
        n0_raw, n1_raw = p0.net_name.strip(), p1.net_name.strip()
        n0_up, n1_up = n0_raw.upper(), n1_raw.upper()
        n0_san, n1_san = _sanitize_node_name(n0_raw).upper(), _sanitize_node_name(n1_raw).upper()

        p0_is_rail = n0_up == rail_up or n0_san == rail_san
        p1_is_rail = n1_up == rail_up or n1_san == rail_san
        p0_is_gnd = is_ground_net(n0_raw) or p0.spice_node == "0"
        p1_is_gnd = is_ground_net(n1_raw) or p1.spice_node == "0"

        if not ((p0_is_rail and p1_is_gnd) or (p1_is_rail and p0_is_gnd)):
            continue

        cap_f = _get_capacitance_f(comp)
        if cap_f is None or cap_f <= 0:
            continue

        pkg, esl_nh = _estimate_cap_package_and_esl(comp, cap_f)
        esr_ohm = estimate_cap_esr(cap_f, footprint=pkg)
        esl_h = esl_nh * 1e-9
        srf_hz = 1.0 / (2.0 * math.pi * math.sqrt(esl_h * cap_f))

        caps.append(
            DecouplingCapInfo(
                designator=comp.designator,
                value_str=(comp.value or _format_cap_zh(cap_f)).strip(),
                capacitance_f=cap_f,
                package=pkg,
                esr_ohm=round(esr_ohm, 6),
                esl_nh=round(esl_nh, 4),
                srf_hz=round(srf_hz, 2),
            )
        )

    caps.sort(key=lambda c: (-c.capacitance_f, c.designator))

    pcb_r_ohm = 0.0
    pcb_l_nh = 0.0
    pcb_c_pf = 0.0
    l_mount_nh = 0.0
    if pcb_model is not None:
        net_para = pcb_model.get_net(rail_clean)
        if net_para is not None:
            pcb_r_ohm = round(float(net_para.r_trace_ohm), 6)
            pcb_l_nh = round(float(net_para.total_l_nh), 4)
            pcb_c_pf = round(float(net_para.c_trace_pf), 4)
            if pcb_l_nh > 0.0:
                # Local pad + via + short stub mounting loop inductance per decoupling cap.
                # Bounded to [0.5, 1.0] nH so local parallel MLCCs always reduce HF |Z(f)|.
                if net_para.via_count > 0 and net_para.l_via_nh > 0.0:
                    l_via_unit = float(net_para.l_via_nh) / float(net_para.via_count)
                    l_mount_nh = min(max(l_via_unit, 0.5), 1.0)
                else:
                    l_mount_nh = 0.6

    f_lo = max(float(f_start_hz), 1.0)
    f_hi = max(float(f_stop_hz), f_lo * 10.0)
    n_pts = 200
    freqs = np.geomspace(f_lo, f_hi, n_pts)
    omega = 2.0 * np.pi * freqs

    # Realistic VRM output impedance branch (R_vrm = 50 mOhm, L_vrm = 200 nH)
    # in series with upstream PCB power-rail feed resistance/inductance.
    z_vrm = 0.05 + 1j * omega * 200e-9
    z_pcb_feed = pcb_r_ohm + 1j * omega * (pcb_l_nh * 1e-9)
    z_vrm_feed = z_vrm + z_pcb_feed
    y_total = 1.0 / z_vrm_feed

    for cap in caps:
        esl_eff_nh = cap.esl_nh + l_mount_nh
        z_c = (
            cap.esr_ohm
            + 1j * omega * (esl_eff_nh * 1e-9)
            + 1.0 / (1j * omega * cap.capacitance_f)
        )
        y_total = y_total + (1.0 / z_c)

    if pcb_c_pf > 0.0:
        y_total = y_total + 1j * omega * (pcb_c_pf * 1e-12)

    z_pdn = 1.0 / y_total
    z_mag = np.abs(z_pdn)

    # Detect interior local maxima (parallel anti-resonance peaks)
    local_peak_indices: list[int] = []
    for idx in range(1, n_pts - 1):
        if z_mag[idx] > z_mag[idx - 1] and z_mag[idx] >= z_mag[idx + 1]:
            # Require at least 5% prominence over nearby valley to ignore numerical noise
            left_min = float(np.min(z_mag[max(0, idx - 8) : idx]))
            right_min = float(np.min(z_mag[idx + 1 : min(n_pts, idx + 9)]))
            if z_mag[idx] > 1.05 * min(left_min, right_min):
                local_peak_indices.append(idx)

    has_anti_res = len(local_peak_indices) > 0
    if has_anti_res:
        peak_idx = max(local_peak_indices, key=lambda i: float(z_mag[i]))
    else:
        peak_idx = int(np.argmax(z_mag))

    min_idx = int(np.argmin(z_mag))
    z_peak = float(z_mag[peak_idx])
    f_peak = float(freqs[peak_idx])
    z_min = float(z_mag[min_idx])
    f_min = float(freqs[min_idx])
    z_band_max = float(np.max(z_mag))

    total_c_uf = round(sum(c.capacitance_f for c in caps) * 1e6, 4)

    recs: list[str] = []
    if not caps:
        status: DomainStatus = "FAIL"
        recs.append(
            f"电源轨 {rail_clean} 未检测到任何对地去耦电容，高频阻抗将急剧抬升；"
            "建议至少配置 10uF 储能电容 + 100nF (0402/0603) 高频去耦电容紧贴芯片电源引脚放置。"
        )
    elif z_peak > target_z_ohm:
        status = "FAIL"
        is_hf_band_edge = (not has_anti_res) and (peak_idx == n_pts - 1)
        is_lf_band_edge = (not has_anti_res) and (peak_idx == 0)
        if is_hf_band_edge:
            recs.append(
                f"在 {_format_freq_zh(f_peak)} 处检测到高频感性阻抗超标 "
                f"|Z|={_format_ohm_zh(z_peak)}（超过目标限值 {_format_ohm_zh(target_z_ohm)}）。"
                "高频末端由电容封装 ESL 与焊盘/过孔安装回路电感主导，建议增加多颗低 ESL 小封装（0402/0603）"
                "去耦电容紧贴电源引脚并联放置，并缩短焊盘到电源/地平面的过孔回流路径以压低高频感性阻抗。"
            )
        elif is_lf_band_edge:
            recs.append(
                f"在 {_format_freq_zh(f_peak)} 处检测到低频/直流阻抗超标 "
                f"|Z|={_format_ohm_zh(z_peak)}（超过目标限值 {_format_ohm_zh(target_z_ohm)}），"
                f"主要由供电内阻与 PCB 走线直流电阻（{pcb_r_ohm:.3f} Ω）决定；"
                "建议加宽电源走线、增加铜厚或改用电源平面层以降低直流阻抗。"
            )
        else:
            # Suggest an intermediate capacitance whose SRF with 0603 ESL (0.6 nH) lands near f_peak
            c_ideal = 1.0 / ((2.0 * math.pi * f_peak) ** 2 * 0.6e-9)
            recs.append(
                f"在 {_format_freq_zh(f_peak)} 处检测到{'反谐振峰' if has_anti_res else '阻抗超标'} "
                f"|Z|={_format_ohm_zh(z_peak)}（超过目标限值 {_format_ohm_zh(target_z_ohm)}）。"
                f"{_build_pdn_cap_advice(c_ideal, has_anti_res=has_anti_res)}"
            )
        if pcb_l_nh > 2.0:
            recs.append(
                f"PCB 上游供电走线寄生电感达 {pcb_l_nh:.2f} nH（直流电阻 {pcb_r_ohm:.3f} Ω），"
                "会抬升中低频反谐振峰值与直流压降；建议加宽电源走线、改用电源平面层并增加多颗并联回流过孔。"
            )
    elif z_band_max > target_z_ohm * 1.2 or z_peak > target_z_ohm * 0.8:
        status = "WARN"
        recs.append(
            f"电源轨 {rail_clean} 阻抗峰值 {_format_ohm_zh(z_peak)}（@{_format_freq_zh(f_peak)}）接近目标限值 "
            f"{_format_ohm_zh(target_z_ohm)}，或高频末端上升较快；建议增加 10nF/100nF 小封装（0402）去耦电容提升高频裕量。"
        )
    else:
        status = "PASS"
        recs.append(
            f"电源轨 {rail_clean} 去耦网络配置合理，峰值阻抗 {_format_ohm_zh(z_peak)}（@{_format_freq_zh(f_peak)}）"
            f"低于目标限值 {_format_ohm_zh(target_z_ohm)}。"
        )

    freqs_list = [round(float(f), 2) for f in freqs]
    z_list = [round(float(z), 6) for z in z_mag]

    svg_chart = _render_pdn_svg(
        rail_clean, freqs_list, z_list, target_z_ohm, f_peak, z_peak, has_anti_res
    )

    pcb_note = (
        f"，含 PCB 寄生 R={pcb_r_ohm:.3f} Ω / L={pcb_l_nh:.2f} nH"
        if (pcb_r_ohm > 0 or pcb_l_nh > 0)
        else ""
    )
    summary = (
        f"电源轨 {rail_clean} 共提取 {len(caps)} 颗真实去耦电容（总容值 {total_c_uf:g} uF{pcb_note}），"
        f"{'最坏反谐振峰' if has_anti_res else '最大阻抗'}为 {_format_ohm_zh(z_peak)} @ {_format_freq_zh(f_peak)}，"
        f"目标限值 {_format_ohm_zh(target_z_ohm)}，判定：{status}。"
    )

    return PdnImpedanceResult(
        rail_net=rail_clean,
        target_z_ohm=target_z_ohm,
        f_start_hz=f_lo,
        f_stop_hz=f_hi,
        cap_count=len(caps),
        total_capacitance_uf=total_c_uf,
        capacitors=caps,
        pcb_r_ohm=pcb_r_ohm,
        pcb_l_nh=pcb_l_nh,
        pcb_c_pf=pcb_c_pf,
        frequencies_hz=freqs_list,
        impedance_ohm=z_list,
        z_min_ohm=round(z_min, 6),
        f_min_hz=round(f_min, 2),
        z_peak_ohm=round(z_peak, 6),
        f_peak_hz=round(f_peak, 2),
        has_anti_resonance=has_anti_res,
        status=status,
        svg_chart=svg_chart,
        summary=summary,
        recommendations=recs,
    )


def discover_power_rails(
    schematic: SchematicModel,
    *,
    max_rails: int = 6,
) -> list[str]:
    """扫描原理图网络，自动发现真实供电电源轨（优先具备去耦电容与负载的核心电源轨，自动排除地网与信号线）。"""
    if max_rails <= 0:
        return []

    # Map canonical net name by sanitized uppercase key
    canonical_names: dict[str, str] = {}
    is_power_map: dict[str, bool] = {}

    for net_name, net_obj in schematic.nets.items():
        clean = net_name.strip()
        if not clean or net_obj.is_ground or net_obj.spice_node == "0" or is_ground_net(clean):
            continue
        key = _sanitize_node_name(clean).upper()
        if key == "0":
            continue
        if key not in canonical_names:
            canonical_names[key] = clean
        is_power_map[key] = is_power_map.get(key, False) or bool(net_obj.is_power)

    # Also inspect pins in case schematic.nets is partially populated
    cap_counts: dict[str, int] = {}
    attached_comps: dict[str, set[str]] = {}

    for comp in schematic.components:
        des = comp.designator.strip()
        is_cap = _is_capacitor(comp)
        cap_f = _get_capacitance_f(comp) if is_cap else None

        pin_keys: list[tuple[str, str, bool]] = []
        for pin in comp.pins:
            if not pin.connected:
                continue
            raw_net = (pin.net_name or "").strip()
            if not raw_net:
                continue
            is_gnd = is_ground_net(raw_net) or pin.spice_node == "0"
            key = "0" if is_gnd else _sanitize_node_name(raw_net).upper()
            pin_keys.append((key, raw_net, is_gnd))
            if not is_gnd and key != "0":
                canonical_names.setdefault(key, raw_net)
                attached_comps.setdefault(key, set()).add(des)

        if is_cap and cap_f is not None and cap_f > 0 and len(pin_keys) >= 2:
            has_gnd = any(is_gnd for _, _, is_gnd in pin_keys)
            if has_gnd:
                for key, _, is_gnd in pin_keys:
                    if not is_gnd and key != "0":
                        cap_counts[key] = cap_counts.get(key, 0) + 1

    scored: list[tuple[int, int, int, int, int, str]] = []
    for key, name in canonical_names.items():
        if _GROUND_LIKE_NET_RE.search(name):
            continue
        if _AUTO_NET_RE.fullmatch(name) and not (is_power_map.get(key, False) and cap_counts.get(key, 0) > 0):
            continue
        if is_power_control_signal_name(name):
            continue

        is_pwr = is_power_map.get(key, False)
        is_core = bool(_CORE_RAIL_RE.search(name) or _is_explicit_power_rail_name(name))
        is_signal = bool(_NON_RAIL_SIGNAL_RE.search(name))
        caps_n = cap_counts.get(key, 0)
        loads_n = len(attached_comps.get(key, set()))

        if is_signal and not is_core:
            continue
        if not (is_pwr or is_core):
            continue
        if is_signal_net_by_topology(schematic, name):
            continue
        # Require real attached capacitors or loads (or explicit power net / power IC with >=1 component)
        if (
            caps_n == 0
            and loads_n < 2
            and not (is_pwr and loads_n >= 1)
            and not (loads_n >= 1 and has_power_ic_connection(schematic, name))
        ):
            continue

        scored.append(
            (
                1 if caps_n > 0 else 0,
                1 if is_core else 0,
                1 if is_pwr else 0,
                caps_n,
                loads_n,
                name,
            )
        )

    scored.sort(key=lambda row: (-row[0], -row[1], -row[2], -row[3], -row[4], row[5]))
    return [row[5] for row in scored[:max_rails]]


def analyze_multirail_pdn(
    schematic: SchematicModel,
    *,
    rails: list[str] | None = None,
    pcb_model: PcbParasiticModel | None = None,
    target_z_ohm: float = 0.5,
    max_rails: int = 6,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 1e8,
) -> MultiRailPdnResult:
    """对原理图自动发现（或指定）的多条核心电源轨执行真实 PDN 阻抗扫描，按最坏峰值阻抗降序排列并生成中文对比 SVG。"""
    if rails is None:
        target_rails = discover_power_rails(schematic, max_rails=max_rails)
    else:
        seen_keys: set[str] = set()
        target_rails = []
        for raw in rails:
            clean = (raw or "").strip()
            if not clean or is_ground_net(clean):
                continue
            key = _sanitize_node_name(clean).upper()
            if key == "0" or key in seen_keys:
                continue
            seen_keys.add(key)
            target_rails.append(clean)

    if not target_rails:
        empty_svg = _render_multirail_pdn_svg([], target_z_ohm)
        return MultiRailPdnResult(
            rails_scanned=[],
            target_z_ohm=target_z_ohm,
            results=[],
            status="WARN",
            svg_overlay_chart=empty_svg,
            summary="未在原理图中自动识别到具备去耦电容或负载的有效电源轨，请通过 --rail 参数显式指定目标网络。",
            recommendations=["请检查电源网络命名（如 3V3、5V、12V、VCC、VDD）或通过 --rail 手动指定待分析电源轨。"],
        )

    per_rail: list[PdnImpedanceResult] = [
        analyze_pdn_impedance(
            schematic,
            rail_name,
            pcb_model=pcb_model,
            target_z_ohm=target_z_ohm,
            f_start_hz=f_start_hz,
            f_stop_hz=f_stop_hz,
        )
        for rail_name in target_rails
    ]
    per_rail.sort(key=lambda r: (-r.z_peak_ohm, r.rail_net))

    fail_n = sum(1 for r in per_rail if r.status == "FAIL")
    warn_n = sum(1 for r in per_rail if r.status == "WARN")
    pass_n = sum(1 for r in per_rail if r.status == "PASS")

    worst = per_rail[0]
    overall: DomainStatus = "PASS"
    if fail_n > 0:
        overall = "FAIL"
    elif warn_n > 0:
        overall = "WARN"

    svg_overlay = _render_multirail_pdn_svg(per_rail, target_z_ohm)

    recs: list[str] = []
    for r in per_rail:
        if r.status in ("FAIL", "WARN") and r.recommendations:
            recs.append(f"[{r.rail_net}] {r.recommendations[0]}")
    if not recs:
        recs.append(
            f"全部 {len(per_rail)} 条电源轨峰值阻抗均低于目标限值 {_format_ohm_zh(target_z_ohm)}，多轨去耦网络设计良好。"
        )

    summary = (
        f"多轨 PDN 联合扫描共覆盖 {len(per_rail)} 条电源轨（目标限值 {_format_ohm_zh(target_z_ohm)}）："
        f"不达标 {fail_n} 条、告警 {warn_n} 条、通过 {pass_n} 条；"
        f"最坏电源轨为 {worst.rail_net}（峰值阻抗 {_format_ohm_zh(worst.z_peak_ohm)} @ {_format_freq_zh(worst.f_peak_hz)}），"
        f"综合判定：{overall}。"
    )

    return MultiRailPdnResult(
        rails_scanned=[r.rail_net for r in per_rail],
        target_z_ohm=target_z_ohm,
        results=per_rail,
        worst_rail=worst.rail_net,
        worst_z_peak_ohm=worst.z_peak_ohm,
        worst_f_peak_hz=worst.f_peak_hz,
        fail_count=fail_n,
        warn_count=warn_n,
        pass_count=pass_n,
        status=overall,
        svg_overlay_chart=svg_overlay,
        summary=summary,
        recommendations=recs,
    )

__all__ = [
    "_build_pdn_cap_advice",
    "_estimate_cap_package_and_esl",
    "_render_multirail_pdn_svg",
    "_render_pdn_svg",
    "analyze_multirail_pdn",
    "analyze_pdn_impedance",
    "discover_power_rails",
]
