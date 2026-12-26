"""Physics regression tests for PDN impedance modeling (upstream PCB feed vs local decoupling)."""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.analysis.multidomain.pdn import analyze_multirail_pdn, analyze_pdn_impedance
from qingpingdiao.eda.epcb2_parser import NetParasiticSummary, PcbParasiticModel, parse_epcb2
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel

REPO_ROOT = Path(__file__).resolve().parents[1]
XM_POWER_KIT_GLOB = "ProPrj_XM_POWER_KIT*.epro2"


def _pin(num: str, name: str, net: str, node: str | None = None) -> PinConnection:
    spice = node if node is not None else ("0" if net.upper() == "GND" else net)
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node=spice,
        position=(0, 0),
    )


def _cap(
    designator: str,
    value: str,
    cap_f: float,
    rail: str,
    footprint: str = "C_0402",
) -> SchematicComponent:
    return SchematicComponent(
        id=f"id_{designator}",
        designator=designator,
        value=value,
        numeric_value=cap_f,
        footprint=footprint,
        pins=[_pin("1", "1", rail), _pin("2", "2", "GND", "0")],
    )


def _make_pcb_model(
    rail: str,
    *,
    r_trace_ohm: float = 0.094,
    l_trace_nh: float = 34.69,
    l_via_nh: float = 3.63,
    total_l_nh: float = 38.32,
    via_count: int = 3,
    c_trace_pf: float = 0.92,
) -> PcbParasiticModel:
    return PcbParasiticModel(
        pcb_path="test_board.epcb2",
        pcb_name="test_board",
        nets={
            rail: NetParasiticSummary(
                net_name=rail,
                segment_count=19,
                via_count=via_count,
                total_length_mm=45.7,
                r_trace_ohm=r_trace_ohm,
                l_trace_nh=l_trace_nh,
                l_via_nh=l_via_nh,
                total_l_nh=total_l_nh,
                c_trace_pf=c_trace_pf,
            )
        },
    )


def test_local_mlccs_reduce_hf_impedance_despite_large_upstream_pcb_l() -> None:
    """With pcb_l_nh=38.32 nH in the upstream feed, adding parallel 100 nF 0402 caps must reduce |Z(100 MHz)|."""
    pcb = _make_pcb_model("VOUT", total_l_nh=38.32)

    bulk = _cap("C1", "100uF", 100e-6, "VOUT", footprint="CP_Radial_D8mm")
    sch_bulk_only = SchematicModel(project_name="vout_bulk", components=[bulk])
    sch_1x_mlcc = SchematicModel(
        project_name="vout_1x",
        components=[bulk, _cap("C2", "100nF", 100e-9, "VOUT", footprint="C_0402")],
    )
    sch_4x_mlcc = SchematicModel(
        project_name="vout_4x",
        components=[
            bulk,
            *[_cap(f"C{i}", "100nF", 100e-9, "VOUT", footprint="C_0402") for i in range(2, 6)],
        ],
    )

    res_bulk = analyze_pdn_impedance(sch_bulk_only, "VOUT", pcb_model=pcb, target_z_ohm=0.5)
    res_1x = analyze_pdn_impedance(sch_1x_mlcc, "VOUT", pcb_model=pcb, target_z_ohm=0.5)
    res_4x = analyze_pdn_impedance(sch_4x_mlcc, "VOUT", pcb_model=pcb, target_z_ohm=0.5)

    # All results still report the extracted PCB net inductance
    assert res_4x.pcb_l_nh == pytest.approx(38.32)

    # No unphysical 2*pi*100MHz*38.32nH = 24.1 Ohm series wall outside local decoupling caps
    z100_bulk = res_bulk.impedance_ohm[-1]
    z100_1x = res_1x.impedance_ohm[-1]
    z100_4x = res_4x.impedance_ohm[-1]

    assert z100_bulk < 5.0
    assert z100_1x < z100_bulk * 0.5
    assert z100_4x < z100_1x * 0.4
    assert z100_4x < 0.35


