"""Tests for QingPingDiao v0.7: Firmware Calibration C Header Generator & LCSC SMT Basic/Extended BOM ECO."""
from __future__ import annotations

import csv
import math
from pathlib import Path

import pytest

from qingpingdiao.analysis.firmware_cal import generate_firmware_cal_patch
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.lcsc_catalog import (
    BOM_ECO_CSV_HEADERS,
    OFFLINE_LCSC_CATALOG,
    SMT_LIBRARY_BASIC,
    SMT_LIBRARY_EXTENDED,
    SMT_LIBRARY_UNLISTED,
    build_bom_eco_items,
    export_lcsc_bom_eco_csv,
    lookup_lcsc_catalog,
    match_lcsc_part,
)
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet

CASE5_EPRJ3 = Path("benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3")


def _pin(num: str, name: str, net: str, spice_node: str | None = None) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node=spice_node or ("0" if net.upper() == "GND" else net),
        position=(0, 0),
        connected=True,
    )


def _make_divider_and_opamp_schematic() -> SchematicModel:
    """Build a realistic SchematicModel with a voltage divider, non-inverting op-amp, and inverting op-amp."""
    nets = {
        "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        "VCC_5V": SchematicNet(name="VCC_5V", spice_node="VCC_5V", is_power=True),
        "VBAT_IN": SchematicNet(name="VBAT_IN", spice_node="VBAT_IN"),
        "ADC_VBAT": SchematicNet(name="ADC_VBAT", spice_node="ADC_VBAT"),
        "VSENSOR": SchematicNet(name="VSENSOR", spice_node="VSENSOR"),
        "U1_INN": SchematicNet(name="U1_INN", spice_node="U1_INN"),
        "U1_OUT": SchematicNet(name="U1_OUT", spice_node="U1_OUT"),
        "VSHUNT": SchematicNet(name="VSHUNT", spice_node="VSHUNT"),
        "U2_INN": SchematicNet(name="U2_INN", spice_node="U2_INN"),
        "U2_OUT": SchematicNet(name="U2_OUT", spice_node="U2_OUT"),
        "R_ISO_A": SchematicNet(name="R_ISO_A", spice_node="R_ISO_A"),
        "R_ISO_B": SchematicNet(name="R_ISO_B", spice_node="R_ISO_B"),
    }
    components = [
        # 电阻分压采样级：VBAT_IN --R65(20k)--> ADC_VBAT --R66(10k)--> GND
        SchematicComponent(
            id="c_r65",
            designator="R65",
            value="20k",
            numeric_value=20_000.0,
            footprint="R0603",
            pins=[_pin("1", "1", "VBAT_IN"), _pin("2", "2", "ADC_VBAT")],
        ),
        SchematicComponent(
            id="c_r66",
            designator="R66",
            value="10k",
            numeric_value=10_000.0,
            footprint="R0603",
            pins=[_pin("1", "1", "ADC_VBAT"), _pin("2", "2", "GND")],
        ),
        # 运放同相放大级：U1 (LM358), Rf=R10(30k), Rg=R11(10k) -> G_before = 1 + 30k/10k = 4.0
        SchematicComponent(
            id="c_u1",
            designator="U1",
            value="LM358",
            pins=[
                _pin("3", "IN+", "VSENSOR"),
                _pin("2", "IN-", "U1_INN"),
                _pin("1", "OUT", "U1_OUT"),
                _pin("8", "VCC", "VCC_5V"),
                _pin("4", "GND", "GND"),
            ],
        ),
        SchematicComponent(
            id="c_r10",
            designator="R10",
            value="30k",
            numeric_value=30_000.0,
            footprint="R0603",
            pins=[_pin("1", "1", "U1_OUT"), _pin("2", "2", "U1_INN")],
        ),
        SchematicComponent(
            id="c_r11",
            designator="R11",
            value="10k",
            numeric_value=10_000.0,
            footprint="R0603",
            pins=[_pin("1", "1", "U1_INN"), _pin("2", "2", "GND")],
        ),
        # 运放反相放大级：U2 (OPA2333, 5-pin unnamed SPICE style), Rf=R20(20k), Rg=R21(10k) -> |G_before| = 2.0
        SchematicComponent(
            id="c_u2",
            designator="U2",
            value="OPA2333",
            pins=[
                _pin("1", "", "GND"),
                _pin("2", "", "U2_INN"),
                _pin("3", "", "VCC_5V"),
                _pin("4", "", "GND"),
                _pin("5", "", "U2_OUT"),
            ],
        ),
        SchematicComponent(
            id="c_r20",
            designator="R20",
            value="20k",
            numeric_value=20_000.0,
            footprint="R0603",
            pins=[_pin("1", "1", "U2_OUT"), _pin("2", "2", "U2_INN")],
        ),
        SchematicComponent(
            id="c_r21",
            designator="R21",
            value="10k",
            numeric_value=10_000.0,
            footprint="R0603",
            pins=[_pin("1", "1", "VSHUNT"), _pin("2", "2", "U2_INN")],
        ),
        # 独立串联电阻（不构成标准分压或运放增益级）
        SchematicComponent(
            id="c_r99",
            designator="R99",
            value="100",
            numeric_value=100.0,
            footprint="R0603",
            pins=[_pin("1", "1", "R_ISO_A"), _pin("2", "2", "R_ISO_B")],
        ),
    ]
    return SchematicModel(
        project_name="v07_sensor_board",
        sheets=["main"],
        components=components,
        nets=nets,
    )


