"""Shared EDA domain constants used across parsers, SPICE runner, and analyzers."""
from __future__ import annotations

# Explicit Do-Not-Populate / No-Connect component values (intentionally unpopulated).
DNP_COMPONENT_VALUES: frozenset[str] = frozenset(
    {"NC", "DNP", "DNI", "NF", "NM", "OPEN", "NOT POPULATED", "空贴", "不焊"}
)
