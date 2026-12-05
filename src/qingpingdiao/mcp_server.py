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


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
