"""Unit, mocked CLI, and live-optional tests for B1 native JLCEDA Pro simulation integration."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from qingpingdiao.eda.cli_client import (
    DYNAMIC_PUSH_EVENT_TYPES,
    SPICE_PUSH_EVENT_TYPES,
    EdaCliClient,
    EdaCliError,
    build_simulation_result_payload,
)
from qingpingdiao.eda.detector import detect_eda_cli
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project
from qingpingdiao.eda.netlist_diff import (
    compare_netlists,
    normalize_component_value,
    normalize_designator,
    normalize_spice_node,
    parse_spice_netlist_components,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE1_EPRJ3 = REPO_ROOT / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
CASE2_EPRJ3 = REPO_ROOT / "benchmarks" / "case2_opamp_filter" / "case2_opamp_filter.eprj3"


# ---------------------------------------------------------------------------
# cli_client.py B1 simulation API tests (mocked)
# ---------------------------------------------------------------------------


def test_export_simulation_netlist_calls_official_api_and_returns_dict(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    captured: dict[str, Any] = {}

    def fake_invoke(session_id: str, code: str, args: Any = None, timeout_ms: int = 60000) -> Any:
        captured["session_id"] = session_id
        captured["code"] = code
        captured["args"] = args
        return {
            "filename": "case1_sim.cir",
            "netlist_type": "Ngspice",
            "size": 42,
            "content": "* Case1\nR1 VIN VOUT 1.5k\n.end\n",
        }

    with patch.object(client, "invoke_js", side_effect=fake_invoke):
        res = client.export_simulation_netlist(
            "sess-sim-1",
            filename="case1_sim",
            netlist_type="Ngspice",
            open_first_schematic=True,
        )

    assert captured["session_id"] == "sess-sim-1"
    assert "eda.sch_ManufactureData.getSimulationNetlistFile" in captured["code"]
    assert "eda.dmt_EditorControl.openDocument" in captured["code"]
    assert "waitForAllDocsConsistent" in captured["code"]
    assert captured["args"] == {
        "filename": "case1_sim",
        "netlistType": "Ngspice",
        "openFirstSchematic": True,
    }
    assert res["filename"] == "case1_sim.cir"
    assert "R1 VIN VOUT 1.5k" in res["content"]


def test_export_simulation_netlist_rejects_invalid_type(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    with pytest.raises(ValueError, match="Unsupported simulation netlist_type"):
        client.export_simulation_netlist("sess-1", netlist_type="LTspice")


def test_export_ngspice_netlist_delegates_to_export_simulation_netlist(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    with patch.object(
        client,
        "export_simulation_netlist",
        return_value={"filename": "rc.cir", "netlist_type": "Ngspice", "content": "* ok"},
    ) as mock_export:
        res = client.export_ngspice_netlist("sess-2", filename="rc")

    assert res["filename"] == "rc.cir"
    mock_export.assert_called_once_with("sess-2", filename="rc", netlist_type="Ngspice")


@pytest.mark.parametrize(
    "event_type",
    sorted(SPICE_PUSH_EVENT_TYPES | DYNAMIC_PUSH_EVENT_TYPES),
)
def test_push_simulation_result_supports_all_official_event_types(
    tmp_path: Path, event_type: str
) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    captured: dict[str, Any] = {}

    def fake_invoke(session_id: str, code: str, args: Any = None, timeout_ms: int = 60000) -> Any:
        captured["session_id"] = session_id
        captured["code"] = code
        captured["args"] = args
        return {"pushed": True, "event_type": args["eventType"], "result": None}

    payload = {"analysis": "tran", "points": [{"t": 0.0, "vout": 3.3}]}
    with patch.object(client, "invoke_js", side_effect=fake_invoke):
        res = client.push_simulation_result("sess-push", payload, event_type=event_type)

    assert "eda.sch_SimulationEngine.pushData" in captured["code"]
    assert captured["args"] == {"eventType": event_type, "payload": payload}
    assert res["pushed"] is True
    assert res["event_type"] == event_type


def test_push_simulation_result_validates_event_type_and_payload(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    with pytest.raises(ValueError, match="Unsupported simulation push event_type"):
        client.push_simulation_result("sess-1", {}, event_type="UNKNOWN_EVENT")
    with pytest.raises(TypeError, match="payload must be a dict"):
        client.push_simulation_result("sess-1", ["not", "a", "dict"])  # type: ignore[arg-type]


def test_build_simulation_result_payload_tran_and_ac_downsampling() -> None:
    tran = build_simulation_result_payload(
        "tran",
        [0.0, 1e-3, 2e-3, 3e-3],
        {"vout": [0.0, 1.5, 3.0, 3.3], "vin": [5.0, 5.0, 5.0, 5.0]},
        max_points=2,
        metadata={"engine": "ngspice-47"},
    )
    assert tran["analysis"] == "tran"
    assert len(tran["points"]) == 2
    assert tran["points"][0] == {"t": 0.0, "vout": 0.0, "vin": 5.0}
    assert tran["points"][1] == {"t": 2e-3, "vout": 3.0, "vin": 5.0}
    assert tran["metadata"] == {"engine": "ngspice-47"}

    ac = build_simulation_result_payload(
        "AC",
        [10.0, 100.0, 1000.0],
        {"vout_mag_db": [0.0, -0.5, -3.0]},
    )
    assert ac["analysis"] == "ac"
    assert ac["points"][2] == {"f": 1000.0, "vout_mag_db": -3.0}


def test_docstrings_distinguish_wrapper_vs_official_api() -> None:
    assert "QingPingDiao" in (EdaCliClient.add_schematic_component_and_wires.__doc__ or "")
    assert "NOT a native JLCEDA Pro API name" in (
        EdaCliClient.add_schematic_component_and_wires.__doc__ or ""
    )
    assert "eda.sch_ManufactureData.getSimulationNetlistFile" in (
        EdaCliClient.export_simulation_netlist.__doc__ or ""
    )
    assert "eda.sch_SimulationEngine.pushData" in (
        EdaCliClient.push_simulation_result.__doc__ or ""
    )


# ---------------------------------------------------------------------------
# netlist_diff.py unit tests (offline)
# ---------------------------------------------------------------------------


def test_normalizers_handle_ground_designators_and_values() -> None:
    assert normalize_spice_node("GND") == "0"
    assert normalize_spice_node("agnd") == "0"
    assert normalize_spice_node("0") == "0"
    assert normalize_spice_node("vout_3v3") == "VOUT_3V3"

    assert normalize_designator("X_U1") == "U1"
    assert normalize_designator("XU1") == "U1"
    assert normalize_designator("D_D1") == "D1"
    assert normalize_designator("R_LOAD") == "R_LOAD"
    assert normalize_designator("C_OUT") == "C_OUT"

    assert normalize_component_value("10k") == ("10k", pytest.approx(1e4))
    assert normalize_component_value("10000") == ("10k", pytest.approx(1e4))
    assert normalize_component_value("100nF") == ("100n", pytest.approx(1e-7))
    assert normalize_component_value("4k7") == ("4.7k", pytest.approx(4700.0))
    assert normalize_component_value("LM358") == ("LM358", None)


def test_parse_spice_netlist_skips_subckt_control_and_joins_continuations() -> None:
    netlist = """
