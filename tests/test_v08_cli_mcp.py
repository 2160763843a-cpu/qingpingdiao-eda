"""End-to-end tests for Phase C (v0.8.0) CLI commands and 16-tool MCP server."""
from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao.agent.tool_registry import execute_tool
from qingpingdiao.cli import app
from qingpingdiao.mcp_server import (
    analyze_loop_stability_tool,
    analyze_multidomain,
    import_spice_model,
    synthesize_spice_model,
)
from qingpingdiao.spice.model_registry import lookup_custom_model

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE2_EPRJ3 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"
CASE6_DIR = REPO_ROOT / "benchmarks" / "case6_buck_pdn_4layer"

runner = CliRunner()

_SAMPLE_VENDOR_LIB = """\
* Vendor test op-amp model
.SUBCKT OPA_VENDOR_TEST INP INN VCC VEE OUT
Rin INP INN 1e12
E1 OUT 0 INP INN 100000
Rout OUT 0 1e6
.ENDS OPA_VENDOR_TEST
"""


def test_cli_multidomain_multirail_and_emi(tmp_path: Path) -> None:
    """Upgraded `qpd multidomain` without --rail runs multi-rail PDN + auto switching EMI."""
    html_out = tmp_path / "case6_multirail.html"
    json_out = tmp_path / "case6_multirail.json"

    res = runner.invoke(
        app,
        [
            "multidomain",
            str(CASE6_DIR),
            "--ambient-c",
            "85.0",
            "--target-z",
            "0.5",
            "--html",
            str(html_out),
            "--json",
            str(json_out),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "多物理场联合分析总览" in res.output
    assert "多轨 PDN" in res.output

    assert html_out.is_file()
    html_text = html_out.read_text(encoding="utf-8")
    assert 'lang="zh-CN"' in html_text
    assert "<svg" in html_text

    assert json_out.is_file()
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["simulation_ok"] is True
    assert payload["multi_pdn"] is not None
    assert len(payload["multi_pdn"]["rails_scanned"]) >= 1
    assert payload["pdn"]["z_peak_ohm"] > 0.0
    assert "emi" in payload


def test_cli_stability_end_to_end(tmp_path: Path) -> None:
    """`qpd stability` runs real ngspice AC loop-breaking and writes Chinese HTML+SVG & JSON."""
    html_out = tmp_path / "case2_stability.html"
    json_out = tmp_path / "case2_stability.json"

    res = runner.invoke(
        app,
        [
            "stability",
            str(CASE2_EPRJ3),
            "--html",
            str(html_out),
            "--json",
            str(json_out),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "环路稳定性分析总览" in res.output
    assert "相位裕度" in res.output

    assert html_out.is_file()
    html_text = html_out.read_text(encoding="utf-8")
    assert 'lang="zh-CN"' in html_text
    assert "<svg" in html_text
    assert "相位裕度" in html_text

    assert json_out.is_file()
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["status"] in ("PASS", "WARN", "FAIL")
    assert payload["crossover_hz"] is not None and payload["crossover_hz"] > 0.0
    assert payload["phase_margin_deg"] is not None
    assert len(payload["frequencies_hz"]) >= 20


def test_cli_model_import_and_synth(tmp_path: Path) -> None:
    """`qpd model-import` and `qpd model-synth` persist Tier-0 SPICE models into `<project>/.qpd_models/`."""
    proj_dir = tmp_path / "demo_proj"
    proj_dir.mkdir()
    lib_file = tmp_path / "opa_vendor.lib"
    lib_file.write_text(_SAMPLE_VENDOR_LIB, encoding="utf-8")

    imp_res = runner.invoke(
        app,
        [
            "model-import",
            "--file",
            str(lib_file),
            "--part",
            "OPA2188_CUSTOM",
            "--subckt",
            "OPA_VENDOR_TEST",
            "--project",
            str(proj_dir),
        ],
    )
    assert imp_res.exit_code == 0, imp_res.output
    assert "Tier-0 SPICE 厂商模型导入成功" in imp_res.output
    assert "OPA2188_CUSTOM" in imp_res.output

    reg_dir = proj_dir / ".qpd_models"
    assert (reg_dir / "registry.json").is_file()
    imported = lookup_custom_model("OPA2188_CUSTOM", registry_dir=reg_dir)
    assert imported is not None
    assert imported.model_name == "OPA_VENDOR_TEST"
    assert imported.pin_count == 5

    synth_opamp = runner.invoke(
        app,
        [
            "model-synth",
            "--kind",
            "opamp",
            "--part",
            "MY_FAST_OPA",
            "--gbw",
            "10Meg",
            "--sr",
            "5",
            "--aol-db",
            "100",
            "--project",
            str(proj_dir),
        ],
    )
    assert synth_opamp.exit_code == 0, synth_opamp.output
    assert "Tier-0 Datasheet SPICE 模型合成成功" in synth_opamp.output

    synth_entry = lookup_custom_model("MY_FAST_OPA", registry_dir=reg_dir)
    assert synth_entry is not None
    assert synth_entry.verified_with_ngspice is True
    assert synth_entry.params["gbw_hz"] == 10e6
    assert synth_entry.params["slew_rate_v_us"] == 5.0
    assert synth_entry.params["aol_db"] == 100.0

    synth_ldo = runner.invoke(
        app,
        [
            "model-synth",
            "--kind",
            "ldo",
            "--part",
            "MY_LDO_3V3",
            "--vout",
            "3.3",
            "--vdrop",
            "0.25",
            "--project",
            str(proj_dir),
        ],
    )
    assert synth_ldo.exit_code == 0, synth_ldo.output
    assert lookup_custom_model("MY_LDO_3V3", registry_dir=reg_dir) is not None


def test_mcp_analyze_multidomain_multirail(tmp_path: Path) -> None:
    """MCP Tool #12 `analyze_multidomain` without rail_net populates multi_pdn and emi."""
    html_out = tmp_path / "mcp_multirail.html"
    res = analyze_multidomain(
        path=str(CASE6_DIR),
        rail_net=None,
        ambient_temp_c=85.0,
        target_z_ohm=0.5,
        html_out=str(html_out),
    )
    assert res["ok"] is True
    assert res["multi_pdn"] is not None
    assert len(res["multi_pdn"]["rails_scanned"]) >= 1
    assert res["pdn"]["cap_count"] >= 5
    assert "emi" in res
    assert html_out.is_file()
    assert "<svg" in html_out.read_text(encoding="utf-8")


def test_mcp_analyze_loop_stability_tool(tmp_path: Path) -> None:
    """MCP Tool #14 `analyze_loop_stability_tool` works directly and via `execute_tool`."""
    html_out = tmp_path / "mcp_stability.html"
    direct = analyze_loop_stability_tool(
        path=str(CASE2_EPRJ3),
        html_out=str(html_out),
    )
    assert direct["ok"] is True
    assert direct["status"] in ("PASS", "WARN", "FAIL")
    assert direct["crossover_hz"] is not None and direct["crossover_hz"] > 0.0
    assert direct["phase_margin_deg"] is not None
    assert html_out.is_file()
    assert "<svg" in html_out.read_text(encoding="utf-8")

    raw, compact_json = execute_tool(
        "analyze_loop_stability_tool",
        {"path": str(CASE2_EPRJ3)},
        max_chars=6000,
    )
    assert raw["ok"] is True
    assert len(compact_json) <= 6000
    parsed = json.loads(compact_json)
    assert parsed["ok"] is True
    assert parsed["phase_margin_deg"] is not None


def test_mcp_import_and_synthesize_spice_model(tmp_path: Path) -> None:
    """MCP Tools #15 & #16 (`import_spice_model`, `synthesize_spice_model`) work directly & via `execute_tool`."""
    proj_dir = tmp_path / "mcp_proj"
    proj_dir.mkdir()
    lib_file = tmp_path / "vendor_mcp.lib"
    lib_file.write_text(_SAMPLE_VENDOR_LIB, encoding="utf-8")

    imp_direct = import_spice_model(
        lib_path=str(lib_file),
        part_name="MCP_OPA_IMPORT",
        project_dir=str(proj_dir),
        subckt_name="OPA_VENDOR_TEST",
    )
    assert imp_direct["ok"] is True
    assert imp_direct["entry"]["model_name"] == "OPA_VENDOR_TEST"
    assert imp_direct["entry"]["pin_count"] == 5

    raw_imp, compact_imp = execute_tool(
        "import_spice_model",
        {
            "lib_path": str(lib_file),
            "part_name": "MCP_OPA_IMPORT_2",
            "project_dir": str(proj_dir),
        },
        max_chars=6000,
    )
    assert raw_imp["ok"] is True
    assert len(compact_imp) <= 6000
    assert json.loads(compact_imp)["ok"] is True

    synth_direct = synthesize_spice_model(
        kind="mosfet",
        part_name="MCP_MOS_20M",
        params={"vth_v": 1.8, "rds_on_ohm": 0.02},
        project_dir=str(proj_dir),
    )
    assert synth_direct["ok"] is True
    assert synth_direct["entry"]["verified_with_ngspice"] is True
    assert synth_direct["entry"]["part_type"] == "mosfet"

    raw_synth, compact_synth = execute_tool(
        "synthesize_spice_model",
        {
            "kind": "diode",
            "part_name": "MCP_SCHOTTKY",
            "params": {"vf_v": 0.35, "rs_ohm": 0.2},
            "project_dir": str(proj_dir),
        },
        max_chars=6000,
    )
    assert raw_synth["ok"] is True
    assert len(compact_synth) <= 6000
    parsed_synth = json.loads(compact_synth)
    assert parsed_synth["ok"] is True
    assert parsed_synth["entry"]["verified_with_ngspice"] is True

    reg_dir = proj_dir / ".qpd_models"
    assert lookup_custom_model("MCP_OPA_IMPORT", registry_dir=reg_dir) is not None
    assert lookup_custom_model("MCP_MOS_20M", registry_dir=reg_dir) is not None
    assert lookup_custom_model("MCP_SCHOTTKY", registry_dir=reg_dir) is not None