def test_firmware_cal_voltage_divider_exact_math_and_c_header(tmp_path: Path) -> None:
    sch = _make_divider_and_opamp_schematic()
    out_h = tmp_path / "inc" / "qpd_board_cal_patch.h"

    patch = generate_firmware_cal_patch(
        sch,
        {"R65": "16k"},
        adc_bits=12,
        vref_v=3.3,
        out_path=out_h,
    )

    assert len(patch.stages) == 1
    st = patch.stages[0]
    assert st.stage_type == "voltage_divider"
    assert st.primary_resistor == "R65"
    assert st.secondary_resistor == "R66"
    assert st.input_net == "VBAT_IN"
    assert st.output_net == "ADC_VBAT"

    # Before: G = 10k / (20k + 10k) = 1/3; After: G = 10k / (16k + 10k) = 10/26
    expected_g_before = 10_000.0 / 30_000.0
    expected_g_after = 10_000.0 / 26_000.0
    expected_vfs_before = 3.3 / expected_g_before
    expected_vfs_after = 3.3 / expected_g_after
    expected_lsb_before = expected_vfs_before / 4095.0
    expected_lsb_after = expected_vfs_after / 4095.0
    expected_pct = (expected_g_after - expected_g_before) / expected_g_before * 100.0

    assert math.isclose(st.gain_before, expected_g_before, rel_tol=1e-9)
    assert math.isclose(st.gain_after, expected_g_after, rel_tol=1e-9)
    assert math.isclose(st.full_scale_before_v, expected_vfs_before, rel_tol=1e-9)
    assert math.isclose(st.full_scale_after_v, expected_vfs_after, rel_tol=1e-9)
    assert math.isclose(st.lsb_scale_before_v, expected_lsb_before, rel_tol=1e-9)
    assert math.isclose(st.lsb_scale_after_v, expected_lsb_after, rel_tol=1e-9)
    assert math.isclose(st.gain_change_pct, expected_pct, rel_tol=1e-9)

    # C/C++ header assertions
    assert out_h.is_file()
    header = out_h.read_text(encoding="utf-8")
    assert header == patch.header_content
    assert "#ifndef QPD_BOARD_CAL_PATCH_H" in header
    assert "#define QPD_BOARD_CAL_PATCH_H" in header
    assert "#endif /* QPD_BOARD_CAL_PATCH_H */" in header
    assert "_Static_assert" in header
    assert "static_assert" in header
    assert "R65" in header and "20k -> 16k" in header
    assert "LSB_SCALE" in header
    assert "GAIN_BEFORE" in header and "GAIN_AFTER" in header
    assert "电阻分压采样级" in header


