"""MCP server entry point (`qpd-mcp`) for QingPingDiao."""
from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[assignment]

from qingpingdiao import __version__
from qingpingdiao.config import load_config
from qingpingdiao.eda import parse_eprj3_project, parse_esch2_sheet
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    SimulationType,
    StimulusSpec,
    resolve_models,
)

mcp = MCPServer("qingpingdiao")


@mcp.tool()
def check_environment() -> dict[str, Any]:
    """Check local JLCEDA Pro CLI and ngspice simulation engine availability."""
    cfg = load_config()
    return {
        "version": __version__,
        "lceda_cli_path": cfg.lceda_cli_path.as_posix() if cfg.lceda_cli_path else None,
        "ngspice_path": cfg.ngspice_path.as_posix() if cfg.ngspice_path else None,
        "offline_eprj3_ready": True,
        "ngspice_ready": cfg.ngspice_path is not None,
    }


@mcp.tool()
def inspect_eprj3(path: str) -> dict[str, Any]:
    """Parse an offline .eprj3 project or .esch2 schematic sheet and return structured topology."""
    target = Path(path)
    model = (
        parse_esch2_sheet(target)
        if target.is_file() and target.suffix.lower() == ".esch2"
        else parse_eprj3_project(target)
    )
    return model.model_dump(mode="json")


@mcp.tool()
def resolve_spice_models(
    path: str,
    custom_specs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve 3-tier SPICE models for all components in a .eprj3 project or .esch2 sheet."""
    target = Path(path)
    model = (
        parse_esch2_sheet(target)
        if target.is_file() and target.suffix.lower() == ".esch2"
        else parse_eprj3_project(target)
    )
    report = resolve_models(model, custom_specs=custom_specs)
    return report.model_dump(mode="json")


@mcp.tool()
def run_circuit_simulation(
    path: str,
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    probe_nodes: list[str] | None = None,
    param_overrides: dict[str, str] | None = None,
    custom_specs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse schematic, resolve SPICE models, and run ngspice simulation with self-healing."""
    target = Path(path)
    model = (
        parse_esch2_sheet(target)
        if target.is_file() and target.suffix.lower() == ".esch2"
        else parse_eprj3_project(target)
    )
    resolved = resolve_models(model, custom_specs=custom_specs)

    stim_specs: list[StimulusSpec] = []
    if stimuli:
        stim_specs = [StimulusSpec.model_validate(item) for item in stimuli]
    else:
        in_node = ""
        for net_name, net_obj in model.nets.items():
            if not net_obj.is_ground and net_name.upper() in ("VIN", "IN", "VCC", "VBUS"):
                in_node = net_obj.spice_node
                break
        if not in_node:
            for net_obj in model.nets.values():
                if not net_obj.is_ground:
                    in_node = net_obj.spice_node
                    break
        if in_node:
            if sim_type in ("ac", "temp_sweep", "monte_carlo"):
                stim_specs.append(
                    StimulusSpec(name="V1", node_pos=in_node, node_neg="0", kind="ac", params={"mag": 1.0})
                )
            elif sim_type == "tran":
                stim_specs.append(
                    StimulusSpec(
                        name="V1",
                        node_pos=in_node,
                        node_neg="0",
                        kind="pulse",
                        params={"v1": 0, "v2": 3.3, "td": 0, "tr": "1n", "tf": "1n", "pw": "5m", "per": "10m"},
                    )
                )
            else:
                stim_specs.append(
                    StimulusSpec(name="V1", node_pos=in_node, node_neg="0", kind="dc", params={"dc": 3.3})
                )

    typed_sim: SimulationType = sim_type  # type: ignore[assignment]
    req = SimulationRequest(
        sim_type=typed_sim,
        stimuli=stim_specs,
        probe_nodes=list(probe_nodes) if probe_nodes else [],
    )
    result = NgspiceRunner().run_schematic(model, resolved, req, param_overrides=param_overrides)
    return result.model_dump(mode="json")


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
