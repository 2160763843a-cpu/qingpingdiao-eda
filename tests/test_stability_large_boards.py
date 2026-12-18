"""Regression tests for large-board loop stability analysis, dual-rail bias, and Bode SVG layout."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from qingpingdiao.analysis.stability import (
    LoopStabilityResult,
    _auto_select_target,
    _build_dc_bias_stimuli,
    _infer_stability_rail_voltage,
    _make_vsource_name,
    _resolve_opamp_pins,
    _translate_ngspice_error_zh,
    analyze_loop_stability,
    render_bode_svg,
    render_stability_html,
)
from qingpingdiao.eda.epro2_parser import parse_epro2_project
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)

_SVG_NS = "{http://www.w3.org/2000/svg}"


def _tag(name: str) -> str:
    return f"{_SVG_NS}{name}"


def _pin(num: str, net: str, name: str | None = None, *, is_gnd: bool = False) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=num if name is None else name,
        net_name=net,
        spice_node="0" if is_gnd else net,
        position=(0, 0),
    )


def _res(des: str, val: str, n1: str, n2: str, *, ohms: float | None = None, spice: str | None = None) -> SchematicComponent:
    return SchematicComponent(
        id=des.lower(),
        designator=des,
        value=val,
        numeric_value=ohms,
        spice_value=spice,
        pins=[
            _pin("1", n1, "1", is_gnd=(n1.upper() in {"GND", "AGND", "DGND", "PGND"})),
            _pin("2", n2, "2", is_gnd=(n2.upper() in {"GND", "AGND", "DGND", "PGND"})),
        ],
    )


def _cap(des: str, val: str, n1: str, n2: str, *, farads: float | None = None, spice: str | None = None) -> SchematicComponent:
    return SchematicComponent(
        id=des.lower(),
        designator=des,
        value=val,
        numeric_value=farads,
        spice_value=spice,
        pins=[
            _pin("1", n1, "1", is_gnd=(n1.upper() in {"GND", "AGND", "DGND", "PGND"})),
            _pin("2", n2, "2", is_gnd=(n2.upper() in {"GND", "AGND", "DGND", "PGND"})),
        ],
    )


def _make_nets(names: list[str]) -> dict[str, SchematicNet]:
    out: dict[str, SchematicNet] = {}
    for n in names:
        is_g = n.upper() in {"GND", "AGND", "DGND", "PGND"}
        out[n] = SchematicNet(name=n, spice_node="0" if is_g else n, is_ground=is_g)
    return out


# ---------------------------------------------------------------------------
# 1. Target Ranking & Multi-Channel Op-Amp Pinout Recognition
# ---------------------------------------------------------------------------


def test_target_ranking_prefers_closed_loop_single_opamp_over_multichannel() -> None:
    """Single-channel 5-pin closed-loop op-amp ranks ahead of 14-pin quad & open 8-pin dual chips."""
    # U1: 14-pin quad TLV2374 with closed unity-gain Ch A
    u1_quad = SchematicComponent(
        id="u1",
        designator="U1",
        value="TLV2374IPWR",
        manufacturer_part="TLV2374IPWR",
        pins=[
            _pin("1", "Q_OUTA"),
            _pin("2", "Q_OUTA"),
            _pin("3", "Q_INPA"),
            _pin("4", "5V+"),
            _pin("5", "Q_INPB"),
            _pin("6", "Q_OUTB"),
            _pin("7", "Q_OUTB"),
            _pin("8", "Q_OUTC"),
            _pin("9", "Q_OUTC"),
            _pin("10", "Q_INPC"),
            _pin("11", "5V-"),
            _pin("12", "Q_INPD"),
            _pin("13", "Q_INDN"),
            _pin("14", "Q_OUTD"),
        ],
    )
    # U2: 8-pin dual NE5532 with NO closed feedback
    u2_dual_open = SchematicComponent(
        id="u2",
        designator="U2",
        value="NE5532DR",
        manufacturer_part="NE5532DR",
        pins=[
            _pin("1", "D_OUTA"),
            _pin("2", "D_INA_N"),
            _pin("3", "D_INA_P"),
            _pin("4", "GND", is_gnd=True),
            _pin("5", "D_INB_P"),
            _pin("6", "D_INB_N"),
            _pin("7", "D_OUTB"),
            _pin("8", "+12V_OPA"),
        ],
    )
    # U3: 5-pin single LMV321 (TI DBV pinout: 1=IN+, 2=V-, 3=IN-, 4=OUT, 5=V+) unity-gain follower
    u3_single = SchematicComponent(
        id="u3",
        designator="U3",
        value="LMV321IDBVR_C7972",
        manufacturer_part="LMV321IDBVR_C7972",
        pins=[
            _pin("1", "S_INP"),
            _pin("2", "DGND", is_gnd=True),
            _pin("3", "S_OUT"),
            _pin("4", "S_OUT"),
            _pin("5", "3V3A"),
        ],
    )
    sch = SchematicModel(
        project_name="mixed_opamp_ranking",
        nets=_make_nets(
            [
                "Q_OUTA", "Q_INPA", "Q_INPB", "Q_OUTB", "Q_OUTC", "Q_INPC", "Q_INPD", "Q_INDN", "Q_OUTD",
                "5V+", "5V-", "D_OUTA", "D_INA_N", "D_INA_P", "D_INB_P", "D_INB_N", "D_OUTB", "+12V_OPA",
                "GND", "DGND", "S_INP", "S_OUT", "3V3A",
            ]
        ),
        components=[
            u1_quad,
            u2_dual_open,
            u3_single,
            _res("R_LOAD", "10k", "S_OUT", "DGND", ohms=1e4, spice="10k"),
        ],
    )

    picked, kind = _auto_select_target(sch)
    assert picked is not None
    assert picked.designator == "U3"
    assert kind == "opamp"

    res = analyze_loop_stability(sch)
    assert res.ok is True
    assert res.status == "PASS"
    assert res.target_ic == "U3"
    assert res.phase_margin_deg is not None and res.phase_margin_deg >= 45.0
    assert res.crossover_hz is not None and res.crossover_hz > 100_000.0


def test_target_ranking_skips_unparsed_and_dnp_feedback_opamp() -> None:
    """Op-amp with valid parsed feedback (U8) ranks ahead of chip with Res_0603/NC feedback (U6)."""
    u6_unparsed = SchematicComponent(
        id="u6",
        designator="U6",
        value="NE5532DR",
        pins=[
            _pin("1", "N_U6_OUT"),
            _pin("2", "N_U6_INN"),
            _pin("3", "+6V_A"),
            _pin("4", "GND", is_gnd=True),
            _pin("5", "+6V_A"),
            _pin("6", "N_U6_INB"),
            _pin("7", "N_U6_OUTB"),
            _pin("8", "+12V_OPA"),
        ],
    )
    u8_valid = SchematicComponent(
        id="u8",
        designator="U8",
        value="NE5532P",
        pins=[
            _pin("1", "N_U8_OUT"),
            _pin("2", "N_U8_INN"),
            _pin("3", "+6V_A"),
            _pin("4", "GND", is_gnd=True),
            _pin("5", "+6V_A"),
            _pin("6", "N_U8_INB"),
            _pin("7", "N_U8_OUTB"),
            _pin("8", "+12V_OPA"),
        ],
    )
    sch = SchematicModel(
        project_name="hifi_dual_ranking",
        nets=_make_nets(
            [
                "N_U6_OUT", "N_U6_INN", "N_U6_INB", "N_U6_OUTB",
                "N_U8_OUT", "N_U8_INN", "N_U8_INB", "N_U8_OUTB",
                "+6V_A", "+12V_OPA", "GND",
            ]
        ),
        components=[
            u6_unparsed,
            u8_valid,
            _res("R37", "Res_0603", "N_U6_OUT", "N_U6_INN"),
            _cap("C28", "NC", "N_U6_OUT", "N_U6_INN"),
            _res("R4", "15k", "N_U8_OUT", "N_U8_INN", ohms=15_000.0, spice="15k"),
            _cap("C5", "100pF", "N_U8_OUT", "N_U8_INN", farads=1e-10, spice="100p"),
            _res("R_LOAD", "10k", "N_U8_OUT", "GND", ohms=1e4, spice="10k"),
        ],
    )

    picked, _ = _auto_select_target(sch)
    assert picked is not None
    assert picked.designator == "U8"

    res = analyze_loop_stability(sch)
    assert res.ok is True
    assert res.status == "PASS"
    assert res.target_ic == "U8"
    assert res.break_mode == "output_pin"
    assert res.break_pin == "1"
    assert res.phase_margin_deg is not None and res.phase_margin_deg >= 45.0
    assert res.crossover_hz is not None and res.crossover_hz > 1_000_000.0


def test_eight_pin_dual_and_fourteen_pin_quad_channel_a_pinout_and_bias() -> None:
    """Recognizes 8-pin dual & 14-pin quad Ch-A pins, breaks at pin 1, and biases high-gain stage linearly."""
    # 14-pin quad RS624XQ differential 20x current-sense amplifier (mirrors FOC U10)
    u10 = SchematicComponent(
        id="u10",
        designator="U10",
        value="RS624XQ",
        manufacturer_part="RS624XQ",
        pins=[
            _pin("1", "OUTA"),
            _pin("2", "INA_N"),
            _pin("3", "INA_P"),
            _pin("4", "AVCC"),
            _pin("5", "INB_P"),
            _pin("6", "INB_N"),
            _pin("7", "OUTB"),
            _pin("8", "OUTC"),
            _pin("9", "INC_N"),
            _pin("10", "INC_P"),
            _pin("11", "AGND", is_gnd=True),
            _pin("12", "IND_P"),
            _pin("13", "IND_N"),
            _pin("14", "OUTD"),
        ],
    )
    sch_quad = SchematicModel(
        project_name="quad_20x_sense",
        nets=_make_nets(
            [
                "OUTA", "INA_N", "INA_P", "AVCC", "AGND", "IA_N", "IC_P", "VREF",
                "INB_P", "INB_N", "OUTB", "OUTC", "INC_N", "INC_P", "IND_P", "IND_N", "OUTD",
            ]
        ),
        components=[
            u10,
            _res("R42", "20k", "OUTA", "INA_N", ohms=20_000.0, spice="20k"),
            _res("R45", "1k", "IA_N", "INA_N", ohms=1000.0, spice="1k"),
            _res("R_SHUNT", "0.01", "IA_N", "AGND", ohms=0.01, spice="0.01"),
            _res("R52", "1k", "IC_P", "INA_P", ohms=1000.0, spice="1k"),
            _res("R55", "20k", "VREF", "INA_P", ohms=20_000.0, spice="20k"),
            _res("R_LOAD", "10k", "OUTA", "AGND", ohms=1e4, spice="10k"),
        ],
    )

    pinout_q = _resolve_opamp_pins(u10, schematic=sch_quad)
    assert pinout_q.is_multi_channel is True
    assert pinout_q.channel_count == 4
    assert pinout_q.out_pin is not None and pinout_q.out_pin.pin_number == "1"
    assert pinout_q.inv_pin is not None and pinout_q.inv_pin.pin_number == "2"
    assert pinout_q.noninv_pin is not None and pinout_q.noninv_pin.pin_number == "3"
    assert pinout_q.vpos_pin is not None and pinout_q.vpos_pin.pin_number == "4"
    assert pinout_q.vneg_pin is not None and pinout_q.vneg_pin.pin_number == "11"

    res_q = analyze_loop_stability(sch_quad)
    assert res_q.ok is True
    assert res_q.status == "PASS"
    assert res_q.break_mode == "output_pin"
    assert res_q.break_pin == "1"
    assert res_q.dc_loop_gain_db is not None and res_q.dc_loop_gain_db > 60.0
    assert res_q.crossover_hz is not None and 100_000.0 <= res_q.crossover_hz <= 1_000_000.0
    assert res_q.phase_margin_deg is not None and res_q.phase_margin_deg >= 45.0

    # 8-pin dual NE5532DR with unnamed numeric pins
    u6 = SchematicComponent(
        id="u6",
        designator="U6",
        value="NE5532DR",
        pins=[
            _pin("1", "OUTA"),
            _pin("2", "INA_N"),
            _pin("3", "INA_P"),
            _pin("4", "GND", is_gnd=True),
            _pin("5", "INB_P"),
            _pin("6", "INB_N"),
            _pin("7", "OUTB"),
            _pin("8", "+12V_OPA"),
        ],
    )
    sch_dual = SchematicModel(
        project_name="dual_8pin_gain2",
        nets=_make_nets(["OUTA", "INA_N", "INA_P", "GND", "INB_P", "INB_N", "OUTB", "+12V_OPA"]),
        components=[
            u6,
            _res("RF", "10k", "OUTA", "INA_N", ohms=10_000.0, spice="10k"),
            _res("RG", "10k", "INA_N", "GND", ohms=10_000.0, spice="10k"),
            _res("RL", "10k", "OUTA", "GND", ohms=10_000.0, spice="10k"),
        ],
    )

    pinout_d = _resolve_opamp_pins(u6, schematic=sch_dual)
    assert pinout_d.is_multi_channel is True
    assert pinout_d.channel_count == 2
    assert pinout_d.out_pin is not None and pinout_d.out_pin.pin_number == "1"
    assert pinout_d.inv_pin is not None and pinout_d.inv_pin.pin_number == "2"
    assert pinout_d.noninv_pin is not None and pinout_d.noninv_pin.pin_number == "3"
    assert pinout_d.vpos_pin is not None and pinout_d.vpos_pin.pin_number == "8"
    assert pinout_d.vneg_pin is not None and pinout_d.vneg_pin.pin_number == "4"

    res_d = analyze_loop_stability(sch_dual)
    assert res_d.ok is True
    assert res_d.status == "PASS"
    assert res_d.break_mode == "output_pin"
    assert res_d.break_pin == "1"
    assert res_d.phase_margin_deg is not None and res_d.phase_margin_deg >= 45.0
    assert res_d.crossover_hz is not None and res_d.crossover_hz > 1_000_000.0


# ---------------------------------------------------------------------------
# 2. Dual-Supply (5V+ / 5V-) Stimulus Naming, Analog Rails, & Real ngspice PASS
# ---------------------------------------------------------------------------


def test_dual_supply_5v_plus_minus_stimulus_naming_and_pass() -> None:
    """5V+ and 5V- produce distinct V_5V_P / V_5V_N sources and converge cleanly to PASS."""
    assert _make_vsource_name("5V+") == "V_5V_P"
    assert _make_vsource_name("5V-") == "V_5V_N"
    assert _make_vsource_name("+12V_OPA") == "V_P12V_OPA"
    assert _make_vsource_name("-12V_OPA") == "V_N12V_OPA"

    # Analog supply rail voltage inference (including negative rails & control-signal rejection)
    assert _infer_stability_rail_voltage("AVCC") == pytest.approx(5.0)
    assert _infer_stability_rail_voltage("+12V_OPA") == pytest.approx(12.0)
    assert _infer_stability_rail_voltage("5V+") == pytest.approx(5.0)
    assert _infer_stability_rail_voltage("5V-") == pytest.approx(-5.0)
    assert _infer_stability_rail_voltage("VCC_3.3V") == pytest.approx(3.3)
    assert _infer_stability_rail_voltage("VCC_8V") == pytest.approx(8.0)
    assert _infer_stability_rail_voltage("3V3A") == pytest.approx(3.3)
    assert _infer_stability_rail_voltage("-12V") == pytest.approx(-12.0)
    assert _infer_stability_rail_voltage("-5V") == pytest.approx(-5.0)
    assert _infer_stability_rail_voltage("PWRKEY") is None
    assert _infer_stability_rail_voltage("5V_PG") is None
    assert _infer_stability_rail_voltage("VBUS_DET") is None

    # Dual-supply 5-pin OPA197 (standard SOT-23-5: 1=OUT, 2=V-, 3=IN+, 4=IN-, 5=V+)
    u_opa = SchematicComponent(
        id="u33",
        designator="U33",
        value="OPA197IDBVR",
        manufacturer_part="OPA197IDBVR",
        pins=[
            _pin("1", "VOUT_AMP"),
            _pin("2", "5V-"),
            _pin("3", "VIN_SIG"),
            _pin("4", "VFB_NODE"),
            _pin("5", "5V+"),
        ],
    )
    sch = SchematicModel(
        project_name="dual_rail_opa197",
        nets=_make_nets(["VOUT_AMP", "5V-", "VIN_SIG", "VFB_NODE", "5V+", "DGND"]),
        components=[
            u_opa,
            _res("RF", "10k", "VOUT_AMP", "VFB_NODE", ohms=10_000.0, spice="10k"),
            _res("RG", "10k", "VFB_NODE", "DGND", ohms=10_000.0, spice="10k"),
            _res("RL", "10k", "VOUT_AMP", "DGND", ohms=10_000.0, spice="10k"),
        ],
    )

    pinout = _resolve_opamp_pins(u_opa, schematic=sch)
    stims = _build_dc_bias_stimuli(
        sch,
        u_opa,
        "opamp",
        "VOUT_AMP",
        inv_net="VFB_NODE",
        noninv_net="VIN_SIG",
        vpos_pin=pinout.vpos_pin,
        vneg_pin=pinout.vneg_pin,
    )
    stim_map = {s.name: s for s in stims}
    assert "V_5V_P" in stim_map
    assert "V_5V_N" in stim_map
    assert stim_map["V_5V_P"].params["dc"] == pytest.approx(5.0)
    assert stim_map["V_5V_N"].params["dc"] == pytest.approx(-5.0)
    assert len(stim_map) == len(stims)  # Zero duplicate stimulus names

    res = analyze_loop_stability(sch)
    assert res.ok is True
    assert res.status == "PASS"
    assert res.target_ic == "U33"
    assert "V_5V_P" in res.netlist
    assert "V_5V_N" in res.netlist
    assert res.phase_margin_deg is not None and res.phase_margin_deg >= 45.0
    assert res.crossover_hz is not None and res.crossover_hz > 1_000_000.0


# ---------------------------------------------------------------------------
# 3. Bode SVG 0 dB & -180° Reference Label Non-Overlap Geometry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mags", "phases"),
    [
        # Moderately negative all-below-0dB curve
        ([-20.0, -35.0, -60.0], [-10.0, -90.0, -150.0]),
        # Deeply negative curve where y_0db - mag_top < 18 (must place label BELOW y_0db)
        ([-180.0, -210.0, -240.0], [-15.0, -90.0, -160.0]),
        # Extreme negative curve (like open-loop fixed LDO -222 dB)
        ([-220.0, -240.0, -280.0], [-175.0, -260.0, -340.0]),
        # Phase near bottom (-180° close to ph_bot)
        ([-25.0, -190.0, -220.0], [170.0, 90.0, 10.0]),
    ],
)
def test_bode_svg_zero_db_and_m180_labels_never_overlap_dashed_lines(
    mags: list[float],
    phases: list[float],
) -> None:
    """0 dB 基准线 & -180° 警戒线 never overlap their dashed lines or subplot borders."""
    res = LoopStabilityResult(
        ok=False,
        status="UNCONVERGED",
        target_ic="U1",
        target_ic_value="TEST_OPAMP",
        break_node="VOUT",
        frequencies_hz=[1.0, 1e3, 1e6],
        magnitude_db=mags,
        phase_deg=phases,
    )
    svg = render_bode_svg(res)
    root = ET.fromstring(svg)

    panel_rects = sorted(
        [r for r in root.findall(_tag("rect")) if r.attrib.get("fill") == "#111c33"],
        key=lambda r: float(r.attrib["y"]),
    )
    assert len(panel_rects) == 2
    mag_top = float(panel_rects[0].attrib["y"])
    mag_bot = mag_top + float(panel_rects[0].attrib["height"])
    ph_top = float(panel_rects[1].attrib["y"])
    ph_bot = ph_top + float(panel_rects[1].attrib["height"])

    zero_lines = [ln for ln in root.findall(_tag("line")) if ln.attrib.get("stroke") == "#f59e0b"]
    m180_lines = [ln for ln in root.findall(_tag("line")) if ln.attrib.get("stroke") == "#f87171"]
    assert len(zero_lines) == 1
    assert len(m180_lines) == 1

    y_zero = float(zero_lines[0].attrib["y1"])
    y_m180 = float(m180_lines[0].attrib["y1"])

    texts = list(root.findall(_tag("text")))
    lbl_0db = next(t for t in texts if (t.text or "").strip() == "0 dB 基准线")
    lbl_m180 = next(t for t in texts if (t.text or "").strip() == "-180° 警戒线")
    ty_0db = float(lbl_0db.attrib["y"])
    ty_m180 = float(lbl_m180.attrib["y"])

    # When y_zero sits within 18 px of mag_top, label must move cleanly BELOW the dashed line (~y_zero + 14)
    if y_zero - mag_top < 18.0:
        assert ty_0db >= y_zero + 12.0

    # Visual text box (~[ty - 10, ty + 2] for 11px font) must NEVER intersect the dashed line
    assert not (ty_0db - 10.0 <= y_zero <= ty_0db + 2.0)
    assert not (ty_m180 - 10.0 <= y_m180 <= ty_m180 + 2.0)

    # Both labels remain strictly inside their subplot boxes
    assert mag_top + 10.0 <= ty_0db <= mag_bot - 2.0
    assert ph_top + 10.0 <= ty_m180 <= ph_bot - 2.0


# ---------------------------------------------------------------------------
# 4. Chinese Error Translation for Raw ngspice Diagnostics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_err", "expected_zh_keyword"),
    [
        ("no simulations run!", "仿真未执行"),
        ("Warning: singular matrix:  check node l12#branch", "奇异矩阵"),
        ("doAnalyses: TRAN: Timestep too small", "步长过小"),
        ("ngspice timed out after 30s", "超时"),
        ("Error: unknown subckt: x_missing_ic", "SPICE 模型定义"),
        ("Some unexpected ASCII engine failure", "执行失败"),
    ],
)
def test_chinese_error_translation_maps_raw_ngspice_messages(
    raw_err: str,
    expected_zh_keyword: str,
) -> None:
    """Raw English ngspice errors always translate to clear Chinese diagnostics in SVG & HTML."""
    translated = _translate_ngspice_error_zh(raw_err)
    assert expected_zh_keyword in translated
    assert translated != raw_err

    # Even if a LoopStabilityResult carries a raw English error directly, SVG & HTML never expose it bare
    res = LoopStabilityResult(
        ok=False,
        status="UNCONVERGED",
        target_ic="U55",
        target_ic_value="TLV2374IPWR",
        break_node="VOUT",
        error=raw_err,
        summary_zh=raw_err,
    )
    svg = render_bode_svg(res)
    assert expected_zh_keyword in svg
    assert f"（{raw_err}）" not in svg

    html_doc = render_stability_html("dual_rail_board", res)
    assert '<html lang="zh-CN">' in html_doc
    assert expected_zh_keyword in html_doc
    assert f"<strong>综合结论：</strong>{raw_err}</p>" not in html_doc


# ---------------------------------------------------------------------------
# 5. Live Real Large Board Verification (200-385 Parts, skipped if absent)
# ---------------------------------------------------------------------------

_REAL_BOARDS_DIR = Path(r"D:\EDA agent\runs\oshwhub_pro")
_REAL_LARGE_BOARDS = [
    (
        _REAL_BOARDS_DIR / "ProPrj_XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一_2026-12-07.epro2",
        {"U25", "U45", "U53"},
    ),
    (
        _REAL_BOARDS_DIR / "ProPrj_星火计划-桌面HiFi功放_2026-12-07.epro2",
        {"U8"},
    ),
    (
        _REAL_BOARDS_DIR / "ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2",
        {"U6", "U10"},
    ),
]


@pytest.mark.parametrize(("board_path", "expected_ics"), _REAL_LARGE_BOARDS)
def test_real_large_boards_auto_stability_pass(board_path: Path, expected_ics: set[str]) -> None:
    """Real 200-385 part OSHWHub Pro boards converge to PASS with finite PM and fc."""
    if not board_path.is_file():
        pytest.skip(f"Local real-board fixture not present: {board_path}")

    sch, _ = parse_epro2_project(board_path)
    res = analyze_loop_stability(sch)

    assert res.ok is True
    assert res.status == "PASS"
    assert res.target_ic in expected_ics
    assert res.phase_margin_deg is not None and res.phase_margin_deg >= 45.0
    assert res.crossover_hz is not None and res.crossover_hz > 0.0
    assert res.dc_loop_gain_db is not None and res.dc_loop_gain_db > 40.0
    assert "no simulations run" not in res.summary_zh.lower()
    assert res.svg_bode.startswith("<svg")
