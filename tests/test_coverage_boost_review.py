"""High-leverage unit & CLI tests boosting coverage across optimizer, tool_registry, provisioner, and CLI core."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from typer.testing import CliRunner

from qingpingdiao.agent.tool_registry import execute_tool, truncate_tool_result
from qingpingdiao.analysis.optimizer import (
    _bounded_e_series_neighbors,
    _compute_min_margin,
    _compute_multi_target_loss,
    _generate_lhs_log_samples,
    _infer_category,
    _snap_within_bounds,
    optimize_parameters,
)
from qingpingdiao.analysis.schemas import MetricEvaluation, MetricTarget
from qingpingdiao.cli import app
from qingpingdiao.cli.common import _parse_csv_options, _parse_eco_options
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.provisioner import NgspiceInfo, provision_ngspice
from qingpingdiao.spice.runner import NgspiceRunner, SimulationRequest, StimulusSpec

cli_runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_RC = REPO_ROOT / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"


# ---------------------------------------------------------------------------
# 1. optimizer.py: bounds safety, multi-target loss/margin, LHS, and >=4-param greedy search
# ---------------------------------------------------------------------------


def test_optimizer_snap_and_neighbors_handle_tight_and_zero_lower_bounds() -> None:
    # Zero lower bound must not raise math domain error
    val, fmt = _snap_within_bounds(1000.0, "R", "E24", (0.0, 10000.0))
    assert val == pytest.approx(1000.0)
    assert fmt == "1k"

    # Tight window with no E12 candidate falls back cleanly to clamped value
    tight_v, _ = _snap_within_bounds(105.0, "R", "E12", (104.0, 106.0))
    assert 104.0 <= tight_v <= 106.0

    # Neighbors filtered outside bounds falls back to _snap_within_bounds
    nbrs = _bounded_e_series_neighbors(105.0, "R", "E12", (104.0, 106.0))
    assert len(nbrs) == 1
    assert 104.0 <= nbrs[0][0] <= 106.0


def test_optimizer_lhs_loss_margin_and_category_edges() -> None:
    assert _generate_lhs_log_samples(np.array([]), 5) == []
    assert _generate_lhs_log_samples(np.array([3.0]), 0) == []
    # Inverted bounds fall back to bounds interval without crashing
    pts = _generate_lhs_log_samples(np.array([5.0]), 4, half_width_decades=0.5, bounds=[(1.0, 2.0)])
    assert len(pts) == 4
    assert all(1.0 <= float(p[0]) <= 2.0 for p in pts)

    # Multi-target loss & min margin covering NaN, min/max, zero target, and no-bound branches
    t_nan = MetricTarget(name="m1", node="OUT", target_value=5.0, tolerance_pct=5.0)
    t_min = MetricTarget(name="m2", node="OUT", target_value=0.0, min_value=1.0)
    t_max = MetricTarget(name="m3", node="OUT", target_value=0.0, max_value=0.5)
    t_zero_tol = MetricTarget(name="m4", node="OUT", target_value=0.0, tolerance_pct=2.0)
    t_plain = MetricTarget(name="m5", node="OUT", target_value=10.0)
    t_plain_zero = MetricTarget(name="m6", node="OUT", target_value=0.0)

    ev_nan = MetricEvaluation(name="m1", target=5.0, measured=math.nan, passed=False)
    ev_min = MetricEvaluation(name="m2", target=0.0, measured=0.2, passed=False)
    ev_max = MetricEvaluation(name="m3", target=0.0, measured=1.2, passed=False)
    ev_zt = MetricEvaluation(name="m4", target=0.0, measured=0.1, passed=False)
    ev_pl = MetricEvaluation(name="m5", target=10.0, measured=9.0, passed=False)
    ev_pz = MetricEvaluation(name="m6", target=0.0, measured=0.2, passed=False)

    loss = _compute_multi_target_loss(
        [t_nan, t_min, t_max, t_zero_tol, t_plain, t_plain_zero],
        [ev_nan, ev_min, ev_max, ev_zt, ev_pl, ev_pz],
    )
    assert loss > 1e4
    assert _compute_min_margin([t_nan], [ev_nan]) == -1e6
    assert _compute_min_margin([], []) == 0.0
    m_val = _compute_min_margin(
        [t_min, t_max, t_zero_tol, t_plain, t_plain_zero],
        [ev_min, ev_max, ev_zt, ev_pl, ev_pz],
    )
    assert m_val < 0.0

    assert _infer_category("R1") == "resistor"
    assert _infer_category("C2") == "capacitor"
    assert _infer_category("L3") == "inductor"
    assert _infer_category("123") == "component"


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
def test_optimize_parameters_empty_unknown_and_four_param_greedy() -> None:
    # Build a 4-resistor divider ladder (R1+R2 top, R3+R4 bottom) to exercise >=4 param greedy path
    def _pin(num: str, net: str, node: str) -> PinConnection:
        return PinConnection(pin_number=num, pin_name=num, net_name=net, spice_node=node, position=(0.0, 0.0))

    comps = [
        SchematicComponent(id="R1", designator="R1", value="1k", pins=[_pin("1", "VIN", "vin"), _pin("2", "N1", "n1")]),
        SchematicComponent(id="R2", designator="R2", value="1k", pins=[_pin("1", "N1", "n1"), _pin("2", "VOUT", "vout")]),
        SchematicComponent(id="R3", designator="R3", value="1k", pins=[_pin("1", "VOUT", "vout"), _pin("2", "N2", "n2")]),
        SchematicComponent(id="R4", designator="R4", value="1k", pins=[_pin("1", "N2", "n2"), _pin("2", "GND", "0")]),
    ]
    nets = {
        "VIN": SchematicNet(name="VIN", spice_node="vin", is_power=True, members=["R1.1"]),
        "N1": SchematicNet(name="N1", spice_node="n1", members=["R1.2", "R2.1"]),
        "VOUT": SchematicNet(name="VOUT", spice_node="vout", members=["R2.2", "R3.1"]),
        "N2": SchematicNet(name="N2", spice_node="n2", members=["R3.2", "R4.1"]),
        "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["R4.2"]),
    }
    sch = SchematicModel(project_name="ladder_4r", components=comps, nets=nets)
    resolved = resolve_models(sch)
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="V1", node_pos="vin", node_neg="0", kind="dc", params={"dc": 10.0})],
        probe_nodes=["vout"],
    )
    target = MetricTarget(name="v_out_dc", node="vout", target_value=3.3, unit="V", tolerance_pct=5.0)

    ng = NgspiceRunner()

    # Unknown designator only -> returns cleanly with 0 iterations
    empty_res = optimize_parameters(sch, resolved, req, [target], tunable_designators=["R_MISSING"], runner=ng)
    assert empty_res.iterations == 0
    assert empty_res.tuned_values == {}

    # joint_discrete_search=False fast snap path
    snap_res = optimize_parameters(
        sch, resolved, req, [target], tunable_designators=["R1"],
        runner=ng, joint_discrete_search=False, lhs_samples=2,
    )
    assert "R1" in snap_res.tuned_values

    # >=4 tunable params triggers Stage 2 greedy coordinate refinement
    greedy_res = optimize_parameters(
        sch, resolved, req, [target], tunable_designators=["R1", "R2", "R3", "R4"],
        runner=ng, joint_discrete_search=True, lhs_samples=2,
    )
    assert len(greedy_res.tuned_values) == 4
    assert any("greedy coordinate refinement" in n for n in greedy_res.notes)


# ---------------------------------------------------------------------------
# 2. tool_registry.py: multi-stage truncation & execute_tool error paths
# ---------------------------------------------------------------------------


def test_truncate_tool_result_all_passes_and_execute_tool_guards() -> None:
    bulky = {
        "ok": True,
        "status": "PASS",
        "waveforms": {"v(out)": [float(i) for i in range(500)]},
        "capacitors": [{"des": f"C{i}"} for i in range(50)],
        "raw_stdout": "X" * 3000,
        "svg_topology": "<svg>" + ("A" * 3000) + "</svg>",
        "extra_noise": "N" * 800,
    }
    # Aggressive stripping pass
    out_agg = truncate_tool_result(bulky, max_chars=1200)
    assert len(out_agg) <= 1200
    parsed_agg = json.loads(out_agg)
    assert "omitted" in str(parsed_agg.get("raw_stdout", "")) or parsed_agg.get("_truncated") is True

    # Priority-keys-only pass
    out_prio = truncate_tool_result(bulky, max_chars=400)
    assert len(out_prio) <= 400
    assert json.loads(out_prio)["_truncated"] is True

    # Final hard wrapper guard
    huge_prio = {"ok": True, "advice": ["Z" * 1000]}
    out_hard = truncate_tool_result(huge_prio, max_chars=120)
    assert len(out_hard) <= 120
    assert json.loads(out_hard)["_truncated"] is True

    # execute_tool error handling: unknown tool, non-dict args, and tool exception
    raw_unk, _ = execute_tool("nonexistent_tool", {})
    assert raw_unk["ok"] is False and "Unknown tool" in raw_unk["error"]

    raw_bad_args, _ = execute_tool("check_environment", "not-a-dict")  # type: ignore[arg-type]
    assert raw_bad_args["ok"] is False and "JSON object" in raw_bad_args["error"]

    raw_none, _ = execute_tool("check_environment", None)
    assert isinstance(raw_none, dict) and "version" in raw_none

    raw_exc, _ = execute_tool("simulate_mcu_closed_loop", {"mode": "invalid_mode"})
    assert raw_exc["ok"] is False and "ValueError" in raw_exc["error"]


# ---------------------------------------------------------------------------
# 3. provisioner.py: non-Windows, missing curl/tar, download & extract errors
# ---------------------------------------------------------------------------


def test_provision_ngspice_error_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) Non-Windows without custom URL
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("qingpingdiao.spice.provisioner.find_ngspice", lambda *a, **kw: NgspiceInfo(executable=None, ready=False))
    with pytest.raises(RuntimeError, match="Windows-only"):
        provision_ngspice(target_dir=tmp_path / "ng1", force=True)

    # 2) Missing curl / tar on Windows
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "curl" else "tar")
    with pytest.raises(RuntimeError, match="curl"):
        provision_ngspice(target_dir=tmp_path / "ng2", force=True)

    monkeypatch.setattr(shutil, "which", lambda name: "curl" if name == "curl" else None)
    with pytest.raises(RuntimeError, match="tar"):
        provision_ngspice(target_dir=tmp_path / "ng3", force=True)

    # 3) Download failure (non-zero return code)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=22, stdout="", stderr="404 Not Found"),
    )
    with pytest.raises(RuntimeError, match="Failed to download"):
        provision_ngspice(target_dir=tmp_path / "ng4", force=True)

    # 4) Download succeeds, tar fails and no binary extracted
    def fake_run(cmd, **kw):
        if cmd[0] == "curl":
            out_idx = cmd.index("-o") + 1
            Path(cmd[out_idx]).write_bytes(b"0" * 2048)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="corrupt 7z")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="Failed to extract"):
        provision_ngspice(target_dir=tmp_path / "ng5", force=True)


# ---------------------------------------------------------------------------
# 4. cli/common.py & cli/core_cmds.py: option parsing, sim modes, setup-ngspice
# ---------------------------------------------------------------------------


def test_cli_common_option_parsers_and_core_cmd_branches(tmp_path: Path) -> None:
    assert _parse_csv_options(["R1, R2", "C1"]) == ["R1", "R2", "C1"]
    assert _parse_eco_options(["R1=10k,R2=20k"]) == {"R1": "10k", "R2": "20k"}
    with pytest.raises(ValueError, match="无效的 --eco"):
        _parse_eco_options(["R1_no_equals"])
    with pytest.raises(ValueError, match="不能为空"):
        _parse_eco_options(["R1="])

    # Nonexistent path & unsupported sim type
    res_missing = cli_runner.invoke(app, ["sim", str(tmp_path / "no_such.eprj3")])
    assert res_missing.exit_code == 1

    res_bad_type = cli_runner.invoke(app, ["sim", str(SAMPLE_RC), "--type", "invalid_sim"])
    assert res_bad_type.exit_code == 1

    # Missing --bom file exits cleanly
    res_bad_bom = cli_runner.invoke(app, ["sim", str(SAMPLE_RC), "--bom", str(tmp_path / "no.csv")])
    assert res_bad_bom.exit_code == 1

    if NgspiceRunner().ready:
        # setup-ngspice fast-path when already ready
        res_setup = cli_runner.invoke(app, ["setup-ngspice"])
        assert res_setup.exit_code == 0
        assert "ngspice" in res_setup.output

        # qpd sim --type op and --type tran with --seed
        res_op = cli_runner.invoke(app, ["sim", str(SAMPLE_RC), "--type", "op", "--seed", "R1"])
        assert res_op.exit_code == 0, res_op.output
        assert "OP V(" in res_op.output

        res_tran = cli_runner.invoke(app, ["sim", str(SAMPLE_RC), "--type", "tran"])
        assert res_tran.exit_code == 0, res_tran.output
        assert "points=" in res_tran.output
