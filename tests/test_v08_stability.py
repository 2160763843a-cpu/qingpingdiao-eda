"""Real ngspice AC loop-breaking stability tests (v0.8)."""
from __future__ import annotations

from pathlib import Path

from qingpingdiao.analysis.stability import (
    analyze_loop_stability,
    render_stability_html,
)
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)

BENCHMARK_CASE2 = (
    Path(__file__).resolve().parents[1]
    / "benchmarks"
    / "case2_opamp_filter"
    / "case2_opamp_filter.eprj3"
)


def _make_cap_loaded_opamp(
    *,
    cload_str: str = "100nF",
    cload_val: float = 1e-7,
    with_fb_rc: bool = False,
) -> SchematicModel:
    """Build a synthetic LM358 unity-gain or RC-feedback op-amp driving a capacitive load."""
    nets = {
        "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
        "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        "VIN": SchematicNet(name="VIN", spice_node="VIN"),
        "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
    }
    inv_net = "VFB" if with_fb_rc else "VOUT"
    if with_fb_rc:
        nets["VFB"] = SchematicNet(name="VFB", spice_node="VFB")

    comps = [
        SchematicComponent(
            id="u1",
            designator="U1",
            value="LM358",
            pins=[
                PinConnection(pin_number="1", pin_name="OUT", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                PinConnection(pin_number="2", pin_name="IN-", net_name=inv_net, spice_node=inv_net, position=(0, 0)),
                PinConnection(pin_number="3", pin_name="IN+", net_name="VIN", spice_node="VIN", position=(0, 0)),
                PinConnection(pin_number="4", pin_name="VEE", net_name="GND", spice_node="0", position=(0, 0)),
                PinConnection(pin_number="8", pin_name="VCC", net_name="VCC", spice_node="VCC", position=(0, 0)),
            ],
        ),
        SchematicComponent(
            id="cl",
            designator="CL",
            value=cload_str,
            numeric_value=cload_val,
            spice_value=cload_str.rstrip("Ff"),
            pins=[
                PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(0, 0)),
            ],
        ),
        SchematicComponent(
            id="rl",
            designator="RL",
            value="10k",
            numeric_value=1e4,
            spice_value="10k",
            pins=[
                PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(0, 0)),
            ],
        ),
    ]
    if with_fb_rc:
        comps.extend(
            [
                SchematicComponent(
                    id="rf",
                    designator="RF",
                    value="10k",
                    numeric_value=1e4,
                    spice_value="10k",
                    pins=[
                        PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                        PinConnection(pin_number="2", pin_name="2", net_name="VFB", spice_node="VFB", position=(0, 0)),
                    ],
                ),
                SchematicComponent(
                    id="cin",
                    designator="CIN",
                    value="1nF",
                    numeric_value=1e-9,
                    spice_value="1n",
                    pins=[
                        PinConnection(pin_number="1", pin_name="1", net_name="VFB", spice_node="VFB", position=(0, 0)),
                        PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(0, 0)),
                    ],
                ),
            ]
        )
    return SchematicModel(project_name="cap_loaded_opamp", nets=nets, components=comps)


def test_case2_opamp_filter_real_ngspice_stability() -> None:
    """Real ngspice AC loop-breaking on benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3."""
    schematic = parse_eprj3_project(BENCHMARK_CASE2)
    result = analyze_loop_stability(schematic)

    assert result.ok is True
    assert result.target_ic == "U1"
    assert result.ic_kind == "opamp"
    assert result.break_node == "VOUT"
    assert "L_LOOP_BREAK" in result.netlist
    assert "C_LOOP_INJ" in result.netlist
    assert "V_LOOP_AC" in result.netlist

    assert result.dc_loop_gain_db is not None
    assert 90.0 <= result.dc_loop_gain_db <= 105.0
    assert result.crossover_hz is not None
    assert 500_000.0 <= result.crossover_hz <= 1_500_000.0
    assert result.phase_margin_deg is not None
    assert result.phase_margin_deg >= 45.0
    assert result.status == "PASS"
    assert result.gain_margin_db is None  # Single-pole LM358 never reaches -180°

    # Verify inline Chinese dual-panel SVG Bode plot
    assert result.svg_bode.startswith("<svg")
    assert "幅频响应" in result.svg_bode
    assert "相频响应" in result.svg_bode
    assert "0 dB" in result.svg_bode
    assert "-180° 警戒线" in result.svg_bode
    assert "相位裕度 PM" in result.svg_bode
    assert "穿越频率 fc" in result.svg_bode

    # Verify offline Chinese HTML report (zero CDN)
    html_doc = render_stability_html(schematic.project_name, result)
    assert '<html lang="zh-CN">' in html_doc
    assert "清平调 · 闭环稳定性与波特图分析报告" in html_doc
    assert "相位裕度 (PM" in html_doc
    assert "增益裕度 (GM" in html_doc
    assert "直流环路增益" in html_doc
    assert "https://" not in html_doc
    assert "http://" not in html_doc.replace('xmlns="http://www.w3.org/2000/svg"', "")
    assert "<script" not in html_doc.lower()


