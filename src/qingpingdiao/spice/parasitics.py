"""Realistic passive parasitic (capacitor ESR & inductor DCR) modeling for SPICE netlists."""
from __future__ import annotations

import re
from dataclasses import dataclass

from qingpingdiao.eda.eprj3_parser import parse_engineering_value

_ELECTROLYTIC_HINTS = (
    "elec",
    "electrolytic",
    "alum",
    "tant",
    "radial",
    "cp_",
    "c_pol",
    "pol",
    "can",
)
_SMALL_SMD_HINTS = ("0201", "0402", "0603", "0805")
_POWER_IND_HINTS = ("shield", "power", "sdr", "cdrh", "ihlp", "1210", "2512", "7x7", "10x10")


@dataclass
class ParasiticConfig:
    """Configuration for injecting passive parasitic resistance (ESR/DCR) into netlists."""

    enabled: bool = True
    mlcc_esr_ohm: float = 0.02
    bulk_esr_ohm: float = 0.15
    ind_dcr_ohm: float = 0.05


def estimate_cap_esr(
    value_f: float,
    footprint: str = "",
    cfg: ParasiticConfig | None = None,
) -> float:
    """Estimate realistic capacitor Equivalent Series Resistance (ESR) in ohms.

    - Small MLCC capacitors (<= 100 nF): ~0.015–0.05 ohm (barely perturbs kHz RC filters).
    - Medium ceramic capacitors (100 nF < C < 47 uF): ~0.015–0.02 ohm.
    - Bulk electrolytic / tantalum capacitors (>= 47 uF or electrolytic footprint): ~0.12–0.20 ohm.
    """
    mlcc_base = cfg.mlcc_esr_ohm if cfg is not None else 0.02
    bulk_base = cfg.bulk_esr_ohm if cfg is not None else 0.15
    fp_low = (footprint or "").lower()

    is_electrolytic = any(hint in fp_low for hint in _ELECTROLYTIC_HINTS)

    if value_f <= 0:
        return bulk_base if is_electrolytic else mlcc_base

    if is_electrolytic:
        if value_f >= 470e-6:
            return round(bulk_base * 0.8, 6)
        if value_f >= 47e-6:
            return round(bulk_base, 6)
        return round(bulk_base * 1.25, 6)

    if value_f >= 470e-6:
        return round(bulk_base * 0.8, 6)
    if value_f >= 47e-6:
        return round(bulk_base, 6)
    if value_f >= 1e-6:
        return round(mlcc_base * 0.85, 6)
    if value_f >= 1e-9:
        return round(mlcc_base, 6)
    return round(mlcc_base * 2.0, 6)


def estimate_ind_dcr(
    value_h: float,
    footprint: str = "",
    cfg: ParasiticConfig | None = None,
) -> float:
    """Estimate realistic inductor DC Resistance (DCR) in ohms."""
    dcr_base = cfg.ind_dcr_ohm if cfg is not None else 0.05
    fp_low = (footprint or "").lower()

    if any(hint in fp_low for hint in _SMALL_SMD_HINTS) and not any(
        hint in fp_low for hint in _POWER_IND_HINTS
    ):
        return round(dcr_base * 4.0, 6)

    if value_h <= 0:
        return round(dcr_base, 6)
    if value_h < 1e-6:
        return round(dcr_base * 0.4, 6)
    if value_h <= 47e-6:
        return round(dcr_base, 6)
    if value_h <= 1e-3:
        return round(dcr_base * 2.0, 6)
    return round(dcr_base * 4.0, 6)


def emit_passive_with_parasitics(
    designator: str,
    node_a: str,
    node_b: str,
    value_str: str,
    footprint: str = "",
    cfg: ParasiticConfig | None = None,
) -> list[str]:
    """Emit SPICE netlist lines for a 2-pin passive component with optional ESR/DCR.

    - ``C*``: splits into ``C<des> node_a <des>_esr <val>`` + ``R_ESR_<des> <des>_esr node_b <esr>``
    - ``L*``: splits into ``L<des> node_a <des>_dcr <val>`` + ``R_DCR_<des> <des>_dcr node_b <dcr>``
    - ``R*``: plain resistor line ``R<des> node_a node_b <val>``
    """
    active_cfg = cfg if cfg is not None else ParasiticConfig()
    des_clean = re.sub(r"[^A-Za-z0-9_]", "_", designator.strip())
    prefix = ""
    for ch in des_clean:
        if ch.isalpha():
            prefix = ch.upper()
            break

    inst_name = des_clean if (prefix and des_clean.upper().startswith(prefix)) else f"{prefix}_{des_clean}"

    if not active_cfg.enabled or prefix not in ("C", "L"):
        return [f"{inst_name} {node_a} {node_b} {value_str}"]

    numeric_val = parse_engineering_value(value_str)
    if numeric_val is None or numeric_val <= 0:
        numeric_val = 0.0

    if prefix == "C":
        esr = estimate_cap_esr(numeric_val, footprint=footprint, cfg=active_cfg)
        if esr <= 0:
            return [f"{inst_name} {node_a} {node_b} {value_str}"]
        mid_node = f"{inst_name}_esr"
        return [
            f"{inst_name} {node_a} {mid_node} {value_str}",
            f"R_ESR_{inst_name} {mid_node} {node_b} {esr:g}",
        ]

    # prefix == "L"
    dcr = estimate_ind_dcr(numeric_val, footprint=footprint, cfg=active_cfg)
    if dcr <= 0:
        return [f"{inst_name} {node_a} {node_b} {value_str}"]
    mid_node = f"{inst_name}_dcr"
    return [
        f"{inst_name} {node_a} {mid_node} {value_str}",
        f"R_DCR_{inst_name} {mid_node} {node_b} {dcr:g}",
    ]


def emit_pcb_net_parasitics(
    net_name: str,
    *,
    source_node: str,
    load_node: str,
    r_trace_ohm: float,
    total_l_nh: float,
    c_trace_pf: float,
) -> list[str]:
    """Emit lumped L-section SPICE trace/via parasitic lines between ``source_node`` and ``load_node``.

    Topology:
        source_node --[R_PCB]-- mid --[L_PCB]-- load_node --[C_PCB]-- 0
    """
    clean = re.sub(r"[^A-Za-z0-9_]", "_", net_name.strip()) or "NET"
    r_val = max(float(r_trace_ohm), 1e-4)
    l_nh = max(float(total_l_nh), 0.0)
    c_pf = max(float(c_trace_pf), 0.0)

    lines: list[str] = []
    if l_nh > 0.05:
        mid = f"{clean}_pcb_mid"
        lines.append(f"R_PCB_{clean} {source_node} {mid} {r_val:.6g}")
        lines.append(f"L_PCB_{clean} {mid} {load_node} {l_nh:.4g}n")
    else:
        lines.append(f"R_PCB_{clean} {source_node} {load_node} {r_val:.6g}")

    if c_pf > 0.05:
        lines.append(f"C_PCB_{clean} {load_node} 0 {c_pf:.4g}p")
    return lines
