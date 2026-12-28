"""Unit tests for JLCEDA schematic/project power-stage parameter extraction."""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.analysis.power_stage_extract import (
    ExtractedPowerStage,
    extract_power_stage_from_project,
    extract_power_stage_from_schematic,
)
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE6_EPRJ3 = REPO_ROOT / "benchmarks" / "case6_buck_pdn_4layer" / "case6_buck_pdn_4layer.eprj3"
LOCAL_FOC_EPRO2 = (
    REPO_ROOT
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_基于STM32G4的FOC电机驱动学习板_2026-12-07.epro2"
)


def _pin(num: str, net: str) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=num,
        net_name=net,
        spice_node="0" if net.upper() == "GND" else net,
        position=(0, 0),
    )


def test_extract_case6_buck_pdn_4layer() -> None:
    stage = extract_power_stage_from_project(CASE6_EPRJ3)
    assert isinstance(stage, ExtractedPowerStage)
    assert stage.detected is True
    assert stage.stage_kind == "buck"
    assert stage.inductor_designator == "L_BUCK"
    assert stage.capacitor_designator == "C_OUT1"
    assert stage.l_uh == pytest.approx(33.0, rel=1e-3)
    # 220u + 47u + 10u + 10u = 287uF
    assert stage.c_uf == pytest.approx(287.0, rel=1e-2)
    assert stage.v_in_v == pytest.approx(24.0)
    assert stage.v_target_v == pytest.approx(5.0)
    assert 0.0 < stage.r_esr_ohm < 0.5
    assert 0.0 < stage.r_dcr_ohm < 0.5
    assert stage.notes


def test_extract_synthetic_foc_current_sense() -> None:
    sch = SchematicModel(
        project_name="synthetic_foc",
        components=[
            SchematicComponent(
                id="r_shunt",
                designator="R_SHUNT",
                value="5mOhm",
                footprint="R2512",
                pins=[_pin("1", "IA_P"), _pin("2", "PGND")],
            ),
            SchematicComponent(
                id="u_csa",
                designator="U1",
                value="RS624",
                manufacturer_part="RS624XQ",
                pins=[
                    _pin("1", "CSA_OUT"),
                    _pin("2", "CSA_INM"),
                    _pin("3", "CSA_INP"),
                    _pin("4", "3V3"),
                    _pin("5", "GND"),
                ],
            ),
            SchematicComponent(
                id="r_in",
                designator="R1",
                value="1k",
                pins=[_pin("1", "IA_P"), _pin("2", "CSA_INM")],
            ),
            SchematicComponent(
                id="r_fb",
                designator="R2",
                value="20k",
                pins=[_pin("1", "CSA_OUT"), _pin("2", "CSA_INM")],
            ),
        ],
        nets={
            "24V": SchematicNet(name="24V", spice_node="24V", is_power=True),
            "3V3": SchematicNet(name="3V3", spice_node="3V3", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "PGND": SchematicNet(name="PGND", spice_node="0", is_ground=True),
            "IA_P": SchematicNet(name="IA_P", spice_node="IA_P"),
            "CSA_INM": SchematicNet(name="CSA_INM", spice_node="CSA_INM"),
            "CSA_INP": SchematicNet(name="CSA_INP", spice_node="CSA_INP"),
            "CSA_OUT": SchematicNet(name="CSA_OUT", spice_node="CSA_OUT"),
        },
    )

    stage = extract_power_stage_from_schematic(sch)
    assert stage.detected is True
    assert stage.stage_kind == "foc_current"
    assert stage.shunt_designator == "R_SHUNT"
    assert stage.r_shunt_ohm == pytest.approx(0.005, rel=1e-3)
    assert stage.csa_gain == pytest.approx(20.0, rel=1e-3)
    assert 0.0 < stage.v_target_v < stage.v_in_v


def test_extract_empty_schematic_returns_default_fallback() -> None:
    empty_sch = SchematicModel(project_name="empty_board", components=[], nets={})
    stage = extract_power_stage_from_schematic(empty_sch)

    assert stage.detected is False
    assert stage.stage_kind == "default_fallback"
    assert stage.v_in_v == pytest.approx(12.0)
    assert stage.v_target_v == pytest.approx(5.0)
    assert stage.l_uh == pytest.approx(47.0)
    assert stage.c_uf == pytest.approx(100.0)
    assert stage.notes
    assert any("默认" in n for n in stage.notes)


@pytest.mark.skipif(
    not LOCAL_FOC_EPRO2.is_file(),
    reason="Local real-world STM32G4 FOC .epro2 archive not present",
)
def test_extract_local_real_foc_epro2() -> None:
    stage = extract_power_stage_from_project(LOCAL_FOC_EPRO2)
    assert isinstance(stage, ExtractedPowerStage)
    assert stage.detected is True
    assert stage.stage_kind in {"buck", "foc_current"}
    assert 0.0 < stage.v_target_v < stage.v_in_v
    assert stage.r_shunt_ohm is not None
    assert 0.0005 <= stage.r_shunt_ohm <= 0.05
    assert stage.csa_gain == pytest.approx(20.0, rel=1e-2)
    assert stage.notes
