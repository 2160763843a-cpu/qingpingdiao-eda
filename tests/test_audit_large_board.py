"""Regression tests for large-board audit: Buck/LDO FB disambiguation, dual-rail stimuli, and Chinese SIM_SKIPPED errors."""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.analysis.audit.checks import _check_adc_overrange, _is_regulator_feedback_node
from qingpingdiao.analysis.audit.discovery import _build_module_stimuli, _rail_stimulus_name
from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.runner import (
    _audit_single_module,
    _translate_ngspice_error_zh,
    audit_board_project,
)
from qingpingdiao.analysis.audit.schemas import DiscoveredModule
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationResult

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE1_EPRJ3 = REPO_ROOT / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
CASE2_EPRJ3 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
CASE3_EPRJ3 = REPO_ROOT / "benchmarks" / "case3_mcu_pwm_adc" / "case3_mcu_pwm_adc.eprj3"
CASE4_EPRJ3 = REPO_ROOT / "benchmarks" / "case4_fault_tolerance" / "case4_fault_tolerance.eprj3"
CASE5_EPRJ3 = REPO_ROOT / "benchmarks" / "case5_power_amp_adc" / "case5_power_amp_adc.eprj3"
FOC_BOARD_EPRO2 = (
    REPO_ROOT
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2"
)
XM_POWER_KIT_EPRO2 = (
    REPO_ROOT
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一_2026-12-07.epro2"
)


def _pin(num: str, name: str, net: str, node: str | None = None) -> PinConnection:
    spice = node if node is not None else ("0" if net.upper() == "GND" else net)
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node=spice,
        position=(0, 0),
    )


def _divider_module(out_net: str, top_r: str = "R1", bot_r: str = "R2") -> DiscoveredModule:
    return DiscoveredModule(
        module_id="M1_voltage_divider",
        name=f"分压/采样网络 ({out_net}: {top_r}/{bot_r})",
        category="voltage_divider",
        seed_designators=[top_r, bot_r],
        seed_nets=[out_net],
        component_designators=[top_r, bot_r],
        net_names=["12V", out_net, "GND"],
        component_count=2,
        net_count=3,
        summary=f"电阻分压网络 {top_r}/{bot_r}",
    )