def test_firmware_cal_opamp_noninverting_and_inverting_stages() -> None:
    sch = _make_divider_and_opamp_schematic()
    patch = generate_firmware_cal_patch(
        sch,
        {"R10": "20k", "R20": "33k"},
        adc_bits=12,
        vref_v=3.3,
    )

    assert len(patch.stages) == 2
    by_type = {st.stage_type: st for st in patch.stages}
    assert "opamp_noninverting" in by_type
    assert "opamp_inverting" in by_type

    # Non-inverting: Before 1 + 30k/10k = 4.0, After 1 + 20k/10k = 3.0 (-25%)
    noninv = by_type["opamp_noninverting"]
    assert noninv.opamp_designator == "U1"
    assert math.isclose(noninv.gain_before, 4.0, rel_tol=1e-9)
    assert math.isclose(noninv.gain_after, 3.0, rel_tol=1e-9)
    assert math.isclose(noninv.gain_change_pct, -25.0, rel_tol=1e-9)
    assert math.isclose(noninv.full_scale_after_v, 3.3 / 3.0, rel_tol=1e-9)
    assert math.isclose(noninv.lsb_scale_after_v, (3.3 / 3.0) / 4095.0, rel_tol=1e-9)

    # Inverting: Before 20k/10k = 2.0, After 33k/10k = 3.3 (+65%)
    inv = by_type["opamp_inverting"]
    assert inv.opamp_designator == "U2"
    assert math.isclose(inv.gain_before, 2.0, rel_tol=1e-9)
    assert math.isclose(inv.gain_after, 3.3, rel_tol=1e-9)
    assert math.isclose(inv.gain_change_pct, 65.0, rel_tol=1e-9)
    assert math.isclose(inv.full_scale_after_v, 1.0, rel_tol=1e-9)
    assert math.isclose(inv.lsb_scale_after_v, 1.0 / 4095.0, rel_tol=1e-9)

    assert "运放同相放大级" in patch.header_content
    assert "运放反相放大级" in patch.header_content


def test_firmware_cal_simultaneous_divider_edit_deduplicates_and_real_case5() -> None:
    # Simultaneous R_top + R_bot edit produces a single deduplicated stage
    sch = _make_divider_and_opamp_schematic()
    patch = generate_firmware_cal_patch(sch, {"R65": "15k", "R66": "15k", "R99": "220"})
    assert len(patch.stages) == 1
    st = patch.stages[0]
    assert len(st.eco_diffs) == 2
    assert math.isclose(st.gain_after, 0.5, rel_tol=1e-9)
    assert "R99" in patch.unmatched_designators

    # Real benchmark .eprj3 schematic (Case 5: R_AA=1k / R_PD=100k -> ADC_PIN)
    case5_sch = parse_eprj3_project(CASE5_EPRJ3)
    case5_patch = generate_firmware_cal_patch(case5_sch, {"R_AA": "10k"}, adc_bits=12, vref_v=3.3)
    assert len(case5_patch.stages) == 1
    c5_st = case5_patch.stages[0]
    assert c5_st.stage_type == "voltage_divider"
    assert c5_st.output_net == "ADC_PIN"
    assert math.isclose(c5_st.gain_before, 100_000.0 / 101_000.0, rel_tol=1e-6)
    assert math.isclose(c5_st.gain_after, 100_000.0 / 110_000.0, rel_tol=1e-6)


