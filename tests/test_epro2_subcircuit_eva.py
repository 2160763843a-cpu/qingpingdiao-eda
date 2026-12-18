"""Unit & regression tests for v0.5.0 large-board (.epro2) engine upgrades:
- Yageo / UNI-ROYAL MPN passive value decoding
- DNP/NC skipping, 3-pin potentiometer midpoint split, +/- rail sanitization, unused pin padding
- EasyEDA internal net name ($1Nxxxx, 5V+) lookup in metrics
- Analog subcircuit extraction & digital boundary isolation
- Sensitivity-guided Extreme Value Analysis (EVA) corners
"""
from __future__ import annotations

import pytest

from qingpingdiao.analysis.metrics import MetricTarget, evaluate_targets
from qingpingdiao.analysis.root_cause import hunt_worst_corners, rank_sensitivity
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.models import decode_lcsc_passive_value, resolve_models
from qingpingdiao.spice.runner import NgspiceRunner, _sanitize_node
from qingpingdiao.spice.schemas import SimulationRequest, SimulationResult, StimulusSpec
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit, is_digital_boundary_component


def _pin(num: str, net: str) -> PinConnection:
    is_gnd = net.upper() in {"GND", "AGND", "DGND", "0"}
    return PinConnection(
        pin_number=num,
        pin_name=num,
        net_name=net,
        spice_node="0" if is_gnd else net,
        position=(0, 0),
    )


def _comp(des: str, val: str, pins: list[tuple[str, str]]) -> SchematicComponent:
    return SchematicComponent(
        id=f"id_{des}",
        designator=des,
        value=val,
        pins=[_pin(n, net) for n, net in pins],
    )


def test_yageo_and_uniroyal_mpn_decoding() -> None:
    assert decode_lcsc_passive_value("RT0603BRD0720KL", "R") == "20k"
    assert decode_lcsc_passive_value("RT0603BRD071KL", "R") == "1k"
    assert decode_lcsc_passive_value("RC0603FR-074K7L", "R") == "4.7k"
    assert decode_lcsc_passive_value("0805W8F1002T5E_C17414", "R") == "10k"
    assert decode_lcsc_passive_value("0603WAF220JT5E", "R") == "22"


def test_plus_minus_rail_sanitization_no_collision() -> None:
    n_pos = _sanitize_node("5V+")
    n_neg = _sanitize_node("5V-")
    assert n_pos != n_neg
    assert n_pos == "5V_P"
    assert n_neg == "5V_N"


def test_metrics_lookup_easyeda_internal_net_names() -> None:
    sim = SimulationResult(
        ok=True,
        sim_type="op",
        op_voltages={"1n52160": 2.631, "5v_p": 5.0},
    )
    evals = evaluate_targets(
        sim,
        [
            MetricTarget(name="dc_voltage", node="$1N52160", target_value=2.65, unit="V", tolerance_pct=3.0),
            MetricTarget(name="dc_voltage", node="5V+", target_value=5.0, unit="V", tolerance_pct=1.0),
        ],
    )
    assert all(e.passed for e in evals)
    assert evals[0].measured == pytest.approx(2.631)
    assert evals[1].measured == pytest.approx(5.0)


def test_runner_handles_dnp_potentiometer_and_unconnected_subckt_pin() -> None:
    sch = SchematicModel(
        project_name="dnp_pot_test",
        components=[
            _comp("R1", "NC", [("1", "VIN"), ("2", "VOUT")]),
            _comp("RV1", "B50K", [("1", "VIN"), ("2", "WIPER"), ("3", "GND")]),
            # 14-pin quad op-amp with pin 8 intentionally unconnected (only 13 pins present)
            _comp(
                "U10",
                "RS624XQ",
                [(str(i), "GND" if i == 11 else ("VCC" if i == 4 else f"N{i}")) for i in range(1, 15) if i != 8],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "WIPER": SchematicNet(name="WIPER", spice_node="WIPER"),
            "VCC": SchematicNet(name="VCC", spice_node="VCC"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 3.3}),
            StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 3.3}),
        ],
    )
    netlist = runner.build_netlist(sch, resolved, req)
    assert "SKIPPED DNP/NC component R1" in netlist
    assert "RV1_A VIN WIPER 25k" in netlist
    assert "RV1_B WIPER 0 25k" in netlist
    assert "R_NC_NC_U10_8 NC_U10_8 0 1G" in netlist


def test_subcircuit_extraction_isolates_digital_mcu_and_runs_eva_corners() -> None:
    sch = SchematicModel(
        project_name="mixed_signal_board",
        components=[
            _comp("R_TOP", "RT0603BRD0720KL", [("1", "VIN"), ("2", "VOUT")]),
            _comp("R_BOT", "RT0603BRD071KL", [("1", "VOUT"), ("2", "GND")]),
            _comp("CN14", "5012", [("1", "VOUT")]),
            _comp("U_MCU", "STM32G431RBT6", [("1", "VOUT"), ("2", "SWDIO"), ("3", "GND")]),
            _comp("R_DIG", "10k", [("1", "SWDIO"), ("2", "VCC")]),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "SWDIO": SchematicNet(name="SWDIO", spice_node="SWDIO"),
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    assert is_digital_boundary_component(sch.get_component("U_MCU")) is True
    sub = extract_analog_subcircuit(sch, seed_designators=["R_TOP"], max_hops=2)
    des_set = {c.designator for c in sub.components}
    assert {"R_TOP", "R_BOT"}.issubset(des_set)
    assert "U_MCU" not in des_set
    assert "R_DIG" not in des_set

    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")
    resolved = resolve_models(sub)
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 21.0})],
    )
    target = MetricTarget(name="dc_voltage", node="VOUT", target_value=1.0, unit="V", tolerance_pct=5.0)
    sens = rank_sensitivity(sub, resolved, req, target, runner)
    # CN14 test point must be excluded; R_TOP & R_BOT must have opposite-sign non-zero sensitivity
    sens_des = [s.designator for s in sens]
    assert "CN14" not in sens_des
    assert set(sens_des) == {"R_TOP", "R_BOT"}
    assert sens[0].sensitivity_pct * sens[1].sensitivity_pct < 0

    corners = hunt_worst_corners(sub, resolved, req, [target], runner, sensitivity=sens)
    names = {c.corner_name for c in corners}
    assert "EVA_Worst_Low" in names and "EVA_Worst_High" in names
    by_name = {c.corner_name: c.metrics[0].measured for c in corners}
    assert by_name["EVA_Worst_High"] > by_name["EVA_Worst_Low"]
