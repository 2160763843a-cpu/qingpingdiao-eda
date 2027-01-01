"""工程版本对比与仿真回归分析引擎（Before vs After ECO Diff）。

对两版嘉立创EDA工程（`.eprj3` / `.epro2` / `.esch2`）执行 100% 真实解析与真实 `ngspice` 物理仿真：
1. 器件级 Diff：精确比对器件新增、删除、参数值（支持厚声 UNI-ROYAL / 国巨 Yageo MPN 智能解码）、封装、型号及引脚网络连接变化。
2. 网络与拓扑 Diff：精确比对网络新增、删除以及引脚成员增删。
3. PCB 伴随文件 Diff：比对走线数、过孔数与网络数变化。
4. 真实仿真回归对比：调用 `audit_board_project`、`analyze_multirail_pdn` 与 `analyze_loop_stability`，
   量化输出变更前后的风险数、AC 频响、DC 工作点、PDN 电源阻抗与环路相位裕度变化。
5. 离线中文 HTML 报告：零 CDN、深色工程主题，内嵌高亮变更器件的交互式 SVG 电路拓扑图。
"""
from __future__ import annotations

import html
import logging
import math
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

from qingpingdiao.analysis.audit.html_report import (
    _format_snapshot_display,
    _sanitize_snapshot_command,
)
from qingpingdiao.analysis.board_audit import (
    BoardAuditReport,
    _load_project_and_pcb,
    audit_board_project,
)
from qingpingdiao.analysis.multidomain import analyze_multirail_pdn
from qingpingdiao.analysis.stability import analyze_loop_stability
from qingpingdiao.analysis.topology_svg import render_subcircuit_topology_svg
from qingpingdiao.eda.epcb2_parser import PcbParasiticModel
from qingpingdiao.eda.eprj3_parser import parse_engineering_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel

DiffChangeType = Literal["added", "removed", "modified"]
DeltaDirection = Literal["improved", "regressed", "changed", "unchanged"]

_DESIGNATOR_SORT_RE = re.compile(r"^([A-Za-z_]+)(\d+)(.*)$")
_INTERNAL_SIM_NODE_SUFFIXES = ("_esr", "_dcr", "_pcb", "_src", "_load")

# Yageo resistors: RC0402FR-0710KL, RC0603JR-074K7L, RC0805FR-07100RL, RT0603FRE071K5L
_YAGEO_RES_RE = re.compile(
    r"^(?:RC|RT|AC|SR|RL|PT)(?:0201|0402|0603|0805|1206|1210|2010|2512)"
    r"[A-Z]{2}(?:-[0-9]{2}|[A-Z][0-9]{2})"
    r"([0-9]+(?:[RKM][0-9]*)?|[RKM][0-9]+)L?$",
    re.IGNORECASE,
)

# UNI-ROYAL (厚声) resistors: 0402WGF1002TCE, 0603WAF1001T5E, 0603WAF100JT5E, 0603WAF4R70T5E, 0603WAJ0103T5E
_UNIROYAL_RES_RE = re.compile(
    r"^(?:0201|0402|0603|0805|1206|1210|2010|2512)W[A-Z0-9]([A-Z])"
    r"([0-9R]{3,4}[JKL]?)T[A-Z0-9]{1,3}$",
    re.IGNORECASE,
)

# Yageo MLCC capacitors: CC0402KRX7R9BB104, CC0603JRNPO9BN101, CC0402CRNPO9BN4R7
_YAGEO_CAP_RE = re.compile(
    r"^CC(?:0201|0402|0603|0805|1206|1210)[A-Z0-9]{4,}?"
    r"([0-9]{3}|[0-9]+R[0-9]+)$",
    re.IGNORECASE,
)

# Samsung / Murata MLCC capacitors (bonus support)
_SAMSUNG_CAP_RE = re.compile(
    r"^CL(?:03|05|10|21|31|32)[A-Z]([0-9]{3}|[0-9]R[0-9])[A-Z0-9]+$",
    re.IGNORECASE,
)
_MURATA_CAP_RE = re.compile(
    r"^GRM[0-9]{3}[A-Z0-9]{4}([0-9]{3}|[0-9]R[0-9])[A-Z0-9]+$",
    re.IGNORECASE,
)


class ComponentDiffItem(BaseModel):
    """单个器件在两版工程之间的变更明细。"""

    designator: str
    change_type: DiffChangeType
    before_value: str | None = None
    after_value: str | None = None
    before_display_value: str | None = None
    after_display_value: str | None = None
    before_footprint: str | None = None
    after_footprint: str | None = None
    before_mpn: str | None = None
    after_mpn: str | None = None
    before_pins: dict[str, str] = Field(default_factory=dict)
    after_pins: dict[str, str] = Field(default_factory=dict)
    changed_fields: list[str] = Field(default_factory=list)
    summary_zh: str = ""


class NetDiffItem(BaseModel):
    """单个电气网络在两版工程之间的拓扑连线变更明细。"""

    net_name: str
    change_type: DiffChangeType
    before_members: list[str] = Field(default_factory=list)
    after_members: list[str] = Field(default_factory=list)
    added_members: list[str] = Field(default_factory=list)
    removed_members: list[str] = Field(default_factory=list)
    summary_zh: str = ""


class PcbDiffSummary(BaseModel):
    """伴随 PCB 文件的走线、过孔与网络数量变化摘要。"""

    has_before_pcb: bool = False
    has_after_pcb: bool = False
    before_pcb_file: str | None = None
    after_pcb_file: str | None = None
    before_track_count: int = 0
    after_track_count: int = 0
    track_delta: int = 0
    before_via_count: int = 0
    after_via_count: int = 0
    via_delta: int = 0
    before_net_count: int = 0
    after_net_count: int = 0
    net_delta: int = 0
    summary_zh: str = ""


class SimMetricDelta(BaseModel):
    """变更前后真实仿真或风险指标的量化对比项。"""

    category: str
    metric_key: str
    label_zh: str
    unit: str = ""
    before_value: float | None = None
    after_value: float | None = None
    delta: float | None = None
    delta_pct: float | None = None
    before_text: str = "—"
    after_text: str = "—"
    delta_text: str = "—"
    status: DeltaDirection = "unchanged"


class OfficialDrcStamp(BaseModel):
    """嘉立创EDA官方原生 DRC / 格式一致性校验印章（来自画布 API 或 lceda-pro CLI）。"""

    checked: bool = False
    status: Literal["PASS", "WARN", "FAIL", "SKIPPED"] = "SKIPPED"
    source: str = ""
    error_count: int = 0
    warn_count: int = 0
    summary_zh: str = ""


class ProjectDiffReport(BaseModel):
    """两版嘉立创EDA工程的完整差异与真实仿真回归报告。"""

    before_project_name: str
    after_project_name: str
    before_path: str
    after_path: str
    before_component_count: int = 0
    after_component_count: int = 0
    before_net_count: int = 0
    after_net_count: int = 0
    added_components: list[ComponentDiffItem] = Field(default_factory=list)
    removed_components: list[ComponentDiffItem] = Field(default_factory=list)
    modified_components: list[ComponentDiffItem] = Field(default_factory=list)
    added_nets: list[NetDiffItem] = Field(default_factory=list)
    removed_nets: list[NetDiffItem] = Field(default_factory=list)
    changed_nets: list[NetDiffItem] = Field(default_factory=list)
    pcb_diff: PcbDiffSummary | None = None
    sim_enabled: bool = True
    before_risk_counts: dict[str, int] = Field(default_factory=dict)
    after_risk_counts: dict[str, int] = Field(default_factory=dict)
    before_total_risks: int = 0
    after_total_risks: int = 0
    risk_delta: int = 0
    sim_deltas: list[SimMetricDelta] = Field(default_factory=list)
    svg_topology: str = ""
    official_drc: OfficialDrcStamp | None = None
    summary_zh: str = ""
    notes: list[str] = Field(default_factory=list)
    html_path: str | None = None
    json_path: str | None = None


