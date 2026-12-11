"""End-to-end tests for Phase B (v0.7.0) CLI commands and MCP tools."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao.agent.tool_registry import execute_tool
from qingpingdiao.cli import app
from qingpingdiao.mcp_server import analyze_multidomain, export_firmware_cal_and_bom

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE6_DIR = REPO_ROOT / "benchmarks" / "case6_buck_pdn_4layer"

runner = CliRunner()


def test_cli_multidomain_end_to_end(tmp_path: Path) -> None:
    """`qpd multidomain` runs real ngspice .op + thermal Tj + PDN Z(f) + Chinese HTML & JSON."""
    html_out = tmp_path / "case6_multidomain.html"
    json_out = tmp_path / "case6_multidomain.json"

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
    assert "VOUT_5V" in res.output

    assert html_out.is_file()
    html_text = html_out.read_text(encoding="utf-8")
    assert 'lang="zh-CN"' in html_text
    assert "<svg" in html_text
    assert "VOUT_5V" in html_text

    assert json_out.is_file()
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["simulation_ok"] is True
    assert payload["rail_net"] == "VOUT_5V"
    assert payload["pcb_found"] is not None
    assert payload["thermal"]["ambient_temp_c"] == 85.0
    assert payload["pdn"]["cap_count"] >= 5
    assert payload["pdn"]["z_peak_ohm"] > 0.0
    assert len(payload["pdn"]["frequencies_hz"]) >= 120


def test_cli_fw_cal_end_to_end(tmp_path: Path) -> None:
    """`qpd fw-cal` generates C/C++ firmware calibration header & JLCPCB Basic-Parts BOM ECO CSV."""
    header_out = tmp_path / "board_cal_patch.h"
    bom_csv_out = tmp_path / "bom_eco.csv"

    res = runner.invoke(
        app,
        [
            "fw-cal",
            str(CASE6_DIR),
            "--eco",
            "R_MON1=16k",
            "--adc-bits",
            "12",
            "--vref",
            "3.3",
            "--out",
            str(header_out),
            "--bom-csv",
            str(bom_csv_out),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "软硬联动固件标定补丁" in res.output
    assert "R_MON1" in res.output

    assert header_out.is_file()
    header_text = header_out.read_text(encoding="utf-8")
    assert "#ifndef QPD_BOARD_CAL_PATCH_H" in header_text
    assert "R_MON1" in header_text
    assert "LSB_SCALE" in header_text
    assert "_Static_assert" in header_text or "static_assert" in header_text

    assert bom_csv_out.is_file()
    raw_bytes = bom_csv_out.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 with BOM for JLCPCB / Excel
    with bom_csv_out.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["Designator"] == "R_MON1"
    assert rows[0]["LCSC Part #"] == "C22814"
    assert "Basic" in rows[0]["SMT库类型"]
    assert rows[0]["原参数"] == "10k"
    assert rows[0]["新参数"] == "16k"


def test_mcp_analyze_multidomain_end_to_end(tmp_path: Path) -> None:
    """MCP Tool #12 `analyze_multidomain` works directly and via `execute_tool`."""
    html_out = tmp_path / "mcp_multidomain.html"

    direct = analyze_multidomain(
        path=str(CASE6_DIR),
        rail_net="VOUT_5V",
        ambient_temp_c=85.0,
        target_z_ohm=0.5,
        html_out=str(html_out),
    )
    assert direct["ok"] is True
    assert direct["simulation_ok"] is True
    assert direct["rail_net"] == "VOUT_5V"
    assert direct["pcb_found"] is not None
    assert direct["thermal"]["ambient_temp_c"] == 85.0
    assert direct["pdn"]["cap_count"] >= 5
    assert html_out.is_file()
    assert "<svg" in html_out.read_text(encoding="utf-8")

    raw, compact_json = execute_tool(
        "analyze_multidomain",
        {
            "path": str(CASE6_DIR),
            "ambient_temp_c": 85.0,
            "target_z_ohm": 0.5,
        },
        max_chars=6000,
    )
    assert raw["ok"] is True
    assert raw["rail_net"] == "VOUT_5V"
    assert len(compact_json) <= 6000
    parsed = json.loads(compact_json)
    assert parsed["ok"] is True
    assert parsed["rail_net"] == "VOUT_5V"


def test_mcp_export_firmware_cal_and_bom_end_to_end(tmp_path: Path) -> None:
    """MCP Tool #13 `export_firmware_cal_and_bom` works directly and via `execute_tool`."""
    header_out = tmp_path / "mcp_board_cal_patch.h"
    bom_csv_out = tmp_path / "mcp_bom_eco.csv"

    direct = export_firmware_cal_and_bom(
        path=str(CASE6_DIR),
        eco_updates={"R_MON1": "16k"},
        adc_bits=12,
        vref_v=3.3,
        header_out=str(header_out),
        bom_csv_out=str(bom_csv_out),
    )
    assert direct["ok"] is True
    assert direct["header_path"] is not None
    assert direct["bom_csv_path"] is not None
    assert header_out.is_file()
    assert bom_csv_out.is_file()

    stages = direct["firmware_cal"]["stages"]
    assert len(stages) >= 1
    assert stages[0]["stage_type"] == "voltage_divider"
    assert stages[0]["gain_before"] > stages[0]["gain_after"]

    bom_items = direct["bom_eco"]
    assert len(bom_items) == 1
    assert bom_items[0]["designator"] == "R_MON1"
    assert bom_items[0]["lcsc_part"] == "C22814"
    assert bom_items[0]["is_basic"] is True

    raw, compact_json = execute_tool(
        "export_firmware_cal_and_bom",
        {
            "path": str(CASE6_DIR),
            "eco_updates": {"R_MON1": "16k"},
            "adc_bits": 12,
            "vref_v": 3.3,
        },
        max_chars=6000,
    )
    assert raw["ok"] is True
    assert len(compact_json) <= 6000
    parsed = json.loads(compact_json)
    assert parsed["ok"] is True
    assert parsed["bom_eco"][0]["lcsc_part"] == "C22814"
