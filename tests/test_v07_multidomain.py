"""Phase B v0.7.0 多物理场分析单元测试：热-电结温 Tj、PDN 阻抗 Z(f)、EMI FFT 与离线中文 HTML。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from qingpingdiao.analysis.multidomain import (
    EmiSpectrumResult,
    MultiRailPdnResult,
    PdnImpedanceResult,
    ThermalAuditResult,
    analyze_emi_fft,
    analyze_junction_thermal,
    analyze_multirail_pdn,
    analyze_pdn_impedance,
    auto_analyze_switching_emi,
    discover_power_rails,
    render_multidomain_html,
)
from qingpingdiao.eda.epcb2_parser import NetParasiticSummary, PcbParasiticModel
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    BranchStress,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)


def _pin(num: str, name: str, net: str, spice_node: str | None = None) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node=spice_node if spice_node is not None else ("0" if net.upper() == "GND" else net),
        position=(0, 0),
    )


def _build_power_stage_schematic() -> SchematicModel:
    """Build a realistic schematic with an AMS1117 LDO, power resistor, MOSFET (UUID footprint), and diode."""
    return SchematicModel(
        project_name="多物理场测试板",
        components=[
            SchematicComponent(
                id="c_u1",
                designator="U1",
                value="AMS1117-3.3",
                manufacturer_part="AMS1117-3.3",
                footprint="SOT-223-3",
                pins=[
                    _pin("1", "GND", "GND", "0"),
                    _pin("2", "VOUT", "VCC_3V3", "VCC_3V3"),
                    _pin("3", "VIN", "VIN_12V", "VIN_12V"),
                ],
            ),
            SchematicComponent(
                id="c_rload",
                designator="R1",
                value="10",
                numeric_value=10.0,
                footprint="R_0805",
                pins=[
                    _pin("1", "1", "VCC_3V3", "VCC_3V3"),
                    _pin("2", "2", "GND", "0"),
                ],
            ),
            SchematicComponent(
                id="c_q1",
                designator="Q1",
                value="AO3400",
                manufacturer_part="AO3400A_SOT-23",
                footprint="a1b2c3d4e5f60718a1b2c3d4e5f60718",  # .epro2 UUID footprint
                pins=[
                    _pin("1", "G", "GATE", "GATE"),
                    _pin("2", "S", "GND", "0"),
                    _pin("3", "D", "SW_NODE", "SW_NODE"),
                ],
            ),
            SchematicComponent(
                id="c_runk",
                designator="R2",
                value="100",
                numeric_value=100.0,
                footprint="deadbeef12345678",  # unknown UUID footprint with no package in MPN
                manufacturer_part="GENERIC_RES",
                pins=[
                    _pin("1", "1", "VCC_3V3", "VCC_3V3"),
                    _pin("2", "2", "GND", "0"),
                ],
            ),
            SchematicComponent(
                id="c_d1",
                designator="D1",
                value="SS34",
                manufacturer_part="SS34",
                footprint="SMA",
                pins=[
                    _pin("1", "A", "VIN_12V", "VIN_12V"),
                    _pin("2", "K", "D_OUT", "D_OUT"),
                ],
            ),
        ],
        nets={
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "VIN_12V": SchematicNet(name="VIN_12V", spice_node="VIN_12V", is_power=True),
            "VCC_3V3": SchematicNet(name="VCC_3V3", spice_node="VCC_3V3", is_power=True),
        },
    )


def test_thermal_junction_temp_ldo_resistor_and_uuid_fallback() -> None:
    """Verify exact Tj = Ta + Pd * RthJA physics, .epro2 UUID fallback, and unknown package WARN."""
    sch = _build_power_stage_schematic()
    sim = SimulationResult(
        ok=True,
        sim_type="op",
        op_voltages={
            "VIN_12V": 12.0,
            "VCC_3V3": 3.3,
            "SW_NODE": 0.2,
            "D_OUT": 11.5,
        },
        branch_stresses=[
            BranchStress(designator="Q1", peak_voltage_v=0.2, rms_current_a=0.5, power_w=0.1),
            BranchStress(designator="D1", peak_voltage_v=0.5, rms_current_a=0.2, power_w=0.1),
        ],
    )

    res = analyze_junction_thermal(sch, sim, ambient_temp_c=85.0)
    assert isinstance(res, ThermalAuditResult)
    assert res.status == "FAIL"
    assert res.fail_count >= 2

    by_des = {c.designator: c for c in res.components}

    # U1 (AMS1117 SOT-223, RthJA=60): I_load = 3.3/10 + 3.3/100 = 0.363 A, Vdrop = 8.7 V -> Pd = 3.1581 W
    u1 = by_des["U1"]
    assert u1.category == "ldo"
    assert u1.package == "SOT-223"
    assert u1.r_theta_ja_c_per_w == 60.0
    assert u1.voltage_drop_v == pytest.approx(8.7, rel=1e-3)
    assert u1.current_a == pytest.approx(0.363, rel=1e-3)
    expected_u1_tj = 85.0 + (8.7 * 0.363) * 60.0
    assert u1.junction_temp_c == pytest.approx(expected_u1_tj, abs=0.2)
    assert u1.status == "FAIL"
    assert "Buck" in u1.recommendation or "封装" in u1.recommendation

    # R1 (0805, RthJA=200): V=3.3V, R=10 -> Pd = 1.089 W -> Tj = 85 + 217.8 = 302.8°C -> FAIL
    r1 = by_des["R1"]
    assert r1.package == "0805"
    assert r1.r_theta_ja_c_per_w == 200.0
    assert r1.power_w == pytest.approx(1.089, rel=1e-3)
    assert r1.junction_temp_c == pytest.approx(302.8, abs=0.2)
    assert r1.status == "FAIL"

    # Q1 (.epro2 UUID footprint -> fallback to MPN "AO3400A_SOT-23" -> SOT-23, 250 °C/W)
    # Pd = 0.1 W -> Tj = 85 + 25 = 110°C -> WARN (>105°C, <=125°C)
    q1 = by_des["Q1"]
    assert q1.package == "SOT-23"
    assert q1.package_known is True
    assert q1.r_theta_ja_c_per_w == 250.0
    assert q1.junction_temp_c == pytest.approx(110.0, abs=0.2)
    assert q1.status == "WARN"

    # R2 (UUID footprint, no package in MPN -> unknown package WARN)
    r2 = by_des["R2"]
    assert r2.package_known is False
    assert r2.status == "WARN"
    assert "未知" in r2.package or "未识别" in r2.recommendation

    # D1 (SMA, RthJA=90): Pd = 0.1 W -> Tj = 85 + 9 = 94°C -> PASS
    d1 = by_des["D1"]
    assert d1.package == "SMA"
    assert d1.junction_temp_c == pytest.approx(94.0, abs=0.2)
    assert d1.status == "PASS"


def test_thermal_with_real_ngspice_op() -> None:
    """Run real ngspice .op on a resistor divider and feed real op_voltages into analyze_junction_thermal."""
    sch = SchematicModel(
        project_name="真实ngspice热分析",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="100",
                numeric_value=100.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "VIN", "VIN"), _pin("2", "2", "VOUT", "VOUT")],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="100",
                numeric_value=100.0,
                footprint="R_1206",
                pins=[_pin("1", "1", "VOUT", "VOUT"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 10.0})],
        probe_nodes=["VIN", "VOUT"],
    )
    sim = runner.run_schematic(sch, resolved, req)
    assert sim.ok, f"ngspice .op failed: {sim.error}"

    # Across each 100 ohm resistor: V = 5V -> Pd = 0.25W
    # R1 (0603, 280°C/W): Tj = 85 + 70 = 155°C -> FAIL
    # R2 (1206, 140°C/W): Tj = 85 + 35 = 120°C -> WARN
    res = analyze_junction_thermal(sch, sim, ambient_temp_c=85.0)
    by_des = {c.designator: c for c in res.components}
    assert by_des["R1"].power_w == pytest.approx(0.25, rel=0.02)
    assert by_des["R1"].junction_temp_c == pytest.approx(155.0, abs=1.0)
    assert by_des["R1"].status == "FAIL"
    assert by_des["R2"].junction_temp_c == pytest.approx(120.0, abs=1.0)
    assert by_des["R2"].status == "WARN"


def test_pdn_anti_resonance_peak_and_pcb_parasitics() -> None:
    """Verify real PDN anti-resonance peak detection, target_z check, PCB trace impact, and Chinese SVG."""
    # Bad decoupling combo: 100uF electrolytic (3nH) + 10nF 0603 (0.6nH) -> strong anti-resonance peak > 0.5 Ohm
    sch_bad = SchematicModel(
        project_name="PDN测试板",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100uF",
                numeric_value=100e-6,
                footprint="CP_Radial_D6.3mm",
                pins=[_pin("1", "+", "VCC_3V3"), _pin("2", "-", "GND", "0")],
            ),
            SchematicComponent(
                id="c2",
                designator="C2",
                value="10nF",
                numeric_value=10e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_3V3"), _pin("2", "2", "GND", "0")],
            ),
        ],
    )

    res_bad = analyze_pdn_impedance(sch_bad, "VCC_3V3", target_z_ohm=0.5)
    assert isinstance(res_bad, PdnImpedanceResult)
    assert res_bad.cap_count == 2
    assert len(res_bad.frequencies_hz) >= 120
    assert len(res_bad.impedance_ohm) == len(res_bad.frequencies_hz)
    assert res_bad.has_anti_resonance is True
    assert res_bad.z_peak_ohm > 0.5
    assert 1e6 < res_bad.f_peak_hz < 1e8
    assert res_bad.status == "FAIL"
    assert "<svg" in res_bad.svg_chart
    assert "PDN 电源阻抗曲线" in res_bad.svg_chart
    assert "反谐振峰" in res_bad.svg_chart

    # Adding PCB trace parasitic R/L increases high-frequency impedance
    pcb = PcbParasiticModel(
        pcb_path="demo.epcb2",
        pcb_name="demo",
        nets={
            "VCC_3V3": NetParasiticSummary(
                net_name="VCC_3V3",
                segment_count=4,
                via_count=2,
                total_length_mm=35.0,
                r_trace_ohm=0.08,
                l_trace_nh=12.0,
                l_via_nh=1.6,
                total_l_nh=13.6,
                c_trace_pf=3.2,
            )
        },
    )
    res_pcb = analyze_pdn_impedance(sch_bad, "VCC_3V3", pcb_model=pcb, target_z_ohm=0.5)
    assert res_pcb.pcb_l_nh == pytest.approx(13.6)
    assert res_pcb.impedance_ohm[-1] > res_bad.impedance_ohm[-1] * 2.0

    # Empty rail with no decoupling caps -> FAIL
    sch_empty = SchematicModel(project_name="无去耦板", components=[])
    res_empty = analyze_pdn_impedance(sch_empty, "VCC_3V3")
    assert res_empty.cap_count == 0
    assert res_empty.status == "FAIL"
    assert any("未检测到" in r for r in res_empty.recommendations)


def test_emi_fft_detects_hf_ringing_and_clean_signal() -> None:
    """Verify real NumPy Hann-window FFT dBuV accuracy on non-uniform transient waveforms."""
    # Non-uniform time grid simulating ngspice variable timestep over 40 us
    t_base = np.linspace(0.0, 40e-6, 4000)
    rng = np.random.default_rng(7)
    jitter = rng.uniform(-1e-9, 1e-9, size=len(t_base))
    jitter[0] = 0.0
    jitter[-1] = 0.0
    t = np.sort(t_base + jitter)

    # 100 kHz switching fundamental (2.0 V peak -> 126.0 dBuV) + 15 MHz HF ringing (0.25 V peak -> 108.0 dBuV)
    v_sw = 5.0 + 2.0 * np.sin(2.0 * np.pi * 100e3 * t) + 0.25 * np.sin(2.0 * np.pi * 15e6 * t)

    sim_ring = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(sw)": v_sw.tolist()},
    )
    emi_ring = analyze_emi_fft(sim_ring, "sw", fundamental_hz=100e3)
    assert isinstance(emi_ring, EmiSpectrumResult)
    assert emi_ring.has_hf_ringing is True
    assert emi_ring.status == "FAIL"
    assert emi_ring.worst_hf_freq_hz is not None
    assert emi_ring.worst_hf_freq_hz == pytest.approx(15e6, rel=0.05)
    assert emi_ring.worst_hf_dbuv is not None
    expected_dbuv = 20.0 * math.log10(0.25 * 1e6)  # 107.96 dBuV
    assert emi_ring.worst_hf_dbuv == pytest.approx(expected_dbuv, abs=1.5)
    assert "<svg" in emi_ring.svg_chart
    assert "EMI 频谱分析" in emi_ring.svg_chart
    assert any("Snubber" in r or "吸收电路" in r for r in emi_ring.recommendations)

    # Clean 100 kHz sine wave without >1 MHz ringing -> PASS
    v_clean = 3.3 + 1.0 * np.sin(2.0 * np.pi * 100e3 * t)
    sim_clean = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t.tolist(),
        waveforms={"v(out)": v_clean.tolist()},
    )
    emi_clean = analyze_emi_fft(sim_clean, "out", fundamental_hz=100e3)
    assert emi_clean.has_hf_ringing is False
    assert emi_clean.status == "PASS"


def test_emi_fft_with_real_ngspice_rlc_ringing() -> None:
    """Run real ngspice .tran on an underdamped LC ringing circuit and verify FFT finds f0 = 1/(2*pi*sqrt(LC))."""
    # L = 1 uH, C = 100 pF -> f0 = 1/(2*pi*sqrt(1e-6 * 100e-12)) = 15.915 MHz
    sch = SchematicModel(
        project_name="真实RLC振铃",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="2",
                numeric_value=2.0,
                pins=[_pin("1", "1", "VIN", "VIN"), _pin("2", "2", "N1", "N1")],
            ),
            SchematicComponent(
                id="l1",
                designator="L1",
                value="1u",
                numeric_value=1e-6,
                pins=[_pin("1", "1", "N1", "N1"), _pin("2", "2", "SW", "SW")],
            ),
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100p",
                numeric_value=100e-12,
                pins=[_pin("1", "1", "SW", "SW"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "N1": SchematicNet(name="N1", spice_node="N1"),
            "SW": SchematicNet(name="SW", spice_node="SW"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="tran",
        stimuli=[
            StimulusSpec(
                name="V1",
                node_pos="VIN",
                node_neg="0",
                kind="pulse",
                params={"v1": 0.0, "v2": 12.0, "td": "50n", "tr": "5n", "tf": "5n", "pw": "500n", "per": "1u"},
            )
        ],
        probe_nodes=["SW"],
        tran_step="2n",
        tran_stop="2u",
        include_parasitics=False,
    )
    sim = runner.run_schematic(sch, resolved, req)
    assert sim.ok, f"ngspice .tran failed: {sim.error}"

    emi = analyze_emi_fft(sim, "SW", fundamental_hz=1e6)
    assert emi.has_hf_ringing is True
    assert emi.worst_hf_freq_hz is not None
    # Expect resonant peak around ~15.9 MHz (within ±20% allowing for pulse harmonics)
    assert any(12e6 <= p.frequency_hz <= 20e6 for p in emi.peaks)


def test_render_multidomain_html_offline_chinese() -> None:
    """Verify self-contained offline Chinese HTML report contains dark theme, tables, SVG charts, and zero CDN."""
    sch = _build_power_stage_schematic()
    sim_op = SimulationResult(
        ok=True,
        sim_type="op",
        op_voltages={"VIN_12V": 12.0, "VCC_3V3": 3.3},
    )
    thermal = analyze_junction_thermal(sch, sim_op, ambient_temp_c=85.0)

    sch_pdn = SchematicModel(
        project_name="PDN演示",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "VCC_3V3"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c2",
                designator="C2",
                value="100nF",
                numeric_value=100e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_3V3"), _pin("2", "2", "GND", "0")],
            ),
        ],
    )
    pdn = analyze_pdn_impedance(sch_pdn, "VCC_3V3")

    t = np.linspace(0.0, 20e-6, 2048)
    v = 5.0 * np.sin(2.0 * np.pi * 200e3 * t) + 0.4 * np.sin(2.0 * np.pi * 12e6 * t)
    sim_tran = SimulationResult(ok=True, sim_type="tran", x_name="time", x_values=t.tolist(), waveforms={"SW": v.tolist()})
    emi = analyze_emi_fft(sim_tran, "SW", fundamental_hz=200e3)

    html_doc = render_multidomain_html("FOC 电机驱动板", thermal=thermal, pdn=pdn, emi=emi)
    assert '<html lang="zh-CN">' in html_doc
    assert "https://" not in html_doc
    assert "cdn." not in html_doc.lower()
    assert "<script" not in html_doc.lower()
    assert "<link " not in html_doc.lower()
    assert "热-电结温审计" in html_doc
    assert "PDN 电源分配网络阻抗分析" in html_doc
    assert "开关节点 EMI FFT 频谱分析" in html_doc
    assert html_doc.count("<svg ") >= 2
    assert "AMS1117-3.3" in html_doc
    assert "VCC_3V3" in html_doc
    assert "Snubber" in html_doc


def _build_multirail_schematic() -> SchematicModel:
    """Build a multi-rail board with 3V3 (bad anti-res), 5V (well-decoupled), 12V (no caps), plus GND/signals."""
    return SchematicModel(
        project_name="多轨电源测试板",
        components=[
            # 3V3 rail: 100uF electrolytic + 10nF 0603 -> strong anti-resonance peak
            SchematicComponent(
                id="c_3v3_bulk",
                designator="C1",
                value="100uF",
                numeric_value=100e-6,
                footprint="CP_Radial_D6.3mm",
                pins=[_pin("1", "+", "VCC_3V3"), _pin("2", "-", "GND", "0")],
            ),
            SchematicComponent(
                id="c_3v3_hf",
                designator="C2",
                value="10nF",
                numeric_value=10e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_3V3"), _pin("2", "2", "GND", "0")],
            ),
            # 5V rail: well-graded 10uF + 1uF + 100nF (0402/0603)
            SchematicComponent(
                id="c_5v_1",
                designator="C3",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "VCC_5V"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_5v_2",
                designator="C4",
                value="1uF",
                numeric_value=1e-6,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_5V"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_5v_3",
                designator="C5",
                value="100nF",
                numeric_value=100e-9,
                footprint="C_0402",
                pins=[_pin("1", "1", "VCC_5V"), _pin("2", "2", "GND", "0")],
            ),
            # 12V rail: attached to LDO and resistor, zero decoupling caps
            SchematicComponent(
                id="u_reg",
                designator="U1",
                value="AMS1117-3.3",
                manufacturer_part="AMS1117-3.3",
                footprint="SOT-223",
                pins=[
                    _pin("1", "GND", "GND", "0"),
                    _pin("2", "VOUT", "VCC_3V3"),
                    _pin("3", "VIN", "VIN_12V"),
                ],
            ),
            SchematicComponent(
                id="r_12v",
                designator="R10",
                value="1k",
                numeric_value=1000.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "VIN_12V"), _pin("2", "2", "GND", "0")],
            ),
            # Signal & switching nets that must NOT be discovered as power rails
            SchematicComponent(
                id="r_sig",
                designator="R11",
                value="10k",
                numeric_value=10000.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "UART_TX"), _pin("2", "2", "NET_42")],
            ),
            SchematicComponent(
                id="c_sig",
                designator="C9",
                value="100pF",
                numeric_value=100e-12,
                footprint="C_0402",
                pins=[_pin("1", "1", "SW_NODE"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "VCC_3V3": SchematicNet(name="VCC_3V3", spice_node="VCC_3V3", is_power=True),
            "VCC_5V": SchematicNet(name="VCC_5V", spice_node="VCC_5V", is_power=True),
            "VIN_12V": SchematicNet(name="VIN_12V", spice_node="VIN_12V", is_power=True),
            "UART_TX": SchematicNet(name="UART_TX", spice_node="UART_TX"),
            "SW_NODE": SchematicNet(name="SW_NODE", spice_node="SW_NODE"),
            "NET_42": SchematicNet(name="NET_42", spice_node="NET_42"),
        },
    )


def test_discover_power_rails_filters_gnd_and_signals() -> None:
    """Verify discover_power_rails finds core power rails, prioritizes capped rails, and excludes GND/signals."""
    sch = _build_multirail_schematic()
    rails = discover_power_rails(sch, max_rails=6)

    assert "VCC_5V" in rails
    assert "VCC_3V3" in rails
    assert "VIN_12V" in rails
    assert "GND" not in rails
    assert "UART_TX" not in rails
    assert "SW_NODE" not in rails
    assert "NET_42" not in rails
    # Capped rails (VCC_5V, VCC_3V3) must rank ahead of uncapped rail (VIN_12V)
    assert rails.index("VCC_5V") < rails.index("VIN_12V")
    assert rails.index("VCC_3V3") < rails.index("VIN_12V")

    # Respects max_rails cap
    assert len(discover_power_rails(sch, max_rails=2)) == 2


def test_analyze_multirail_pdn_sorting_and_chinese_overlay_svg() -> None:
    """Verify analyze_multirail_pdn scans all rails, sorts by worst z_peak descending, and emits Chinese SVG."""
    sch = _build_multirail_schematic()
    multi = analyze_multirail_pdn(sch, target_z_ohm=0.5, max_rails=6)

    assert isinstance(multi, MultiRailPdnResult)
    assert len(multi.results) == 3
    assert set(multi.rails_scanned) == {"VCC_3V3", "VCC_5V", "VIN_12V"}
    # Sorted descending by worst z_peak_ohm
    peaks = [r.z_peak_ohm for r in multi.results]
    assert peaks == sorted(peaks, reverse=True)
    assert multi.worst_rail == multi.results[0].rail_net
    assert multi.worst_z_peak_ohm == multi.results[0].z_peak_ohm
    assert multi.fail_count >= 2  # VIN_12V (no caps) + VCC_3V3 (anti-resonance)
    assert multi.status == "FAIL"
    assert "<svg " in multi.svg_overlay_chart
    assert "多轨 PDN 电源阻抗对比曲线" in multi.svg_overlay_chart
    assert "目标阻抗限值" in multi.svg_overlay_chart
    assert "VCC_3V3" in multi.svg_overlay_chart
    assert "VCC_5V" in multi.svg_overlay_chart
    assert "多轨 PDN 联合扫描" in multi.summary

    # Explicit rail subset override
    subset = analyze_multirail_pdn(sch, rails=["VCC_5V", "GND"])
    assert subset.rails_scanned == ["VCC_5V"]
    assert len(subset.results) == 1


def test_auto_analyze_switching_emi_real_ngspice_and_clean_none() -> None:
    """Verify auto_analyze_switching_emi runs real ngspice .tran on SW nodes and returns None when absent or failed."""
    runner = NgspiceRunner()

    # 1. Pure LDO/resistor schematic with no switching node -> cleanly returns None
    sch_linear = SchematicModel(
        project_name="纯线性电源板",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="100",
                numeric_value=100.0,
                pins=[_pin("1", "1", "VCC_3V3"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "VCC_3V3": SchematicNet(name="VCC_3V3", spice_node="VCC_3V3", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    assert auto_analyze_switching_emi(sch_linear, runner) is None

    # 2. Real switching RLC node (L=1uH, C=100pF -> f0 ~ 15.9 MHz) -> real ngspice .tran + FFT
    sch_sw = SchematicModel(
        project_name="真实开关节点自动EMI",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="2",
                numeric_value=2.0,
                pins=[_pin("1", "1", "VIN_12V"), _pin("2", "2", "N1")],
            ),
            SchematicComponent(
                id="l1",
                designator="L1",
                value="1u",
                numeric_value=1e-6,
                pins=[_pin("1", "1", "N1"), _pin("2", "2", "SW")],
            ),
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100p",
                numeric_value=100e-12,
                pins=[_pin("1", "1", "SW"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "VIN_12V": SchematicNet(name="VIN_12V", spice_node="VIN_12V", is_power=True),
            "N1": SchematicNet(name="N1", spice_node="N1"),
            "SW": SchematicNet(name="SW", spice_node="SW"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    emi = auto_analyze_switching_emi(sch_sw, runner)
    assert isinstance(emi, EmiSpectrumResult)
    assert emi.node_name == "SW"
    assert emi.sample_count >= 1024
    assert emi.has_hf_ringing is True
    assert emi.worst_hf_freq_hz is not None
    assert any(11e6 <= p.frequency_hz <= 21e6 for p in emi.peaks)
    assert "<svg " in emi.svg_chart

    # 3. Runner failure -> returns None cleanly (never fabricates fake waveforms)
    class _FailingRunner:
        def run_schematic(self, *args, **kwargs):
            return SimulationResult(ok=False, sim_type="tran", error="timestep too small")

    assert auto_analyze_switching_emi(sch_sw, _FailingRunner()) is None  # type: ignore[arg-type]


def test_render_multidomain_html_with_multirail_pdn_and_emi() -> None:
    """Verify upgraded render_multidomain_html renders thermal + multi-rail PDN comparison & overlay SVG + EMI."""
    sch_th = _build_power_stage_schematic()
    sim_op = SimulationResult(ok=True, sim_type="op", op_voltages={"VIN_12V": 12.0, "VCC_3V3": 3.3})
    thermal = analyze_junction_thermal(sch_th, sim_op, ambient_temp_c=85.0)

    multi_pdn = analyze_multirail_pdn(_build_multirail_schematic(), target_z_ohm=0.5)

    t = np.linspace(0.0, 20e-6, 2048)
    v = 5.0 * np.sin(2.0 * np.pi * 200e3 * t) + 0.35 * np.sin(2.0 * np.pi * 14e6 * t)
    sim_tran = SimulationResult(ok=True, sim_type="tran", x_name="time", x_values=t.tolist(), waveforms={"SW": v.tolist()})
    emi = analyze_emi_fft(sim_tran, "SW", fundamental_hz=200e3)

    html_doc = render_multidomain_html(
        "多轨FOC驱动板",
        thermal=thermal,
        multi_pdn=multi_pdn,
        emi=emi,
    )
    assert '<html lang="zh-CN">' in html_doc
    assert "https://" not in html_doc
    assert "<script" not in html_doc.lower()
    assert "<link " not in html_doc.lower()
    assert "热-电结温审计" in html_doc
    assert "多轨 PDN 电源分配网络阻抗分析" in html_doc
    assert "多电源轨 PDN 阻抗对比表" in html_doc
    assert "多轨 PDN 电源阻抗对比曲线" in html_doc
    assert "开关节点 EMI FFT 频谱分析" in html_doc
    assert "VCC_3V3" in html_doc
    assert "VCC_5V" in html_doc
    assert "VIN_12V" in html_doc
    assert html_doc.count("<svg ") >= 2
