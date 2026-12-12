"""Unit tests for v0.5.0 subcircuit extraction wiring across CLI, MCP server, and tool_registry."""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from qingpingdiao import cli, mcp_server
from qingpingdiao.agent.tool_registry import TOOL_SPECS
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.schemas import SimulationResult


def _pin(num: str, net: str) -> PinConnection:
    is_gnd = net.upper() in {"GND", "AGND", "DGND", "0"}
    return PinConnection(
        pin_number=num,
        pin_name=num,
        net_name=net,
        spice_node="0" if is_gnd else net,
        position=(0, 0),
    )


def _comp(des: str, val: str, pins: list[tuple[str, str]]) -> SchematicComponent:
    return SchematicComponent(
        id=f"id_{des}",
        designator=des,
        value=val,
        pins=[_pin(n, net) for n, net in pins],
    )


def _build_mixed_signal_schematic() -> SchematicModel:
    """Create a mixed-signal board with an analog RC filter (R1, C1) and an isolated digital MCU (U2, R99)."""
    comps = [
        _comp("R1", "1k", [("1", "VIN"), ("2", "VOUT")]),
        _comp("C1", "100n", [("1", "VOUT"), ("2", "GND")]),
        _comp("R2", "10k", [("1", "VOUT"), ("2", "VFB")]),
        _comp("U2", "STM32F103C8T6", [("1", "+3V3"), ("2", "GND"), ("3", "GPIO1")]),
        _comp("R99", "4.7k", [("1", "GPIO1"), ("2", "GND")]),
    ]
    nets: dict[str, SchematicNet] = {}
    for c in comps:
        for p in c.pins:
            is_gnd = p.net_name == "GND"
            is_pwr = p.net_name == "+3V3"
            if p.net_name not in nets:
                nets[p.net_name] = SchematicNet(
                    name=p.net_name,
                    spice_node="0" if is_gnd else p.net_name,
                    is_ground=is_gnd,
                    is_power=is_pwr,
                    is_global=is_gnd or is_pwr,
                    members=[],
                )
            nets[p.net_name].members.append(f"{c.designator}.{p.pin_number}")
    return SchematicModel(
        project_name="MixedSignalBoard",
        components=comps,
        nets=nets,
    )


def test_parse_csv_options() -> None:
    assert cli._parse_csv_options(None) == []
    assert cli._parse_csv_options(["R1, C1", " U1 ", "", "R2,R3"]) == ["R1", "C1", "U1", "R2", "R3"]