def test_hf_band_edge_inductive_rise_advice_avoids_arbitrary_single_cap() -> None:
    """When no anti-resonance exists and f_peak is at f_stop_hz, advice must target ESL & via loops, not 4.22 nF."""
    # Single 100 uF electrolytic cap (3.0 nH ESL, 0.15 Ohm ESR): well damped at low freq,
    # rises inductively to ~1.9 Ohm at 100 MHz with no interior anti-resonance peak.
    sch = SchematicModel(
        project_name="hf_band_edge",
        components=[_cap("C1", "100uF", 100e-6, "VOUT", footprint="CP_Radial_D8mm")],
    )
    res = analyze_pdn_impedance(sch, "VOUT", target_z_ohm=0.5, f_start_hz=1e3, f_stop_hz=1e8)

    assert res.status == "FAIL"
    assert res.has_anti_resonance is False
    assert res.f_peak_hz == pytest.approx(1e8, rel=1e-3)
    assert res.recommendations
    primary_rec = res.recommendations[0]
    assert "4.22 nF" not in primary_rec
    assert "并联约" not in primary_rec
    assert "ESL" in primary_rec
    assert "0402/0603" in primary_rec
    assert "过孔" in primary_rec


def test_interior_anti_resonance_still_gives_targeted_cap_advice() -> None:
    """An interior parallel anti-resonance peak (f_peak < f_stop_hz) still emits tiered capacitor guidance."""
    sch = SchematicModel(
        project_name="anti_res_peak",
        components=[
            _cap("C1", "100uF", 100e-6, "VCC_3V3", footprint="CP_Radial_D6.3mm"),
            _cap("C2", "10nF", 10e-9, "VCC_3V3", footprint="C_0603"),
        ],
    )
    res = analyze_pdn_impedance(sch, "VCC_3V3", target_z_ohm=0.5)

    assert res.status == "FAIL"
    assert res.has_anti_resonance is True
    assert 1e6 < res.f_peak_hz < 1e8
    assert "反谐振峰" in res.recommendations[0]
    assert "0402/0603 低 ESL MLCC" in res.recommendations[0]


def test_upstream_pcb_resistance_raises_dc_floor_while_local_caps_bypass_hf() -> None:
    """PCB trace resistance raises low-frequency Z(1 kHz) without blocking high-frequency local decoupling."""
    sch = SchematicModel(
        project_name="dc_vs_hf",
        components=[
            _cap("C1", "10uF", 10e-6, "VCC_3V3", footprint="C_0805"),
            _cap("C2", "100nF", 100e-9, "VCC_3V3", footprint="C_0402"),
            _cap("C3", "100nF", 100e-9, "VCC_3V3", footprint="C_0402"),
        ],
    )
    pcb = _make_pcb_model("VCC_3V3", r_trace_ohm=0.25, total_l_nh=50.0, via_count=4, l_via_nh=3.2)

    res_no_pcb = analyze_pdn_impedance(sch, "VCC_3V3", target_z_ohm=0.5)
    res_with_pcb = analyze_pdn_impedance(sch, "VCC_3V3", pcb_model=pcb, target_z_ohm=0.5)

    # Low-frequency impedance reflects R_vrm (0.05) + R_pcb (0.25)
    assert res_with_pcb.impedance_ohm[0] > res_no_pcb.impedance_ohm[0] + 0.20
    # High-frequency impedance stays well below the unphysical 2*pi*100MHz*50nH = 31.4 Ohm wall
    assert res_with_pcb.impedance_ohm[-1] < 0.5


def test_real_xm_power_kit_vout_has_no_unphysical_series_wall() -> None:
    """Real XM_POWER_KIT VOUT (16 caps, 546 uF, 38.32 nH PCB net) must not hit a 24.1 Ohm 100 MHz wall."""
    matches = list((REPO_ROOT / "runs" / "oshwhub_pro").glob(XM_POWER_KIT_GLOB))
    if not matches:
        pytest.skip("XM_POWER_KIT fixture not present")

    epro2_path = matches[0]
    sch = parse_eprj3_project(epro2_path)
    pcb = parse_epcb2(epro2_path)
    multi = analyze_multirail_pdn(sch, pcb_model=pcb, target_z_ohm=0.5, max_rails=6)

    by_rail = {r.rail_net: r for r in multi.results}
    assert "VOUT" in by_rail
    vout = by_rail["VOUT"]
    assert vout.pcb_l_nh > 30.0
    assert vout.impedance_ohm[-1] < 0.5
    assert vout.z_peak_ohm < 0.5
    for r in multi.results:
        for rec in r.recommendations:
            assert "4.22 nF" not in rec
