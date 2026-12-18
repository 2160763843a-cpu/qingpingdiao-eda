"""Unit & integration tests for real JLCEDA Project Version Diff & Sim Regression (v0.9)."""
from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

from qingpingdiao.analysis.project_diff import (
    ProjectDiffReport,
    _diff_components,
    _diff_nets,
    _diff_pcb,
    decode_mpn_value,
    diff_projects,
    render_project_diff_html,
)
from qingpingdiao.eda.epcb2_parser import NetParasiticSummary, PcbParasiticModel
from qingpingdiao.eda.eprj3_writer import apply_parameter_updates
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet

BENCH_CASE2_DIR = Path(__file__).resolve().parents[1] / "benchmarks" / "case2_opamp_filter"


def _copy_case2(tmp_path: Path, name: str) -> Path:
    dst = tmp_path / name
    shutil.copytree(BENCH_CASE2_DIR, dst)
    return dst / "case2_opamp_filter.eprj3"


def test_real_eco_project_diff_case2_opamp_filter(tmp_path: Path) -> None:
    """Real Before vs After ECO diff on case2_opamp_filter (R1=20k, R2=1.5k) with real ngspice."""
    before_proj = _copy_case2(tmp_path, "before_case2")
    after_proj = _copy_case2(tmp_path, "after_case2")

    eco_report = apply_parameter_updates(after_proj, {"R1": "20k", "R2": "1.5k"})
    assert eco_report.success
    assert len(eco_report.changes) == 2

    html_out = tmp_path / "diff_report.html"
    json_out = tmp_path / "diff_report.json"

    report = diff_projects(
        before_proj,
        after_proj,
        run_sim=True,
        html_out=html_out,
        json_out=json_out,
    )

    assert isinstance(report, ProjectDiffReport)
    assert report.sim_enabled is True
    assert report.before_component_count == report.after_component_count == 6
    assert report.added_components == []
    assert report.removed_components == []

    # Exact modified components: R1 and R2
    mod_by_des = {c.designator: c for c in report.modified_components}
    assert set(mod_by_des) == {"R1", "R2"}
    assert mod_by_des["R1"].before_value == "10k"
    assert mod_by_des["R1"].after_value == "20k"
    assert "value" in mod_by_des["R1"].changed_fields
    assert mod_by_des["R2"].before_value == "10k"
    assert mod_by_des["R2"].after_value == "1.5k"
    assert "value" in mod_by_des["R2"].changed_fields

    # Pure parameter ECO should keep topology identical
    assert report.added_nets == []
    assert report.removed_nets == []
    assert report.changed_nets == []

    # Real ngspice Before -> After risk & metric deltas
    assert report.before_risk_counts.get("HIGH", 0) >= 1
    assert report.after_risk_counts.get("HIGH", 0) == 0
    assert report.risk_delta < 0

    delta_by_key = {d.metric_key: d for d in report.sim_deltas}
    assert "actionable_risks" in delta_by_key
    assert delta_by_key["actionable_risks"].status == "improved"

    peaking_deltas = [d for d in report.sim_deltas if d.metric_key.endswith(":peaking_db")]
    assert len(peaking_deltas) >= 1
    pk = peaking_deltas[0]
    assert pk.before_value is not None and pk.before_value > 3.0
    assert pk.after_value is not None and pk.after_value < 1.0
    assert pk.status == "improved"

    cutoff_deltas = [d for d in report.sim_deltas if d.metric_key.endswith(":cutoff_hz")]
    assert len(cutoff_deltas) >= 1
    fc = cutoff_deltas[0]
    assert fc.before_value is not None and fc.after_value is not None
    assert abs(fc.after_value - fc.before_value) > 200.0

    # Loop stability delta should also be populated from real ngspice AC loop-breaking
    assert "phase_margin_deg" in delta_by_key
    pm = delta_by_key["phase_margin_deg"]
    assert pm.before_value is not None and pm.after_value is not None
    assert math.isfinite(pm.before_value) and math.isfinite(pm.after_value)

    # JSON output check
    assert json_out.is_file()
    parsed_json = json.loads(json_out.read_text(encoding="utf-8"))
    assert parsed_json["risk_delta"] == report.risk_delta
    assert len(parsed_json["modified_components"]) == 2

    # HTML output strict checks: Chinese, SVG, 0 NaN, 0 CDN, 0 English UI headings
    assert html_out.is_file()
    html_text = html_out.read_text(encoding="utf-8")
    assert '<html lang="zh-CN">' in html_text
    assert "<svg" in html_text
    assert "R1" in html_text and "R2" in html_text
    assert not re.search(r"\bNaN\b", html_text)
    assert "http://" not in html_text.lower()
    assert "https://" not in html_text.lower()
    assert "cdn." not in html_text.lower()

    # Check all UI headings (<h1>, <h2>, <th>) contain Chinese characters (0 English-only UI headings)
    headings = re.findall(r"<(?:h1|h2|h3|th)[^>]*>(.*?)</(?:h1|h2|h3|th)>", html_text, flags=re.DOTALL)
    assert len(headings) >= 10
    for heading in headings:
        plain = re.sub(r"<[^>]+>", "", heading).strip()
        assert plain, "Empty heading found"
        assert re.search(r"[\u4e00-\u9fff]", plain), f"Non-Chinese UI heading found: {plain!r}"


