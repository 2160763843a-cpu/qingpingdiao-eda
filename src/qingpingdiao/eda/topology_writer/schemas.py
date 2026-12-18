"""Schemas, dataclasses, and constants for .esch2 schematic topology write-back."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

# Default EasyEDA Pro A4 sheet usable bounds (yAxisDirection == "up", width=1170, height=825)
_A4_MIN_X = 80
_A4_MAX_X = 1110
_A4_MIN_Y = 60
_A4_MAX_Y = 770
# Bottom-right A4 title block obstacle box
_TITLE_BLOCK_BOX = (450, 0, 1170, 200)
_GRID_STEP = 10
_SLOT_MARGIN = 20

# Canonical fallback UUIDs (matching standard EasyEDA Pro RES / CAP / GND library docs)
_DEFAULT_RES_SYM_UUID = "dd106a1f05582744"
_DEFAULT_RES_DEV_UUID = "6f23933e24c33d48"
_DEFAULT_RES_FP_UUID = "6fc3a9e2015d7e9d"

_DEFAULT_CAP_SYM_UUID = "84d5bcea93c1d8f2"
_DEFAULT_CAP_DEV_UUID = "e7cfe1c99febe3c5"
_DEFAULT_CAP_FP_UUID = "f11fd053052c204d"

_DEFAULT_GND_SYM_UUID = "431f5894a45d5ee4"
_DEFAULT_GND_DEV_UUID = "c632c452d4f71c99"

_DEFAULT_PART_ID = "pid8a0e77bacb214e"


class TopologyPatchAction(BaseModel):
    """Single schematic-level topology addition to apply to an .esch2 sheet."""

    kind: Literal["decoupling_cap", "rc_snubber", "bias_divider", "series_damping"]
    target_net: str
    return_net: str = "GND"
    values: dict[str, str] = Field(default_factory=dict)
    designator_prefix: str = ""
    reason: str = ""


class TopologyWriteResult(BaseModel):
    """Structured result of applying schematic-level topology patches."""

    ok: bool
    channel: Literal["offline_esch2", "online_cli"] = "offline_esch2"
    added_designators: list[str] = Field(default_factory=list)
    added_nets: list[str] = Field(default_factory=list)
    file_modified: str = ""
    backup_path: str | None = None
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)


@dataclass
class _LibRef:
    """Resolved embedded SYMBOL / DEVICE / FOOTPRINT references for a standard part."""

    symbol_uuid: str
    device_uuid: str
    footprint_uuid: str
    device_name: str
    pin1_local: tuple[float, float] = (-20.0, 0.0)
    pin2_local: tuple[float, float] = (20.0, 0.0)
