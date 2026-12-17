"""Pydantic v2 data models for offline .eprj3/.esch2 schematic parsing and ECO updates."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PinConnection(BaseModel):
    """Electrical connection of a single component pin on a schematic sheet."""

    pin_number: str
    pin_name: str = ""
    pin_type: str = ""
    net_name: str
    spice_node: str
    position: tuple[int, int]
    connected: bool = True
    no_connect: bool = False


class SchematicComponent(BaseModel):
    """Parsed schematic component with geometry, attributes, and pin connectivity."""

    id: str
    designator: str
    value: str = ""
    value_attr_key: str = "Name"
    value_attr_line_index: int | None = None
    numeric_value: float | None = None
    spice_value: str | None = None
    footprint: str = ""
    symbol_uuid: str = ""
    device_uuid: str = ""
    manufacturer_part: str = ""
    supplier_part: str = ""
    sheet_name: str = ""
    sheet_path: str = ""
    position: tuple[float, float] = (0.0, 0.0)
    rotation: float = 0.0
    is_mirror: bool = False
    pins: list[PinConnection] = Field(default_factory=list)
    attributes: dict[str, str] = Field(default_factory=dict)


class SchematicNet(BaseModel):
    """Logical electrical net merged across wires, power flags, net ports, and sheets."""

    name: str
    spice_node: str
    is_ground: bool = False
    normalized_ground_domain: str | None = None
    is_power: bool = False
    is_global: bool = False
    members: list[str] = Field(default_factory=list)
    sheets: list[str] = Field(default_factory=list)


class StaticIssue(BaseModel):
    """Static electrical/schematic rule violation detected during offline analysis."""

    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    component: str | None = None
    pin: str | None = None
    net: str | None = None
    sheet: str | None = None


class SchematicModel(BaseModel):
    """Complete offline representation of a schematic sheet or multi-sheet project."""

    project_name: str = ""
    project_path: str = ""
    sheets: list[str] = Field(default_factory=list)
    components: list[SchematicComponent] = Field(default_factory=list)
    nets: dict[str, SchematicNet] = Field(default_factory=dict)
    issues: list[StaticIssue] = Field(default_factory=list)

    def get_component(self, designator: str) -> SchematicComponent | None:
        """Return the first component matching the given designator."""
        for comp in self.components:
            if comp.designator == designator:
                return comp
        return None

    def get_net(self, name: str) -> SchematicNet | None:
        """Return the net matching the given raw net name."""
        return self.nets.get(name)


class EcoChange(BaseModel):
    """Record of a single surgical attribute update applied to an .esch2 file."""

    designator: str
    attribute_key: str
    old_value: str
    new_value: str
    file_path: str
    line_index: int


class EcoReport(BaseModel):
    """Structured report of parameter ECO updates applied to a project or sheet."""

    target_path: str
    changes: list[EcoChange] = Field(default_factory=list)
    not_found: list[str] = Field(default_factory=list)
    backup_paths: list[str] = Field(default_factory=list)
    files_modified: list[str] = Field(default_factory=list)
    success: bool = True
