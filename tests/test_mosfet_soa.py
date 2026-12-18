"""Unit tests for v0.5.0 domestic/power MOSFET classification and SOA package fallback."""
from __future__ import annotations

import pytest

from qingpingdiao.analysis.optimizer import check_soa_derating
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.schemas import BranchStress, SimulationResult


@pytest.mark.parametrize(
    "part_name",
    [
        "NCE7560K",
        "HYG015N10",
        "STP55NF06",
        "IPD90N04",
        "BSC014N04",
        "FDS6680",
        "AON7408",
        "SUD50N04",
        "CRST030N10",
        "AP2302",
    ],
)
def test_domestic_and_power_mosfet_classification(part_name: str) -> None:
    """Q-prefixed domestic & power MOSFETs must classify as mosfet, not NPN BJT."""
    sch = SchematicModel(
        components=[
            SchematicComponent(
                id="q1",
                designator="Q1",
                value=part_name,
                manufacturer_part=part_name,
            )
        ]
    )
    report = resolve_models(sch)
    by_des = {m.designator: m for m in report.models}
    m = by_des["Q1"]
    assert m.part_type == "mosfet", f"{part_name} classified as {m.part_type}"
    assert m.confidence == "tier2_behavioral_macro"
    assert m.spice_prefix == "X"
    assert "NMOS" in m.subckt_or_model_card


@pytest.mark.parametrize("bjt_part", ["2N3904", "S8050", "BC547", "TIP41C", "2N2222CAP"])
def test_bjt_not_misclassified_as_mosfet(bjt_part: str) -> None:
    """Ensure BJT parts (including substring 'CAP') are not misclassified as AP* MOSFETs."""
    sch = SchematicModel(
        components=[
            SchematicComponent(
                id="q1",
                designator="Q1",
                value=bjt_part,
                manufacturer_part=bjt_part,
            )
        ]
    )
    report = resolve_models(sch)
    by_des = {m.designator: m for m in report.models}
    assert by_des["Q1"].part_type == "bjt"


def test_soa_derating_uuid_footprint_falls_back_to_mpn() -> None:
    """16/32-char .epro2 footprint UUID hashes must fall back to manufacturer_part SMD codes."""
    sch = SchematicModel(
        project_name="epro2_soa_fallback",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="20k",
                footprint="b6a01e0395f9f7e2",
                manufacturer_part="RT0603BRD0720KL",
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="10k",
                footprint="0123456789abcdef06030000deadbeef",
                manufacturer_part="0805W8F1002T5E_C17414",
            ),
        ],
    )
    sim = SimulationResult(
        ok=True,
        sim_type="op",
        branch_stresses=[
            # 0603 rated 0.1W (derated 0.06W): 0.01W -> PASS
            BranchStress(designator="R1", peak_voltage_v=5.0, rms_current_a=0.002, power_w=0.01),
            # 0805 rated 0.125W (derated 0.075W): 0.09W -> WARN (must NOT match 0603 inside UUID)
            BranchStress(designator="R2", peak_voltage_v=30.0, rms_current_a=0.003, power_w=0.09),
        ],
    )
    checks = check_soa_derating(sch, sim, power_derating=0.6, voltage_derating=0.7)
    by_des = {c.designator: c for c in checks}

    assert by_des["R1"].footprint == "0603"
    assert by_des["R1"].rated_power_w == pytest.approx(0.1)
    assert by_des["R1"].status == "PASS"

    assert by_des["R2"].footprint == "0805"
    assert by_des["R2"].rated_power_w == pytest.approx(0.125)
    assert by_des["R2"].status == "WARN"


def test_soa_derating_unknown_footprint_returns_warn_not_pass() -> None:
    """Unknown footprint with rated_power_w=None must report WARN, never PASS."""
    sch = SchematicModel(
        project_name="soa_unknown_fp",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="10k",
                footprint="b6a01e0395f9f7e2",
                manufacturer_part="CUSTOM_RES_10K",
            ),
            SchematicComponent(
                id="u1",
                designator="U1",
                value="LM358",
                footprint="",
                manufacturer_part="LM358DR",
            ),
        ],
    )
    sim = SimulationResult(
        ok=True,
        sim_type="op",
        branch_stresses=[
            BranchStress(designator="R1", peak_voltage_v=3.3, rms_current_a=0.00033, power_w=0.0011),
            BranchStress(designator="U1", peak_voltage_v=5.0, rms_current_a=0.001, power_w=0.005),
        ],
    )
    checks = check_soa_derating(sch, sim)
    by_des = {c.designator: c for c in checks}

    for des in ("R1", "U1"):
        assert by_des[des].rated_power_w is None
        assert by_des[des].status == "WARN"
        assert "未知封装" in by_des[des].recommendation
