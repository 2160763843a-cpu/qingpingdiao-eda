"""EDA dual-channel integration: offline .eprj3 parser/writer and JLCEDA Pro CLI bridge."""
from __future__ import annotations

from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
from qingpingdiao.eda.detector import EdaInstallation, detect_eda_cli
from qingpingdiao.eda.eprj3_parser import (
    format_spice_value,
    parse_engineering_value,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.eda.eprj3_topology_writer import (
    TopologyPatchAction,
    TopologyWriteResult,
    apply_topology_patch_to_esch2,
    find_free_schematic_slot,
)
from qingpingdiao.eda.eprj3_writer import apply_parameter_updates
from qingpingdiao.eda.models import (
    EcoChange,
    EcoReport,
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
    StaticIssue,
)

__all__ = [
    "EcoChange",
    "EcoReport",
    "EdaCliClient",
    "EdaCliError",
    "EdaInstallation",
    "PinConnection",
    "SchematicComponent",
    "SchematicModel",
    "SchematicNet",
    "StaticIssue",
    "TopologyPatchAction",
    "TopologyWriteResult",
    "apply_parameter_updates",
    "apply_topology_patch_to_esch2",
    "detect_eda_cli",
    "find_free_schematic_slot",
    "format_spice_value",
    "parse_engineering_value",
    "parse_eprj3_project",
    "parse_esch2_sheet",
]