def _designator_sort_key(designator: str) -> tuple[str, int, str]:
    m = _DESIGNATOR_SORT_RE.match(designator.strip())
    if m:
        return (m.group(1).upper(), int(m.group(2)), m.group(3).upper())
    return (designator.strip().upper(), 0, "")


def _format_ohm_readable(ohms: float) -> str:
    if not math.isfinite(ohms) or ohms < 0:
        return "—"
    if ohms == 0.0:
        return "0 Ω"
    if ohms >= 1e6:
        return f"{ohms / 1e6:.4g} MΩ"
    if ohms >= 1e3:
        return f"{ohms / 1e3:.4g} kΩ"
    return f"{ohms:.4g} Ω"


def _format_farad_readable(farads: float) -> str:
    if not math.isfinite(farads) or farads < 0:
        return "—"
    if farads == 0.0:
        return "0 F"
    if farads >= 1e-3:
        return f"{farads * 1e3:.4g} mF"
    if farads >= 1e-6:
        return f"{farads * 1e6:.4g} µF"
    if farads >= 1e-9:
        return f"{farads * 1e9:.4g} nF"
    return f"{farads * 1e12:.4g} pF"


def _format_freq_readable(freq_hz: float) -> str:
    if not math.isfinite(freq_hz) or freq_hz <= 0:
        return "—"
    if freq_hz >= 1e6:
        return f"{freq_hz / 1e6:.4g} MHz"
    if freq_hz >= 1e3:
        return f"{freq_hz / 1e3:.4g} kHz"
    return f"{freq_hz:.4g} Hz"


def _decode_rkm_ohm(code: str) -> float | None:
    s = code.strip().upper()
    if not s:
        return None
    if s in {"0R", "0R0", "0R00", "000", "0000"}:
        return 0.0
    for sep, mult in (("M", 1e6), ("K", 1e3), ("R", 1.0)):
        if sep in s:
            left, right = s.split(sep, 1)
            if not left and not right:
                return None
            num_str = f"{left or '0'}.{right}" if right else left
            try:
                return float(num_str) * mult
            except ValueError:
                return None
    try:
        return float(s)
    except ValueError:
        return None


def _decode_eia_pf_code(code: str) -> float | None:
    s = code.strip().upper()
    if "R" in s:
        left, right = s.split("R", 1)
        try:
            pf = float(f"{left or '0'}.{right or '0'}")
            return pf * 1e-12
        except ValueError:
            return None
    if len(s) == 3 and s.isdigit():
        sig = int(s[:2])
        exp = int(s[2])
        if exp <= 7:
            return sig * (10.0**exp) * 1e-12
    return None


def decode_mpn_value(mpn: str) -> tuple[float, str] | None:
    """解码常见国巨 (Yageo) / 厚声 (UNI-ROYAL) / 三星 / 村田无源器件 MPN 为可读阻容值。

    返回 ``(si_float, readable_str)``，无法识别时返回 ``None``。
    """
    token = (mpn or "").strip()
    if not token:
        return None

    # 1. Yageo thick/thin-film resistors: RC0603FR-0710KL, RC0402JR-074K7L
    m_yag_r = _YAGEO_RES_RE.fullmatch(token)
    if m_yag_r:
        ohms = _decode_rkm_ohm(m_yag_r.group(1))
        if ohms is not None:
            return ohms, _format_ohm_readable(ohms)

    # 2. UNI-ROYAL (厚声) resistors: 0603WAF1002T5E, 0603WAF100JT5E, 0603WAJ0103T5E, 0603WAF4R70T5E
    m_uni_r = _UNIROYAL_RES_RE.fullmatch(token)
    if m_uni_r:
        tol_code = m_uni_r.group(1).upper()
        val_code = m_uni_r.group(2).upper()
        if "R" in val_code:
            ohms = _decode_rkm_ohm(val_code)
            if ohms is not None:
                return ohms, _format_ohm_readable(ohms)
        elif len(val_code) == 4 and val_code[:3].isdigit() and val_code[3] in {"J", "K", "L"}:
            sig = int(val_code[:3])
            mult = {"J": 1e-1, "K": 1e-2, "L": 1e-3}[val_code[3]]
            ohms = sig * mult
            return ohms, _format_ohm_readable(ohms)
        elif len(val_code) == 4 and val_code.isdigit():
            if val_code == "0000":
                return 0.0, "0 Ω"
            if tol_code in {"J", "K"} and val_code.startswith("0"):
                # 5%/10% series uses '0' + 3-digit EIA (e.g. 0103 -> 10k, 0472 -> 4.7k)
                sig = int(val_code[1:3])
                exp = int(val_code[3])
            else:
                # 1% / 0.5% / 0.1% series uses 4-digit EIA (e.g. 1002 -> 10k, 4700 -> 470)
                sig = int(val_code[:3])
                exp = int(val_code[3])
            if exp <= 7:
                ohms = sig * (10.0**exp)
                return ohms, _format_ohm_readable(ohms)

    # 3. Yageo / Samsung / Murata MLCC capacitors
    for cap_re in (_YAGEO_CAP_RE, _SAMSUNG_CAP_RE, _MURATA_CAP_RE):
        m_cap = cap_re.fullmatch(token)
        if m_cap:
            farads = _decode_eia_pf_code(m_cap.group(1))
            if farads is not None:
                return farads, _format_farad_readable(farads)

    return None


def _readable_component_value(comp: SchematicComponent) -> str:
    """生成可读器件参数字符串，自动解码国巨/厚声等 MPN 编码。"""
    raw_val = (comp.value or "").strip()
    mpn = (comp.manufacturer_part or "").strip()

    # If raw_val itself is an MPN, decode it directly
    decoded_val = decode_mpn_value(raw_val)
    if decoded_val is not None:
        return f"{decoded_val[1]}（{raw_val}）"

    # If raw_val is present and parses as a normal engineering value, keep it clean
    if raw_val:
        try:
            num = parse_engineering_value(raw_val)
            des_up = comp.designator.strip().upper()
            if des_up.startswith("R") and not des_up.startswith(("RP", "RN", "RLY", "REG")):
                return _format_ohm_readable(num)
            if des_up.startswith("C") and not des_up.startswith(("CN", "CON", "CONN")):
                return _format_farad_readable(num)
        except (ValueError, TypeError):
            pass
        return raw_val

    # Fallback: decode manufacturer_part when value is blank
    decoded_mpn = decode_mpn_value(mpn)
    if decoded_mpn is not None:
        return f"{decoded_mpn[1]}（{mpn}）"
    return mpn or "—"


def _pin_map(comp: SchematicComponent) -> dict[str, str]:
    return {
        str(p.pin_number).strip(): str(p.net_name).strip()
        for p in sorted(comp.pins, key=lambda x: (0, int(x.pin_number), x.pin_number) if x.pin_number.isdigit() else (1, 0, x.pin_number))
    }


