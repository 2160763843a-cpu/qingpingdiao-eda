"""Pure-Python JLCEDA Pro (.epcb2) PCB geometry parser & RLC trace/via parasitic extractor.

Parses line-oriented `.epcb2` records (`LINE`, `VIA`, `LAYER_PHYS`, `COMPONENT`, `DOCHEAD`)
to compute physical trace length (mm), width (mil), via count, DC resistance R_trace,
microstrip inductance L_trace, trace-to-plane capacitance C_trace, and via inductance L_via
for Post-Layout SPICE back-annotation.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

_MIL_TO_MM = 0.0254
_MIL_TO_M = 2.54e-5
_COPPER_RESISTIVITY_OHM_M = 1.724e-8  # annealed copper at 25C
_EPS0_F_PER_M = 8.854187817e-12
# Copper layers in JLCEDA Pro: 1=Top, 2=Bottom, 15..46=Inner1..Inner32
_COPPER_LAYER_IDS = frozenset({1, 2, *range(15, 47)})


class PcbStackup(BaseModel):
    """Extracted copper & dielectric stackup parameters from LAYER_PHYS records."""

    copper_thickness_mil: float = 1.379  # 1 oz ≈ 35 um ≈ 1.379 mil
    dielectric_thickness_mil: float = 59.449  # ~1.51 mm standard 2-layer FR4
    dielectric_er: float = 4.5
    copper_oz: float = 1.0


class PcbTrackSegment(BaseModel):
    """Single copper track segment parsed from a `.epcb2` LINE record."""

    net_name: str
    layer_id: int
    start_x_mil: float
    start_y_mil: float
    end_x_mil: float
    end_y_mil: float
    width_mil: float

    @property
    def length_mil(self) -> float:
        return math.hypot(self.end_x_mil - self.start_x_mil, self.end_y_mil - self.start_y_mil)

    @property
    def length_mm(self) -> float:
        return self.length_mil * _MIL_TO_MM


class PcbVia(BaseModel):
    """Single via parsed from a `.epcb2` VIA record."""

    net_name: str
    center_x_mil: float
    center_y_mil: float
    hole_diameter_mil: float = 12.0
    via_diameter_mil: float = 24.0


class NetParasiticSummary(BaseModel):
    """Aggregated physical geometry and extracted lumped RLC parasitics for one PCB net."""

    net_name: str
    segment_count: int = 0
    via_count: int = 0
    total_length_mm: float = 0.0
    min_width_mil: float = 0.0
    avg_width_mil: float = 0.0
    r_trace_ohm: float = 0.0
    l_trace_nh: float = 0.0
    l_via_nh: float = 0.0
    total_l_nh: float = 0.0
    c_trace_pf: float = 0.0


class PcbParasiticModel(BaseModel):
    """Complete extracted PCB geometry and per-net parasitic RLC model."""

    pcb_path: str
    pcb_name: str = ""
    stackup: PcbStackup = Field(default_factory=PcbStackup)
    track_count: int = 0
    via_count: int = 0
    component_count: int = 0
    nets: dict[str, NetParasiticSummary] = Field(default_factory=dict)

    def get_net(self, net_name: str) -> NetParasiticSummary | None:
        """Case-insensitive lookup of net parasitics."""
        if net_name in self.nets:
            return self.nets[net_name]
        target = net_name.strip().upper()
        for k, v in self.nets.items():
            if k.strip().upper() == target:
                return v
        return None


def _estimate_segment_rlc(
    length_mm: float,
    width_mil: float,
    stackup: PcbStackup,
) -> tuple[float, float, float]:
    """Return (r_ohm, l_nh, c_pf) for a copper microstrip segment."""
    if length_mm <= 0.0:
        return 0.0, 0.0, 0.0

    w_mil = max(width_mil, 3.0)
    w_mm = w_mil * _MIL_TO_MM
    t_mm = max(stackup.copper_thickness_mil * _MIL_TO_MM, 0.0175)
    h_mm = max(stackup.dielectric_thickness_mil * _MIL_TO_MM, 0.1)

    length_m = length_mm * 1e-3
    w_m = w_mm * 1e-3
    t_m = t_mm * 1e-3

    # DC copper resistance
    r_ohm = _COPPER_RESISTIVITY_OHM_M * length_m / (w_m * t_m)

    # Straight rectangular trace self-inductance (Grover / IPC approximation, nH)
    ratio = max((2.0 * length_mm) / (w_mm + t_mm), 1.5)
    l_nh = 0.2 * length_mm * (math.log(ratio) + 0.5)

    # Microstrip capacitance to reference plane with fringing correction (pF)
    er = max(stackup.dielectric_er, 1.0)
    er_eff = (er + 1.0) / 2.0 + ((er - 1.0) / 2.0) / math.sqrt(1.0 + 12.0 * h_mm / w_mm)
    w_eff_m = (w_mm + 0.6 * h_mm) * 1e-3
    h_m = h_mm * 1e-3
    c_f = _EPS0_F_PER_M * er_eff * (w_eff_m / h_m) * length_m
    c_pf = c_f * 1e12

    return r_ohm, l_nh, c_pf


def _estimate_via_inductance_nh(hole_diameter_mil: float, stackup: PcbStackup) -> float:
    """Estimate single through-hole via inductance (nH) using Goldfarb/IPC formula."""
    h_mm = max(stackup.dielectric_thickness_mil * _MIL_TO_MM, 0.2)
    d_mm = max(hole_diameter_mil * _MIL_TO_MM, 0.15)
    ratio = max((4.0 * h_mm) / d_mm, 2.0)
    return 0.2 * h_mm * (math.log(ratio) + 1.0)


def find_project_pcb(project_path: str | Path) -> Path | None:
    """Locate the primary `.epcb2` (or `.epro2`/`.epru`) PCB source associated with a project."""
    p = Path(project_path)
    if p.is_file() and p.suffix.lower() in {".epcb2", ".epro2", ".epru"}:
        return p
    proj_dir = p.parent if p.is_file() else p
    pcb_dir = proj_dir / "pcb"
    if not pcb_dir.is_dir():
        return None
    epcb_files = sorted(pcb_dir.glob("*.epcb2"))
    if not epcb_files:
        return None
    # Prefer largest .epcb2 (the routed board, avoiding empty default templates)
    epcb_files.sort(key=lambda f: f.stat().st_size, reverse=True)
    return epcb_files[0]


def parse_epcb2(pcb_path: str | Path) -> PcbParasiticModel:
    """Parse a JLCEDA Pro `.epcb2` (or `.epro2`/`.epru`) file and extract per-net R/L/C parasitics."""
    path = Path(pcb_path)
    if not path.is_file():
        raise FileNotFoundError(f"PCB file not found: {path}")
    if path.suffix.lower() in {".epro2", ".epru"}:
        from qingpingdiao.eda.epro2_parser import parse_epro2_project

        _, pcb_model = parse_epro2_project(path)
        if pcb_model is None:
            raise ValueError(f"No PCB document found inside archive: {path}")
        return pcb_model

    stackup = PcbStackup()
    tracks: list[PcbTrackSegment] = []
    vias: list[PcbVia] = []
    component_count = 0
    pcb_name = path.stem

    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "||" not in raw_line:
            continue
        head_str, body_str = raw_line.split("||", 1)
        body_str = body_str.rstrip("|").strip()
        try:
            head: dict[str, Any] = json.loads(head_str)
            body: dict[str, Any] = json.loads(body_str)
        except json.JSONDecodeError:
            continue

        rec_type = str(head.get("type", "")).upper()

        if rec_type == "META" and isinstance(body.get("title"), str) and body["title"].strip():
            pcb_name = body["title"].strip()

        elif rec_type == "LAYER_PHYS":
            rec_id = str(head.get("id", ""))
            thickness = body.get("thickness")
            permittivity = body.get("permittivity")
            material = str(body.get("material") or "").upper()
            # Layer 5/6 are Top/Bottom SolderMask (~0.394 mil = 0.01 mm, er≈3.3), NOT FR4 core.
            is_solder_mask = '"LAYER_PHYS",5]' in rec_id or '"LAYER_PHYS",6]' in rec_id
            if isinstance(thickness, (int, float)) and thickness > 0:
                if '"LAYER_PHYS",1]' in rec_id or '"LAYER_PHYS",2]' in rec_id:
                    stackup.copper_thickness_mil = float(thickness)
                    stackup.copper_oz = round(float(thickness) / 1.379, 2)
                elif not is_solder_mask and (
                    "FR4" in material
                    or "CORE" in material
                    or "PREPREG" in material
                    or (
                        isinstance(permittivity, (int, float))
                        and permittivity >= 2.0
                        and float(thickness) >= 2.0
                    )
                ):
                    stackup.dielectric_thickness_mil = float(thickness)
                    if isinstance(permittivity, (int, float)) and permittivity > 0:
                        stackup.dielectric_er = float(permittivity)

        elif rec_type == "COMPONENT":
            component_count += 1

        elif rec_type == "LINE":
            layer_id = body.get("layerId")
            net_name = str(body.get("netName") or "").strip()
            if not net_name or layer_id not in _COPPER_LAYER_IDS:
                continue
            try:
                seg = PcbTrackSegment(
                    net_name=net_name,
                    layer_id=int(layer_id),
                    start_x_mil=float(body["startX"]),
                    start_y_mil=float(body["startY"]),
                    end_x_mil=float(body["endX"]),
                    end_y_mil=float(body["endY"]),
                    width_mil=float(body.get("width", 10.0)),
                )
            except (KeyError, TypeError, ValueError):
                continue
            if seg.length_mm > 1e-4:
                tracks.append(seg)

        elif rec_type == "VIA":
            net_name = str(body.get("netName") or "").strip()
            if not net_name:
                continue
            try:
                vias.append(
                    PcbVia(
                        net_name=net_name,
                        center_x_mil=float(body["centerX"]),
                        center_y_mil=float(body["centerY"]),
                        hole_diameter_mil=float(body.get("holeDiameter", 12.0)),
                        via_diameter_mil=float(body.get("viaDiameter", 24.0)),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue

    # Aggregate per net
    tracks_by_net: dict[str, list[PcbTrackSegment]] = {}
    for seg in tracks:
        tracks_by_net.setdefault(seg.net_name, []).append(seg)

    vias_by_net: dict[str, list[PcbVia]] = {}
    for via in vias:
        vias_by_net.setdefault(via.net_name, []).append(via)

    all_nets = sorted(set(tracks_by_net.keys()) | set(vias_by_net.keys()))
    net_summaries: dict[str, NetParasiticSummary] = {}

    for net_name in all_nets:
        segs = tracks_by_net.get(net_name, [])
        net_vias = vias_by_net.get(net_name, [])

        total_len_mm = 0.0
        weighted_w = 0.0
        min_w = float("inf")
        r_total = 0.0
        l_trace_total = 0.0
        c_trace_total = 0.0

        for seg in segs:
            l_mm = seg.length_mm
            total_len_mm += l_mm
            weighted_w += seg.width_mil * l_mm
            min_w = min(min_w, seg.width_mil)
            r_s, l_s, c_s = _estimate_segment_rlc(l_mm, seg.width_mil, stackup)
            r_total += r_s
            l_trace_total += l_s
            c_trace_total += c_s

        l_via_total = sum(
            _estimate_via_inductance_nh(v.hole_diameter_mil, stackup) for v in net_vias
        )
        avg_w = (weighted_w / total_len_mm) if total_len_mm > 0 else 0.0
        net_summaries[net_name] = NetParasiticSummary(
            net_name=net_name,
            segment_count=len(segs),
            via_count=len(net_vias),
            total_length_mm=round(total_len_mm, 3),
            min_width_mil=round(min_w if min_w != float("inf") else 0.0, 2),
            avg_width_mil=round(avg_w, 2),
            r_trace_ohm=round(r_total, 5),
            l_trace_nh=round(l_trace_total, 3),
            l_via_nh=round(l_via_total, 3),
            total_l_nh=round(l_trace_total + l_via_total, 3),
            c_trace_pf=round(c_trace_total, 3),
        )

    return PcbParasiticModel(
        pcb_path=str(path),
        pcb_name=pcb_name,
        stackup=stackup,
        track_count=len(tracks),
        via_count=len(vias),
        component_count=component_count,
        nets=net_summaries,
    )