* Sample Ngspice Netlist
.subckt X_AMP in+ in- out
R_INT in+ in- 1Meg
.ends X_AMP

R1 VIN
+ VMID 10K ; inline comment
C1 GND VMID 100nF
X_U1 VMID 0 VOUT X_AMP params: gain=100
V_IN VIN 0 DC 5

.control
op
print all
.endc
.end
"""
    comps = parse_spice_netlist_components(netlist, include_sources=False)
    by_des = {c.designator: c for c in comps}
    assert set(by_des) == {"R1", "C1", "U1"}
    assert by_des["R1"].nodes == ["VIN", "VMID"]
    assert by_des["R1"].normalized_value == "10k"
    assert by_des["C1"].nodes == ["0", "VMID"]
    assert by_des["C1"].normalized_value == "100n"
    assert by_des["U1"].nodes == ["VMID", "0", "VOUT"]
    assert by_des["U1"].normalized_value == "X_AMP"


def test_compare_netlists_detects_matches_and_diffs_and_renders_markdown() -> None:
    official = """
* Official Export
R1 VIN VMID 10000
C1 0 VMID 100n
R2 VMID VOUT 4.7k
C_EXTRA VOUT 0 1u
.end
"""
    offline = """
* Offline Parsed
R1 VMID VIN 10k
C1 VMID GND 100nF
R2 VMID WRONG_NET 10k
R_ONLY_OFFLINE VOUT 0 1k
.end
"""
    report = compare_netlists(official, offline)
    assert report.official_component_count == 4
    assert report.offline_component_count == 4
    assert report.exact_matches == 2  # R1 (swapped symmetric pins) & C1 (GND==0)
    assert report.only_in_official == ["C_EXTRA"]
    assert report.only_in_offline == ["R_ONLY_OFFLINE"]
    assert report.value_mismatches == ["R2"]
    assert report.connectivity_mismatches == ["R2"]
    assert report.is_consistent is False

    md = report.to_markdown_table()
    assert "### Netlist Consistency Diff:" in md
    assert "| `R1` |" in md
    assert "**PASS**" in md
    assert "**VALUE+NET_DIFF**" in md
    assert "**ONLY_OFFICIAL**" in md
    assert "**ONLY_OFFLINE**" in md


@pytest.mark.parametrize(
    ("project_path", "expected_count"),
    [
        (CASE1_EPRJ3, 8),
        (CASE2_EPRJ3, 6),
    ],
)
def test_compare_netlists_on_real_benchmarks(project_path: Path, expected_count: int) -> None:
    sch = parse_eprj3_project(project_path)
    resolved = resolve_models(sch)
    runner = NgspiceRunner()
    netlist = runner.build_netlist(
        sch,
        resolved,
        SimulationRequest(sim_type="op", include_parasitics=False),
    )

    report = compare_netlists(
        netlist,
        sch,
        official_label=f"{project_path.stem} Ngspice Netlist",
        offline_label=f"{project_path.stem} Offline .esch2",
    )
    assert report.official_component_count == expected_count
    assert report.offline_component_count == expected_count
    assert report.exact_matches == expected_count
    assert report.is_consistent is True
    assert report.consistency_pct == pytest.approx(100.0)
    md = report.to_markdown_table()
    assert "100.0% (CONSISTENT)" in md


def test_netlist_diff_collapses_injected_parasitics_transparently() -> None:
    """With include_parasitics=True, collapsing expected ESR/DCR items yields 100% topological equivalence."""
    proj = Path(__file__).resolve().parents[1] / "benchmarks" / "case1_power_regulator" / "case1_power_regulator.eprj3"
    sch = parse_eprj3_project(proj)
    resolved = resolve_models(sch)
    req = SimulationRequest(sim_type="op", include_parasitics=True)
    netlist_with_p = NgspiceRunner().build_netlist(sch, resolved, req)

    collapsed = compare_netlists(netlist_with_p, sch, collapse_parasitics=True)
    assert collapsed.is_consistent
    assert collapsed.consistency_pct == pytest.approx(100.0)
    assert collapsed.parasitics_collapsed is True
    assert set(collapsed.injected_parasitic_elements) == {"R_DCR_L1", "R_ESR_C1", "R_ESR_C3", "R_ESR_C_OUT"}
    assert "Injected Parasitics Collapsed" in collapsed.to_markdown_table()

    raw_strict = compare_netlists(netlist_with_p, sch, collapse_parasitics=False)
    assert not raw_strict.is_consistent
    assert len(raw_strict.only_in_official) == 4
    assert len(raw_strict.connectivity_mismatches) == 4


def test_compare_netlists_rejects_polarized_and_multipin_swaps() -> None:
    """Reversed diode, MOSFET, and op-amp pin orders MUST fail consistency check."""
    official = """