def _values_equivalent(before_comp: SchematicComponent, after_comp: SchematicComponent) -> bool:
    b_raw = (before_comp.value or "").strip()
    a_raw = (after_comp.value or "").strip()
    if b_raw == a_raw:
        return True
    try:
        b_num = parse_engineering_value(b_raw) if b_raw else None
    except (ValueError, TypeError):
        dec_b = decode_mpn_value(b_raw)
        b_num = dec_b[0] if dec_b is not None else None
    try:
        a_num = parse_engineering_value(a_raw) if a_raw else None
    except (ValueError, TypeError):
        dec_a = decode_mpn_value(a_raw)
        a_num = dec_a[0] if dec_a is not None else None

    if b_num is not None and a_num is not None:
        return math.isclose(b_num, a_num, rel_tol=1e-6, abs_tol=1e-15)
    return b_raw.upper() == a_raw.upper()


def _diff_components(
    before_sch: SchematicModel,
    after_sch: SchematicModel,
) -> tuple[list[ComponentDiffItem], list[ComponentDiffItem], list[ComponentDiffItem]]:
    before_map = {c.designator.strip(): c for c in before_sch.components if c.designator.strip()}
    after_map = {c.designator.strip(): c for c in after_sch.components if c.designator.strip()}

    added: list[ComponentDiffItem] = []
    removed: list[ComponentDiffItem] = []
    modified: list[ComponentDiffItem] = []

    all_des = sorted(set(before_map) | set(after_map), key=_designator_sort_key)
    for des in all_des:
        b_comp = before_map.get(des)
        a_comp = after_map.get(des)

        if b_comp is None and a_comp is not None:
            a_disp = _readable_component_value(a_comp)
            added.append(
                ComponentDiffItem(
                    designator=des,
                    change_type="added",
                    after_value=a_comp.value,
                    after_display_value=a_disp,
                    after_footprint=a_comp.footprint,
                    after_mpn=a_comp.manufacturer_part,
                    after_pins=_pin_map(a_comp),
                    changed_fields=["added"],
                    summary_zh=f"新增器件 {des}（参数：{a_disp}，封装：{a_comp.footprint or '—'}）",
                )
            )
            continue

        if a_comp is None and b_comp is not None:
            b_disp = _readable_component_value(b_comp)
            removed.append(
                ComponentDiffItem(
                    designator=des,
                    change_type="removed",
                    before_value=b_comp.value,
                    before_display_value=b_disp,
                    before_footprint=b_comp.footprint,
                    before_mpn=b_comp.manufacturer_part,
                    before_pins=_pin_map(b_comp),
                    changed_fields=["removed"],
                    summary_zh=f"删除器件 {des}（原参数：{b_disp}，封装：{b_comp.footprint or '—'}）",
                )
            )
            continue

        assert b_comp is not None and a_comp is not None
        changed_fields: list[str] = []
        notes_parts: list[str] = []

        b_disp = _readable_component_value(b_comp)
        a_disp = _readable_component_value(a_comp)

        if not _values_equivalent(b_comp, a_comp):
            changed_fields.append("value")
            notes_parts.append(f"参数：{b_disp} → {a_disp}")

        b_fp = (b_comp.footprint or "").strip()
        a_fp = (a_comp.footprint or "").strip()
        if b_fp != a_fp:
            changed_fields.append("footprint")
            notes_parts.append(f"封装：{b_fp or '—'} → {a_fp or '—'}")

        b_mpn = (b_comp.manufacturer_part or "").strip()
        a_mpn = (a_comp.manufacturer_part or "").strip()
        if b_mpn != a_mpn:
            changed_fields.append("manufacturer_part")
            notes_parts.append(f"厂商型号：{b_mpn or '—'} → {a_mpn or '—'}")

        b_pins = _pin_map(b_comp)
        a_pins = _pin_map(a_comp)
        if b_pins != a_pins:
            changed_fields.append("pins")
            pin_diffs: list[str] = []
            for pnum in sorted(set(b_pins) | set(a_pins)):
                bn = b_pins.get(pnum, "未连接")
                an = a_pins.get(pnum, "未连接")
                if bn != an:
                    pin_diffs.append(f"Pin{pnum}({bn}→{an})")
            notes_parts.append("引脚连线：" + "、".join(pin_diffs))

        if changed_fields:
            modified.append(
                ComponentDiffItem(
                    designator=des,
                    change_type="modified",
                    before_value=b_comp.value,
                    after_value=a_comp.value,
                    before_display_value=b_disp,
                    after_display_value=a_disp,
                    before_footprint=b_fp,
                    after_footprint=a_fp,
                    before_mpn=b_mpn,
                    after_mpn=a_mpn,
                    before_pins=b_pins,
                    after_pins=a_pins,
                    changed_fields=changed_fields,
                    summary_zh="；".join(notes_parts),
                )
            )

    return added, removed, modified


def _diff_nets(
    before_sch: SchematicModel,
    after_sch: SchematicModel,
) -> tuple[list[NetDiffItem], list[NetDiffItem], list[NetDiffItem]]:
    before_nets = {k: sorted(set(v.members)) for k, v in before_sch.nets.items()}
    after_nets = {k: sorted(set(v.members)) for k, v in after_sch.nets.items()}

    added: list[NetDiffItem] = []
    removed: list[NetDiffItem] = []
    changed: list[NetDiffItem] = []

    for net_name in sorted(set(before_nets) | set(after_nets)):
        b_mem = before_nets.get(net_name)
        a_mem = after_nets.get(net_name)

        if b_mem is None and a_mem is not None:
            added.append(
                NetDiffItem(
                    net_name=net_name,
                    change_type="added",
                    after_members=a_mem,
                    added_members=a_mem,
                    summary_zh=f"新增网络 {net_name}（连接 {len(a_mem)} 个引脚）",
                )
            )
            continue

        if a_mem is None and b_mem is not None:
            removed.append(
                NetDiffItem(
                    net_name=net_name,
                    change_type="removed",
                    before_members=b_mem,
                    removed_members=b_mem,
                    summary_zh=f"删除网络 {net_name}（原连接 {len(b_mem)} 个引脚）",
                )
            )
            continue

        assert b_mem is not None and a_mem is not None
        b_set, a_set = set(b_mem), set(a_mem)
        if b_set != a_set:
            add_m = sorted(a_set - b_set)
            rem_m = sorted(b_set - a_set)
            parts: list[str] = []
            if add_m:
                parts.append(f"新增引脚：{', '.join(add_m)}")
            if rem_m:
                parts.append(f"移除引脚：{', '.join(rem_m)}")
            changed.append(
                NetDiffItem(
                    net_name=net_name,
                    change_type="modified",
                    before_members=b_mem,
                    after_members=a_mem,
                    added_members=add_m,
                    removed_members=rem_m,
                    summary_zh="；".join(parts),
                )
            )

    return added, removed, changed


def _diff_pcb(
    before_pcb: PcbParasiticModel | None,
    before_file: str | None,
    after_pcb: PcbParasiticModel | None,
    after_file: str | None,
) -> PcbDiffSummary | None:
    if before_pcb is None and after_pcb is None:
        return None
    b_tracks = before_pcb.track_count if before_pcb is not None else 0
    a_tracks = after_pcb.track_count if after_pcb is not None else 0
    b_vias = before_pcb.via_count if before_pcb is not None else 0
    a_vias = after_pcb.via_count if after_pcb is not None else 0
    b_nets = len(before_pcb.nets) if before_pcb is not None else 0
    a_nets = len(after_pcb.nets) if after_pcb is not None else 0

    t_delta = a_tracks - b_tracks
    v_delta = a_vias - b_vias
    n_delta = a_nets - b_nets
    summary = (
        f"走线 {b_tracks} → {a_tracks}（{t_delta:+d}），"
        f"过孔 {b_vias} → {a_vias}（{v_delta:+d}），"
        f"PCB 网络 {b_nets} → {a_nets}（{n_delta:+d}）"
    )
    return PcbDiffSummary(
        has_before_pcb=before_pcb is not None,
        has_after_pcb=after_pcb is not None,
        before_pcb_file=before_file,
        after_pcb_file=after_file,
        before_track_count=b_tracks,
        after_track_count=a_tracks,
        track_delta=t_delta,
        before_via_count=b_vias,
        after_via_count=a_vias,
        via_delta=v_delta,
        before_net_count=b_nets,
        after_net_count=a_nets,
        net_delta=n_delta,
        summary_zh=summary,
    )


