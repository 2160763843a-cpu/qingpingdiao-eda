"""Regression tests for topology-aware Power Rail vs Signal Net disambiguation."""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.analysis.board_audit import audit_board_project
from qingpingdiao.analysis.multidomain.pdn import analyze_multirail_pdn, discover_power_rails
from qingpingdiao.analysis.multidomain.thermal import run_partitioned_thermal_audit
from qingpingdiao.analysis.topology import (
    _check_missing_decoupling,
    diagnose_topology,
    is_signal_net_by_topology,
)
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE1_EPRJ3 = REPO_ROOT / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
CASE2_EPRJ3 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
CASE6_EPRJ3 = REPO_ROOT / "benchmarks" / "case6_buck_pdn_4layer" / "case6_buck_pdn_4layer.eprj3"
XM_POWER_KIT_EPRO2 = (
    REPO_ROOT
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一_2026-12-07.epro2"
)
FOC_BOARD_EPRO2 = (
    REPO_ROOT
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2"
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


# ---------------------------------------------------------------------------
# 1. Real benchmark verification
# ---------------------------------------------------------------------------


def test_case2_opamp_filter_excludes_vin_vout_across_pdn_thermal_and_audit() -> None:
    """case2_opamp_filter must discover ONLY VCC and never warn decoupling on VIN/VOUT."""
    sch = parse_eprj3_project(CASE2_EPRJ3)

    assert is_signal_net_by_topology(sch, "VIN") is True
    assert is_signal_net_by_topology(sch, "VOUT") is True
    assert is_signal_net_by_topology(sch, "VCC") is False

    rails = discover_power_rails(sch, max_rails=6)
    assert rails == ["VCC"]

    multi_pdn = analyze_multirail_pdn(sch)
    assert multi_pdn.rails_scanned == ["VCC"]

    decap_findings = _check_missing_decoupling(sch)
    decap_nets = [net for f in decap_findings for net in f.affected_nets]
    assert decap_nets == ["VCC"]
    assert "VIN" not in decap_nets
    assert "VOUT" not in decap_nets

    runner = NgspiceRunner()
    if runner.ready:
        thermal = run_partitioned_thermal_audit(sch, resolve_models(sch), runner)
        partition_rails = [pt.rail_name for pt in thermal.partitions]
        assert "VOUT" not in partition_rails
        assert "VIN" not in partition_rails

    report = audit_board_project(CASE2_EPRJ3, max_modules=4, run_eva=False)
    audit_decap_nets = [
        net
        for risk in report.risks
        if risk.code == "MISSING_DECOUPLING"
        for net in risk.affected_nets
    ]
    assert audit_decap_nets == ["VCC"]


def test_case1_power_regulator_retains_genuine_power_rails() -> None:
    """case1_power_regulator must retain VIN and VREG_3V3 with zero false decap warnings."""
    sch = parse_eprj3_project(CASE1_EPRJ3)

    assert is_signal_net_by_topology(sch, "VIN") is False
    assert is_signal_net_by_topology(sch, "VREG_3V3") is False

    rails = discover_power_rails(sch, max_rails=6)
    assert "VIN" in rails
    assert "VREG_3V3" in rails
    assert _check_missing_decoupling(sch) == []


def test_case6_buck_pdn_4layer_retains_buck_power_rails() -> None:
    """case6_buck_pdn_4layer must retain its 5V buck output power rail."""
    sch = parse_eprj3_project(CASE6_EPRJ3)

    assert is_signal_net_by_topology(sch, "VOUT_5V") is False
    rails = discover_power_rails(sch, max_rails=6)
    assert "VOUT_5V" in rails
    assert _check_missing_decoupling(sch) == []


@pytest.mark.skipif(not XM_POWER_KIT_EPRO2.is_file(), reason="XM_POWER_KIT fixture not present")
def test_xm_power_kit_retains_real_power_vin_and_vout() -> None:
    """Real 385-part XM_POWER_KIT power supply board keeps its genuine VIN/VOUT power rails."""
    sch = parse_eprj3_project(XM_POWER_KIT_EPRO2)
    rails = discover_power_rails(sch, max_rails=20)
    for expected in ("VCC_3.3V", "VOUT", "VCC_8V", "VIN", "LDO_5V", "5V-", "VCC_4V"):
        assert expected in rails, f"Missing genuine rail {expected} in {rails}"


@pytest.mark.skipif(not FOC_BOARD_EPRO2.is_file(), reason="FOC fixture not present")
def test_foc_board_retains_all_power_rails() -> None:
    """Real 326-part FOC board keeps all genuine power rails."""
    sch = parse_eprj3_project(FOC_BOARD_EPRO2)
    rails = discover_power_rails(sch, max_rails=10)
    for expected in ("DCBUS", "12V", "VCC", "5V", "VBUS", "DCBUS_IN"):
        assert expected in rails, f"Missing genuine rail {expected} in {rails}"


# ---------------------------------------------------------------------------
# 2. Synthetic op-amp / comparator / signal-chain rejection tests
# ---------------------------------------------------------------------------


def test_opamp_ac_coupled_input_and_output_rejected_even_with_is_power_flag() -> None:
    """Series 10uF AC coupling cap and small 10nF EMI cap to GND must NOT make VIN a power rail."""
    sch = SchematicModel(
        project_name="ac_coupled_opamp",
        components=[
            # Series 10uF coupling cap (NOT to GND!)
            SchematicComponent(
                id="c_ac",
                designator="C1",
                value="10uF",
                numeric_value=10e-6,
                footprint="CP_Radial_D6.3",
                pins=[_pin("1", "+", "VIN"), _pin("2", "-", "N_IN")],
            ),
            # Small 10nF signal EMI filter cap to GND (< 1uF)
            SchematicComponent(
                id="c_emi",
                designator="C2",
                value="10nF",
                numeric_value=10e-9,
                footprint="C0603",
                pins=[_pin("1", "1", "VIN"), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="r_bias",
                designator="R1",
                value="100k",
                numeric_value=1e5,
                pins=[_pin("1", "1", "N_IN"), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="u1",
                designator="U1",
                value="OPA2134",
                pins=[
                    _pin("1", "OUT", "VOUT"),
                    _pin("2", "IN-", "VOUT"),
                    _pin("3", "IN+", "N_IN"),
                    _pin("4", "VEE", "GND"),
                    _pin("8", "VCC", "VCC"),
                ],
            ),
            SchematicComponent(
                id="c_vcc",
                designator="C_DEC",
                value="100nF",
                numeric_value=100e-9,
                pins=[_pin("1", "1", "VCC"), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="r_load",
                designator="R_LOAD",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT", is_power=True),
            "N_IN": SchematicNet(name="N_IN", spice_node="N_IN"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    assert is_signal_net_by_topology(sch, "VIN") is True
    assert is_signal_net_by_topology(sch, "VOUT") is True
    assert is_signal_net_by_topology(sch, "VCC") is False
    assert discover_power_rails(sch) == ["VCC"]
    assert _check_missing_decoupling(sch) == []


def test_comparator_and_generic_amp_vout_and_direct_vin_rejected() -> None:
    """Comparator LM393 and generic diff-input amp outputs/inputs are classified as signal nets."""
    sch = SchematicModel(
        project_name="comparator_and_amp",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="LM393",
                pins=[
                    _pin("1", "OUTA", "VOUT"),
                    _pin("2", "IN-", "VREF_MID"),
                    _pin("3", "IN+", "VIN"),
                    _pin("4", "GND", "GND"),
                    _pin("8", "VCC", "5V"),
                ],
            ),
            SchematicComponent(
                id="u2",
                designator="U2",
                value="CUSTOM_DIFF_AMP",
                pins=[
                    _pin("1", "IN+", "VIN_AC"),
                    _pin("2", "IN-", "VOUT_FILT"),
                    _pin("3", "OUT", "VOUT_FILT"),
                    _pin("4", "GND", "GND"),
                    _pin("5", "VDD", "5V"),
                ],
            ),
            SchematicComponent(
                id="r_pu",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "5V")],
            ),
            SchematicComponent(
                id="r_l2",
                designator="R2",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VOUT_FILT"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "5V": SchematicNet(name="5V", spice_node="5V", is_power=True),
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VIN_AC": SchematicNet(name="VIN_AC", spice_node="VIN_AC", is_power=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "VOUT_FILT": SchematicNet(name="VOUT_FILT", spice_node="VOUT_FILT"),
            "VREF_MID": SchematicNet(name="VREF_MID", spice_node="VREF_MID"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    assert is_signal_net_by_topology(sch, "VIN") is True
    assert is_signal_net_by_topology(sch, "VIN_AC") is True
    assert is_signal_net_by_topology(sch, "VOUT") is True
    assert is_signal_net_by_topology(sch, "VOUT_FILT") is True
    assert is_signal_net_by_topology(sch, "5V") is False

    assert discover_power_rails(sch) == ["5V"]
    decap_nets = [net for f in diagnose_topology(sch) if f.code == "MISSING_DECOUPLING" for net in f.affected_nets]
    assert decap_nets == ["5V"]


def test_unnamed_5pin_spice_opamp_vout_rejected() -> None:
    """5-pin SPICE-order LM358 with blank pin names still marks pin 5 (VOUT) as signal net."""
    sch = SchematicModel(
        project_name="spice_macro_opamp",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="LM358",
                pins=[
                    _pin("1", "", "VIN"),
                    _pin("2", "", "VOUT"),
                    _pin("3", "", "VDD_3V3"),
                    _pin("4", "", "GND"),
                    _pin("5", "", "VOUT"),
                ],
            ),
            SchematicComponent(
                id="r_load",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "VDD_3V3": SchematicNet(name="VDD_3V3", spice_node="VDD_3V3", is_power=True),
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    assert discover_power_rails(sch) == ["VDD_3V3"]
    decap_nets = [net for f in _check_missing_decoupling(sch) for net in f.affected_nets]
    assert decap_nets == ["VDD_3V3"]


# ---------------------------------------------------------------------------
# 3. Synthetic LDO / Buck / Power-stage retention tests
# ---------------------------------------------------------------------------


def test_ldo_vin_and_vout_retained_and_checked_for_missing_decoupling() -> None:
    """An uncapped LDO's VIN and VOUT are both genuine power rails and trigger MISSING_DECOUPLING."""
    sch = SchematicModel(
        project_name="uncapped_ldo",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="AMS1117-3.3",
                pins=[
                    _pin("1", "GND", "GND"),
                    _pin("2", "VOUT", "VOUT"),
                    _pin("3", "VIN", "VIN"),
                ],
            ),
            SchematicComponent(
                id="r_load",
                designator="R1",
                value="100",
                numeric_value=100.0,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    assert is_signal_net_by_topology(sch, "VIN") is False
    assert is_signal_net_by_topology(sch, "VOUT") is False

    rails = discover_power_rails(sch)
    assert set(rails) == {"VIN", "VOUT"}

    decap_nets = {net for f in _check_missing_decoupling(sch) for net in f.affected_nets}
    assert decap_nets == {"VIN", "VOUT"}


def test_buck_stage_vin_and_vout_retained_even_with_opamp_voltage_monitor() -> None:
    """Buck VIN (diode/PVIN) and VOUT (power inductor L1 + bulk cap + op-amp sense) remain power rails."""
    sch = SchematicModel(
        project_name="buck_with_opamp_sense",
        components=[
            SchematicComponent(
                id="d_rev",
                designator="D1",
                value="SS34",
                pins=[_pin("1", "A", "VIN"), _pin("2", "K", "VIN_PROT")],
            ),
            SchematicComponent(
                id="c_in",
                designator="C1",
                value="22uF",
                numeric_value=22e-6,
                pins=[_pin("1", "1", "VIN_PROT"), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="u_buck",
                designator="U1",
                value="TPS5430",
                pins=[
                    _pin("1", "PVIN", "VIN_PROT"),
                    _pin("2", "GND", "GND"),
                    _pin("3", "SW", "SW1"),
                ],
            ),
            SchematicComponent(
                id="l_buck",
                designator="L1",
                value="10uH",
                numeric_value=10e-6,
                pins=[_pin("1", "1", "SW1"), _pin("2", "2", "VOUT")],
            ),
            SchematicComponent(
                id="c_out",
                designator="C2",
                value="47uF",
                numeric_value=47e-6,
                pins=[_pin("1", "1", "VOUT"), _pin("2", "2", "GND")],
            ),
            # Op-amp sensing VOUT on IN+ (NOT driving VOUT)
            SchematicComponent(
                id="u_mon",
                designator="U2",
                value="LM358",
                pins=[
                    _pin("1", "OUT", "VSENSE_OUT"),
                    _pin("2", "IN-", "VSENSE_OUT"),
                    _pin("3", "IN+", "VOUT"),
                    _pin("4", "GND", "GND"),
                    _pin("8", "VCC", "VCC_5V"),
                ],
            ),
            SchematicComponent(
                id="c_vcc",
                designator="C3",
                value="100nF",
                numeric_value=100e-9,
                pins=[_pin("1", "1", "VCC_5V"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VIN_PROT": SchematicNet(name="VIN_PROT", spice_node="VIN_PROT"),
            "SW1": SchematicNet(name="SW1", spice_node="SW1"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "VCC_5V": SchematicNet(name="VCC_5V", spice_node="VCC_5V", is_power=True),
            "VSENSE_OUT": SchematicNet(name="VSENSE_OUT", spice_node="VSENSE_OUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    assert is_signal_net_by_topology(sch, "VIN") is False
    assert is_signal_net_by_topology(sch, "VOUT") is False
    assert is_signal_net_by_topology(sch, "SW1") is True

    rails = discover_power_rails(sch, max_rails=6)
    assert "VIN" in rails
    assert "VOUT" in rails
    assert "VCC_5V" in rails
    assert "SW1" not in rails
    assert "VSENSE_OUT" not in rails

    # VIN has no direct decap (only VIN_PROT has C1), while VOUT and VCC_5V are capped
    decap_nets = [net for f in _check_missing_decoupling(sch) for net in f.affected_nets]
    assert decap_nets == ["VIN"]


def test_vin_with_bulk_cap_or_power_shunt_or_mosfet_retained() -> None:
    """VIN with >=1uF bulk cap to GND, low-ohm power shunt, or power MOSFET drain stays a power rail."""
    sch_bulk = SchematicModel(
        project_name="vin_bulk_cap",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="1uF",
                numeric_value=1e-6,
                pins=[_pin("1", "1", "VIN"), _pin("2", "2", "GND")],
            ),
            SchematicComponent(
                id="r1",
                designator="R1",
                value="100",
                numeric_value=100.0,
                pins=[_pin("1", "1", "VIN"), _pin("2", "2", "GND")],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    assert is_signal_net_by_topology(sch_bulk, "VIN") is False
    assert discover_power_rails(sch_bulk) == ["VIN"]
    assert _check_missing_decoupling(sch_bulk) == []

    sch_shunt = SchematicModel(
        project_name="vin_shunt_to_ldo",
        components=[
            SchematicComponent(
                id="r_shunt",
                designator="R1",
                value="0.01",
                numeric_value=0.01,
                pins=[_pin("1", "1", "VIN"), _pin("2", "2", "VIN_SENSE")],
            ),
            SchematicComponent(
                id="u1",
                designator="U1",
                value="AMS1117-3.3",
                pins=[
                    _pin("1", "GND", "GND"),
                    _pin("2", "VOUT", "VREG_3V3"),
                    _pin("3", "VIN", "VIN_SENSE"),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VIN_SENSE": SchematicNet(name="VIN_SENSE", spice_node="VIN_SENSE"),
            "VREG_3V3": SchematicNet(name="VREG_3V3", spice_node="VREG_3V3"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    assert is_signal_net_by_topology(sch_shunt, "VIN") is False
    assert "VIN" in discover_power_rails(sch_shunt)

    sch_mos = SchematicModel(
        project_name="vin_power_mosfet",
        components=[
            SchematicComponent(
                id="q1",
                designator="Q1",
                value="IRLZ44N",
                pins=[
                    _pin("1", "G", "PWM_IN"),
                    _pin("2", "D", "VIN"),
                    _pin("3", "S", "SW_NODE"),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "PWM_IN": SchematicNet(name="PWM_IN", spice_node="PWM_IN", is_power=True),
            "SW_NODE": SchematicNet(name="SW_NODE", spice_node="SW_NODE"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    assert is_signal_net_by_topology(sch_mos, "VIN") is False
    assert is_signal_net_by_topology(sch_mos, "PWM_IN") is True
    assert discover_power_rails(sch_mos) == ["VIN"]
    decap_nets = [net for f in _check_missing_decoupling(sch_mos) for net in f.affected_nets]
    assert decap_nets == ["VIN"]


def test_explicit_voltage_and_supply_rails_always_preserved() -> None:
    """Explicitly named voltage/supply rails are never mistakenly filtered as signal nets."""
    rail_names = [
        "VCC",
        "VDD",
        "3V3",
        "+3V3",
        "5V",
        "12V",
        "VBAT",
        "VBUS",
        "VREG_3V3",
        "VOUT_5V",
        "VIN_12V",
    ]
    comps = [
        SchematicComponent(
            id=f"r_{idx}",
            designator=f"R{idx + 1}",
            value="10k",
            numeric_value=1e4,
            pins=[_pin("1", "1", name), _pin("2", "2", "GND")],
        )
        for idx, name in enumerate(rail_names)
    ]
    nets = {name: SchematicNet(name=name, spice_node=name, is_power=True) for name in rail_names}
    nets["GND"] = SchematicNet(name="GND", spice_node="0", is_ground=True)
    sch = SchematicModel(project_name="explicit_rails", components=comps, nets=nets)

    for name in rail_names:
        assert is_signal_net_by_topology(sch, name) is False, f"{name} should stay a power rail"

    discovered = set(discover_power_rails(sch, max_rails=20))
    assert discovered == set(rail_names)
