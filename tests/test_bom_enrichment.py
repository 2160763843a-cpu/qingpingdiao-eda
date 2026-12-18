"""Unit tests for MPN decoder completion (FRH/mR/FTC) and offline BOM CSV/TSV enrichment."""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.eda.bom_enrichment import (
    BomEnrichmentReport,
    enrich_schematic_from_bom_csv,
)
from qingpingdiao.eda.eprj3_parser import (
    decode_smd_mpn_value,
    extract_plaintext_passive_value,
    format_spice_value,
    parse_engineering_value,
    parse_eprj3_project,
)
from qingpingdiao.eda.models import SchematicComponent, SchematicModel, StaticIssue


@pytest.mark.parametrize(
    ("mpn", "designator", "expected_ohms", "expected_spice"),
    [
        ("FRH0603B1001TS", "R98", 1000.0, "1k"),
        ("FRH0603B1002TS", "R99", 10000.0, "10k"),
        ("FRH0805B472TS", "R10", 4700.0, "4.7k"),
        ("FRH0603B4R7TS", "R11", 4.7, "4.7"),
    ],
)
def test_frh_resistor_mpn_decoder(
    mpn: str, designator: str, expected_ohms: float, expected_spice: str
) -> None:
    decoded = decode_smd_mpn_value(mpn, designator)
    assert decoded is not None
    assert decoded == pytest.approx(expected_ohms, rel=1e-6)
    assert format_spice_value(decoded) == expected_spice


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5m", 0.005),
        ("5mR", 0.005),
        ("10mR", 0.01),
        ("0.5mR", 0.0005),
        ("10M", 1e7),
        ("10MR", 1e7),
        ("10Meg", 1e7),
        ("4.7kR", 4700.0),
        ("100R", 100.0),
    ],
)
def test_parse_engineering_value_milliohm_and_megaohm(raw: str, expected: float) -> None:
    assert parse_engineering_value(raw) == pytest.approx(expected, rel=1e-6)


@pytest.mark.parametrize(
    ("text", "designator", "expected"),
    [
        ("HoYLR2512-2W-5mR-1%", "R52", 0.005),
        ("10mR", "R55", 0.01),
        ("0.5mR", "R56", 0.0005),
        ("合金采样电阻 2512 5mR ±1% 2W", "R57", 0.005),
        ("10MΩ ±1% 0603", "R58", 1e7),
    ],
)
def test_milliohm_shunt_plaintext_and_mpn_extraction(
    text: str, designator: str, expected: float
) -> None:
    val = extract_plaintext_passive_value(text, designator)
    assert val is not None
    assert val == pytest.approx(expected, rel=1e-6)


def test_milliohm_shunt_decode_smd_mpn_fallback() -> None:
    val = decode_smd_mpn_value("HoYLR2512-2W-5mR-1%", "R52")
    assert val is not None
    assert val == pytest.approx(0.005, rel=1e-6)
    assert format_spice_value(val) == "5m"


@pytest.mark.parametrize(
    ("mpn", "designator", "expected_h", "expected_spice"),
    [
        ("FTC252012S100MBCA", "L4", 10e-6, "10u"),
        ("FTC252012S4R7MBCA", "L6", 4.7e-6, "4.7u"),
        ("FTC252012100MBCA", "L11", 10e-6, "10u"),
        ("FTC252012SR47MBCA", "L12", 0.47e-6, "470n"),
    ],
)
def test_ftc_molded_inductor_mpn_decoder(
    mpn: str, designator: str, expected_h: float, expected_spice: str
) -> None:
    decoded = decode_smd_mpn_value(mpn, designator)
    assert decoded is not None
    assert decoded == pytest.approx(expected_h, rel=1e-6)
    assert format_spice_value(decoded) == expected_spice