# ---------------------------------------------------------------------------
# 1. Buck / LDO FB feedback divider vs MCU ADC over-range disambiguation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fb_net,v_meas",
    [
        ("FB", -0.198),
        ("FB_12V", 4.5),
        ("VFB", -0.25),
        ("FEEDBACK", 5.1),
        ("COMP", -0.4),
        ("ADJ", 6.2),
        ("VSENSE_FB", 4.8),
        ("BUCK_FB", -0.3),
    ],
)
def test_buck_ldo_fb_divider_does_not_trigger_false_adc_overrange(
    fb_net: str, v_meas: float
) -> None:
    """DC-DC Buck / LDO feedback divider nets must NOT emit false MCU ADC_OVERRANGE alarms."""
    sch = SchematicModel(
        project_name="buck_fb_divider",
        components=[
            SchematicComponent(
                id="r1",
                designator="R16",
                value="453k",
                numeric_value=453e3,
                pins=[_pin("1", "1", "12V"), _pin("2", "2", fb_net)],
            ),
            SchematicComponent(
                id="r2",
                designator="R20",
                value="49.9k",
                numeric_value=49.9e3,
                pins=[_pin("1", "1", fb_net), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="u2",
                designator="U2",
                value="LM5164DDAR",
                manufacturer_part="LM5164DDAR",
                pins=[
                    _pin("1", "1", "GND"),
                    _pin("2", "2", "12V"),
                    _pin("5", "5", fb_net),
                ],
            ),
        ],
        nets={
            "12V": SchematicNet(name="12V", spice_node="12V", is_power=True),
            fb_net: SchematicNet(name=fb_net, spice_node=fb_net),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    op_res = SimulationResult(ok=True, sim_type="op", op_voltages={fb_net.lower(): v_meas})
    mod = _divider_module(fb_net, "R16", "R20")

    assert _is_regulator_feedback_node(fb_net, sch) is True
    risks = _check_adc_overrange(sch, op_res, mod, Path("buck.epro2"), fb_net, ["R16", "R20"])
    assert risks == []


@pytest.mark.parametrize(
    "reg_value,pin_name",
    [
        ("LM2596", "FB"),
        ("TPS5430", "VSENSE"),
        ("LM317", "ADJ"),
        ("MP1584", "COMP"),
    ],
)
def test_unnamed_net_connected_to_regulator_fb_pin_suppressed(
    reg_value: str, pin_name: str
) -> None:
    """An anonymous net (e.g. $1N9001) wired to a regulator FB/ADJ/COMP/VSENSE pin is suppressed."""
    anon_net = "$1N9001"
    sch = SchematicModel(
        project_name="reg_pin_fb",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="100k",
                numeric_value=1e5,
                pins=[_pin("1", "1", "12V"), _pin("2", "2", anon_net)],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", anon_net), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="u1",
                designator="U1",
                value=reg_value,
                pins=[
                    _pin("1", "VIN", "12V"),
                    _pin("2", "GND", "GND"),
                    _pin("3", pin_name, anon_net),
                ],
            ),
        ],
        nets={
            "12V": SchematicNet(name="12V", spice_node="12V", is_power=True),
            anon_net: SchematicNet(name=anon_net, spice_node="N9001"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    op_res = SimulationResult(ok=True, sim_type="op", op_voltages={"n9001": -0.25})
    mod = _divider_module(anon_net)

    assert _is_regulator_feedback_node(anon_net, sch) is True
    risks = _check_adc_overrange(sch, op_res, mod, Path("reg.eprj3"), anon_net, ["R1", "R2"])
    assert risks == []


@pytest.mark.parametrize(
    "adc_net,v_meas",
    [
        ("V_ADC", 4.8),
        ("V_ADC", -0.35),
        ("ADC_BAT", 5.2),
        ("VOUT", 4.6),
        ("V_MON_ADC", 3.9),
    ],
)
def test_real_mcu_adc_divider_still_triggers_adc_overrange(adc_net: str, v_meas: float) -> None:
    """Real MCU ADC / voltage-sensing dividers > 3.35V or < -0.1V MUST still trigger ADC_OVERRANGE."""
    sch = SchematicModel(
        project_name="mcu_adc_overrange",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "12V"), _pin("2", "2", adc_net)],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", adc_net), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="u1",
                designator="U1",
                value="STM32G431CBU6",
                pins=[
                    _pin("1", "VDD", "3V3"),
                    _pin("2", "GND", "GND"),
                    _pin("10", "PA0", adc_net),
                ],
            ),
        ],
        nets={
            "12V": SchematicNet(name="12V", spice_node="12V", is_power=True),
            "3V3": SchematicNet(name="3V3", spice_node="3V3", is_power=True),
            adc_net: SchematicNet(name=adc_net, spice_node=adc_net),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    op_res = SimulationResult(ok=True, sim_type="op", op_voltages={adc_net.lower(): v_meas})
    mod = _divider_module(adc_net)

    assert _is_regulator_feedback_node(adc_net, sch) is False
    risks = _check_adc_overrange(sch, op_res, mod, Path("adc.eprj3"), adc_net, ["R1", "R2"])
    assert len(risks) == 1
    assert risks[0].code == "ADC_OVERRANGE"
    assert risks[0].severity == "HIGH"
    assert adc_net in risks[0].affected_nets


def test_fb_net_wired_directly_to_mcu_adc_still_triggers_overrange() -> None:
    """If a net named 'FB' actually connects to an MCU ADC pin in the full schematic, keep the alarm."""
    sub_sch = SchematicModel(
        project_name="fb_to_mcu_sub",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "12V"), _pin("2", "2", "FB")],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "FB"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "12V": SchematicNet(name="12V", spice_node="12V", is_power=True),
            "FB": SchematicNet(name="FB", spice_node="FB"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    # Full schematic retains the STM32 that extract_analog_subcircuit excludes
    full_sch = sub_sch.model_copy(deep=True)
    full_sch.components.append(
        SchematicComponent(
            id="u_mcu",
            designator="U1",
            value="STM32G431CBU6",
            pins=[_pin("14", "ADC1_IN1", "FB"), _pin("1", "GND", "GND")],
        )
    )
    op_res = SimulationResult(ok=True, sim_type="op", op_voltages={"fb": 6.0})
    mod = _divider_module("FB")

    assert _is_regulator_feedback_node("FB", full_sch) is False
    risks = _check_adc_overrange(
        sub_sch, op_res, mod, Path("mcu_fb.eprj3"), "FB", ["R1", "R2"], full_schematic=full_sch
    )
    assert len(risks) == 1
    assert risks[0].code == "ADC_OVERRANGE"


# ---------------------------------------------------------------------------
# 2. Dual-supply stimulus naming (_build_module_stimuli)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pos_rail,neg_rail,exp_pos_name,exp_neg_name,exp_pos_v,exp_neg_v",
    [
        ("5V+", "5V-", "V_5V_P", "V_5V_N", 5.0, -5.0),
        ("+12V", "-12V", "V_P12V", "V_N12V", 12.0, -12.0),
        ("+15V", "-15V", "V_P15V", "V_N15V", 15.0, -15.0),
        ("+12V_OPA", "-12V_OPA", "V_P12V_OPA", "V_N12V_OPA", 12.0, -12.0),
    ],
)
def test_build_module_stimuli_preserves_dual_rail_polarity(
    pos_rail: str,
    neg_rail: str,
    exp_pos_name: str,
    exp_neg_name: str,
    exp_pos_v: float,
    exp_neg_v: float,
) -> None:
    """Dual-supply rails (5V+/5V-, +12V/-12V, etc.) must produce distinct stimulus names."""
    assert _rail_stimulus_name(pos_rail) == exp_pos_name
    assert _rail_stimulus_name(neg_rail) == exp_neg_name
    assert exp_pos_name != exp_neg_name

    sub_sch = SchematicModel(
        project_name="dual_rail_opamp",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="OPA197",
                pins=[
                    _pin("1", "OUT", "VOUT"),
                    _pin("2", "IN-", "VOUT"),
                    _pin("3", "IN+", "VIN"),
                    _pin("4", "V-", neg_rail),
                    _pin("5", "V+", pos_rail),
                ],
            ),
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            pos_rail: SchematicNet(name=pos_rail, spice_node=pos_rail, is_power=True),
            neg_rail: SchematicNet(name=neg_rail, spice_node=neg_rail, is_power=True),
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    mod = DiscoveredModule(
        module_id="M1_opamp_stage",
        name="运放放大/滤波级 (U1 OPA197)",
        category="opamp_stage",
        seed_designators=["U1"],
        seed_nets=[],
        component_designators=["R1", "U1"],
        net_names=sorted(sub_sch.nets),
        component_count=2,
        net_count=len(sub_sch.nets),
        summary="双电源运放测试级",
    )

    stimuli, _in_net, _out_net = _build_module_stimuli(sub_sch, mod, for_ac=False)
    by_name = {s.name: s for s in stimuli}
    assert len(by_name) == len(stimuli), f"Duplicate stimulus names: {[s.name for s in stimuli]}"
    assert exp_pos_name in by_name
    assert exp_neg_name in by_name
    assert by_name[exp_pos_name].params["dc"] == exp_pos_v
    assert by_name[exp_neg_name].params["dc"] == exp_neg_v


def test_build_module_stimuli_deduplicates_sanitized_collisions() -> None:
    """Distinct rails whose sanitized names match (e.g. VCC_3.3V and VCC_3_3V) stay unique."""
    sub_sch = SchematicModel(
        project_name="rail_collision_guard",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VCC_3.3V"), _pin("2", "2", "V_MID")],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "V_MID"), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="r3",
                designator="R3",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VCC_3_3V"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "VCC_3.3V": SchematicNet(name="VCC_3.3V", spice_node="VCC_3_3V", is_power=True),
            "VCC_3_3V": SchematicNet(name="VCC_3_3V", spice_node="VCC_3_3V_B", is_power=True),
            "V_MID": SchematicNet(name="V_MID", spice_node="V_MID"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    mod = _divider_module("V_MID")
    stimuli, _in_net, _out_net = _build_module_stimuli(sub_sch, mod, for_ac=False)
    names = [s.name for s in stimuli]
    assert len(names) == len(set(names))
    assert "V_VCC_3_3V" in names
    assert "V_VCC_3_3V_2" in names


def test_dual_rail_5v_plus_minus_converges_in_real_ngspice() -> None:
    """A 5V+/5V- dual-rail op-amp module converges cleanly in real ngspice without V_5V_ collision."""
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    sch = SchematicModel(
        project_name="dual_5v_opamp_sim",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="LM358",
                pins=[
                    _pin("1", "IN+", "VIN"),
                    _pin("2", "IN-", "VOUT"),
                    _pin("3", "VCC", "5V+"),
                    _pin("4", "VEE", "5V-"),
                    _pin("5", "OUT", "VOUT"),
                ],
            ),
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "5V+": SchematicNet(name="5V+", spice_node="5V+", is_power=True),
            "5V-": SchematicNet(name="5V-", spice_node="5V-", is_power=True),
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    mod = DiscoveredModule(
        module_id="M1_opamp_stage",
        name="运放放大/滤波级 (U1 LM358)",
        category="opamp_stage",
        seed_designators=["U1"],
        seed_nets=[],
        component_designators=["R1", "U1"],
        net_names=sorted(sch.nets),
        component_count=2,
        net_count=len(sch.nets),
        summary="5V+/5V- 双电源运放跟随器",
    )

    m_res = _audit_single_module(sch, mod, Path("dual5v.eprj3"), runner, run_eva=False)
    assert m_res.status != "SIM_SKIPPED", f"Unexpected skip: {m_res.sim_skip_reason}"
    stim_names = {s["name"] for s in m_res.stimuli_used}
    assert "V_5V_P" in stim_names
    assert "V_5V_N" in stim_names


# ---------------------------------------------------------------------------
# 3. SIM_SKIPPED Chinese ngspice error translation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_err,expected_substr,forbidden_substr",
    [
        ("no simulations run!", "未执行仿真", "no simulations run!"),
        ("singular matrix", "矩阵奇异", "singular matrix"),
        (
            "Error: singular matrix: check nodes n_float and n_float",
            "相关节点：n_float",
            "singular matrix",
        ),
        (
            "doAnalyses: TRAN: Timestep too small; trouble with node vout",
            "步长过小",
            "Timestep too small",
        ),
        ("ngspice timed out after 5.0s", "超时", "timed out"),
        ("unable to find definition of model d_custom", "缺失定义：d_custom", "unable to find"),
        ("Simulation failed after all convergence stages", "未收敛", "Simulation failed"),
        ("", "未知求解错误", ""),
    ],
)
def test_translate_ngspice_error_zh(
    raw_err: str, expected_substr: str, forbidden_substr: str
) -> None:
    """Common raw English ngspice errors are translated into clear Chinese diagnostics."""
    zh = _translate_ngspice_error_zh(raw_err)
    assert expected_substr in zh
    if forbidden_substr:
        assert forbidden_substr not in zh


def test_sim_skipped_emits_chinese_message_in_audit_and_html(monkeypatch) -> None:
    """When ngspice fails with 'no simulations run!', SIM_SKIPPED and HTML show Chinese diagnostics."""
    sch = SchematicModel(
        project_name="sim_fail_zh",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "5V"), _pin("2", "2", "V_MID")],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "V_MID"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "5V": SchematicNet(name="5V", spice_node="5V", is_power=True),
            "V_MID": SchematicNet(name="V_MID", spice_node="V_MID"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    mod = _divider_module("V_MID")
    runner = NgspiceRunner()
    monkeypatch.setattr(NgspiceRunner, "ready", property(lambda _self: True))
    monkeypatch.setattr(
        runner,
        "run_schematic",
        lambda *_a, **_kw: SimulationResult(
            ok=False, sim_type="op", error="no simulations run!"
        ),
    )

    m_res = _audit_single_module(sch, mod, Path("fail.epro2"), runner, run_eva=False)
    assert m_res.status == "SIM_SKIPPED"
    assert "no simulations run!" not in m_res.sim_skip_reason
    assert "未执行仿真" in m_res.sim_skip_reason
    assert len(m_res.risks) == 1
    assert m_res.risks[0].code == "SIM_SKIPPED"
    assert "no simulations run!" not in m_res.risks[0].measured_detail

    # Verify rendered Chinese HTML report contains no bare English ngspice string
    from qingpingdiao.analysis.audit.schemas import BoardAuditReport

    report = BoardAuditReport(
        project_name="sim_fail_zh",
        project_path="fail.epro2",
        total_components=2,
        total_nets=3,
        modules=[m_res],
        risks=m_res.risks,
        risk_counts={"INFO": 1},
    )
    html_text = render_board_audit_html(report)
    assert "no simulations run!" not in html_text
    assert "未执行仿真" in html_text


# ---------------------------------------------------------------------------
# 4. Real benchmark & real large-board verification
# ---------------------------------------------------------------------------


def test_benchmarks_case1_to_case5_audit_regression() -> None:
    """case1..case5 board audits continue to run cleanly with expected risk detection."""
    for case_path in (CASE1_EPRJ3, CASE2_EPRJ3, CASE3_EPRJ3, CASE4_EPRJ3, CASE5_EPRJ3):
        report = audit_board_project(case_path, max_modules=4, run_eva=False)
        assert report.read_only is True
        assert report.total_components > 0

    rep2 = audit_board_project(CASE2_EPRJ3, max_modules=4, run_eva=False)
    assert any(r.code == "AC_PEAKING_INSTABILITY" for r in rep2.risks)


@pytest.mark.skipif(not FOC_BOARD_EPRO2.is_file(), reason="FOC board fixture not present")
def test_foc_board_m3_buck_fb_divider_has_no_false_adc_overrange() -> None:
    """Real 326-part FOC board: M3_voltage_divider (FB: R16/R20) must NOT false-alarm MCU ADC."""
    report = audit_board_project(
        FOC_BOARD_EPRO2,
        max_modules=6,
        run_eva=False,
        total_time_budget_s=20.0,
    )
    fb_modules = [
        m
        for m in report.modules
        if m.module.category == "voltage_divider" and "FB" in m.module.seed_nets
    ]
    assert len(fb_modules) == 1
    assert fb_modules[0].status != "SIM_SKIPPED"
    assert not any(r.code == "ADC_OVERRANGE" for r in fb_modules[0].risks)
    assert not any(r.code == "ADC_OVERRANGE" and "FB" in r.affected_nets for r in report.risks)


@pytest.mark.skipif(not XM_POWER_KIT_EPRO2.is_file(), reason="XM_POWER_KIT fixture not present")
def test_xm_power_kit_dual_5v_rails_emit_distinct_stimuli_and_converge() -> None:
    """Real 385-part XM_POWER_KIT: 5V+/5V- op-amp stages use V_5V_P/V_5V_N and converge."""
    report = audit_board_project(
        XM_POWER_KIT_EPRO2,
        max_modules=6,
        run_eva=False,
        total_time_budget_s=20.0,
    )
    dual_mods = [
        m
        for m in report.modules
        if {"V_5V_P", "V_5V_N"} <= {s["name"] for s in m.stimuli_used}
    ]
    assert len(dual_mods) >= 3
    for mod_res in dual_mods:
        assert mod_res.status != "SIM_SKIPPED", f"Dual-rail module skipped: {mod_res.sim_skip_reason}"
        assert "no simulations run!" not in mod_res.sim_skip_reason