def test_project_diff_no_sim_mode(tmp_path: Path) -> None:
    """Structural-only diff with run_sim=False runs fast and renders clean Chinese HTML."""
    before_proj = _copy_case2(tmp_path, "before_nosim")
    after_proj = _copy_case2(tmp_path, "after_nosim")
    apply_parameter_updates(after_proj, {"R1": "20k"})

    report = diff_projects(before_proj, after_proj, run_sim=False)
    assert report.sim_enabled is False
    assert report.sim_deltas == []
    assert len(report.modified_components) == 1
    assert report.modified_components[0].designator == "R1"

    html_text = render_project_diff_html(report)
    assert '<html lang="zh-CN">' in html_text
    assert "<svg" in html_text
    assert "未开启仿真回归" in html_text
    assert not re.search(r"\bNaN\b", html_text)


def test_mpn_decoding_yageo_and_uniroyal() -> None:
    """Decode Yageo and UNI-ROYAL resistor & capacitor MPNs cleanly into readable SI values."""
    res_10k = decode_mpn_value("RC0603FR-0710KL")
    assert res_10k is not None
    assert math.isclose(res_10k[0], 10_000.0, rel_tol=1e-6)
    assert res_10k[1] == "10 kΩ"

    res_4k7 = decode_mpn_value("RC0402JR-074K7L")
    assert res_4k7 is not None
    assert math.isclose(res_4k7[0], 4_700.0, rel_tol=1e-6)
    assert res_4k7[1] == "4.7 kΩ"

    uni_10k = decode_mpn_value("0603WAF1002T5E")
    assert uni_10k is not None
    assert math.isclose(uni_10k[0], 10_000.0, rel_tol=1e-6)
    assert uni_10k[1] == "10 kΩ"

    uni_10r = decode_mpn_value("0603WAF100JT5E")
    assert uni_10r is not None
    assert math.isclose(uni_10r[0], 10.0, rel_tol=1e-6)
    assert uni_10r[1] == "10 Ω"

    uni_5pct = decode_mpn_value("0603WAJ0103T5E")
    assert uni_5pct is not None
    assert math.isclose(uni_5pct[0], 10_000.0, rel_tol=1e-6)
    assert uni_5pct[1] == "10 kΩ"

    cap_100n = decode_mpn_value("CC0603KRX7R9BB104")
    assert cap_100n is not None
    assert math.isclose(cap_100n[0], 100e-9, rel_tol=1e-6)
    assert cap_100n[1] == "100 nF"

    cap_4p7 = decode_mpn_value("CC0402CRNPO9BN4R7")
    assert cap_4p7 is not None
    assert math.isclose(cap_4p7[0], 4.7e-12, rel_tol=1e-6)
    assert cap_4p7[1] == "4.7 pF"

    assert decode_mpn_value("LM358DR") is None