def test_firmware_cal_mpn_valued_resistors_and_quad_opamp_regression() -> None:
    """Regression: Yageo/UNI-ROYAL MPN resistor values & 14-pin quad op-amp channels decode cleanly."""
    nets = {
        "AGND": SchematicNet(name="AGND", spice_node="0", is_ground=True),
        "AVCC": SchematicNet(name="AVCC", spice_node="AVCC", is_power=True),
        "VREF": SchematicNet(name="VREF", spice_node="VREF"),
        "IA+": SchematicNet(name="IA+", spice_node="IA_P"),
        "IA-": SchematicNet(name="IA-", spice_node="IA_N"),
        "N_OUT": SchematicNet(name="N_OUT", spice_node="N_OUT"),
        "N_INN": SchematicNet(name="N_INN", spice_node="N_INN"),
        "N_INP": SchematicNet(name="N_INP", spice_node="N_INP"),
    }
    components = [
        # 14-pin quad op-amp (RS624XQ) channel 3: pin 10=IN+, pin 9=IN-, pin 8=OUT
        SchematicComponent(
            id="c_u10",
            designator="U10",
            value="RS624XQ",
            manufacturer_part="RS624XQ",
            pins=[
                _pin("4", "4", "AVCC"),
                _pin("8", "8", "N_OUT"),
                _pin("9", "9", "N_INN"),
                _pin("10", "10", "N_INP"),
                _pin("11", "11", "AGND"),
            ],
        ),
        SchematicComponent(
            id="c_r65",
            designator="R65",
            value="RT0603BRD0720KL",
            numeric_value=None,
            manufacturer_part="RT0603BRD0720KL",
            pins=[_pin("1", "1", "N_OUT"), _pin("2", "2", "N_INN")],
        ),
        SchematicComponent(
            id="c_r67",
            designator="R67",
            value="RT0603BRD071KL",
            numeric_value=None,
            manufacturer_part="RT0603BRD071KL",
            pins=[_pin("1", "1", "IA-"), _pin("2", "2", "N_INN")],
        ),
        SchematicComponent(
            id="c_r69",
            designator="R69",
            value="RT0603BRD071KL",
            numeric_value=None,
            manufacturer_part="RT0603BRD071KL",
            pins=[_pin("1", "1", "IA+"), _pin("2", "2", "N_INP")],
        ),
        SchematicComponent(
            id="c_r71",
            designator="R71",
            value="RT0603BRD0720KL",
            numeric_value=None,
            manufacturer_part="RT0603BRD0720KL",
            pins=[_pin("1", "1", "VREF"), _pin("2", "2", "N_INP")],
        ),
    ]
    sch = SchematicModel(project_name="foc_mpn_regression", sheets=["main"], components=components, nets=nets)

    patch = generate_firmware_cal_patch(sch, {"R65": "16k"}, adc_bits=12, vref_v=3.3)
    assert len(patch.stages) == 1
    st = patch.stages[0]
    assert st.opamp_designator == "U10"
    assert st.stage_type == "opamp_inverting"
    assert math.isclose(st.gain_before, 20.0, rel_tol=1e-9)
    assert math.isclose(st.gain_after, 16.0, rel_tol=1e-9)
    assert math.isclose(st.gain_change_pct, -20.0, rel_tol=1e-9)
    assert "RT0603BRD0720KL" in patch.header_content
    assert "GAIN_BEFORE" in patch.header_content and "LSB_SCALE" in patch.header_content

    # Unparseable ECO string must be skipped gracefully rather than raising ValueError
    patch_bad = generate_firmware_cal_patch(sch, {"R65": "NOT_A_RESISTANCE"})
    assert patch_bad.stages == []
    assert "R65" in patch_bad.unmatched_designators


def test_firmware_cal_invalid_args_raise() -> None:
    sch = _make_divider_and_opamp_schematic()
    with pytest.raises(ValueError):
        generate_firmware_cal_patch(sch, {"R65": "16k"}, adc_bits=4)
    with pytest.raises(ValueError):
        generate_firmware_cal_patch(sch, {"R65": "16k"}, vref_v=0.0)