def test_unstable_capacitive_loaded_opamp_fail_and_advice() -> None:
    """Heavy 100nF capacitive load on LM358 output collapses PM < 30° (FAIL) with R_iso advice."""
    sch = _make_cap_loaded_opamp(cload_str="100nF", cload_val=1e-7, with_fb_rc=False)
    result = analyze_loop_stability(sch, target_ic="U1")

    assert result.ok is True
    assert result.status == "FAIL"
    assert result.phase_margin_deg is not None
    assert result.phase_margin_deg < 30.0
    assert result.crossover_hz is not None
    assert 50_000.0 <= result.crossover_hz <= 400_000.0
    assert "R_iso" in result.recommendation_zh
    assert "隔离电阻" in result.recommendation_zh
    assert "C_f" in result.recommendation_zh

    html_doc = render_stability_html("cap_loaded_fail", result)
    assert '<html lang="zh-CN">' in html_doc
    assert "失稳告警 (FAIL)" in html_doc
    assert "R_iso" in html_doc


def test_three_pole_opamp_extracts_real_pm_and_finite_gm() -> None:
    """Capacitive load + feedback RC pole crosses -180°, yielding real finite Gain Margin (GM)."""
    sch = _make_cap_loaded_opamp(cload_str="100nF", cload_val=1e-7, with_fb_rc=True)
    result = analyze_loop_stability(sch, target_ic="U1", break_node="VFB")

    assert result.ok is True
    assert result.status == "FAIL"
    assert result.phase_margin_deg is not None
    assert result.phase_margin_deg < 30.0
    assert result.gain_margin_db is not None
    assert result.phase_crossover_hz is not None
    assert result.phase_crossover_hz > 0.0
    assert "增益裕度 GM" in result.svg_bode
    assert "C_f" in result.recommendation_zh
    assert "RF" in result.recommendation_zh


def test_marginal_capacitive_load_triggers_warn_status() -> None:
    """Moderate capacitive load yields 30° <= PM < 45° -> WARN status."""
    # LM358 GBW=1MHz, Rout=50 ohm; CL=4.7nF -> fp2 ≈ 677 kHz -> PM ≈ 36°..42°
    sch = _make_cap_loaded_opamp(cload_str="4.7nF", cload_val=4.7e-9, with_fb_rc=False)
    result = analyze_loop_stability(sch)

    assert result.ok is True
    assert result.phase_margin_deg is not None
    assert 30.0 <= result.phase_margin_deg < 45.0
    assert result.status == "WARN"
    html_doc = render_stability_html("cap_loaded_warn", result)
    assert "裕度偏低 (WARN)" in html_doc


def test_regulator_fb_loop_auto_discovery() -> None:
    """Auto-discovers a Buck/LDO regulator with FB pin (TPS5430) and runs real AC loop sweep."""
    sch = SchematicModel(
        project_name="tps5430_fb_loop",
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "FB": SchematicNet(name="FB", spice_node="FB"),
        },
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="TPS5430",
                pins=[
                    PinConnection(pin_number="1", pin_name="VIN", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="GND", net_name="GND", spice_node="0", position=(0, 0)),
                    PinConnection(pin_number="3", pin_name="VOUT", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                    PinConnection(pin_number="4", pin_name="FB", net_name="FB", spice_node="FB", position=(0, 0)),
                ],
            ),
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                spice_value="10k",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="FB", spice_node="FB", position=(0, 0)),
                ],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="3.3k",
                numeric_value=3300.0,
                spice_value="3.3k",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="FB", spice_node="FB", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(0, 0)),
                ],
            ),
            SchematicComponent(
                id="rl",
                designator="RL",
                value="10",
                numeric_value=10.0,
                spice_value="10",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(0, 0)),
                ],
            ),
        ],
    )
    result = analyze_loop_stability(sch)

    assert result.ok is True
    assert result.target_ic == "U1"
    assert result.ic_kind == "regulator"
    assert result.break_node == "FB"
    assert result.dc_loop_gain_db is not None
    assert result.dc_loop_gain_db > 30.0
    assert result.crossover_hz is not None
    assert result.phase_margin_deg is not None
    assert result.status == "PASS"


def test_missing_feedback_ic_returns_unconverged_chinese_diagnostic() -> None:
    """Passive-only schematic returns clean UNCONVERGED Chinese diagnostic without crashing."""
    sch = SchematicModel(
        project_name="passive_only",
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="1k",
                numeric_value=1000.0,
                spice_value="1k",
                pins=[
                    PinConnection(pin_number="1", pin_name="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="2", net_name="GND", spice_node="0", position=(0, 0)),
                ],
            )
        ],
    )
    result = analyze_loop_stability(sch)
    assert result.ok is False
    assert result.status == "UNCONVERGED"
    assert result.error is not None
    assert "未在原理图中" in result.error
    assert "<svg" in result.svg_bode
    html_doc = render_stability_html("passive_only", result)
    assert '<html lang="zh-CN">' in html_doc
    assert "未收敛 (UNCONVERGED)" in html_doc
