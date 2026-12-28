"""Analog/Power subcircuit extractor for large (100+ component) mixed-signal boards.

Real industrial boards (200–400+ parts) combine analog/power subsystems with digital
MCUs, Bluetooth SoCs, Flash memories, and communication transceivers. Running whole-board
SPICE directly across unmodeled digital ICs creates floating nodes or irrelevant bloat.

This module extracts a clean, electrically connected analog/power ``SchematicModel``
starting from seed components or seed nets (BFS over non-supply signal nets up to
``max_hops``), while automatically classifying digital/interface ICs at the boundary
so the extracted analog/power subsystem simulates cleanly in ``ngspice``.
"""
from __future__ import annotations

from collections import deque

from qingpingdiao.eda.eprj3_parser import is_ground_net, is_power_net
from qingpingdiao.eda.models import SchematicComponent, SchematicModel, SchematicNet

_DIGITAL_BOUNDARY_KEYWORDS = (
    # ARM / RISC-V / 8051 / AVR / MSP430 MCUs and SoCs
    "STM32",
    "AT32",
    "GD32",
    "ESP32",
    "RP2040",
    "AB5301",
    "CW32",
    "CH32",
    "CH55",
    "CH58",
    "CH59",
    "PY32",
    "STC8",
    "STC32",
    "STC15",
    "STC12",
    "STC89",
    "MM32",
    "APM32",
    "HC32",
    "AIR001",
    "AIR32",
    "N32G",
    "HK32",
    "NRF52",
    "NRF51",
    "ATMEGA",
    "ATTINY",
    "MSP430",
    "LPC17",
    "LPC11",
    "LPC8",
    "W25Q",
    "TJA105",
    "CH224",
    "CH340",
    "CP210",
    "FUSB302",
    "TMP102",
    # I2C/SPI digital current/power monitors, ADCs, DACs, and IO expanders
    "INA226",
    "INA219",
    "INA228",
    "INA238",
    "INA3221",
    "ADS1115",
    "MCP4725",
    "PCF8574",
    "PCA9685",
    "OLED",
    "LCD",
    "TFT",
    "TYPE-C",
    "USB",
    "SWD",
    "JTAG",
)


def is_digital_boundary_component(comp: SchematicComponent) -> bool:
    """Return True if a component is a digital MCU/SoC/memory/interface IC."""
    hay = f"{comp.value} {comp.manufacturer_part}".upper()
    return any(kw in hay for kw in _DIGITAL_BOUNDARY_KEYWORDS)


def extract_analog_subcircuit(
    schematic: SchematicModel,
    *,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 2,
    exclude_digital_ics: bool = True,
) -> SchematicModel:
    """Extract a connected analog/power subcircuit around seed components/nets via BFS.

    Traversal only expands through non-ground, non-power signal nets so that global
    ``GND`` / ``+3V3`` rails do not pull in the entire digital portion of the board.
    """
    comp_by_des = {c.designator: c for c in schematic.components}
    net_to_comps: dict[str, list[str]] = {}
    for comp in schematic.components:
        for pin in comp.pins:
            net_to_comps.setdefault(pin.net_name, []).append(comp.designator)

    visited_comps: set[str] = set()
    queue: deque[tuple[str, int]] = deque()

    for des in seed_designators or []:
        if des in comp_by_des and des not in visited_comps:
            visited_comps.add(des)
            queue.append((des, 0))

    for net_name in seed_nets or []:
        for des in net_to_comps.get(net_name, []):
            if des in comp_by_des and des not in visited_comps:
                if exclude_digital_ics and is_digital_boundary_component(comp_by_des[des]):
                    continue
                visited_comps.add(des)
                queue.append((des, 0))

    while queue:
        des, depth = queue.popleft()
        if depth >= max_hops:
            continue
        comp = comp_by_des[des]
        for pin in comp.pins:
            nn = pin.net_name
            if not nn or is_ground_net(nn) or is_power_net(nn):
                continue
            for nb in net_to_comps.get(nn, []):
                if nb in visited_comps:
                    continue
                nb_comp = comp_by_des[nb]
                if exclude_digital_ics and is_digital_boundary_component(nb_comp):
                    continue
                visited_comps.add(nb)
                queue.append((nb, depth + 1))

    sub_comps: list[SchematicComponent] = []
    sub_nets: dict[str, SchematicNet] = {}
    for comp in schematic.components:
        if comp.designator not in visited_comps:
            continue
        sub_comps.append(comp.model_copy(deep=True))
        for pin in comp.pins:
            nn = pin.net_name
            if nn not in sub_nets and nn in schematic.nets:
                orig = schematic.nets[nn]
                sub_nets[nn] = SchematicNet(
                    name=orig.name,
                    spice_node=orig.spice_node,
                    is_ground=orig.is_ground,
                    normalized_ground_domain=orig.normalized_ground_domain,
                    is_power=orig.is_power,
                    is_global=orig.is_global,
                    members=[],
                )
            if nn in sub_nets:
                ref = f"{comp.designator}.{pin.pin_number}"
                if ref not in sub_nets[nn].members:
                    sub_nets[nn].members.append(ref)

    return SchematicModel(
        project_name=f"{schematic.project_name}_subckt",
        project_path=schematic.project_path,
        sheets=list(schematic.sheets),
        components=sub_comps,
        nets=sub_nets,
    )
