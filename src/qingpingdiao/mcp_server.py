"""MCP server entry point (`qpd-mcp`) for QingPingDiao."""
from __future__ import annotations

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[assignment]

from qingpingdiao import __version__
from qingpingdiao.config import load_config

mcp = MCPServer("qingpingdiao")


@mcp.tool()
def check_environment() -> dict:
    """Check local JLCEDA Pro CLI and ngspice simulation engine availability."""
    cfg = load_config()
    return {
        "version": __version__,
        "lceda_cli_path": cfg.lceda_cli_path.as_posix() if cfg.lceda_cli_path else None,
        "ngspice_path": cfg.ngspice_path.as_posix() if cfg.ngspice_path else None,
        "offline_eprj3_ready": True,
        "ngspice_ready": cfg.ngspice_path is not None,
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