def test_structural_component_net_and_pcb_diff() -> None:
    """Verify added/removed/modified components (with MPN decoding), net member diffs, and PCB deltas."""
    before_sch = SchematicModel(
        project_name="Demo_V1",
        components=[
            SchematicComponent(
                id="c1",
                designator="R1",
                value="0603WAF1002T5E",
                footprint="R0603",
                manufacturer_part="0603WAF1002T5E",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c2",
                designator="R_OLD",
                value="1k",
                footprint="R0603",
                pins=[
                    PinConnection(pin_number="1", net_name="OLD_NET", spice_node="OLD_NET", position=(0, 10)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(10, 10)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", members=["R1.1"]),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT", members=["R1.2"]),
            "OLD_NET": SchematicNet(name="OLD_NET", spice_node="OLD_NET", members=["R_OLD.1"]),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["R_OLD.2"]),
        },
    )

    after_sch = SchematicModel(
        project_name="Demo_V2",
        components=[
            SchematicComponent(
                id="c1",
                designator="R1",
                value="RC0603FR-0720KL",
                footprint="R0402",
                manufacturer_part="RC0603FR-0720KL",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="VOUT_FILT", spice_node="VOUT_FILT", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c3",
                designator="C_NEW",
                value="CC0603KRX7R9BB104",
                footprint="C0603",
                manufacturer_part="CC0603KRX7R9BB104",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT_FILT", spice_node="VOUT_FILT", position=(20, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(20, 10)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", members=["R1.1"]),
            "VOUT_FILT": SchematicNet(name="VOUT_FILT", spice_node="VOUT_FILT", members=["R1.2", "C_NEW.1"]),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["C_NEW.2"]),
        },
    )

    added_c, removed_c, modified_c = _diff_components(before_sch, after_sch)
    assert [c.designator for c in added_c] == ["C_NEW"]
    assert "100 nF" in (added_c[0].after_display_value or "")
    assert [c.designator for c in removed_c] == ["R_OLD"]
    assert [c.designator for c in modified_c] == ["R1"]
    assert set(modified_c[0].changed_fields) == {"value", "footprint", "manufacturer_part", "pins"}
    assert "10 kΩ" in (modified_c[0].before_display_value or "")
    assert "20 kΩ" in (modified_c[0].after_display_value or "")

    added_n, removed_n, changed_n = _diff_nets(before_sch, after_sch)
    assert [n.net_name for n in added_n] == ["VOUT_FILT"]
    assert {n.net_name for n in removed_n} == {"VOUT", "OLD_NET"}
    assert [n.net_name for n in changed_n] == ["GND"]
    assert changed_n[0].added_members == ["C_NEW.2"]
    assert changed_n[0].removed_members == ["R_OLD.2"]

    pcb_before = PcbParasiticModel(
        pcb_path="v1.epcb2",
        pcb_name="v1",
        track_count=12,
        via_count=4,
        nets={"VIN": NetParasiticSummary(net_name="VIN"), "GND": NetParasiticSummary(net_name="GND")},
    )
    pcb_after = PcbParasiticModel(
        pcb_path="v2.epcb2",
        pcb_name="v2",
        track_count=18,
        via_count=6,
        nets={
            "VIN": NetParasiticSummary(net_name="VIN"),
            "GND": NetParasiticSummary(net_name="GND"),
            "VOUT_FILT": NetParasiticSummary(net_name="VOUT_FILT"),
        },
    )
    pcb_diff = _diff_pcb(pcb_before, "v1.epcb2", pcb_after, "v2.epcb2")
    assert pcb_diff is not None
    assert pcb_diff.track_delta == 6
    assert pcb_diff.via_delta == 2
    assert pcb_diff.net_delta == 1