def test_xm_power_kit_decodes_target_passives() -> None:
    epro2 = Path(
        "runs/oshwhub_pro/ProPrj_XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一_2026-12-07.epro2"
    )
    if not epro2.is_file():
        pytest.skip("XM_POWER_KIT real-board archive not present")

    sch = parse_eprj3_project(epro2)
    for des in ("R52", "R55"):
        comp = sch.get_component(des)
        assert comp is not None
        assert comp.numeric_value == pytest.approx(0.005, rel=1e-6)
        assert comp.spice_value == "5m"
    for des in ("R98", "R99", "R118", "R119"):
        comp = sch.get_component(des)
        assert comp is not None
        assert comp.numeric_value == pytest.approx(1000.0, rel=1e-6)
        assert comp.spice_value == "1k"
    for des in ("L4", "L6", "L11", "L12", "L13", "L14"):
        comp = sch.get_component(des)
        assert comp is not None
        assert comp.numeric_value == pytest.approx(10e-6, rel=1e-6)
        assert comp.spice_value == "10u"


def _make_sample_schematic() -> SchematicModel:
    return SchematicModel(
        project_name="BomTestBoard",
        project_path="bom_test.eprj3",
        sheets=["Main"],
        components=[
            SchematicComponent(id="c1", designator="R1", value="?"),
            SchematicComponent(id="c2", designator="R2", value=""),
            SchematicComponent(id="c3", designator="R5", value="UNKNOWN_RES"),
            SchematicComponent(id="c4", designator="R52", value=""),
            SchematicComponent(id="c5", designator="C1", value="CAP"),
            SchematicComponent(id="c6", designator="C2", value="?"),
            SchematicComponent(id="c7", designator="L4", value=""),
            SchematicComponent(id="c8", designator="U1", value=""),
        ],
        issues=[
            StaticIssue(
                severity="warning",
                code="MISSING_VALUE",
                message="R1 missing",
                component="R1",
                sheet="Main",
            ),
            StaticIssue(
                severity="warning",
                code="MISSING_VALUE",
                message="L4 missing",
                component="L4",
                sheet="Main",
            ),
        ],
    )


def test_bom_enrichment_utf8_sig_english_csv_and_grouped_designators(
    tmp_path: Path,
) -> None:
    bom_path = tmp_path / "bom_en.csv"
    csv_text = (
        "Designator,Value,Manufacturer Part,LCSC Part #,Footprint,Description\n"
        '"R1, R2, R5",,FRH0603B1002TS,C25804,R0603,Precision resistor\n'
        "R52,HoYLR2512-2W-5mR-1%,HoYLR2512-2W-5mR-1%,C192512,R2512,Alloy shunt\n"
        '"C1,C2",,CL10B104KB8NNNC,C1591,C0603,100nF 50V X7R\n'
        "L4,,FTC252012S4R7MBCA,C408412,IND_2520,Power inductor\n"
        "U1,LM358DR,LM358DR,C7950,SOIC-8,Dual Op-Amp\n"
        "R999,10k,RC0603FR-0710KL,C99999,R0603,Not in schematic\n"
    )
    bom_path.write_bytes(csv_text.encode("utf-8-sig"))

    original = _make_sample_schematic()
    enriched, report = enrich_schematic_from_bom_csv(original, bom_path)

    assert isinstance(report, BomEnrichmentReport)
    assert report.bom_path == str(bom_path)
    assert report.matched_designators == 8
    assert set(report.enriched_values) == {"R1", "R2", "R5", "R52", "C1", "C2", "L4", "U1"}
    assert report.enriched_lcsc_parts == 8
    assert report.unresolved_rows == 1  # R999 not in schematic

    # Verify original schematic was NOT mutated
    assert original.get_component("R1").value == "?"  # type: ignore[union-attr]
    assert original.get_component("R1").numeric_value is None  # type: ignore[union-attr]
    assert original.get_component("R1").supplier_part == ""  # type: ignore[union-attr]
    assert len(original.issues) == 2

    # Verify enriched values and metadata backfill
    for des in ("R1", "R2", "R5"):
        comp = enriched.get_component(des)
        assert comp is not None
        assert comp.numeric_value == pytest.approx(10000.0, rel=1e-6)
        assert comp.spice_value == "10k"
        assert comp.value == "10k"
        assert comp.supplier_part == "C25804"
        assert comp.manufacturer_part == "FRH0603B1002TS"
        assert comp.footprint == "R0603"

    r52 = enriched.get_component("R52")
    assert r52 is not None
    assert r52.numeric_value == pytest.approx(0.005, rel=1e-6)
    assert r52.spice_value == "5m"

    for des in ("C1", "C2"):
        comp = enriched.get_component(des)
        assert comp is not None
        assert comp.numeric_value == pytest.approx(100e-9, rel=1e-6)
        assert comp.spice_value == "100n"
        assert comp.supplier_part == "C1591"

    l4 = enriched.get_component("L4")
    assert l4 is not None
    assert l4.numeric_value == pytest.approx(4.7e-6, rel=1e-6)
    assert l4.spice_value == "4.7u"

    u1 = enriched.get_component("U1")
    assert u1 is not None
    assert u1.value == "LM358DR"
    assert u1.supplier_part == "C7950"
    assert u1.footprint == "SOIC-8"

    # Resolved MISSING_VALUE issues are cleared
    assert enriched.issues == []


