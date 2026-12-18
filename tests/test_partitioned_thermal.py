"""Phase 1.1 (#12) 电源域分区热-电结温仿真与多轨电压推断单元测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.analysis.multidomain import (
    ThermalAuditResult,
    ThermalPartitionSummary,
    render_multidomain_html,
    run_partitioned_thermal_audit,
)
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet
from qingpingdiao.pipelines import infer_rail_voltage
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
)

_XM_POWER_KIT = (
    Path(__file__).resolve().parent.parent
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一_2026-12-07.epro2"
)


def _pin(num: str, name: str, net: str, spice_node: str | None = None) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node=spice_node if spice_node is not None else ("0" if net.upper() == "GND" else net),
        position=(0, 0),
    )


@pytest.mark.parametrize(
    ("net_name", "expected_v"),
    [
        # Positive standard voltages & backwards-compatible inputs
        ("1.2V", 1.2),
        ("VDD_1V2", 1.2),
        ("1.8V", 1.8),
        ("VDD_1V8", 1.8),
        ("+1.8", 1.8),
        ("2.5V", 2.5),
        ("VREF_2V5", 2.5),
        ("3.3V", 3.3),
        ("VCC_3.3V", 3.3),
        ("VDD_3V3", 3.3),
        ("V3V3", 3.3),
        ("DMM_3V3", 3.3),
        ("5V", 5.0),
        ("LDO_5V", 5.0),
        ("VCC_8V", 8.0),
        ("8V", 8.0),
        ("9V", 9.0),
        ("V9", 9.0),
        ("+9", 9.0),
        ("12V", 12.0),
        ("VIN_12V", 12.0),
        ("V12_IN", 12.0),
        ("+12", 12.0),
        ("15V", 15.0),
        ("VCC_15V", 15.0),
        ("24V", 24.0),
        ("VIN_24V", 24.0),
        ("V24", 24.0),
        ("+24", 24.0),
        ("48V", 48.0),
        ("DCBUS_48V", 48.0),
        ("VCC", 5.0),
        ("VIN", 5.0),
        ("VBUS", 5.0),
        ("VCC-5V", 5.0),
        # Negative power rails
        ("5V-", -5.0),
        ("-5V", -5.0),
        ("VCC_-5V", -5.0),
        ("N5V", -5.0),
        ("-12V", -12.0),
        ("12V-", -12.0),
        ("N12V", -12.0),
        ("-15V", -15.0),
        ("15V-", -15.0),
        ("VEE_15V", -15.0),
        ("VEE_12V", -12.0),
        ("AVEE", -5.0),
        ("VEE", -5.0),
        ("-3.3V", -3.3),
        ("3V3-", -3.3),
    ],
)
def test_infer_rail_voltage_positive_and_negative_rails(net_name: str, expected_v: float) -> None:
    """Verify infer_rail_voltage parses positive, negative, and backwards-compatible rail names."""
    assert infer_rail_voltage(net_name) == pytest.approx(expected_v, abs=1e-6)


def _build_synthetic_multirail_board() -> SchematicModel:
    """Build a 3-rail board (+8V, +3.3V, -5V) with real resistive loads and decoupling caps."""
    return SchematicModel(
        project_name="多轨分区测试板",
        components=[
            # VCC_8V domain: 100 ohm 0805 load -> P = 64/100 = 0.64W, Tj = 85 + 0.64*200 = 213°C (FAIL)
            SchematicComponent(
                id="r_8v",
                designator="R1",
                value="100",
                numeric_value=100.0,
                footprint="R_0805",
                pins=[_pin("1", "1", "VCC_8V"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_8v",
                designator="C1",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "VCC_8V"), _pin("2", "2", "GND", "0")],
            ),
            # VCC_3.3V domain: 100 ohm 0603 load -> P = 10.89/100 = 0.1089W, Tj = 85 + 30.49 = 115.49°C (WARN)
            SchematicComponent(
                id="r_3v3",
                designator="R2",
                value="100",
                numeric_value=100.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "VCC_3.3V", "VCC_3_3V"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_3v3",
                designator="C2",
                value="100nF",
                numeric_value=100e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_3.3V", "VCC_3_3V"), _pin("2", "2", "GND", "0")],
            ),
            # 5V- negative domain: 200 ohm 0603 load -> P = 25/200 = 0.125W, Tj = 85 + 35 = 120.0°C (WARN)
            SchematicComponent(
                id="r_neg5",
                designator="R3",
                value="200",
                numeric_value=200.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "5V-", "5V_N"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_neg5",
                designator="C3",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "5V-", "5V_N"), _pin("2", "2", "GND", "0")],
            ),
            # Cross-rail resistor bridging VCC_8V and VCC_3.3V (appears in both subcircuits -> dedup keeps max power)
            SchematicComponent(
                id="r_shared",
                designator="R4",
                value="500",
                numeric_value=500.0,
                footprint="R_0805",
                pins=[
                    _pin("1", "1", "VCC_8V"),
                    _pin("2", "2", "VCC_3.3V", "VCC_3_3V"),
                ],
            ),
        ],
        nets={
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "VCC_8V": SchematicNet(name="VCC_8V", spice_node="VCC_8V", is_power=True),
            "VCC_3.3V": SchematicNet(name="VCC_3.3V", spice_node="VCC_3_3V", is_power=True),
            "5V-": SchematicNet(name="5V-", spice_node="5V_N", is_power=True),
        },
    )


def test_partitioned_thermal_stage1_fast_path_when_whole_board_converges() -> None:
    """When Stage 1 whole-board DC OP converges with >=1 thermal component, return normal non-partitioned result."""
    sch = SchematicModel(
        project_name="单轨快路径板",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="100",
                numeric_value=100.0,
                footprint="R_1206",
                pins=[_pin("1", "1", "VCC_5V"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "VCC_5V": SchematicNet(name="VCC_5V", spice_node="VCC_5V", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()

    res = run_partitioned_thermal_audit(sch, resolved, runner, ambient_temp_c=85.0)
    assert isinstance(res, ThermalAuditResult)
    assert res.partitioned is False
    assert res.partitions == []
    assert res.status == "WARN"  # P=0.25W * 140 = 35°C -> Tj = 120°C
    assert res.hottest_designator == "R1"
    assert res.max_junction_temp_c == pytest.approx(120.0, abs=1.0)


def test_partitioned_thermal_multi_rail_fallback_merges_and_renders_html() -> None:
    """When Stage 1 whole-board OP fails, Stage 2 partitions by rail, runs real ngspice, merges & deduplicates."""
    sch = _build_synthetic_multirail_board()
    resolved = resolve_models(sch)
    real_runner = NgspiceRunner()

    class _Stage1FailRunner:
        """Simulates whole-board DC OP non-convergence while delegating rail subcircuits to real ngspice."""

        def run_schematic(
            self,
            model: SchematicModel,
            model_res: ModelResolutionReport,
            request: SimulationRequest,
        ) -> SimulationResult:
            if not model.project_name.endswith("_subckt"):
                return SimulationResult(
                    ok=False,
                    sim_type="op",
                    error="Error: Transient op failed, timestep too small",
                    skipped_unparsed=["R99 (MYSTERY)"],
                )
            return real_runner.run_schematic(model, model_res, request)

    th = run_partitioned_thermal_audit(
        sch,
        resolved,
        _Stage1FailRunner(),  # type: ignore[arg-type]
        ambient_temp_c=85.0,
    )
    assert th.partitioned is True
    assert len(th.partitions) == 3
    by_rail = {p.rail_name: p for p in th.partitions}
    assert set(by_rail.keys()) == {"VCC_8V", "VCC_3.3V", "5V-"}
    assert by_rail["VCC_8V"].excitation_v == pytest.approx(8.0)
    assert by_rail["VCC_3.3V"].excitation_v == pytest.approx(3.3)
    assert by_rail["5V-"].excitation_v == pytest.approx(-5.0)
    assert all(p.converged for p in th.partitions)
    assert all(not p.degraded_passive_only for p in th.partitions)

    # Deduplicated component merge across all 3 rails
    by_des = {c.designator: c for c in th.components}
    assert set(by_des.keys()) >= {"R1", "R2", "R3"}
    assert len(th.components) == len(by_des)  # strictly unique designators
    assert by_des["R1"].power_w == pytest.approx(0.64, rel=0.03)
    assert by_des["R2"].power_w == pytest.approx(0.1089, rel=0.03)
    assert by_des["R3"].power_w == pytest.approx(0.125, rel=0.03)
    assert th.hottest_designator == "R1"
    assert th.max_junction_temp_c == pytest.approx(213.0, abs=1.5)
    assert th.status == "FAIL"
    assert th.fail_count >= 1
    assert "R99 (MYSTERY)" in th.skipped_unparsed

    # Offline Chinese HTML renders partition table with zero CDN
    html_doc = render_multidomain_html("多轨分区测试板", thermal=th)
    assert '<html lang="zh-CN">' in html_doc
    assert "https://" not in html_doc
    assert "<script" not in html_doc.lower()
    assert "<link " not in html_doc.lower()
    assert "电源域分区热收敛明细" in html_doc
    assert "VCC_8V" in html_doc
    assert "VCC_3.3V" in html_doc
    assert "5V-" in html_doc
    assert "已收敛" in html_doc


def test_partitioned_thermal_degraded_passive_only_retry_and_html_banner() -> None:
    """When a rail fails with nonlinear discretes, retry passive+linear only, flag degraded_passive_only, never fake."""
    sch = SchematicModel(
        project_name="非线性降级测试板",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value="100",
                numeric_value=100.0,
                footprint="R_0805",
                pins=[_pin("1", "1", "VCC_12V"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="d1",
                designator="D1",
                value="SS34",
                manufacturer_part="SS34",
                footprint="SMA",
                pins=[_pin("1", "A", "VCC_12V"), _pin("2", "K", "NODE_D")],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="1k",
                numeric_value=1000.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "NODE_D"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "VCC_12V": SchematicNet(name="VCC_12V", spice_node="VCC_12V", is_power=True),
            "NODE_D": SchematicNet(name="NODE_D", spice_node="NODE_D"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    real_runner = NgspiceRunner()

    class _NonlinearFailRunner:
        """Fails whenever diode D1 is present; runs real ngspice once D1 is stripped in passive fallback."""

        def run_schematic(
            self,
            model: SchematicModel,
            model_res: ModelResolutionReport,
            request: SimulationRequest,
        ) -> SimulationResult:
            if any(c.designator == "D1" for c in model.components):
                return SimulationResult(
                    ok=False,
                    sim_type="op",
                    error="Error: Transient op failed, timestep too small",
                )
            return real_runner.run_schematic(model, model_res, request)

    th = run_partitioned_thermal_audit(
        sch,
        resolved,
        _NonlinearFailRunner(),  # type: ignore[arg-type]
        ambient_temp_c=85.0,
    )
    assert th.partitioned is True
    assert len(th.partitions) == 1
    part = th.partitions[0]
    assert isinstance(part, ThermalPartitionSummary)
    assert part.rail_name == "VCC_12V"
    assert part.excitation_v == pytest.approx(12.0)
    assert part.converged is True
    assert part.degraded_passive_only is True
    assert part.evaluated_components == len(th.components)
    assert part.evaluated_components >= 1
    assert "降级" in part.note
    assert len(th.degradation_notes) == 1
    assert "VCC_12V" in th.degradation_notes[0]

    # R1 evaluated with real physics (12^2/100 = 1.44W); stripped nonlinear D1 is NEVER fabricated
    by_des = {c.designator: c for c in th.components}
    assert "D1" not in by_des
    assert "R1" in by_des
    assert by_des["R1"].power_w == pytest.approx(1.44, rel=0.02)
    if "R2" in by_des:
        assert by_des["R2"].power_w == pytest.approx(0.0, abs=1e-6)
    assert th.status == "FAIL"

    html_doc = render_multidomain_html("非线性降级测试板", thermal=th)
    assert "分区降级与收敛提示" in html_doc
    assert "电源域分区热收敛明细" in html_doc
    assert "降级收敛（无源/线性）" in html_doc
    assert "https://" not in html_doc


def test_partitioned_thermal_stage1_converged_unenergized_rails_falls_through() -> None:
    """When Stage 1 converges on a multi-rail board but leaves downstream rails at 0V / 0W, Stage 2 must energize all rails."""
    sch = SchematicModel(
        project_name="下游电源轨未激励板",
        components=[
            # Primary VIN only connects to an unmodeled PMIC U1 (0W in Stage 1 whole-board OP)
            SchematicComponent(
                id="u_pmic",
                designator="U1",
                value="CUSTOM_ASIC_PMIC",
                manufacturer_part="CUSTOM_ASIC_PMIC",
                footprint="QFN-16",
                pins=[
                    _pin("1", "VIN", "VIN"),
                    _pin("2", "VOUT", "VCC_3.3V", "VCC_3_3V"),
                    _pin("3", "VNEG", "5V-", "5V_N"),
                    _pin("4", "GND", "GND", "0"),
                ],
            ),
            SchematicComponent(
                id="c_vin",
                designator="C1",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "VIN"), _pin("2", "2", "GND", "0")],
            ),
            # Downstream 3.3V load (0V in Stage 1, 3.3V -> 0.1089W in Stage 2)
            SchematicComponent(
                id="r_3v3",
                designator="R1",
                value="100",
                numeric_value=100.0,
                footprint="R_0603",
                pins=[_pin("1", "1", "VCC_3.3V", "VCC_3_3V"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_3v3",
                designator="C2",
                value="100nF",
                numeric_value=100e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_3.3V", "VCC_3_3V"), _pin("2", "2", "GND", "0")],
            ),
            # Downstream -5V load (0V in Stage 1, -5V -> 0.25W in Stage 2)
            SchematicComponent(
                id="r_neg5",
                designator="R2",
                value="100",
                numeric_value=100.0,
                footprint="R_0805",
                pins=[_pin("1", "1", "5V-", "5V_N"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_neg5",
                designator="C3",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "5V-", "5V_N"), _pin("2", "2", "GND", "0")],
            ),
        ],
        nets={
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True),
            "VCC_3.3V": SchematicNet(name="VCC_3.3V", spice_node="VCC_3_3V", is_power=True),
            "5V-": SchematicNet(name="5V-", spice_node="5V_N", is_power=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()

    # Real Stage 1 converges (ok=True) with VIN=5V and R1/R2 at 0V (0W); Stage 2 must kick in and energize all rails
    th = run_partitioned_thermal_audit(sch, resolved, runner, ambient_temp_c=85.0)
    assert th.partitioned is True
    assert th.total_power_w > 0.3
    by_des = {c.designator: c for c in th.components}
    assert by_des["R1"].power_w == pytest.approx(0.1089, rel=0.03)
    assert by_des["R2"].power_w == pytest.approx(0.25, rel=0.03)
    assert th.hottest_designator == "R2"
    assert th.max_junction_temp_c == pytest.approx(135.0, abs=1.5)
    assert th.status == "FAIL"


def test_partitioned_thermal_all_fail_returns_honest_na() -> None:
    """When both whole-board and every rail partition fail DC OP, honestly return status='N/A' and max_tj=None."""
    sch = _build_synthetic_multirail_board()
    resolved = resolve_models(sch)

    class _AlwaysFailRunner:
        def run_schematic(
            self,
            model: SchematicModel,
            model_res: ModelResolutionReport,
            request: SimulationRequest,
        ) -> SimulationResult:
            return SimulationResult(
                ok=False,
                sim_type="op",
                error="Error: Transient op failed, timestep too small",
            )

    th = run_partitioned_thermal_audit(
        sch,
        resolved,
        _AlwaysFailRunner(),  # type: ignore[arg-type]
        ambient_temp_c=85.0,
    )
    assert th.partitioned is True
    assert th.status == "N/A"
    assert th.max_junction_temp_c is None
    assert th.hottest_designator is None
    assert th.total_power_w == 0.0
    assert th.components == []
    assert len(th.partitions) == 3
    assert all(not p.converged and p.evaluated_components == 0 for p in th.partitions)
    assert len(th.degradation_notes) == 3

    html_doc = render_multidomain_html("全部未收敛测试板", thermal=th)
    assert "未收敛 / 无数据 (N/A)" in html_doc
    assert "电源域分区热收敛明细" in html_doc
    assert "分区降级与收敛提示" in html_doc
    assert "—" in html_doc


@pytest.mark.skipif(not _XM_POWER_KIT.is_file(), reason="XM_POWER_KIT real board archive not present")
def test_partitioned_thermal_real_board_xm_power_kit() -> None:
    """Real 385-part XM_POWER_KIT board must converge via rail-domain partitioning with real Tj (not N/A)."""
    sch = parse_eprj3_project(_XM_POWER_KIT)
    resolved = resolve_models(sch)
    runner = NgspiceRunner()

    th = run_partitioned_thermal_audit(sch, resolved, runner, ambient_temp_c=85.0)
    assert th.partitioned is True
    assert th.status != "N/A"
    assert th.max_junction_temp_c is not None
    assert th.max_junction_temp_c > 85.0
    assert th.hottest_designator is not None
    assert len(th.components) >= 20
    assert sum(1 for p in th.partitions if p.converged) >= 4

    by_rail = {p.rail_name: p for p in th.partitions}
    if "5V-" in by_rail:
        assert by_rail["5V-"].excitation_v == pytest.approx(-5.0)
    if "VCC_8V" in by_rail:
        assert by_rail["VCC_8V"].excitation_v == pytest.approx(8.0)

    html_doc = render_multidomain_html(sch.project_name, thermal=th)
    assert "电源域分区热收敛明细" in html_doc
    assert "https://" not in html_doc
    assert "<script" not in html_doc.lower()
