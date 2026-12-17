"""Unit tests for v1.1.0 correctness hardening and architecture improvements."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from qingpingdiao.analysis.multidomain import analyze_junction_thermal, render_multidomain_html
from qingpingdiao.analysis.root_cause import _component_nominal_value, rank_sensitivity
from qingpingdiao.analysis.schemas import MetricTarget
from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES
from qingpingdiao.eda.eprj3_parser import decode_smd_mpn_value, extract_plaintext_passive_value
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet
from qingpingdiao.pipelines import infer_rail_voltage, pick_primary_pdn_rail
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, SimulationResult, StimulusSpec


def test_thermal_unconverged_returns_na_not_pass() -> None:
    """Unconverged DC OP must yield status='N/A' and max_junction_temp_c=None (never PASS)."""
    model = SchematicModel(project_name="empty", project_path="empty.eprj3")
    failed_sim = SimulationResult(ok=False, sim_type="op", error="singular matrix")
    th = analyze_junction_thermal(model, failed_sim, ambient_temp_c=85.0)
    assert th.status == "N/A"
    assert th.max_junction_temp_c is None
    assert "未收敛" in th.summary

    html_out = render_multidomain_html("empty", thermal=th)
    assert "未收敛 / 无数据 (N/A)" in html_out
    assert "—" in html_out
    assert "85.0 °C" not in html_out


def test_runner_skips_unparsed_passive_instead_of_fabricating_10k() -> None:
    """Scheme A: unparsed passive values must be skipped and recorded, never guessed as 10k/100n/10u."""
    model = SchematicModel(
        project_name="unparsed",
        project_path="unparsed.eprj3",
        components=[
            SchematicComponent(
                id="c1",
                designator="R1",
                value="MYSTERY_PART",
                pins=[
                    PinConnection(pin_number="1", net_name="VCC", spice_node="VCC", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(10, 0)),
                ],
            )
        ],
        nets={
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True, members=["R1.1"]),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["R1.2"]),
        },
    )
    resolved = resolve_models(model)
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="V1", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0})],
    )
    runner = NgspiceRunner()
    netlist = runner.build_netlist(model, resolved, req)
    assert "SKIPPED UNPARSED passive R1" in netlist
    assert " 10k" not in netlist

    r1 = model.get_component("R1")
    assert r1 is not None
    assert _component_nominal_value(r1, passive_kind="R") is None


@pytest.mark.parametrize(
    ("text", "des", "expected"),
    [
        ("100nF ±10% 50V X7R 0603", "C1", 100e-9),
        ("10kΩ ±1% 1/10W 0603", "R1", 10000.0),
        ("4.7uH ±20% 2.1A", "L1", 4.7e-6),
        ("贴片电容 22µF 16V", "C2", 22e-6),
    ],
)
def test_extract_plaintext_passive_value(text: str, des: str, expected: float) -> None:
    val = extract_plaintext_passive_value(text, des)
    assert val is not None
    assert val == pytest.approx(expected, rel=1e-3)


@pytest.mark.parametrize(
    ("mpn", "des", "expected"),
    [
        ("FN18X103K500PSG", "C10", 10e-9),
        ("CAI0603C0G120J500JT", "C26", 12e-12),
        ("HGC1206R5106K500NSPJ", "C30", 10e-6),
        ("TCC1206X7R105M500HT", "C32", 1e-6),
        ("HV1H476M0607PZ", "C35", 47e-6),
        ("MA50V100M8X12", "C29", 100e-6),
    ],
)
def test_extended_capacitor_mpn_decoders(mpn: str, des: str, expected: float) -> None:
    val = decode_smd_mpn_value(mpn, des)
    assert val is not None
    assert val == pytest.approx(expected, rel=1e-3)


def test_rank_sensitivity_reuses_base_sim() -> None:
    """When base_sim is supplied, rank_sensitivity must not re-run the nominal simulation."""
    model = SchematicModel(project_name="reuse", project_path="reuse.eprj3")
    resolved = resolve_models(model)
    req = SimulationRequest(sim_type="op")
    target = MetricTarget(name="dc_voltage", node="OUT", target_value=2.5, unit="V", tolerance_pct=5.0)
    base_sim = SimulationResult(ok=True, sim_type="op", op_voltages={"OUT": 2.5})
    mock_runner = MagicMock(spec=NgspiceRunner)

    items = rank_sensitivity(model, resolved, req, target, mock_runner, base_sim=base_sim)
    assert items == []
    mock_runner.run_schematic.assert_not_called()


def test_shared_constants_and_pipelines() -> None:
    assert "DNP" in DNP_COMPONENT_VALUES and "NC" in DNP_COMPONENT_VALUES
    assert infer_rail_voltage("VDD_3V3") == 3.3
    assert infer_rail_voltage("VIN_24V") == 24.0
    m = SchematicModel(project_name="p", project_path="p.eprj3")
    assert pick_primary_pdn_rail(m) == "VCC"


def test_skipped_unparsed_banner_rendered_in_html() -> None:
    """HTML reports must display the amber zero-guessing banner when passives were skipped."""
    from qingpingdiao.analysis.report import render_html_report
    from qingpingdiao.analysis.schemas import DiagnosticReportData

    failed_sim = SimulationResult(
        ok=False, sim_type="op", skipped_unparsed=["R1 (MYSTERY)", "C9 (UNKNOWN)"]
    )
    th = analyze_junction_thermal(
        SchematicModel(project_name="m", project_path="m.eprj3"), failed_sim
    )
    assert th.skipped_unparsed == ["R1 (MYSTERY)", "C9 (UNKNOWN)"]
    md_html = render_multidomain_html("m", thermal=th)
    assert "零猜值提醒" in md_html
    assert "R1 (MYSTERY)" in md_html

    diag = DiagnosticReportData(
        project_name="m",
        goal_summary="g",
        passed=True,
        skipped_unparsed=["L3 (NO_VAL)"],
    )
    diag_html = render_html_report(diag)
    assert "零猜值提醒" in diag_html
    assert "L3 (NO_VAL)" in diag_html