* Official
D1 VIN VOUT D_1N4148
M1 DRAIN GATE SRC 0 M_2N7002
X_U1 INP INN VCC 0 VOUT X_OP07
R1 VIN VOUT 10k
.end
"""
    # R1 swapped is allowed (symmetric 2-pin), but D1/M1/U1 swapped MUST fail!
    offline = """
* Offline with reversed polarized/multi-pin devices
D1 VOUT VIN 1N4148
M1 SRC GATE DRAIN 0 M_2N7002
X_U1 INN INP VCC 0 VOUT OP07C
R1 VOUT VIN 10k
.end
"""
    report = compare_netlists(official, offline)
    assert report.is_consistent is False
    assert set(report.connectivity_mismatches) == {"D1", "M1", "U1"}
    assert report.value_mismatches == []
    assert report.exact_matches == 1  # Only symmetric R1 matches
    by_des = {d.designator: d for d in report.component_diffs}
    for des in ("D1", "M1", "U1"):
        assert by_des[des].status == "connectivity_mismatch"
        assert "polarized/multi-pin order mismatch" in by_des[des].notes


def test_compare_netlists_rejects_short_numeric_model_substring_mismatch() -> None:
    """OP07 must not falsely match OP070, while OP07 vs OP07C still matches."""
    official = """
