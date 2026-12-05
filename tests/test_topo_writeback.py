"""Tests for dual-channel real schematic-level topology write-back (.esch2 + online CLI)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from qingpingdiao import mcp_server
from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
from qingpingdiao.eda.detector import EdaInstallation
from qingpingdiao.eda.eprj3_parser import (
    parse_eprj3_project,
    parse_esch2_lines,
    parse_esch2_sheet,
    split_documents,
)
from qingpingdiao.eda.eprj3_topology_writer import (
    TopologyPatchAction,
    TopologyWriteResult,
    apply_topology_patch,
    apply_topology_patch_to_esch2,
    find_free_schematic_slot,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

REPO_ROOT = Path(__file__).resolve().parents[1]
RC_DEMO_DIR = REPO_ROOT / "samples" / "rc_filter_demo"
CASE2_OPAMP_DIR = REPO_ROOT / "benchmarks" / "case2_opamp_filter"


def _assert_no_component_overlap(
    before_positions: list[tuple[float, float]],
    added_positions: list[tuple[float, float]],
    min_dist: float = 25.0,
) -> None:
    """Assert newly added components do not overlap existing components or each other."""
    for ax, ay in added_positions:
        for bx, by in before_positions:
            assert max(abs(ax - bx), abs(ay - by)) >= min_dist, (
                f"Added component at ({ax}, {ay}) overlaps existing component at ({bx}, {by})"
            )
    for i, (ax, ay) in enumerate(added_positions):
        for bx, by in added_positions[i + 1 :]:
            assert max(abs(ax - bx), abs(ay - by)) >= min_dist, (
                f"Added components at ({ax}, {ay}) and ({bx}, {by}) overlap each other"
            )


def _assert_valid_esch2_page_tickets_and_ids(esch2_path: Path) -> None:
    """Assert SCH_PAGE has strictly increasing ticket numbers on newly appended records and unique IDs."""
    records = parse_esch2_lines(esch2_path)
    docs = split_documents(records)
    sch_pages = [d for d in docs if d.head.get("docType") == "SCH_PAGE"]
    assert sch_pages
    page = sch_pages[-1]

    seen_ids: set[str] = set()
    prev_ticket = 0
    for rec in page.records:
        rid = rec.head.get("id")
        assert isinstance(rid, str) and rid
        assert rid not in seen_ids, f"Duplicate record id in SCH_PAGE: {rid}"
        seen_ids.add(rid)

        ticket = rec.head.get("ticket")
        assert isinstance(ticket, int)
        assert ticket >= prev_ticket, f"Non-monotonic ticket {ticket} after {prev_ticket}"
        prev_ticket = ticket


def test_find_free_schematic_slot_grid_aligned_and_collision_free(tmp_path: Path) -> None:
    proj_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    esch2_path = proj_copy / "sch" / "Schematic1" / "P1.esch2"

    sx, sy = find_free_schematic_slot(esch2_path, width=160, height=120)
    assert sx % 10 == 0
    assert sy % 10 == 0
    assert 60 <= sx <= 1110 - 160
    assert 60 <= sy <= 780 - 120

    model = parse_esch2_sheet(esch2_path)
    for comp in model.components:
        cx, cy = comp.position
        in_slot = (sx - 20) <= cx <= (sx + 160 + 20) and (sy - 20) <= cy <= (sy + 120 + 20)
        assert not in_slot, f"Slot ({sx}, {sy}) overlaps existing component {comp.designator} at ({cx}, {cy})"


def test_apply_topology_patches_rc_filter_demo_and_simulate(tmp_path: Path) -> None:
    proj_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    eprj3_path = proj_copy / "rc_filter_demo.eprj3"

    before_model = parse_eprj3_project(eprj3_path)
    before_positions = [c.position for c in before_model.components]

    actions = [
        TopologyPatchAction(
            kind="decoupling_cap",
            target_net="VCC",
            return_net="GND",
            values={"C": "100nF"},
            reason="Add VCC decoupling capacitor",
        ),
        TopologyPatchAction(
            kind="rc_snubber",
            target_net="VOUT",
            return_net="GND",
            values={"R": "22", "C": "1nF"},
            reason="Damp high-frequency ringing on VOUT",
        ),
        TopologyPatchAction(
            kind="bias_divider",
            target_net="VBIAS",
            return_net="GND",
            values={"R_top": "10k", "R_bot": "10k", "supply_net": "VCC"},
            reason="Create mid-rail VBIAS reference",
        ),
    ]

    result = apply_topology_patch_to_esch2(eprj3_path, actions, backup=True)
    assert isinstance(result, TopologyWriteResult)
    assert result.ok is True
    assert result.channel == "offline_esch2"
    assert result.backup_path is not None and Path(result.backup_path).is_file()
    assert result.added_designators == [
        "C_DEC1",
        "R_SNUB1",
        "C_SNUB1",
        "R_BIAS_TOP1",
        "R_BIAS_BOT1",
    ]
    assert set(result.added_nets) >= {"VCC", "SNUB_1", "VBIAS"}

    esch2_path = Path(result.file_modified)
    _assert_valid_esch2_page_tickets_and_ids(esch2_path)

    # Re-parse via parse_eprj3_project and verify full electrical netlist
    after_model = parse_eprj3_project(eprj3_path)
    assert after_model.issues == [], f"Unexpected static issues: {after_model.issues}"

    c_dec = after_model.get_component("C_DEC1")
    r_snub = after_model.get_component("R_SNUB1")
    c_snub = after_model.get_component("C_SNUB1")
    r_top = after_model.get_component("R_BIAS_TOP1")
    r_bot = after_model.get_component("R_BIAS_BOT1")

    assert c_dec is not None and c_dec.value == "100nF" and c_dec.numeric_value == pytest.approx(100e-9)
    assert r_snub is not None and r_snub.value == "22" and r_snub.numeric_value == pytest.approx(22.0)
    assert c_snub is not None and c_snub.value == "1nF" and c_snub.numeric_value == pytest.approx(1e-9)
    assert r_top is not None and r_top.value == "10k" and r_top.numeric_value == pytest.approx(10_000.0)
    assert r_bot is not None and r_bot.value == "10k" and r_bot.numeric_value == pytest.approx(10_000.0)

    # Verify exact pin-to-net connectivity
    assert {p.net_name for p in c_dec.pins} == {"VCC", "GND"}
    assert {p.net_name for p in r_snub.pins} == {"VOUT", "SNUB_1"}
    assert {p.net_name for p in c_snub.pins} == {"SNUB_1", "GND"}
    assert {p.net_name for p in r_top.pins} == {"VCC", "VBIAS"}
    assert {p.net_name for p in r_bot.pins} == {"VBIAS", "GND"}

    assert "C_DEC1.1" in after_model.nets["VCC"].members
    assert "R_BIAS_TOP1.1" in after_model.nets["VCC"].members
    assert "R_SNUB1.1" in after_model.nets["VOUT"].members
    assert set(after_model.nets["SNUB_1"].members) == {"C_SNUB1.1", "R_SNUB1.2"}
    assert set(after_model.nets["VBIAS"].members) == {"R_BIAS_BOT1.1", "R_BIAS_TOP1.2"}

    # Verify no coordinate overlap with existing or newly added components
    added_positions = [
        c.position for c in after_model.components if c.designator in set(result.added_designators)
    ]
    _assert_no_component_overlap(before_positions, added_positions)

    # Run patched schematic cleanly in NgspiceRunner (DC OP + AC)
    runner = NgspiceRunner()
    models = resolve_models(after_model)
    assert models.missing_designators == []

    op_req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 1.0}),
        ],
        probe_nodes=["VCC", "VBIAS", "VOUT"],
    )
    op_res = runner.run_schematic(after_model, models, op_req)
    assert op_res.ok is True, op_res.error
    vbias_v = op_res.op_voltages.get("vbias", op_res.op_voltages.get("v(vbias)"))
    assert vbias_v == pytest.approx(2.5, abs=0.05)

    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"mag": 1.0}),
        ],
        probe_nodes=["VOUT"],
        ac_points_per_dec=20,
        ac_fstart=10.0,
        ac_fstop=1e6,
    )
    ac_res = runner.run_schematic(after_model, models, ac_req)
    assert ac_res.ok is True, ac_res.error
    assert "v(vout)_mag_db" in ac_res.waveforms
    assert len(ac_res.waveforms["v(vout)_mag_db"]) > 50


def test_apply_topology_patches_case2_opamp_filter_and_simulate(tmp_path: Path) -> None:
    proj_copy = tmp_path / "case2_opamp_filter"
    shutil.copytree(CASE2_OPAMP_DIR, proj_copy)
    eprj3_path = proj_copy / "case2_opamp_filter.eprj3"

    before_model = parse_eprj3_project(eprj3_path)
    before_positions = [c.position for c in before_model.components]

    actions = [
        TopologyPatchAction(
            kind="decoupling_cap",
            target_net="VCC",
            return_net="GND",
            values={"C": "100nF"},
        ),
        TopologyPatchAction(
            kind="rc_snubber",
            target_net="VOUT",
            return_net="GND",
            values={"R": "22", "C": "1nF"},
        ),
        TopologyPatchAction(
            kind="bias_divider",
            target_net="VBIAS",
            return_net="GND",
            values={"R_top": "10k", "R_bot": "10k", "supply_net": "VCC"},
        ),
    ]

    result = apply_topology_patch_to_esch2(eprj3_path, actions, backup=True)
    assert result.ok is True
    assert result.added_designators == [
        "C_DEC1",
        "R_SNUB1",
        "C_SNUB1",
        "R_BIAS_TOP1",
        "R_BIAS_BOT1",
    ]
    # VCC already existed in case2_opamp_filter, and SNUB_1 / VBIAS are newly created nets
    assert "VCC" not in result.added_nets
    assert {"SNUB_1", "VBIAS"}.issubset(set(result.added_nets))

    after_model = parse_eprj3_project(eprj3_path)
    assert after_model.issues == [], f"Unexpected static issues: {after_model.issues}"

    # Verify VCC decoupling cap is electrically tied to the existing U1 VCC rail
    assert "C_DEC1.1" in after_model.nets["VCC"].members
    assert "R_BIAS_TOP1.1" in after_model.nets["VCC"].members
    assert "R_SNUB1.1" in after_model.nets["VOUT"].members

    added_positions = [
        c.position for c in after_model.components if c.designator in set(result.added_designators)
    ]
    _assert_no_component_overlap(before_positions, added_positions)

    # Simulate patched case2_opamp_filter in NgspiceRunner
    runner = NgspiceRunner()
    models = resolve_models(after_model)
    assert models.missing_designators == []

    ac_req = SimulationRequest(
        sim_type="ac",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="ac", params={"dc": 1.0, "mag": 1.0}),
        ],
        probe_nodes=["VOUT", "VBIAS"],
        ac_points_per_dec=20,
        ac_fstart=10.0,
        ac_fstop=1e5,
    )
    ac_res = runner.run_schematic(after_model, models, ac_req)
    assert ac_res.ok is True, ac_res.error
    assert "v(vout)_mag_db" in ac_res.waveforms
    assert len(ac_res.waveforms["v(vout)_mag_db"]) > 40


def test_series_damping_auto_increment_and_embedded_lib_synthesis(tmp_path: Path) -> None:
    """Verify series_damping, auto-incrementing designators, and synthesizing missing RES/CAP/GND docs."""
    # Create a bare-minimum .esch2 with NO embedded RES/CAP/GND library documents
    bare_esch2 = tmp_path / "bare.esch2"
    lines = [
        json.dumps({"type": "DOCHEAD", "ticket": 1}, separators=(",", ":"))
        + "||"
        + json.dumps({"docType": "SCH_PAGE", "uuid": "page_bare"}, separators=(",", ":"))
        + "|",
        json.dumps({"type": "META", "ticket": 1, "id": "META"}, separators=(",", ":"))
        + "||"
        + json.dumps({"title": "P1"}, separators=(",", ":"))
        + "|",
    ]
    bare_esch2.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Apply decoupling_cap + two series_damping actions to verify lib synthesis & index auto-increment
    res1 = apply_topology_patch_to_esch2(
        bare_esch2,
        [
            TopologyPatchAction(kind="decoupling_cap", target_net="VCC", return_net="GND", values={"C": "470nF"}),
            TopologyPatchAction(kind="series_damping", target_net="SIG", values={"R": "33"}),
            TopologyPatchAction(kind="series_damping", target_net="CLK", values={"R": "22", "out_net": "CLK_OUT"}),
        ],
        backup=False,
    )
    assert res1.ok is True
    assert res1.backup_path is None
    assert res1.added_designators == ["C_DEC1", "R_DAMP1", "R_DAMP2"]

    model = parse_esch2_sheet(bare_esch2)
    assert model.issues == [], f"Unexpected static issues: {model.issues}"

    c1 = model.get_component("C_DEC1")
    r1 = model.get_component("R_DAMP1")
    r2 = model.get_component("R_DAMP2")
    assert c1 is not None and {p.net_name for p in c1.pins} == {"VCC", "GND"}
    assert r1 is not None and r1.value == "33" and {p.net_name for p in r1.pins} == {"SIG", "SIG_DAMP"}
    assert r2 is not None and r2.value == "22" and {p.net_name for p in r2.pins} == {"CLK", "CLK_OUT"}


def test_cli_client_add_schematic_component_and_wires_mock() -> None:
    client = EdaCliClient(executable="D:/lceda-pro/lceda-pro.exe")
    invoked: list[tuple[str, str, Any]] = []

    def fake_invoke(session_id: str, code: str, args: Any = None, timeout_ms: int = 60000) -> Any:
        invoked.append((session_id, code, args))
        return {
            "components": [{"id": "comp_c_dec1", "designator": "C_DEC1"}],
            "wires": [{"id": "wire_1", "net": "VCC"}, {"id": "wire_2", "net": "GND"}],
        }

    comps = [{"designator": "C_DEC1", "value": "100nF", "x": 600, "y": 400, "rotation": 270}]
    wires = [
        {"net": "VCC", "points": [[600, 420], [600, 440]]},
        {"net": "GND", "points": [[600, 380], [600, 360]]},
    ]

    with patch.object(client, "invoke_js", side_effect=fake_invoke):
        out = client.add_schematic_component_and_wires(
            session_id="sess-99",
            project_id="proj-1",
            schematic_name="Schematic1",
            page_name="P1",
            components=comps,
            wires=wires,
        )

    assert len(invoked) == 1
    sid, js_code, js_args = invoked[0]
    assert sid == "sess-99"
    assert "eda.sch_SourcePrimitiveComponent.add" in js_code
    assert "eda.sch_SourcePrimitiveWire.add" in js_code
    assert "eda.sch_SourceDocument.waitForPersistReady" in js_code
    assert js_args == {
        "projectId": "proj-1",
        "schematicName": "Schematic1",
        "pageName": "P1",
        "components": comps,
        "wires": wires,
    }
    assert out["components"][0]["designator"] == "C_DEC1"
    assert len(out["wires"]) == 2


def test_apply_topology_patch_online_cli_routing_and_fallback(tmp_path: Path) -> None:
    proj_copy = tmp_path / "rc_filter_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    eprj3_path = proj_copy / "rc_filter_demo.eprj3"

    fake_install = EdaInstallation(
        executable=Path("D:/lceda-pro/lceda-pro.exe"),
        edition="JLCEDA Pro",
        version="4.1.126",
        source_api_supported=True,
        wait_barriers_supported=True,
    )
    action = TopologyPatchAction(
        kind="decoupling_cap",
        target_net="VCC",
        return_net="GND",
        values={"C": "100nF"},
    )

    # 1. Online CLI connected -> routes to channel="online_cli"
    mock_client = MagicMock()
    mock_client.doctor.return_value = {"connected": True}
    mock_client.session_context.return_value.__enter__.return_value = "sess-online-1"
    mock_client.session_context.return_value.__exit__.return_value = None
    mock_client.add_schematic_component_and_wires.return_value = {
        "components": [{"id": "c1", "designator": "C_DEC1"}],
        "wires": [{"id": "w1"}, {"id": "w2"}],
    }

    with (
        patch("qingpingdiao.eda.eprj3_topology_writer.detect_eda_cli", return_value=fake_install),
        patch("qingpingdiao.eda.eprj3_topology_writer.EdaCliClient", return_value=mock_client),
    ):
        online_res = apply_topology_patch(eprj3_path, [action], prefer_online_cli=True)

    assert online_res.ok is True
    assert online_res.channel == "online_cli"
    assert online_res.added_designators == ["C_DEC1"]
    assert online_res.warnings == []
    mock_client.doctor.assert_called_once()
    mock_client.add_schematic_component_and_wires.assert_called_once()

    # 2. Online CLI error -> gracefully falls back to channel="offline_esch2" and patches disk
    failing_client = MagicMock()
    failing_client.doctor.return_value = {"connected": True}
    failing_client.session_context.return_value.__enter__.return_value = "sess-online-2"
    failing_client.session_context.return_value.__exit__.return_value = None
    failing_client.add_schematic_component_and_wires.side_effect = EdaCliError(
        code="BRIDGE_ERROR", message="timeout"
    )

    with (
        patch("qingpingdiao.eda.eprj3_topology_writer.detect_eda_cli", return_value=fake_install),
        patch("qingpingdiao.eda.eprj3_topology_writer.EdaCliClient", return_value=failing_client),
    ):
        fallback_res = apply_topology_patch(eprj3_path, [action], backup=True, prefer_online_cli=True)

    assert fallback_res.ok is True
    assert fallback_res.channel == "offline_esch2"
    assert fallback_res.added_designators == ["C_DEC1"]
    assert len(fallback_res.warnings) == 1
    assert "offline_esch2" in fallback_res.warnings[0]

    reloaded = parse_eprj3_project(eprj3_path)
    assert reloaded.get_component("C_DEC1") is not None


def test_mcp_session_cache_per_project_isolation_and_cir_export(tmp_path: Path) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    shutil.copytree(RC_DEMO_DIR, proj_a)
    shutil.copytree(CASE2_OPAMP_DIR, proj_b)
    eprj_a = proj_a / "rc_filter_demo.eprj3"
    eprj_b = proj_b / "case2_opamp_filter.eprj3"

    mcp_server._PROJECT_SESSION_CACHES.clear()
    mcp_server._SESSION_CACHE.clear()
    mcp_server._LAST_PROJECT_KEY = None

    targets = [{"name": "cutoff_hz", "node": "VOUT", "target_value": 1000.0, "unit": "Hz", "tolerance_pct": 5.0}]
    diag_a = mcp_server.diagnose_root_cause(str(eprj_a), targets=targets, sim_type="ac")
    diag_b = mcp_server.diagnose_root_cause(str(eprj_b), targets=targets, sim_type="ac")
    assert diag_a["ok"] is True
    assert diag_b["ok"] is True

    key_a = mcp_server._project_cache_key(eprj_a)
    key_b = mcp_server._project_cache_key(eprj_b)
    assert key_a != key_b
    assert key_a in mcp_server._PROJECT_SESSION_CACHES
    assert key_b in mcp_server._PROJECT_SESSION_CACHES
    # Project A cache has only R1/C1 confidences; Project B has U1 (LM358) — no cross-contamination!
    assert "U1" not in mcp_server._PROJECT_SESSION_CACHES[key_a]["model_confidences"]
    assert "U1" in mcp_server._PROJECT_SESSION_CACHES[key_b]["model_confidences"]
    assert mcp_server._PROJECT_SESSION_CACHES[key_a].get("netlist_text")
    assert mcp_server._PROJECT_SESSION_CACHES[key_b].get("netlist_text")

    # Generating report for Project A after running Project B must hydrate Project A's netlist/cache
    report_a_path = tmp_path / "report_a.html"
    rep_a = mcp_server.generate_diagnostic_report(
        report_data={
            "project_name": "proj_a",
            "goal_summary": "Verify Project A isolation",
            "passed": True,
        },
        output_path=str(report_a_path),
        project_path=str(eprj_a),
    )
    assert rep_a["ok"] is True
    assert report_a_path.is_file()
    cir_a_path = report_a_path.with_suffix(".cir")
    assert cir_a_path.is_file()
    cir_text = cir_a_path.read_text(encoding="utf-8")
    assert "LM358" not in cir_text
    assert "R1" in cir_text