def test_bom_enrichment_gb18030_chinese_csv_and_tsv(tmp_path: Path) -> None:
    # 1. GB18030-encoded Chinese CSV
    bom_cn = tmp_path / "bom_cn.csv"
    cn_csv = (
        "位号,名称,厂家型号,立创商城编号,封装,描述\n"
        '"R1, R2",贴片电阻,FRH0603B1001TS,C21190,0603,1kΩ ±0.1% 1/10W 0603\n'
        "R52,采样电阻,HoYLR2512-2W-5mR-1%,C55555,2512,合金电阻 0.5mR ±1%\n"
        '"C1,C2",贴片电容,CL10B104KB8NNNC,C1591,0603,贴片电容 100nF 50V X7R\n'
        "L4,功率电感,FTC252012S100MBCA,C408413,2520,一体成型电感\n"
    )
    bom_cn.write_bytes(cn_csv.encode("gb18030"))

    sch = SchematicModel(
        project_name="CnBoard",
        project_path="cn.eprj3",
        components=[
            SchematicComponent(id="1", designator="R1", value=""),
            SchematicComponent(id="2", designator="R2", value=""),
            SchematicComponent(id="3", designator="R52", value=""),
            SchematicComponent(id="4", designator="C1", value=""),
            SchematicComponent(id="5", designator="C2", value=""),
            SchematicComponent(id="6", designator="L4", value=""),
        ],
    )
    enriched, report = enrich_schematic_from_bom_csv(sch, bom_cn)
    assert report.matched_designators == 6
    assert report.enriched_lcsc_parts == 6
    assert report.unresolved_rows == 0
    assert enriched.get_component("R1").numeric_value == pytest.approx(1000.0)  # type: ignore[union-attr]
    assert enriched.get_component("R2").numeric_value == pytest.approx(1000.0)  # type: ignore[union-attr]
    # Description plaintext (0.5mR) takes precedence over MPN fallback (5mR)
    assert enriched.get_component("R52").numeric_value == pytest.approx(0.0005)  # type: ignore[union-attr]
    assert enriched.get_component("C1").numeric_value == pytest.approx(100e-9)  # type: ignore[union-attr]
    assert enriched.get_component("L4").numeric_value == pytest.approx(10e-6)  # type: ignore[union-attr]

    # 2. Tab-delimited TSV with grouped designators containing commas
    bom_tsv = tmp_path / "bom.tsv"
    tsv_text = (
        "元件位号\t参数\t制造商编号\t商城编号\t封装\n"
        "R1, R2\t10M\tRC0603FR-0710ML\tC2297\tR0603\n"
    )
    bom_tsv.write_text(tsv_text, encoding="utf-8")
    enriched_tsv, report_tsv = enrich_schematic_from_bom_csv(sch, bom_tsv)
    assert report_tsv.matched_designators == 2
    assert enriched_tsv.get_component("R1").numeric_value == pytest.approx(1e7)  # type: ignore[union-attr]
    assert enriched_tsv.get_component("R2").numeric_value == pytest.approx(1e7)  # type: ignore[union-attr]
    assert enriched_tsv.get_component("R1").supplier_part == "C2297"  # type: ignore[union-attr]