X_U1 INP INN VCC 0 VOUT X_OP07
X_U2 INP INN VCC 0 VOUT X_OP07
.end
"""
    offline = """
X_U1 INP INN VCC 0 VOUT OP070
X_U2 INP INN VCC 0 VOUT OP07C
.end
"""
    report = compare_netlists(official, offline)
    assert report.is_consistent is False
    assert report.value_mismatches == ["U1"]
    assert report.exact_matches == 1


def test_compare_netlists_collapses_chained_parasitics_and_keeps_normal_parts() -> None:
    """Chained R_PCB/L_PCB/R_ESR parasitics collapse via Union-Find without dropping normal parts."""
    official = """
* Official with chained parasitics + shunt parasitic cap + normal R_PCB_SENSE
R_ESR_C1 VOUT_PCB2 C1_ESR 0.02
L_PCB_1 VOUT_PCB1 VOUT_PCB2 2n
R_PCB_1 VOUT VOUT_PCB1 0.05
C_PCB_1 VOUT_PCB1 0 3p
C1 C1_ESR 0 10u
R_PCB_SENSE VIN VOUT 10k
.end
"""
    offline = """
* Clean schematic
C1 VOUT 0 10uF
R_PCB_SENSE VIN VOUT 10k
.end
"""
    report = compare_netlists(official, offline, collapse_parasitics=True)
    assert report.is_consistent is True
    assert report.consistency_pct == pytest.approx(100.0)
    assert report.official_component_count == 2
    assert set(report.matched_designators) == {"C1", "R_PCB_SENSE"}
    assert set(report.injected_parasitic_elements) == {
        "C_PCB_1",
        "L_PCB_1",
        "R_ESR_C1",
        "R_PCB_1",
    }


# ---------------------------------------------------------------------------
# Live-optional test (auto-skipped if local JLCEDA Pro CLI is unavailable)
# ---------------------------------------------------------------------------


def test_live_jlceda_pro_push_simulation_result() -> None:
    installation = detect_eda_cli()
    if installation is None:
        pytest.skip("Local JLCEDA Pro / EasyEDA Pro CLI not found")

    client = EdaCliClient(executable=installation.executable)
    try:
        doctor = client.doctor()
    except EdaCliError:
        pytest.skip("Local JLCEDA Pro CLI bridge is not running")
    if not doctor.get("connected"):
        pytest.skip("Local JLCEDA Pro CLI bridge is not connected")

    payload = build_simulation_result_payload(
        "tran",
        [0.0, 0.001],
        {"vout": [0.0, 3.3]},
    )
    with client.session_context(project_path=None, headless=True) as sid:
        res = client.push_simulation_result(sid, payload, event_type="SIMULATION_RESULT")
    assert res["pushed"] is True
    assert res["event_type"] == "SIMULATION_RESULT"