def test_cli_inspect_with_seed_and_max_hops(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(cli, "parse_eprj3_project", lambda _p: full_model)

    runner = CliRunner()
    res = runner.invoke(
        cli.app,
        ["inspect", str(dummy_proj), "--seed", "R1", "--max-hops", "1"],
    )
    assert res.exit_code == 0, res.output
    assert "5 -> 3" in res.output
    assert "R1" in res.output
    assert "C1" in res.output
    assert "U2" not in res.output
    assert "R99" not in res.output


def test_cli_inspect_with_seed_net_comma_separated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.epro2"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(cli, "parse_eprj3_project", lambda _p: full_model)

    runner = CliRunner()
    res = runner.invoke(
        cli.app,
        ["inspect", str(dummy_proj), "--seed-net", "GPIO1", "--max-hops", "1"],
    )
    assert res.exit_code == 0, res.output
    # U2 is a digital boundary IC (STM32F103C8T6) so only R99 is extracted on GPIO1
    assert "5 -> 1" in res.output
    assert "R99" in res.output
    assert "U2" not in res.output


def test_cli_sim_passes_extracted_subcircuit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(cli, "parse_eprj3_project", lambda _p: full_model)

    captured: list[SchematicModel] = []

    def fake_run_schematic(self, model, resolved, req, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(model)
        return SimulationResult(ok=True, sim_type="ac", netlist="* fake")

    monkeypatch.setattr(cli.NgspiceRunner, "run_schematic", fake_run_schematic)

    runner = CliRunner()
    res = runner.invoke(
        cli.app,
        ["sim", str(dummy_proj), "--type", "ac", "--seed", "R1", "--max-hops", "0"],
    )
    assert res.exit_code == 0, res.output
    assert "5 -> 1" in res.output
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1"]


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def test_cli_tune_and_post_layout_accept_seed_options() -> None:
    runner = CliRunner()
    for cmd in ("tune", "post-layout"):
        res = runner.invoke(
            cli.app,
            [cmd, "--help"],
            env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "160"},
        )
        assert res.exit_code == 0
        plain = _ANSI_RE.sub("", res.output)
        assert "--seed" in plain
        assert "--seed-net" in plain
        assert "--max-hops" in plain


def test_mcp_inspect_eprj3_subcircuit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(mcp_server, "parse_eprj3_project", lambda _p: full_model)

    payload = mcp_server.inspect_eprj3(
        str(dummy_proj),
        seed_designators=["R1"],
        max_hops=1,
    )
    designators = [c["designator"] for c in payload["components"]]
    assert designators == ["R1", "C1", "R2"]
    assert "U2" not in designators


def test_mcp_run_circuit_simulation_subcircuit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(mcp_server, "parse_eprj3_project", lambda _p: full_model)

    captured: list[SchematicModel] = []

    def fake_run_schematic(self, model, resolved, req, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(model)
        return SimulationResult(ok=True, sim_type="ac", netlist="* subckt")

    monkeypatch.setattr(mcp_server.NgspiceRunner, "run_schematic", fake_run_schematic)

    result = mcp_server.run_circuit_simulation(
        str(dummy_proj),
        sim_type="ac",
        seed_nets=["VIN"],
        max_hops=0,
    )
    assert result["ok"] is True
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1"]


def test_mcp_diagnose_root_cause_subcircuit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(mcp_server, "parse_eprj3_project", lambda _p: full_model)

    captured: list[SchematicModel] = []

    def fake_run_schematic(self, model, resolved, req, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(model)
        return SimulationResult(ok=False, sim_type=req.sim_type, error="mocked")

    monkeypatch.setattr(mcp_server.NgspiceRunner, "run_schematic", fake_run_schematic)
    monkeypatch.setattr(mcp_server, "diagnose_topology", MagicMock(return_value=[]))

    res = mcp_server.diagnose_root_cause(
        str(dummy_proj),
        targets=[{"name": "cutoff_hz", "node": "VOUT", "target_value": 1000.0}],
        seed_designators=["R1"],
        max_hops=1,
    )
    assert res["ok"] is False
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1", "C1", "R2"]


def test_mcp_optimize_circuit_subcircuit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(mcp_server, "parse_eprj3_project", lambda _p: full_model)

    captured: list[SchematicModel] = []

    def fake_optimize_parameters(*, schematic, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(schematic)
        res = MagicMock()
        res.tuned_values = {"R1": "1.6k"}
        res.soa_checks = []
        res.model_dump.return_value = {"ok": True, "tuned_values": {"R1": "1.6k"}}
        return res

    monkeypatch.setattr(mcp_server, "optimize_parameters", fake_optimize_parameters)

    res = mcp_server.optimize_circuit(
        str(dummy_proj),
        targets=[{"name": "cutoff_hz", "node": "VOUT", "target_value": 1000.0}],
        tunable_designators=["R1"],
        seed_designators=["R1"],
        max_hops=1,
    )
    assert res["ok"] is True
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1", "C1", "R2"]

    captured.clear()
    res_net = mcp_server.optimize_circuit(
        str(dummy_proj),
        targets=[{"name": "cutoff_hz", "node": "VOUT", "target_value": 1000.0}],
        tunable_designators=["R1"],
        seed_nets=["VIN"],
        max_hops=0,
    )
    assert res_net["ok"] is True
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1"]


def test_mcp_apply_eco_and_verify_subcircuit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dummy_proj = tmp_path / "board.eprj3"
    dummy_proj.write_text("{}", encoding="utf-8")
    full_model = _build_mixed_signal_schematic()
    monkeypatch.setattr(mcp_server, "parse_eprj3_project", lambda _p: full_model)

    fake_eco = MagicMock()
    fake_eco.success = True
    fake_eco.files_modified = []
    fake_eco.changes = []
    fake_eco.model_dump.return_value = {"success": True, "files_modified": [], "changes": []}
    monkeypatch.setattr(mcp_server, "apply_parameter_updates", lambda *_a, **_kw: fake_eco)
    monkeypatch.setattr(mcp_server, "detect_eda_cli", lambda: None)

    captured: list[SchematicModel] = []

    def fake_run_schematic(self, model, resolved, req, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(model)
        return SimulationResult(ok=True, sim_type=req.sim_type, netlist="* eco subckt")

    monkeypatch.setattr(mcp_server.NgspiceRunner, "run_schematic", fake_run_schematic)

    res = mcp_server.apply_eco_and_verify(
        str(dummy_proj),
        updates={"R1": "1.6k"},
        seed_designators=["R1"],
        max_hops=1,
    )
    assert res["verified"] is True
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1", "C1", "R2"]

    captured.clear()
    res_net = mcp_server.apply_eco_and_verify(
        str(dummy_proj),
        updates={"R1": "1.6k"},
        seed_nets=["VIN"],
        max_hops=0,
    )
    assert res_net["verified"] is True
    assert len(captured) == 1
    assert [c.designator for c in captured[0].components] == ["R1"]


def test_tool_registry_exposes_subcircuit_parameters() -> None:
    specs_by_name = {spec.name: spec for spec in TOOL_SPECS}
    for tool_name in (
        "inspect_eprj3",
        "run_circuit_simulation",
        "diagnose_root_cause",
        "optimize_circuit",
        "apply_eco_and_verify",
    ):
        props = specs_by_name[tool_name].parameters["properties"]
        assert "seed_designators" in props
        assert props["seed_designators"]["type"] == "array"
        assert "seed_nets" in props
        assert props["seed_nets"]["type"] == "array"
        assert "max_hops" in props
        assert props["max_hops"]["type"] == "integer"