def _actionable_risk_count(risk_counts: dict[str, int]) -> int:
    return sum(risk_counts.get(k, 0) for k in ("CRITICAL", "HIGH", "MEDIUM", "WARN"))


def _make_delta(
    category: str,
    metric_key: str,
    label_zh: str,
    before_val: float | None,
    after_val: float | None,
    *,
    unit: str = "",
    lower_is_better: bool | None = None,
    is_int: bool = False,
    fmt_kind: Literal["default", "freq", "ohm"] = "default",
) -> SimMetricDelta:
    def _clean(v: float | None) -> float | None:
        if v is None or not math.isfinite(v):
            return None
        return float(v)

    bv = _clean(before_val)
    av = _clean(after_val)

    def _fmt(v: float | None) -> str:
        if v is None:
            return "—"
        if fmt_kind == "freq":
            return _format_freq_readable(v)
        if fmt_kind == "ohm":
            return _format_ohm_readable(v)
        if is_int:
            return f"{round(v)}{(' ' + unit) if unit else ''}"
        return f"{v:.4g}{(' ' + unit) if unit else ''}"

    delta: float | None = None
    delta_pct: float | None = None
    delta_text = "—"
    status: DeltaDirection = "unchanged"

    if bv is not None and av is not None:
        delta = av - bv
        if abs(bv) > 1e-12:
            delta_pct = (delta / abs(bv)) * 100.0

        tol = 1e-6 if not is_int else 0.5
        if abs(delta) < tol:
            status = "unchanged"
            delta_text = "无变化"
        else:
            if fmt_kind == "freq":
                sign = "+" if delta > 0 else "-"
                delta_text = f"{sign}{_format_freq_readable(abs(delta))}"
            elif fmt_kind == "ohm":
                sign = "+" if delta > 0 else "-"
                delta_text = f"{sign}{_format_ohm_readable(abs(delta))}"
            elif is_int:
                delta_text = f"{round(delta):+d}{(' ' + unit) if unit else ''}"
            else:
                delta_text = f"{delta:+.4g}{(' ' + unit) if unit else ''}"

            if delta_pct is not None and math.isfinite(delta_pct):
                delta_text = f"{delta_text}（{delta_pct:+.1f}%）"

            if lower_is_better is True:
                status = "improved" if delta < 0 else "regressed"
            elif lower_is_better is False:
                status = "improved" if delta > 0 else "regressed"
            else:
                status = "changed"
    elif bv is None and av is not None:
        status = "changed"
        delta_text = "新增指标"
    elif bv is not None and av is None:
        status = "changed"
        delta_text = "指标消失"

    return SimMetricDelta(
        category=category,
        metric_key=metric_key,
        label_zh=label_zh,
        unit=unit,
        before_value=round(bv, 6) if bv is not None else None,
        after_value=round(av, 6) if av is not None else None,
        delta=round(delta, 6) if delta is not None else None,
        delta_pct=round(delta_pct, 2) if (delta_pct is not None and math.isfinite(delta_pct)) else None,
        before_text=_fmt(bv),
        after_text=_fmt(av),
        delta_text=delta_text,
        status=status,
    )


def _extract_audit_deltas(
    before_audit: BoardAuditReport,
    after_audit: BoardAuditReport,
) -> list[SimMetricDelta]:
    deltas: list[SimMetricDelta] = []

    b_act = _actionable_risk_count(before_audit.risk_counts)
    a_act = _actionable_risk_count(after_audit.risk_counts)
    deltas.append(
        _make_delta(
            "整板风险",
            "actionable_risks",
            "电气与 ERC 风险总数（致命/高危/中危/告警）",
            float(b_act),
            float(a_act),
            unit="项",
            lower_is_better=True,
            is_int=True,
        )
    )

    b_ch = before_audit.risk_counts.get("CRITICAL", 0) + before_audit.risk_counts.get("HIGH", 0)
    a_ch = after_audit.risk_counts.get("CRITICAL", 0) + after_audit.risk_counts.get("HIGH", 0)
    deltas.append(
        _make_delta(
            "整板风险",
            "critical_high_risks",
            "致命 + 高危风险数",
            float(b_ch),
            float(a_ch),
            unit="项",
            lower_is_better=True,
            is_int=True,
        )
    )

    # Match modules between before and after by category + overlapping seeds or module_id
    used_after_idx: set[int] = set()
    for b_mod in before_audit.modules:
        b_seeds = set(b_mod.module.seed_designators)
        best_idx: int | None = None
        best_score = -1
        for idx, a_mod in enumerate(after_audit.modules):
            if idx in used_after_idx:
                continue
            if a_mod.module.category != b_mod.module.category:
                continue
            overlap = len(b_seeds & set(a_mod.module.seed_designators))
            score = overlap * 10 + (1 if a_mod.module.module_id == b_mod.module.module_id else 0)
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx is None:
            continue
        used_after_idx.add(best_idx)
        a_mod = after_audit.modules[best_idx]
        mod_label = b_mod.module.name

        # AC metrics: cutoff_hz, peaking_db
        b_fc = b_mod.ac_metrics.get("cutoff_hz")
        a_fc = a_mod.ac_metrics.get("cutoff_hz")
        if b_fc is not None or a_fc is not None:
            deltas.append(
                _make_delta(
                    "AC 频响",
                    f"{b_mod.module.module_id}:cutoff_hz",
                    f"{mod_label} · -3dB 截止频率 fc",
                    b_fc,
                    a_fc,
                    unit="Hz",
                    lower_is_better=None,
                    fmt_kind="freq",
                )
            )

        b_pk = b_mod.ac_metrics.get("peaking_db")
        a_pk = a_mod.ac_metrics.get("peaking_db")
        if b_pk is not None or a_pk is not None:
            deltas.append(
                _make_delta(
                    "AC 频响",
                    f"{b_mod.module.module_id}:peaking_db",
                    f"{mod_label} · 通带增益尖峰",
                    b_pk,
                    a_pk,
                    unit="dB",
                    lower_is_better=True,
                )
            )

        # Key DC operating point voltages (filter out internal _esr/_dcr/_pcb nodes)
        common_nodes = [
            n
            for n in sorted(set(b_mod.dc_voltages) & set(a_mod.dc_voltages))
            if not n.lower().endswith(_INTERNAL_SIM_NODE_SUFFIXES)
        ]
        # Prefer nodes that changed or look like outputs/midpoints, cap at 4 per module
        prioritized = sorted(
            common_nodes,
            key=lambda n: (
                0 if abs(a_mod.dc_voltages[n] - b_mod.dc_voltages[n]) > 1e-3 else 1,
                0 if any(tok in n.lower() for tok in ("vout", "out", "adc", "fb", "sense", "nfilt")) else 1,
                n,
            ),
        )[:4]
        for node in prioritized:
            deltas.append(
                _make_delta(
                    "DC 工作点",
                    f"{b_mod.module.module_id}:dc:{node}",
                    f"{mod_label} · 直流节点 V({node.upper()})",
                    b_mod.dc_voltages[node],
                    a_mod.dc_voltages[node],
                    unit="V",
                    lower_is_better=None,
                )
            )

    return deltas


