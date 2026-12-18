"""Regression tests for PDN rail filtering (PWRKEY exclusion), tiered PDN cap advice, and collapsible thermal HTML."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from qingpingdiao.analysis.multidomain.html_report import render_multidomain_html
from qingpingdiao.analysis.multidomain.pdn import (
    _build_pdn_cap_advice,
    analyze_multirail_pdn,
    analyze_pdn_impedance,
    discover_power_rails,
)
from qingpingdiao.analysis.multidomain.schemas import (
    DomainStatus,
    ThermalAuditResult,
    ThermalComponentResult,
)
from qingpingdiao.analysis.topology import (
    _check_missing_decoupling,
    _is_supply_rail,
    is_power_control_signal_name,
    is_signal_net_by_topology,
)
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
HIFI_BOARD_EPRO2 = (
    REPO_ROOT
    / "runs"
    / "oshwhub_pro"
    / "ProPrj_星火计划-桌面HiFi功放_2026-12-07.epro2"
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


def _make_thermal_item(
    idx: int,
    *,
    tj: float,
    status: DomainStatus,
    power_w: float = 0.0,
) -> ThermalComponentResult:
    return ThermalComponentResult(
        designator=f"R{idx:03d}",
        category="resistor",
        part_name="10k",
        package="0603",
        package_known=True,
        r_theta_ja_c_per_w=280.0,
        voltage_drop_v=0.0 if power_w == 0 else 3.3,
        current_a=0.0 if power_w == 0 else power_w / 3.3,
        power_w=power_w,
        ambient_temp_c=85.0,
        junction_temp_c=tj,
        margin_to_125c=round(125.0 - tj, 2),
        status=status,
        recommendation="正常" if status == "PASS" else "建议优化散热或升级封装",
    )


def _build_thermal_result(items: list[ThermalComponentResult]) -> ThermalAuditResult:
    fail_n = sum(1 for c in items if c.status == "FAIL")
    warn_n = sum(1 for c in items if c.status == "WARN")
    pass_n = sum(1 for c in items if c.status == "PASS")
    overall: DomainStatus = "FAIL" if fail_n > 0 else ("WARN" if warn_n > 0 else "PASS")
    hottest = max(items, key=lambda c: c.junction_temp_c) if items else None
    return ThermalAuditResult(
        ambient_temp_c=85.0,
        max_junction_temp_c=hottest.junction_temp_c if hottest else None,
        hottest_designator=hottest.designator if hottest else None,
        total_power_w=round(sum(c.power_w for c in items), 4),
        status=overall,
        fail_count=fail_n,
        warn_count=warn_n,
        pass_count=pass_n,
        components=items,
        summary=f"共评估 {len(items)} 个器件。",
    )


# ---------------------------------------------------------------------------
# 1. Control / button / enable / status signal exclusion vs genuine rails
# ---------------------------------------------------------------------------


CONTROL_SIGNAL_NAMES = [
    "PWRKEY",
    "PWRKEY_N",
    "BT_PWRKEY",
    "PWR_EN",
    "PWR_ENABLE",
    "PWR_ON",
    "PWR_OFF",
    "PWR_BTN",
    "PWR_BUTTON",
    "PWR_SW",
    "PWR_DIS",
    "PWR_SHDN",
    "PWR_OK",
    "PWR_GOOD",
    "PWR_PGOOD",
    "PWR_DET",
    "PWR_DETECT",
    "PWR_SENS",
    "PWR_SENSE",
    "PWR_MON",
    "PWR_LED",
    "PWR_IND",
    "PWR_CTRL",
    "PWR_CTL",
    "PWR_INT",
    "PWR_IRQ",
    "PWR_RST",
    "PWR_RESET",
    "PWR_STAT",
    "PWR_FLAG",
    "PWR_FAULT",
    "PWR_FLT",
    "PWR_PWM",
    "PWR_CLK",
    "PWR_TX",
    "PWR_RX",
    "PWR_SDA",
    "PWR_SCL",
    "VBUS_DET",
    "VBUSDET",
    "VCC_EN",
    "VCCEN",
    "5V_PG",
    "5VPG",
    "3V3_PGOOD",
    "12V_EN_N",
    "VDD_SHDN",
]

GENUINE_POWER_RAIL_NAMES = [
    "VCC",
    "VDD",
    "VDDBT",
    "VDDCORE",
    "VDDIO",
    "AVCC",
    "DVCC",
    "PVDD",
    "VBUS",
    "VBUS_IN",
    "VBUS_USB",
    "VBAT",
    "DCBUS",
    "DCBUS_IN",
    "VREG_3V3",
    "LDO_5V",
    "VCC_3.3V",
    "VCC_8V",
    "VCC_4V",
    "+5V",
    "5V+",
    "5V-",
    "+12V",
    "+12V_OPA",
    "12V",
    "5V",
    "3V3",
    "PWR",
    "PWR_5V",
    "PWR_IN",
]


def test_control_signals_excluded_and_genuine_rails_retained_in_topology_and_pdn() -> None:
    """Control/button/enable/status nets (e.g. PWRKEY, PWR_EN, VBUS_DET, 5V_PG) must never be power rails."""
    components: list[SchematicComponent] = []
    nets: dict[str, SchematicNet] = {
        "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
    }

    # Add control signals WITH 100 nF debounce caps & is_power=True to prove strict exclusion
    for idx, name in enumerate(CONTROL_SIGNAL_NAMES):
        nets[name] = SchematicNet(name=name, spice_node=f"SIG_{idx}", is_power=True)
        components.append(
            SchematicComponent(
                id=f"c_ctrl_{idx}",
                designator=f"C{idx + 1}",
                value="100nF",
                numeric_value=100e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", name, f"SIG_{idx}"), _pin("2", "2", "GND", "0")],
            )
        )
        components.append(
            SchematicComponent(
                id=f"r_ctrl_{idx}",
                designator=f"R{idx + 1}",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", name, f"SIG_{idx}"), _pin("2", "2", "GND", "0")],
            )
        )

    # Add genuine power rails (leave is_power=False as in .epro2 files to prove name discovery works too)
    offset = len(CONTROL_SIGNAL_NAMES) + 10
    for idx, name in enumerate(GENUINE_POWER_RAIL_NAMES):
        node = f"RAIL_{idx}"
        nets[name] = SchematicNet(name=name, spice_node=node, is_power=False)
        components.append(
            SchematicComponent(
                id=f"c_rail_{idx}",
                designator=f"C{offset + idx}",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", name, node), _pin("2", "2", "GND", "0")],
            )
        )

    # Add an LDO with genuine VIN and VOUT rails
    nets["VIN"] = SchematicNet(name="VIN", spice_node="VIN", is_power=True)
    nets["VOUT"] = SchematicNet(name="VOUT", spice_node="VOUT", is_power=False)
    components.extend(
        [
            SchematicComponent(
                id="u_ldo",
                designator="U1",
                value="AMS1117-3.3",
                pins=[
                    _pin("1", "GND", "GND", "0"),
                    _pin("2", "VOUT", "VOUT", "VOUT"),
                    _pin("3", "VIN", "VIN", "VIN"),
                ],
            ),
            SchematicComponent(
                id="c_vin",
                designator="C500",
                value="10uF",
                numeric_value=10e-6,
                pins=[_pin("1", "1", "VIN", "VIN"), _pin("2", "2", "GND", "0")],
            ),
            SchematicComponent(
                id="c_vout",
                designator="C501",
                value="10uF",
                numeric_value=10e-6,
                pins=[_pin("1", "1", "VOUT", "VOUT"), _pin("2", "2", "GND", "0")],
            ),
        ]
    )

    sch = SchematicModel(project_name="rail_filter_regression", components=components, nets=nets)

    for sig in CONTROL_SIGNAL_NAMES:
        assert is_power_control_signal_name(sig) is True, f"{sig} should be control signal"
        assert is_signal_net_by_topology(sch, sig) is True, f"{sig} must be signal net"
        assert _is_supply_rail(nets[sig], sch) is False, f"{sig} must not be supply rail"
        assert _is_supply_rail(nets[sig], None) is False, f"{sig} must not be supply rail (no schematic)"

    expected_rails = [*GENUINE_POWER_RAIL_NAMES, "VIN", "VOUT"]
    for rail in expected_rails:
        assert is_power_control_signal_name(rail) is False, f"{rail} falsely marked control signal"
        assert is_signal_net_by_topology(sch, rail) is False, f"{rail} falsely marked signal net"
        powered_net = nets[rail].model_copy(update={"is_power": True})
        assert _is_supply_rail(powered_net, sch) is True, f"{rail} must remain a supply rail"

    discovered = set(discover_power_rails(sch, max_rails=100))
    for sig in CONTROL_SIGNAL_NAMES:
        assert sig not in discovered, f"Control signal {sig} leaked into discovered power rails"
    for rail in expected_rails:
        assert rail in discovered, f"Genuine power rail {rail} missing from discovered rails"

    # Uncapped control signal must NEVER trigger MISSING_DECOUPLING
    sch_uncapped_ctrl = SchematicModel(
        project_name="uncapped_ctrl",
        components=[
            SchematicComponent(
                id="r_btn",
                designator="R1",
                value="10k",
                numeric_value=1e4,
                pins=[_pin("1", "1", "PWRKEY"), _pin("2", "2", "GND", "0")],
            )
        ],
        nets={
            "PWRKEY": SchematicNet(name="PWRKEY", spice_node="PWRKEY", is_power=True),
            "5V_PG": SchematicNet(name="5V_PG", spice_node="5V_PG", is_power=True),
            "VBUS_DET": SchematicNet(name="VBUS_DET", spice_node="VBUS_DET", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    assert _check_missing_decoupling(sch_uncapped_ctrl) == []


@pytest.mark.skipif(not HIFI_BOARD_EPRO2.is_file(), reason="HiFi board fixture not present")
def test_real_hifi_board_excludes_pwrkey_and_emits_realistic_pdn_advice() -> None:
    """Real desktop HiFi amp board must exclude PWRKEY, retain genuine rails, and avoid absurd MLCC sizing."""
    sch = parse_eprj3_project(HIFI_BOARD_EPRO2)

    assert is_signal_net_by_topology(sch, "PWRKEY") is True
    rails = discover_power_rails(sch, max_rails=20)
    assert "PWRKEY" not in rails
    for expected in ("PVDD", "VDDBT", "+5V", "+12V", "+12V_OPA", "VDDCORE", "VDDIO"):
        assert expected in rails, f"Missing genuine rail {expected} in {rails}"

    multi = analyze_multirail_pdn(sch, max_rails=10)
    assert "PWRKEY" not in multi.rails_scanned
    for res in multi.results:
        for rec in res.recommendations:
            assert " mF" not in rec, f"Absurd mF recommendation on {res.rail_net}: {rec}"
            assert not re.search(r"\b(?:[5-9]\d|\d{3,})\s*uF（0402/0603", rec), (
                f"Oversized >47uF cap paired with 0402/0603 MLCC on {res.rail_net}: {rec}"
            )


# ---------------------------------------------------------------------------
# 2. Realistic tiered PDN capacitor sizing advice
# ---------------------------------------------------------------------------


def test_pdn_cap_advice_tiers_never_pair_oversized_caps_with_0402_0603() -> None:
    """Verify all 4 PDN capacitor advice tiers across 100 nF, 22 uF, 150 uF, and 2.3 mF regimes."""
    # Tier 1: <= 10 uF -> 0402/0603 low-ESL MLCC
    adv_100n = _build_pdn_cap_advice(100e-9)
    assert "100 nF" in adv_100n
    assert "0402/0603 低 ESL MLCC" in adv_100n

    adv_10u = _build_pdn_cap_advice(10e-6)
    assert "10 uF" in adv_10u
    assert "0402/0603 低 ESL MLCC" in adv_10u

    # Tier 2: 10–47 uF -> 0805/1206 X5R/X7R MLCC + 100 nF (0402/0603)
    adv_22u = _build_pdn_cap_advice(22e-6)
    assert "22 uF（0805/1206 X5R/X7R MLCC）" in adv_22u
    assert "100 nF（0402/0603）" in adv_22u
    assert "22 uF（0402/0603" not in adv_22u

    adv_47u = _build_pdn_cap_advice(47e-6)
    assert "47 uF（0805/1206 X5R/X7R MLCC）" in adv_47u
    assert "47 uF（0402/0603" not in adv_47u

    # Tier 3: 47–470 uF -> low-ESR solid/tantalum/electrolytic bulk + 10 uF (0805/1206) + 100 nF (0402/0603)
    adv_150u = _build_pdn_cap_advice(150e-6)
    assert "150 uF 低 ESR 固态/钽/铝电解储能电容" in adv_150u
    assert "10 µF（0805/1206）" in adv_150u
    assert "100 nF（0402/0603）" in adv_150u
    assert "150 uF（0402/0603" not in adv_150u
    assert " mF" not in adv_150u

    # Tier 4: > 470 uF (e.g. 633 uF, 2.3 mF) -> 100–470 uF bulk + multi-stage + loop-L guidance, never mF
    for c_big in (633e-6, 2.3e-3):
        adv_big = _build_pdn_cap_advice(c_big)
        assert "100–470 µF 低 ESR 铝电解/固态聚合物储能电容" in adv_big
        assert "10 µF（0805/1206）" in adv_big
        assert "100 nF（0402/0603）" in adv_big
        assert "寄生电感 L" in adv_big
        assert " mF" not in adv_big
        assert "633 uF" not in adv_big
        assert "0402/0603 低 ESL MLCC" not in adv_big


def test_analyze_pdn_impedance_end_to_end_across_regimes() -> None:
    """End-to-end analyze_pdn_impedance emits realistic package advice across low-freq bulk and HF peaks."""
    # 1. Single 10 uF MLCC -> anti-resonance with VRM 200 nH near ~112 kHz -> c_ideal > 2 mF -> Tier 4 (no mF)
    sch_bulk_peak = SchematicModel(
        project_name="pdn_low_freq_peak",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="10uF",
                numeric_value=10e-6,
                footprint="C_0805",
                pins=[_pin("1", "1", "VCC_5V"), _pin("2", "2", "GND", "0")],
            ),
        ],
    )
    res_bulk = analyze_pdn_impedance(sch_bulk_peak, "VCC_5V", target_z_ohm=0.2)
    assert res_bulk.status == "FAIL"
    assert res_bulk.recommendations
    assert " mF" not in res_bulk.recommendations[0]
    assert "100–470 µF 低 ESR 铝电解/固态聚合物储能电容" in res_bulk.recommendations[0]

    # 2. Single 100 nF 0603 MLCC -> anti-resonance with VRM 200 nH near ~1.1 MHz -> c_ideal ~35 uF -> Tier 2
    sch_mid_peak = SchematicModel(
        project_name="pdn_mid_freq_peak",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100nF",
                numeric_value=100e-9,
                footprint="C_0603",
                pins=[_pin("1", "1", "VCC_3V3"), _pin("2", "2", "GND", "0")],
            ),
        ],
    )
    res_mid = analyze_pdn_impedance(sch_mid_peak, "VCC_3V3", target_z_ohm=0.5)
    assert res_mid.status == "FAIL"
    assert "0805/1206 X5R/X7R MLCC" in res_mid.recommendations[0]
    assert "35.1 uF（0402/0603" not in res_mid.recommendations[0]

    # 3. 100 uF electrolytic + 10 nF 0603 -> HF anti-resonance > 5 MHz -> c_ideal <= 10 uF -> Tier 1
    sch_hf_peak = SchematicModel(
        project_name="pdn_hf_peak",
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
    res_hf = analyze_pdn_impedance(sch_hf_peak, "VCC_3V3", target_z_ohm=0.5)
    assert res_hf.status == "FAIL"
    assert "0402/0603 低 ESL MLCC" in res_hf.recommendations[0]
    assert " mF" not in res_hf.recommendations[0]


# ---------------------------------------------------------------------------
# 3. Collapsible thermal table in multidomain HTML reports
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [8, 25])
def test_thermal_html_renders_flat_without_details_for_small_boards(count: int) -> None:
    """Boards with <= 25 thermal components render a flat table with no <details> collapse."""
    items = [
        _make_thermal_item(
            i + 1,
            tj=130.0 if i == 0 else (110.0 if i == 1 else 85.0 + (count - i) * 0.2),
            status="FAIL" if i == 0 else ("WARN" if i == 1 else "PASS"),
            power_w=0.2 if i < 2 else 0.001,
        )
        for i in range(count)
    ]
    thermal = _build_thermal_result(items)
    html_doc = render_multidomain_html("小板测试", thermal=thermal)

    assert '<html lang="zh-CN">' in html_doc
    assert "https://" not in html_doc
    assert "<script" not in html_doc.lower()
    assert "<link " not in html_doc.lower()
    assert '<details class="thermal-more">' not in html_doc
    for item in items:
        assert f"<code>{item.designator}</code>" in html_doc


def test_thermal_html_collapses_low_power_pass_tail_for_60_components() -> None:
    """Boards with > 25 parts keep all FAIL/WARN + top 20 hottest visible and collapse low-power PASS tail."""
    items: list[ThermalComponentResult] = []
    # 3 FAIL (R001-R003), 2 WARN (R004-R005), 55 PASS (R006-R060), descending by Tj
    for i in range(1, 61):
        if i <= 3:
            items.append(_make_thermal_item(i, tj=140.0 - i, status="FAIL", power_w=0.5))
        elif i <= 5:
            items.append(_make_thermal_item(i, tj=118.0 - i, status="WARN", power_w=0.15))
        elif i <= 20:
            items.append(_make_thermal_item(i, tj=100.0 - (i - 5) * 0.5, status="PASS", power_w=0.05))
        else:
            # Remaining 40 low-power PASS tail rows: max tail Tj = 89.5 °C (R021)
            tj_tail = 89.5 if i == 21 else 85.0
            items.append(_make_thermal_item(i, tj=tj_tail, status="PASS", power_w=0.0))

    thermal = _build_thermal_result(items)
    html_doc = render_multidomain_html("大型多轨板", thermal=thermal)

    assert '<html lang="zh-CN">' in html_doc
    assert "https://" not in html_doc
    assert "<script" not in html_doc.lower()
    assert "<link " not in html_doc.lower()

    marker = '<details class="thermal-more">'
    assert marker in html_doc
    before_details, details_chunk = html_doc.split(marker, maxsplit=1)
    assert "展开其余 40 颗低功耗 PASS 器件明细（最高结温 89.5 °C）" in details_chunk

    # Top 20 (all 3 FAIL + 2 WARN + 15 hottest PASS) live in the primary table only
    for i in range(1, 21):
        tag = f"<code>R{i:03d}</code>"
        assert tag in before_details, f"{tag} should be visible in primary table"
        assert tag not in details_chunk, f"{tag} must not be duplicated in <details>"

    # Remaining 40 PASS tail rows live inside <details> only
    for i in range(21, 61):
        tag = f"<code>R{i:03d}</code>"
        assert tag not in before_details, f"{tag} should be collapsed into <details>"
        assert tag in details_chunk, f"{tag} missing from <details>"


def test_thermal_html_keeps_all_fail_and_warn_visible_even_when_exceeding_top_20() -> None:
    """When > 20 components are FAIL/WARN, ALL FAIL/WARN remain in the primary table and only PASS tail collapses."""
    items: list[ThermalComponentResult] = []
    # 12 FAIL + 13 WARN (= 25 non-PASS) + 15 low-power PASS = 40 components
    for i in range(1, 41):
        if i <= 12:
            items.append(_make_thermal_item(i, tj=150.0 - i, status="FAIL", power_w=0.4))
        elif i <= 25:
            items.append(_make_thermal_item(i, tj=120.0 - (i - 12) * 0.5, status="WARN", power_w=0.1))
        else:
            items.append(_make_thermal_item(i, tj=85.4 if i == 26 else 85.0, status="PASS", power_w=0.0))

    thermal = _build_thermal_result(items)
    html_doc = render_multidomain_html("高告警密度板", thermal=thermal)

    marker = '<details class="thermal-more">'
    assert marker in html_doc
    before_details, details_chunk = html_doc.split(marker, maxsplit=1)
    assert "展开其余 15 颗低功耗 PASS 器件明细（最高结温 85.4 °C）" in details_chunk

    for i in range(1, 26):
        assert f"<code>R{i:03d}</code>" in before_details
        assert f"<code>R{i:03d}</code>" not in details_chunk
    for i in range(26, 41):
        assert f"<code>R{i:03d}</code>" not in before_details
        assert f"<code>R{i:03d}</code>" in details_chunk

    # If all 30 components are WARN (zero PASS tail), do not emit an empty <details>
    all_warn = [_make_thermal_item(i, tj=112.0, status="WARN", power_w=0.1) for i in range(1, 31)]
    html_no_tail = render_multidomain_html("全告警板", thermal=_build_thermal_result(all_warn))
    assert marker not in html_no_tail
