"""Regression tests for B3 Case 3 bugfixes (designator normalization, snubber bounds, atomic .bak safety)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from qingpingdiao import mcp_server
from qingpingdiao.analysis.metrics import extract_tran_ringing
from qingpingdiao.analysis.optimizer import _infer_physical_bounds, optimize_parameters
from qingpingdiao.analysis.schemas import MetricTarget
from qingpingdiao.eda.eprj3_parser import parse_engineering_value, parse_eprj3_project
from qingpingdiao.eda.eprj3_topology_writer import (
    TopologyPatchAction,
    _build_online_cli_payloads,
    apply_topology_patch_to_esch2,
)
from qingpingdiao.eda.eprj3_writer import apply_parameter_updates
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

REPO_ROOT = Path(__file__).resolve().parents[1]
RC_DEMO_DIR = REPO_ROOT / "samples" / "rc_filter_demo"
CASE3_DIR = REPO_ROOT / "benchmarks" / "case3_mcu_pwm_adc"


# ---------------------------------------------------------------------------
# Bug 1: Designator prefix normalization across all 4 topology patch kinds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_prefix", "expected"),
    [
        ("", ["R_SNUB1", "C_SNUB1"]),
        ("SNUB", ["R_SNUB1", "C_SNUB1"]),
        ("SNUB1", ["R_SNUB1", "C_SNUB1"]),
        ("SNUB_1", ["R_SNUB1", "C_SNUB1"]),
        ("R_SNUB", ["R_SNUB1", "C_SNUB1"]),
        ("C_SNUB", ["R_SNUB1", "C_SNUB1"]),
        ("R_SNUB1", ["R_SNUB1", "C_SNUB1"]),
        ("C_SNUB1", ["R_SNUB1", "C_SNUB1"]),
        ("R_R_SNUB11", ["R_SNUB1", "C_SNUB1"]),
        ("R_VDS2", ["R_VDS1", "C_VDS1"]),
    ],
)
def test_rc_snubber_designator_prefix_normalization(
    tmp_path: Path,
    raw_prefix: str,
    expected: list[str],
) -> None:
    proj_copy = tmp_path / "rc_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    eprj3 = proj_copy / "rc_filter_demo.eprj3"
    esch2 = proj_copy / "sch" / "Schematic1" / "P1.esch2"

    action = TopologyPatchAction(
        kind="rc_snubber",
        target_net="VOUT",
        return_net="GND",
        values={"R": "47", "C": "10nF"},
        designator_prefix=raw_prefix,
    )

    # Online CLI payload builder must produce identical normalized designators
    _, _, online_added, _ = _build_online_cli_payloads(esch2, [action])
    assert online_added == expected

    # Offline .esch2 writer must produce clean designators (never R_SNUB11 or R_R_SNUB11)
    res = apply_topology_patch_to_esch2(eprj3, [action], backup=True)
    assert res.ok is True
    assert res.added_designators == expected


def test_rc_snubber_prefix_increments_cleanly_when_snub1_exists(tmp_path: Path) -> None:
    proj_copy = tmp_path / "rc_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    eprj3 = proj_copy / "rc_filter_demo.eprj3"

    first = apply_topology_patch_to_esch2(
        eprj3,
        [
            TopologyPatchAction(
                kind="rc_snubber",
                target_net="VOUT",
                return_net="GND",
                values={"R": "47", "C": "10nF"},
                designator_prefix="R_SNUB1",
            )
        ],
    )
    assert first.added_designators == ["R_SNUB1", "C_SNUB1"]

    second = apply_topology_patch_to_esch2(
        eprj3,
        [
            TopologyPatchAction(
                kind="rc_snubber",
                target_net="VOUT",
                return_net="GND",
                values={"R": "33", "C": "4.7nF"},
                designator_prefix="R_SNUB1",
            )
        ],
    )
    assert second.added_designators == ["R_SNUB2", "C_SNUB2"]


@pytest.mark.parametrize(
    ("kind", "raw_prefix", "values", "expected"),
    [
        ("decoupling_cap", "C_DEC1", {"C": "100nF"}, ["C_DEC1"]),
        ("decoupling_cap", "C_C_DEC11", {"C": "100nF"}, ["C_DEC1"]),
        ("decoupling_cap", "DEC1", {"C": "100nF"}, ["C_DEC1"]),
        ("decoupling_cap", "C_VCC2", {"C": "100nF"}, ["C_VCC1"]),
        ("series_damping", "R_DAMP1", {"R": "22"}, ["R_DAMP1"]),
        ("series_damping", "R_R_DAMP11", {"R": "22"}, ["R_DAMP1"]),
        ("series_damping", "DAMP1", {"R": "22"}, ["R_DAMP1"]),
        ("series_damping", "R_GATE1", {"R": "10"}, ["R_GATE1"]),
        ("bias_divider", "R_BIAS1", {"R_top": "10k", "R_bot": "10k"}, ["R_BIAS_TOP1", "R_BIAS_BOT1"]),
        ("bias_divider", "R_BIAS_TOP1", {"R_top": "10k", "R_bot": "10k"}, ["R_BIAS_TOP1", "R_BIAS_BOT1"]),
        ("bias_divider", "BIAS1", {"R_top": "10k", "R_bot": "10k"}, ["R_BIAS_TOP1", "R_BIAS_BOT1"]),
        ("bias_divider", "R_VREF2", {"R_top": "10k", "R_bot": "10k"}, ["R_VREF_TOP1", "R_VREF_BOT1"]),
    ],
)
def test_other_patch_kinds_designator_prefix_normalization(
    tmp_path: Path,
    kind: str,
    raw_prefix: str,
    values: dict[str, str],
    expected: list[str],
) -> None:
    proj_copy = tmp_path / "rc_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    eprj3 = proj_copy / "rc_filter_demo.eprj3"

    action = TopologyPatchAction(
        kind=kind,  # type: ignore[arg-type]
        target_net="VOUT",
        return_net="GND",
        values=values,
        designator_prefix=raw_prefix,
    )
    res = apply_topology_patch_to_esch2(eprj3, [action], backup=False)
    assert res.ok is True
    assert res.added_designators == expected


# ---------------------------------------------------------------------------
# Bug 2: Physical bounds for snubber/damping optimization + overshoot_pct default
# ---------------------------------------------------------------------------


def test_infer_physical_bounds_for_snubber_and_damping() -> None:
    assert _infer_physical_bounds("R_SNUB1", "R", 47.0) == (4.7, 1000.0)
    assert _infer_physical_bounds("R_DAMP1", "R", 22.0) == (4.7, 1000.0)
    assert _infer_physical_bounds("R_GATE1", "R", 10.0) == (4.7, 1000.0)
    assert _infer_physical_bounds("C_SNUB1", "C", 10e-9) == (100e-12, 1e-6)
    # Regular signal/filter resistors enforce >= 100 ohm physical lower bound
    assert _infer_physical_bounds("R1", "R", 1000.0) == (100.0, 1e6)
    # Shunt/load resistors retain default ±3 decade range
    assert _infer_physical_bounds("R_LOAD", "R", 1000.0) == (1.0, 1e6)
    assert _infer_physical_bounds("R_SHUNT", "R", 1000.0) == (1.0, 1e6)
    # Explicit bounds override defaults
    assert _infer_physical_bounds("R_SNUB1", "R", 47.0, {"R_SNUB1": (10.0, 220.0)}) == (10.0, 220.0)


def test_case3_snubber_optimization_stays_within_physical_bounds_and_reduces_overshoot(
    tmp_path: Path,
) -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice executable not available in environment")

    proj_copy = tmp_path / "case3_mcu_pwm_adc"
    shutil.copytree(CASE3_DIR, proj_copy)
    eprj3 = proj_copy / "case3_mcu_pwm_adc.eprj3"

    stimuli_dicts = [
        {"name": "VBUS", "node_pos": "VBUS", "node_neg": "0", "kind": "dc", "params": {"dc": 12.0}},
        {
            "name": "VPWM",
            "node_pos": "PWM_IN",
            "node_neg": "0",
            "kind": "pulse",
            "params": {
                "v1": 0.0,
                "v2": 5.0,
                "td": 0.0,
                "tr": "20n",
                "tf": "20n",
                "pw": "25u",
                "per": "50u",
            },
        },
    ]
    stim_specs = [StimulusSpec.model_validate(s) for s in stimuli_dicts]
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=stim_specs,
        probe_nodes=["VDS"],
        tran_step="20n",
        tran_stop="100u",
    )

    # Baseline VDS overshoot without snubber is >80%
    base_model = parse_eprj3_project(eprj3)
    base_sim = runner.run_schematic(base_model, resolve_models(base_model), tran_req)
    assert base_sim.ok, base_sim.error
    base_overshoot = extract_tran_ringing(base_sim, "VDS", nominal_v=12.0)["peak_overshoot_pct"]
    assert base_overshoot > 80.0

    # Insert RC snubber with malformed prefix "R_SNUB1" via MCP tool omitting max_value on overshoot_pct
    mcp_server._PROJECT_SESSION_CACHES.clear()
    patch_res = mcp_server.apply_topology_patch_and_verify(
        path=str(eprj3),
        actions=[
            {
                "kind": "rc_snubber",
                "target_net": "VDS",
                "return_net": "GND",
                "values": {"R": "47", "C": "10nF"},
                "designator_prefix": "R_SNUB1",
            }
        ],
        targets=[{"name": "overshoot_pct", "node": "VDS", "target_value": 0.0, "unit": "%"}],
        sim_type="tran",
        stimuli=stimuli_dicts,
        backup=True,
    )
    assert patch_res["ok"] is True
    assert patch_res["topology_write_result"]["added_designators"] == ["R_SNUB1", "C_SNUB1"]
    # Omitting max_value on overshoot_pct must default to <= 50.0% rather than failing on == 0.0
    assert patch_res["metrics"][0]["passed"] is True, patch_res["metrics"]
    assert patch_res["verified"] is True

    # Optimize R_SNUB1 + C_SNUB1 and verify R_SNUB1 never runs away to >1k ohm open-circuit
    patched_model = parse_eprj3_project(eprj3)
    opt_res = optimize_parameters(
        schematic=patched_model,
        resolved=resolve_models(patched_model),
        request=tran_req,
        targets=[MetricTarget(name="overshoot_pct", node="VDS", target_value=0.0, max_value=50.0, unit="%")],
        tunable_designators=["R_SNUB1", "C_SNUB1"],
        runner=runner,
        series="E24",
        use_lhs=True,
        lhs_samples=6,
        joint_discrete_search=True,
    )
    assert opt_res.ok is True, f"Snubber optimization failed: {opt_res}"
    r_val = parse_engineering_value(opt_res.tuned_values["R_SNUB1"])
    c_val = parse_engineering_value(opt_res.tuned_values["C_SNUB1"])
    assert r_val is not None and 4.7 <= r_val <= 1000.0, f"R_SNUB1 out of physical bounds: {opt_res.tuned_values}"
    assert c_val is not None and 100e-12 <= c_val <= 1e-6, f"C_SNUB1 out of physical bounds: {opt_res.tuned_values}"
    assert opt_res.after_metrics[0].measured < 50.0
    assert opt_res.after_metrics[0].measured < base_overshoot * 0.5


# ---------------------------------------------------------------------------
# Offline concurrent-write safety: .bak preservation + atomic os.replace
# ---------------------------------------------------------------------------


def test_offline_backup_preserved_across_multi_step_writes_and_no_tmp_leftovers(
    tmp_path: Path,
) -> None:
    proj_copy = tmp_path / "rc_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    eprj3 = proj_copy / "rc_filter_demo.eprj3"
    esch2 = proj_copy / "sch" / "Schematic1" / "P1.esch2"
    bak = esch2.with_name(f"{esch2.name}.bak")
    original_bytes = esch2.read_bytes()

    # Step 1: Topology write creates .bak containing exact original snapshot
    topo_res = apply_topology_patch_to_esch2(
        eprj3,
        [
            TopologyPatchAction(
                kind="decoupling_cap",
                target_net="VCC",
                return_net="GND",
                values={"C": "100nF"},
            )
        ],
        backup=True,
    )
    assert topo_res.ok is True
    assert topo_res.backup_path == str(bak)
    assert bak.is_file()
    assert bak.read_bytes() == original_bytes

    # Step 2: Parameter ECO write preserves original .bak (never clobbers it) and records backup_paths
    eco_res = apply_parameter_updates(eprj3, {"R1": "2.2k"}, backup=True)
    assert eco_res.success is True
    assert eco_res.backup_paths == [str(bak)]
    assert bak.read_bytes() == original_bytes

    # No lingering temporary files in sheet directory
    tmp_leftovers = list(esch2.parent.glob("*.tmp"))
    assert tmp_leftovers == []


def test_atomic_write_failure_leaves_original_esch2_intact_and_cleans_tmp(tmp_path: Path) -> None:
    proj_copy = tmp_path / "rc_demo"
    shutil.copytree(RC_DEMO_DIR, proj_copy)
    esch2 = proj_copy / "sch" / "Schematic1" / "P1.esch2"
    original_bytes = esch2.read_bytes()

    with (
        patch.object(os, "replace", side_effect=OSError("simulated disk lock")),
        pytest.raises(OSError, match="simulated disk lock"),
    ):
        apply_parameter_updates(esch2, {"R1": "4.7k"}, backup=False, atomic=True)

    # Original file is completely untouched and no temp file remains
    assert esch2.read_bytes() == original_bytes
    assert list(esch2.parent.glob("*.tmp")) == []