def test_lcsc_catalog_metadata_packages_and_prefer_basic() -> None:
    # Catalog covers 0402 / 0603 / 0805 Basic parts + Extended parts with full metadata
    packages = {e.package for e in OFFLINE_LCSC_CATALOG}
    assert {"0402", "0603", "0805"}.issubset(packages)
    assert any(e.is_basic and e.smt_library_type == SMT_LIBRARY_BASIC for e in OFFLINE_LCSC_CATALOG)
    assert any((not e.is_basic) and e.smt_library_type == SMT_LIBRARY_EXTENDED for e in OFFLINE_LCSC_CATALOG)

    # 0402 & 0805 resistors and capacitors resolve to verified Basic parts
    r_0402 = match_lcsc_part("R10", "10k", old_value="4.7k", footprint="R0402")
    assert r_0402.lcsc_part == "C25744"
    assert r_0402.is_basic is True and r_0402.basic_library is True
    assert r_0402.smt_library_type == SMT_LIBRARY_BASIC
    assert r_0402.unit_price_cny is not None and r_0402.unit_price_cny > 0

    r_0805 = match_lcsc_part("R11", "20k", footprint="R0805")
    assert r_0805.lcsc_part == "C4328"
    assert r_0805.is_basic is True
    assert r_0805.smt_library_type == SMT_LIBRARY_BASIC

    c_0402 = match_lcsc_part("C12", "100nF", footprint="C0402")
    assert c_0402.lcsc_part == "C1525"
    assert c_0402.is_basic is True

    # prefer_basic=True vs prefer_basic=False on 16.2k (within 6% of Basic 16k C22814, exact Extended 16.2k C22815)
    basic_first = lookup_lcsc_catalog("resistor", 16_200.0, package="R0603", prefer_basic=True)
    exact_ext = lookup_lcsc_catalog("resistor", 16_200.0, package="R0603", prefer_basic=False)
    assert basic_first is not None and basic_first.is_basic is True and basic_first.lcsc_part == "C22814"
    assert exact_ext is not None and exact_ext.is_basic is False and exact_ext.lcsc_part == "C22815"

    # Extended-only E96 value (49.9 ohm 0603) returns Extended metadata honestly
    r_ext = match_lcsc_part("R_TERM", "49.9", old_value="51", footprint="R0603", prefer_basic=False)
    assert r_ext.lcsc_part == "C22731"
    assert r_ext.is_basic is False and r_ext.basic_library is False
    assert r_ext.smt_library_type == SMT_LIBRARY_EXTENDED

    # Unlisted exotic value never fabricates a C-part number
    r_unlisted = match_lcsc_part("R_EXOTIC", "3.71M", footprint="R0603")
    assert r_unlisted.lcsc_part == "UNLISTED"
    assert r_unlisted.is_basic is False
    assert r_unlisted.smt_library_type == SMT_LIBRARY_UNLISTED


def test_export_lcsc_bom_eco_csv_utf8_sig_and_columns(tmp_path: Path) -> None:
    bom_items = build_bom_eco_items(
        [
            {"designator": "R65", "old_value": "20k", "new_value": "16k", "footprint": "R0603"},
            {"designator": "R_TERM", "old_value": "51", "new_value": "49.9", "footprint": "R0603"},
            {"designator": "C10", "old_value": "10nF", "new_value": "100nF", "footprint": "C0402"},
        ],
        prefer_basic=False,
    )
    out_csv = tmp_path / "bom" / "lcsc_bom_eco.csv"
    written = export_lcsc_bom_eco_csv(bom_items, out_csv)

    assert written == out_csv
    assert out_csv.is_file()

    # Must start with UTF-8 BOM (utf-8-sig) for Excel / JLCPCB SMT import
    raw_bytes = out_csv.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")

    with out_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))

    assert tuple(rows[0]) == BOM_ECO_CSV_HEADERS
    assert len(rows) == 4

    # Row 1: R65 16k -> C22814 Basic
    assert rows[1][0] == "16k"
    assert rows[1][1] == "R65"
    assert rows[1][2] == "R0603"
    assert rows[1][3] == "C22814"
    assert rows[1][4] == SMT_LIBRARY_BASIC
    assert rows[1][5] == "20k"
    assert rows[1][6] == "16k"
    assert "20k -> 16k" in rows[1][7]

    # Row 2: R_TERM 49.9 -> C22731 Extended
    assert rows[2][1] == "R_TERM"
    assert rows[2][3] == "C22731"
    assert rows[2][4] == SMT_LIBRARY_EXTENDED

    # Row 3: C10 100nF 0402 -> C1525 Basic
    assert rows[3][1] == "C10"
    assert rows[3][3] == "C1525"
    assert rows[3][4] == SMT_LIBRARY_BASIC