def _count_drc_violations(raw_drc: Any) -> tuple[int, int]:
    """Count (fatal/error, warn) violations from ``eda.sch_Drc.check`` output."""
    if isinstance(raw_drc, bool):
        return (0, 0) if raw_drc else (1, 0)
    if isinstance(raw_drc, dict):
        if "error_count" in raw_drc or "warn_count" in raw_drc:
            return int(raw_drc.get("error_count", 0)), int(raw_drc.get("warn_count", 0))
        items = raw_drc.get("violations") or raw_drc.get("errors") or raw_drc.get("value")
        if isinstance(items, (list, bool)):
            return _count_drc_violations(items)
        return (0, 0)
    if isinstance(raw_drc, list):
        err_n = 0
        warn_n = 0
        for entry in raw_drc:
            if isinstance(entry, dict):
                sev = str(entry.get("type") or entry.get("errorType") or entry.get("severity") or "").lower()
                children = entry.get("children") or entry.get("items")
                if isinstance(children, list) and children:
                    ce, cw = _count_drc_violations(children)
                    err_n += ce
                    warn_n += cw
                elif sev in {"fatalerror", "fatal", "error"}:
                    err_n += 1
                else:
                    warn_n += 1
            elif isinstance(entry, list):
                ce, cw = _count_drc_violations(entry)
                err_n += ce
                warn_n += cw
        return err_n, warn_n
    return (0, 0)


def verify_project_with_official_cli(after_path: Path) -> OfficialDrcStamp:
    """Best-effort native verification via local JLCEDA Pro CLI (``lceda-pro``).

    Never fabricates a PASS when ``lceda-pro`` is absent or its desktop bridge is offline.
    """
    from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
    from qingpingdiao.eda.detector import detect_eda_cli

    install = detect_eda_cli()
    if install is None or install.executable is None:
        return OfficialDrcStamp(
            checked=False,
            status="SKIPPED",
            source="嘉立创EDA官方 CLI (lceda-pro)",
            summary_zh="本机未检测到嘉立创EDA专业版 CLI (lceda-pro)，已跳过官方原生 DRC 复验。",
        )

    client = EdaCliClient(install.executable)
    try:
        doc = client.doctor()
        if isinstance(doc, dict) and doc.get("connected"):
            with client.session_context(project_path=after_path, headless=True) as sid:
                raw_drc = client.run_sch_drc(sid)
            err_n, warn_n = _count_drc_violations(raw_drc)
            status: Literal["PASS", "WARN", "FAIL"] = (
                "FAIL" if err_n > 0 else ("WARN" if warn_n > 0 else "PASS")
            )
            verdict = "通过" if err_n == 0 else f"检出 {err_n} 项错误"
            return OfficialDrcStamp(
                checked=True,
                status=status,
                source="嘉立创EDA官方 CLI (eda.sch_Drc.check)",
                error_count=err_n,
                warn_count=warn_n,
                summary_zh=f"嘉立创EDA官方 CLI 原生原理图 DRC 复验{verdict}（错误 {err_n} 项，告警 {warn_n} 项）。",
            )
    except (EdaCliError, OSError, RuntimeError):
        pass

    validate_target: Path | None = None
    if after_path.is_file() and after_path.suffix.lower() in {".esch2", ".epcb2"}:
        validate_target = after_path
    elif after_path.is_file() and after_path.suffix.lower() == ".eprj3":
        sheets = sorted(after_path.parent.rglob("*.esch2"))
        validate_target = sheets[0] if sheets else after_path
    elif after_path.is_dir():
        sheets = sorted(after_path.rglob("*.esch2"))
        validate_target = sheets[0] if sheets else None

    if validate_target is not None:
        try:
            val_res = client.format_validate(validate_target)
            valid_ok = bool(val_res.get("valid", True)) and val_res.get("ok") is not False
            return OfficialDrcStamp(
                checked=True,
                status="PASS" if valid_ok else "FAIL",
                source="嘉立创EDA官方 CLI (lceda-pro format validate)",
                error_count=0 if valid_ok else 1,
                warn_count=0,
                summary_zh=(
                    f"嘉立创EDA官方 CLI 原生文件格式校验通过（{validate_target.name}）。"
                    if valid_ok
                    else f"嘉立创EDA官方 CLI 原生文件格式校验未通过（{validate_target.name}）。"
                ),
            )
        except (EdaCliError, OSError, RuntimeError) as exc:
            return OfficialDrcStamp(
                checked=False,
                status="SKIPPED",
                source="嘉立创EDA官方 CLI (lceda-pro)",
                summary_zh=f"嘉立创EDA官方 CLI 未处于连接状态，已跳过在线 DRC（{exc}）。",
            )

    return OfficialDrcStamp(
        checked=False,
        status="SKIPPED",
        source="嘉立创EDA官方 CLI (lceda-pro)",
        summary_zh="嘉立创EDA桌面端桥接未启动，单文件 .epro2 在线 DRC 已跳过（可通过插件画布一键改参自动触发原生 DRC）。",
    )