def test_bom_enrichment_non_destructive_default_vs_overwrite(tmp_path: Path) -> None:
    bom_path = tmp_path / "bom_override.csv"
    bom_path.write_text(
        "Designator,Comment,Manufacturer Part,Supplier Part,Footprint\n"
        "R1,22k,RC0603FR-0722KL,C99999,R0805\n"
        "R2,4.7k,RC0603FR-074K7L,C23162,R0603\n"
        "R3,UNKNOWN_PART,BAD_MPN,,\n",
        encoding="utf-8",
    )

    sch = SchematicModel(
        project_name="PreserveBoard",
        project_path="preserve.eprj3",
        components=[
            SchematicComponent(
                id="1",
                designator="R1",
                value="10k",
                numeric_value=10000.0,
                spice_value="10k",
                supplier_part="C25804",
                manufacturer_part="RC0603FR-0710KL",
                footprint="R0603",
            ),
            SchematicComponent(id="2", designator="R2", value="?"),
            SchematicComponent(id="3", designator="R3", value=""),
        ],
    )

    # Default overwrite_existing=False must preserve R1's valid value and metadata
    kept, rep_keep = enrich_schematic_from_bom_csv(sch, bom_path, overwrite_existing=False)
    r1_keep = kept.get_component("R1")
    r2_keep = kept.get_component("R2")
    assert r1_keep is not None and r2_keep is not None
    assert r1_keep.value == "10k"
    assert r1_keep.numeric_value == pytest.approx(10000.0)
    assert r1_keep.supplier_part == "C25804"
    assert r1_keep.manufacturer_part == "RC0603FR-0710KL"
    assert r1_keep.footprint == "R0603"

    assert r2_keep.value == "4.7k"
    assert r2_keep.numeric_value == pytest.approx(4700.0)
    assert r2_keep.supplier_part == "C23162"
    assert r2_keep.footprint == "R0603"

    assert rep_keep.matched_designators == 3
    assert rep_keep.enriched_values == ["R2"]
    assert rep_keep.enriched_lcsc_parts == 1
    assert rep_keep.unresolved_rows == 1  # R3 remained unparseable

    # overwrite_existing=True updates R1's value to 22k while keeping non-empty metadata intact
    over, rep_over = enrich_schematic_from_bom_csv(sch, bom_path, overwrite_existing=True)
    r1_over = over.get_component("R1")
    assert r1_over is not None
    assert r1_over.value == "22k"
    assert r1_over.numeric_value == pytest.approx(22000.0)
    assert r1_over.spice_value == "22k"
    assert r1_over.supplier_part == "C25804"
    assert r1_over.footprint == "R0603"
    assert set(rep_over.enriched_values) == {"R1", "R2"}

    # Caller schematic remains untouched
    assert sch.get_component("R1").value == "10k"  # type: ignore[union-attr]
    assert sch.get_component("R2").value == "?"  # type: ignore[union-attr]


def test_underscored_designators_lcsc_suffix_and_power_inductors() -> None:
    """Real-machine TinyBot32 / FOC patterns: R_CC1, C_PWR_IN, _C15850 suffix, RS-03000FT, MPIH, APS."""
    assert decode_smd_mpn_value("0402WGF5101TCE", "R_CC1") == pytest.approx(5100.0)
    assert decode_smd_mpn_value("FRC0402F1801TS", "R_ISET") == pytest.approx(1800.0)
    assert decode_smd_mpn_value("RS-03000FT", "R10") == pytest.approx(0.0)
    assert decode_smd_mpn_value("CL21A106KAYNNNE_C15850", "C_PWR_IN") == pytest.approx(10e-6)
    assert decode_smd_mpn_value("CL05B104KO5NNNC", "C_MIC") == pytest.approx(100e-9)
    assert decode_smd_mpn_value("MPIH252010-4R7M-LF", "L7") == pytest.approx(4.7e-6)
    assert decode_smd_mpn_value("APS0420M2R2A", "L_PWR") == pytest.approx(2.2e-6)