def _render_diff_topology_svg(
    after_sch: SchematicModel,
    modified_components: list[ComponentDiffItem],
    added_components: list[ComponentDiffItem],
    changed_nets: list[NetDiffItem],
) -> str:
    """渲染高亮变更器件的内嵌交互式 SVG 拓扑图。"""
    eco_updates: dict[str, str] = {}
    for item in modified_components:
        if "value" in item.changed_fields:
            b_val = item.before_display_value or item.before_value or "?"
            a_val = item.after_display_value or item.after_value or "?"
            eco_updates[item.designator] = f"{b_val} -> {a_val}"
        else:
            eco_updates[item.designator] = "属性/连线变更"
    for item in added_components:
        a_val = item.after_display_value or item.after_value or "新增"
        eco_updates[item.designator] = f"新增 -> {a_val}"

    target_nodes = [n.net_name for n in changed_nets[:6]]
    try:
        return render_subcircuit_topology_svg(
            after_sch,
            eco_updates=eco_updates or None,
            target_nodes=target_nodes or None,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("改版对比拓扑 SVG 渲染失败，已降级跳过: %s", exc)
        return ""


def render_project_diff_html(report: ProjectDiffReport) -> str:
    """渲染自包含离线中文工程版本对比 HTML 报告（零 CDN，深色工程主题）。"""
    esc = html.escape

    change_badges = {
        "added": ("新增", "#16a34a", "#dcfce7"),
        "removed": ("删除", "#dc2626", "#fee2e2"),
        "modified": ("修改", "#d97706", "#fef3c7"),
    }
    trend_badges = {
        "improved": ("改善", "#16a34a", "#dcfce7"),
        "regressed": ("退化", "#dc2626", "#fee2e2"),
        "changed": ("变化", "#2563eb", "#dbeafe"),
        "unchanged": ("持平", "#475569", "#e2e8f0"),
    }

    def _pill(text: str, fg: str, bg: str) -> str:
        return (
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            f'font-size:12px;font-weight:700;white-space:nowrap;color:{fg};background:{bg};">'
            f"{esc(text)}</span>"
        )

    # 1. Simulation metric delta rows
    sim_rows: list[str] = []
    if report.sim_deltas:
        for d in report.sim_deltas:
            lbl, fg, bg = trend_badges.get(d.status, ("变化", "#475569", "#e2e8f0"))
            sim_rows.append(
                "<tr>"
                f"<td><span class='cat-tag'>{esc(d.category)}</span></td>"
                f"<td><strong>{esc(d.label_zh)}</strong></td>"
                f"<td><code>{esc(d.before_text)}</code></td>"
                f"<td><code>{esc(d.after_text)}</code></td>"
                f"<td><strong>{esc(d.delta_text)}</strong></td>"
                f"<td>{_pill(lbl, fg, bg)}</td>"
                "</tr>"
            )
    else:
        msg = (
            "本次对比未开启仿真回归（已跳过 ngspice 仿真）。"
            if not report.sim_enabled
            else "两版工程中未提取到可对比的仿真指标。"
        )
        sim_rows.append(f"<tr><td colspan='6' class='muted'>{esc(msg)}</td></tr>")

    # 2. Component diff rows
    comp_items = [*report.modified_components, *report.added_components, *report.removed_components]
    comp_rows: list[str] = []
    if comp_items:
        for item in comp_items:
            lbl, fg, bg = change_badges.get(item.change_type, ("变更", "#475569", "#e2e8f0"))
            b_val = item.before_display_value or item.before_value or "—"
            a_val = item.after_display_value or item.after_value or "—"
            fp_mpn_parts: list[str] = []
            if (item.before_footprint or "") != (item.after_footprint or ""):
                fp_mpn_parts.append(f"封装：{item.before_footprint or '—'} → {item.after_footprint or '—'}")
            elif item.after_footprint or item.before_footprint:
                fp_mpn_parts.append(f"封装：{item.after_footprint or item.before_footprint}")
            if (item.before_mpn or "") != (item.after_mpn or ""):
                fp_mpn_parts.append(f"型号：{item.before_mpn or '—'} → {item.after_mpn or '—'}")
            elif item.after_mpn or item.before_mpn:
                fp_mpn_parts.append(f"型号：{item.after_mpn or item.before_mpn}")
            fp_mpn_str = "；".join(fp_mpn_parts) if fp_mpn_parts else "—"
            comp_rows.append(
                "<tr>"
                f"<td><strong><code>{esc(item.designator)}</code></strong></td>"
                f"<td>{_pill(lbl, fg, bg)}</td>"
                f"<td>{esc(b_val)}</td>"
                f"<td><strong>{esc(a_val)}</strong></td>"
                f"<td class='sub-cell'>{esc(fp_mpn_str)}</td>"
                f"<td>{esc(item.summary_zh or '—')}</td>"
                "</tr>"
            )
    else:
        comp_rows.append("<tr><td colspan='6' class='muted'>两版工程的器件清单与参数完全一致，无器件变更。</td></tr>")

    # 3. Net / topology diff rows
    net_items = [*report.changed_nets, *report.added_nets, *report.removed_nets]
    net_rows: list[str] = []
    if net_items:
        for net_item in net_items:
            lbl, fg, bg = change_badges.get(net_item.change_type, ("变更", "#475569", "#e2e8f0"))
            add_str = ", ".join(net_item.added_members) if net_item.added_members else "—"
            rem_str = ", ".join(net_item.removed_members) if net_item.removed_members else "—"
            net_rows.append(
                "<tr>"
                f"<td><strong><code>{esc(net_item.net_name)}</code></strong></td>"
                f"<td>{_pill(lbl, fg, bg)}</td>"
                f"<td><code>{esc(add_str)}</code></td>"
                f"<td><code>{esc(rem_str)}</code></td>"
                f"<td>{esc(net_item.summary_zh or '—')}</td>"
                "</tr>"
            )
    else:
        net_rows.append("<tr><td colspan='5' class='muted'>两版工程的电气网络与引脚拓扑连线完全一致，无网络变更。</td></tr>")

    # 4. PCB diff KPI & optional section
    if report.pcb_diff is not None:
        pcb_kpi_val = f"{report.pcb_diff.track_delta:+d} / {report.pcb_diff.via_delta:+d}"
        pcb_kpi_sub = "PCB 走线 / 过孔变化"
        pcb_section = f"""
  <h2>4. PCB 布局变更统计</h2>
  <table>
    <thead>
      <tr>
        <th>统计项</th>
        <th>变更前</th>
        <th>变更后</th>
        <th>变化量</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td>走线数量</td>
        <td><code>{report.pcb_diff.before_track_count}</code></td>
        <td><code>{report.pcb_diff.after_track_count}</code></td>
        <td><strong>{report.pcb_diff.track_delta:+d}</strong></td>
      </tr>
      <tr>
        <td>过孔数量</td>
        <td><code>{report.pcb_diff.before_via_count}</code></td>
        <td><code>{report.pcb_diff.after_via_count}</code></td>
        <td><strong>{report.pcb_diff.via_delta:+d}</strong></td>
      </tr>
      <tr>
        <td>PCB 网络数量</td>
        <td><code>{report.pcb_diff.before_net_count}</code></td>
        <td><code>{report.pcb_diff.after_net_count}</code></td>
        <td><strong>{report.pcb_diff.net_delta:+d}</strong></td>
      </tr>
    </tbody>
  </table>
"""
        topo_sec_num = "5"
    else:
        pcb_kpi_val = "无伴随 PCB"
        pcb_kpi_sub = "PCB 布局变更"
        pcb_section = ""
        topo_sec_num = "4"

    risk_color = "#4ade80" if report.risk_delta < 0 else ("#f87171" if report.risk_delta > 0 else "#f8fafc")
    risk_kpi_val = (
        f"{report.before_total_risks} → {report.after_total_risks}（{report.risk_delta:+d}）"
        if report.sim_enabled
        else "未仿真"
    )

    svg_block = (
        f'<div class="svg-box">{report.svg_topology}</div>'
        if report.svg_topology
        else '<div class="card"><p class="muted">当前工程未能生成交互式电路拓扑图。</p></div>'
    )

    notes_html = ""
    if report.notes:
        items_li = "".join(f"<li>{esc(_sanitize_snapshot_command(n))}</li>" for n in report.notes)
        notes_html = f'<div class="note-box"><strong>分析附注：</strong><ul>{items_li}</ul></div>'

    drc_banner_html = ""
    if report.official_drc is not None:
        drc = report.official_drc
        drc_palette = {
            "PASS": ("#064e3b", "#10b981", "#a7f3d0", "官方 DRC 校验通过 PASS"),
            "WARN": ("#064e3b", "#34d399", "#d1fae5", "官方 DRC 零错误通过（含非致命告警）"),
            "FAIL": ("#7f1d1d", "#ef4444", "#fecaca", "官方 DRC 检出错误 FAIL"),
            "SKIPPED": ("#1e293b", "#64748b", "#cbd5e1", "官方 CLI 未连接（离线跳过）"),
        }
        d_bg, d_bdr, d_fg, d_tag = drc_palette.get(
            drc.status, ("#1e293b", "#64748b", "#cbd5e1", drc.status)
        )
        drc_banner_html = (
            f'<div style="background:{d_bg};border:1px solid {d_bdr};border-radius:10px;'
            f'padding:11px 16px;margin-bottom:18px;display:flex;align-items:center;'
            f'justify-content:space-between;flex-wrap:wrap;gap:10px;color:{d_fg};font-size:13px;">'
            f'<div><strong>🏅 {esc(drc.source or "嘉立创EDA官方原生校验")}：</strong>{esc(drc.summary_zh)}</div>'
            f'<span style="padding:3px 10px;border-radius:999px;border:1px solid {d_bdr};'
            f'font-weight:700;font-size:12px;white-space:nowrap;">{esc(d_tag)}</span>'
            f"</div>"
        )

    b_is_snap, _b_title, b_friendly = _format_snapshot_display(
        report.before_project_name, report.before_path, diff_slot="before"
    )
    a_is_snap, _a_title, a_friendly = _format_snapshot_display(
        report.after_project_name, report.after_path, diff_slot="after"
    )
    if b_is_snap:
        before_header_html = f"变更前工程：<strong>{esc(b_friendly)}</strong>"
    else:
        before_header_html = (
            f"变更前工程：<strong>{esc(report.before_project_name)}</strong>"
            f"（<code>{esc(report.before_path)}</code>）"
        )
    if a_is_snap:
        after_header_html = f"变更后工程：<strong>{esc(a_friendly)}</strong>"
    else:
        after_header_html = (
            f"变更后工程：<strong>{esc(report.after_project_name)}</strong>"
            f"（<code>{esc(report.after_path)}</code>）"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>清平调 · 工程版本对比与仿真回归报告</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC","Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  .wrap {{ max-width:1280px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  h1 {{ margin:0 0 6px 0; font-size:26px; color:#f8fafc; }}
  h2 {{ margin:28px 0 12px 0; font-size:19px; color:#f8fafc; border-left:4px solid var(--accent); padding-left:10px; }}
  .sub {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .sub-cell {{ font-size:12px; color:#cbd5e1; }}
  .muted {{ color:var(--muted); }}
  .mode-badge {{ background:#0c4a6e; color:#7dd3fc; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:700; }}
  .summary-bar {{ background:var(--card); border:1px solid var(--border); border-left:4px solid var(--accent); border-radius:10px; padding:12px 16px; margin-bottom:20px; font-size:14px; color:#f1f5f9; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:14px; margin-bottom:24px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi-val {{ font-size:22px; font-weight:800; color:#f8fafc; }}
  .kpi-lbl {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:12px; overflow:hidden; }}
  th, td {{ padding:11px 14px; text-align:left; border-bottom:1px solid var(--border); vertical-align:top; font-size:13px; }}
  th {{ background:#0b1220; color:#cbd5e1; font-size:12px; letter-spacing:0.03em; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; background:#0b1220; padding:2px 6px; border-radius:4px; color:#7dd3fc; font-size:12px; }}
  .cat-tag {{ display:inline-block; background:#0b1220; border:1px solid var(--border); color:#93c5fd; padding:2px 8px; border-radius:6px; font-size:12px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:16px; }}
  .svg-box {{ margin-top:12px; background:#0b1220; border:1px solid var(--border); border-radius:10px; padding:12px; overflow-x:auto; }}
  .note-box {{ margin-top:18px; background:#172554; border:1px solid #1d4ed8; border-radius:10px; padding:12px 16px; font-size:13px; color:#dbeafe; }}
  .note-box ul {{ margin:6px 0 0 0; padding-left:18px; }}
  footer {{ margin-top:32px; padding-top:14px; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>清平调 · 工程版本对比与仿真回归报告</h1>
      <div class="sub">{before_header_html}</div>
      <div class="sub">{after_header_html}</div>
    </div>
    <div><span class="mode-badge">只读工程比对 · 真实物理仿真</span></div>
  </header>

  <div class="summary-bar">{esc(report.summary_zh)}</div>
  {drc_banner_html}

  <section class="kpis">
    <div class="kpi">
      <div class="kpi-val">+{len(report.added_components)} / -{len(report.removed_components)} / ~{len(report.modified_components)}</div>
      <div class="kpi-lbl">器件变更（新增 / 删除 / 修改）</div>
    </div>
    <div class="kpi">
      <div class="kpi-val">+{len(report.added_nets)} / -{len(report.removed_nets)} / ~{len(report.changed_nets)}</div>
      <div class="kpi-lbl">网络变更（新增 / 删除 / 拓扑变动）</div>
    </div>
    <div class="kpi">
      <div class="kpi-val" style="color:{risk_color};">{esc(risk_kpi_val)}</div>
      <div class="kpi-lbl">风险总数变化（变更前 → 变更后）</div>
    </div>
    <div class="kpi">
      <div class="kpi-val">{esc(pcb_kpi_val)}</div>
      <div class="kpi-lbl">{esc(pcb_kpi_sub)}</div>
    </div>
  </section>

  <h2>1. 仿真指标变更对比（变更前 → 变更后）</h2>
  <table>
    <thead>
      <tr>
        <th style="width:120px;">指标分类</th>
        <th>仿真指标名称</th>
        <th style="width:140px;">变更前</th>
        <th style="width:140px;">变更后</th>
        <th style="width:190px;">变化量</th>
        <th style="width:90px;">趋势评估</th>
      </tr>
    </thead>
    <tbody>
      {''.join(sim_rows)}
    </tbody>
  </table>

  <h2>2. 器件参数变更明细（共 {len(comp_items)} 项）</h2>
  <table>
    <thead>
      <tr>
        <th style="width:100px;">器件位号</th>
        <th style="width:90px;">变更类型</th>
        <th style="width:160px;">变更前参数</th>
        <th style="width:160px;">变更后参数</th>
        <th style="width:220px;">封装 / 厂商型号</th>
        <th>变更详情</th>
      </tr>
    </thead>
    <tbody>
      {''.join(comp_rows)}
    </tbody>
  </table>

  <h2>3. 网络与拓扑连线变更明细（共 {len(net_items)} 项）</h2>
  <table>
    <thead>
      <tr>
        <th style="width:160px;">网络名称</th>
        <th style="width:90px;">变更类型</th>
        <th style="width:220px;">新增连接引脚</th>
        <th style="width:220px;">移除连接引脚</th>
        <th>变更说明</th>
      </tr>
    </thead>
    <tbody>
      {''.join(net_rows)}
    </tbody>
  </table>

  {pcb_section}

  <h2>{topo_sec_num}. 交互式电路拓扑图（高亮变更器件）</h2>
  {svg_block}

  {notes_html}

  <footer>
    由 清平调 (QingPingDiao) 离线生成 · 100% 真实嘉立创EDA工程解析与 ngspice 物理仿真对比（零预设数据、零外部依赖）。
  </footer>
</div>
</body>
</html>
"""


def diff_projects(
    before_path: Path,
    after_path: Path,
    *,
    run_sim: bool = True,
    verify_official_cli: bool = False,
    official_drc_override: OfficialDrcStamp | dict[str, Any] | None = None,
    html_out: Path | None = None,
    json_out: Path | None = None,
) -> ProjectDiffReport:
    """对两版嘉立创EDA工程执行真实器件/拓扑/PCB 差异比对与真实 ngspice 仿真回归分析。"""
    b_target = Path(before_path)
    a_target = Path(after_path)

    before_sch, before_pcb, before_pcb_file = _load_project_and_pcb(b_target)
    after_sch, after_pcb, after_pcb_file = _load_project_and_pcb(a_target)

    added_comps, removed_comps, modified_comps = _diff_components(before_sch, after_sch)
    added_nets, removed_nets, changed_nets = _diff_nets(before_sch, after_sch)
    pcb_diff = _diff_pcb(before_pcb, before_pcb_file, after_pcb, after_pcb_file)

    sim_deltas: list[SimMetricDelta] = []
    before_risk_counts: dict[str, int] = {}
    after_risk_counts: dict[str, int] = {}
    before_total_risks = 0
    after_total_risks = 0
    risk_delta = 0
    notes: list[str] = []

    if run_sim:
        # 1. Full-board audit comparison (real ngspice OP/AC/SOA)
        try:
            b_audit = audit_board_project(b_target, max_modules=4, run_eva=False)
            a_audit = audit_board_project(a_target, max_modules=4, run_eva=False)
            before_risk_counts = dict(b_audit.risk_counts)
            after_risk_counts = dict(a_audit.risk_counts)
            before_total_risks = _actionable_risk_count(before_risk_counts)
            after_total_risks = _actionable_risk_count(after_risk_counts)
            risk_delta = after_total_risks - before_total_risks
            sim_deltas.extend(_extract_audit_deltas(b_audit, a_audit))
        except Exception as exc:  # noqa: BLE001
            notes.append(f"整板主动体检对比未能完成：{exc}")

        # 2. Multi-rail PDN impedance comparison (when power rails exist)
        try:
            b_pdn = analyze_multirail_pdn(before_sch, pcb_model=before_pcb)
            a_pdn = analyze_multirail_pdn(after_sch, pcb_model=after_pcb)
            if b_pdn.rails_scanned or a_pdn.rails_scanned:
                b_z = b_pdn.worst_z_peak_ohm if b_pdn.rails_scanned and b_pdn.worst_z_peak_ohm > 0 else None
                a_z = a_pdn.worst_z_peak_ohm if a_pdn.rails_scanned and a_pdn.worst_z_peak_ohm > 0 else None
                if b_z is not None or a_z is not None:
                    rail_hint = a_pdn.worst_rail or b_pdn.worst_rail or "主电源轨"
                    sim_deltas.append(
                        _make_delta(
                            "PDN 电源阻抗",
                            "pdn_worst_z_peak_ohm",
                            f"最坏电源轨峰值阻抗 |Z_peak|（{rail_hint}）",
                            b_z,
                            a_z,
                            unit="Ω",
                            lower_is_better=True,
                            fmt_kind="ohm",
                        )
                    )
                    sim_deltas.append(
                        _make_delta(
                            "PDN 电源阻抗",
                            "pdn_fail_count",
                            "PDN 阻抗超标电源轨数量",
                            float(b_pdn.fail_count) if b_pdn.rails_scanned else None,
                            float(a_pdn.fail_count) if a_pdn.rails_scanned else None,
                            unit="条",
                            lower_is_better=True,
                            is_int=True,
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"多轨 PDN 电源阻抗对比已跳过：{exc}")

        # 3. Op-amp / LDO AC loop stability comparison (when feedback loop exists)
        try:
            b_stab = analyze_loop_stability(before_sch)
            a_stab = analyze_loop_stability(after_sch)
            if b_stab.ok or a_stab.ok:
                ic_tag = a_stab.target_ic or b_stab.target_ic or "闭环芯片"
                if b_stab.phase_margin_deg is not None or a_stab.phase_margin_deg is not None:
                    sim_deltas.append(
                        _make_delta(
                            "环路稳定性",
                            "phase_margin_deg",
                            f"闭环相位裕度 PM（{ic_tag}）",
                            b_stab.phase_margin_deg if b_stab.ok else None,
                            a_stab.phase_margin_deg if a_stab.ok else None,
                            unit="°",
                            lower_is_better=False,
                        )
                    )
                if (b_stab.ok and b_stab.gain_margin_db is not None) or (
                    a_stab.ok and a_stab.gain_margin_db is not None
                ):
                    sim_deltas.append(
                        _make_delta(
                            "环路稳定性",
                            "gain_margin_db",
                            f"闭环增益裕度 GM（{ic_tag}）",
                            b_stab.gain_margin_db if b_stab.ok else None,
                            a_stab.gain_margin_db if a_stab.ok else None,
                            unit="dB",
                            lower_is_better=False,
                        )
                    )
                if (b_stab.ok and b_stab.crossover_hz is not None) or (
                    a_stab.ok and a_stab.crossover_hz is not None
                ):
                    sim_deltas.append(
                        _make_delta(
                            "环路稳定性",
                            "crossover_hz",
                            f"环路穿越频率 fc（{ic_tag}）",
                            b_stab.crossover_hz if b_stab.ok else None,
                            a_stab.crossover_hz if a_stab.ok else None,
                            unit="Hz",
                            lower_is_better=None,
                            fmt_kind="freq",
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"环路稳定性对比已跳过：{exc}")

    svg_topology = _render_diff_topology_svg(after_sch, modified_comps, added_comps, changed_nets)

    official_drc: OfficialDrcStamp | None = None
    if isinstance(official_drc_override, OfficialDrcStamp):
        official_drc = official_drc_override
    elif isinstance(official_drc_override, dict):
        official_drc = OfficialDrcStamp.model_validate(official_drc_override)
    elif verify_official_cli:
        official_drc = verify_project_with_official_cli(a_target)

    # Concise Chinese executive summary
    summary_parts = [
        f"器件变更：新增 {len(added_comps)} 个、删除 {len(removed_comps)} 个、修改 {len(modified_comps)} 个；",
        f"网络变更：新增 {len(added_nets)} 条、删除 {len(removed_nets)} 条、连线变动 {len(changed_nets)} 条",
    ]
    if run_sim:
        summary_parts.append(
            f"；仿真风险：{before_total_risks} → {after_total_risks}（{risk_delta:+d} 项）"
        )
    if pcb_diff is not None:
        summary_parts.append(f"；PCB：{pcb_diff.summary_zh}")
    if official_drc is not None and official_drc.checked:
        summary_parts.append(
            f"；官方 DRC：{official_drc.status}（错误 {official_drc.error_count} / 告警 {official_drc.warn_count}）"
        )
    summary_zh = "".join(summary_parts) + "。"

    report = ProjectDiffReport(
        before_project_name=before_sch.project_name or b_target.stem,
        after_project_name=after_sch.project_name or a_target.stem,
        before_path=b_target.as_posix(),
        after_path=a_target.as_posix(),
        before_component_count=len(before_sch.components),
        after_component_count=len(after_sch.components),
        before_net_count=len(before_sch.nets),
        after_net_count=len(after_sch.nets),
        added_components=added_comps,
        removed_components=removed_comps,
        modified_components=modified_comps,
        added_nets=added_nets,
        removed_nets=removed_nets,
        changed_nets=changed_nets,
        pcb_diff=pcb_diff,
        sim_enabled=run_sim,
        before_risk_counts=before_risk_counts,
        after_risk_counts=after_risk_counts,
        before_total_risks=before_total_risks,
        after_total_risks=after_total_risks,
        risk_delta=risk_delta,
        sim_deltas=sim_deltas,
        svg_topology=svg_topology,
        official_drc=official_drc,
        summary_zh=summary_zh,
        notes=notes,
    )

    if html_out is not None:
        h_path = Path(html_out)
        h_path.parent.mkdir(parents=True, exist_ok=True)
        h_path.write_text(render_project_diff_html(report), encoding="utf-8")
        report.html_path = h_path.as_posix()

    if json_out is not None:
        j_path = Path(json_out)
        j_path.parent.mkdir(parents=True, exist_ok=True)
        j_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        report.json_path = j_path.as_posix()

    return report


__all__ = [
    "ComponentDiffItem",
    "DeltaDirection",
    "DiffChangeType",
    "NetDiffItem",
    "OfficialDrcStamp",
    "PcbDiffSummary",
    "ProjectDiffReport",
    "SimMetricDelta",
    "decode_mpn_value",
    "diff_projects",
    "render_project_diff_html",
    "verify_project_with_official_cli",
]
