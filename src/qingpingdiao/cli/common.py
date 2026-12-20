"""Shared CLI console, option parsers, BOM enrichment, and ECO persistence helpers."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import typer
from rich.console import Console

from qingpingdiao.eda import SchematicModel
from qingpingdiao.spice import StimulusSpec
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

console = Console()


def _infer_ac_dc_bias(
    model: SchematicModel,
    resolved: Any,
    in_node: str,
    explicit_dc_bias: float | None = None,
) -> float:
    """Infer an appropriate DC bias for default AC stimuli.

    Single-supply op-amp circuits (e.g. LM358 powered by VCC/GND without a negative
    rail) saturate at the 0 V rail if driven with a 0 V DC AC source, collapsing
    small-signal open-loop gain. Returning 1.5 V keeps both 3.3 V and 5 V single-supply
    op-amps cleanly inside their linear active region while leaving passive and
    dual-supply circuits at 0 V.
    """
    if explicit_dc_bias is not None:
        return float(explicit_dc_bias)
    if not in_node or in_node.strip().upper() in {"VCC", "VDD", "VBUS", "AVCC", "AVDD"}:
        return 0.0
    has_opamp = any(m.part_type == "opamp" for m in resolved.models)
    if not has_opamp:
        return 0.0
    neg_rail_names = {"VEE", "VSS", "AVEE", "AVSS", "VN", "VNEG"}
    has_neg_rail = any(
        not net.is_ground
        and (net_name.strip().upper() in neg_rail_names or net_name.strip().startswith("-"))
        for net_name, net in model.nets.items()
    )
    return 0.0 if has_neg_rail else 1.5


def _build_default_ac_stimuli(
    model: SchematicModel,
    resolved: Any,
    in_node: str,
    explicit_dc_bias: float | None = None,
) -> list[StimulusSpec]:
    """Build default AC stimulus plus required DC supply rails for active IC circuits."""
    stimuli: list[StimulusSpec] = []
    if not in_node:
        return stimuli

    inferred_dc = _infer_ac_dc_bias(model, resolved, in_node, explicit_dc_bias)
    ac_params: dict[str, float | str] = {"mag": 1.0}
    if inferred_dc != 0.0:
        ac_params["dc"] = inferred_dc
    stimuli.append(StimulusSpec(name="V1", node_pos=in_node, node_neg="0", kind="ac", params=ac_params))

    has_active_ic = any(m.part_type in {"opamp", "regulator", "ic", "bjt", "mosfet"} for m in resolved.models)
    if not has_active_ic:
        return stimuli

    rail_defaults: dict[str, float] = {
        "VCC": 5.0,
        "+5V": 5.0,
        "5V": 5.0,
        "VBUS": 5.0,
        "AVCC": 5.0,
        "VDD": 3.3,
        "+3V3": 3.3,
        "3V3": 3.3,
        "AVDD": 3.3,
        "VCC_3V3": 3.3,
        "+12V": 12.0,
        "12V": 12.0,
        "VEE": -5.0,
        "-5V": -5.0,
        "-12V": -12.0,
        "-15V": -15.0,
    }
    used_nodes = {in_node.upper()}
    rail_idx = 0
    for net_name, net_obj in model.nets.items():
        if net_obj.is_ground:
            continue
        upper = net_name.strip().upper()
        spice_node = net_obj.spice_node
        if spice_node.upper() in used_nodes:
            continue
        if upper in rail_defaults:
            rail_idx += 1
            used_nodes.add(spice_node.upper())
            stimuli.append(
                StimulusSpec(
                    name=f"VSUP{rail_idx}",
                    node_pos=spice_node,
                    node_neg="0",
                    kind="dc",
                    params={"dc": rail_defaults[upper]},
                )
            )
    return stimuli


def _load_dotenv_if_present() -> None:
    """Load key=value pairs from local .env into os.environ without overwriting existing vars."""
    env_path = Path(".env")
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _probe_version(exe: str, args: list[str]) -> str | None:
    try:
        p = subprocess.run(
            [exe, *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        text = (p.stdout or p.stderr or "").strip()
        for line in text.splitlines():
            s = line.strip()
            if s and not s.startswith("*"):
                return s
            if "ngspice-" in s:
                return s.strip("* ")
        return text.splitlines()[0] if text else None
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_csv_options(values: list[str] | None) -> list[str]:
    """Flatten repeatable or comma-separated CLI option values into a clean list."""
    parsed: list[str] = []
    for raw in values or []:
        for part in raw.split(","):
            item = part.strip()
            if item:
                parsed.append(item)
    return parsed


def _parse_eco_options(values: list[str] | None) -> dict[str, str]:
    """Parse repeatable or comma-separated `--eco R1=16k` arguments into a dict."""
    updates: dict[str, str] = {}
    for item in _parse_csv_options(values):
        if "=" not in item:
            raise ValueError(f"无效的 --eco 参数 '{item}'，请使用 `位号=新阻值` 格式（例如 R1=16k）")
        des, val = item.split("=", 1)
        des = des.strip()
        val = val.strip()
        if not des or not val:
            raise ValueError(f"无效的 --eco 参数 '{item}'，位号与参数值均不能为空")
        updates[des] = val
    return updates


def _apply_optional_bom(model: SchematicModel, bom: Path | None) -> SchematicModel:
    """Enrich a parsed schematic with an optional offline BOM CSV/TSV and print a Chinese summary."""
    if bom is None:
        return model
    if not bom.is_file():
        console.print(f"[red]BOM 文件不存在:[/red] {bom.as_posix()}")
        raise typer.Exit(code=1)

    from qingpingdiao.eda.bom_enrichment import enrich_schematic_from_bom_csv

    try:
        enriched, bom_report = enrich_schematic_from_bom_csv(model, bom)
    except (OSError, ValueError) as exc:
        console.print(f"[red]BOM 补全失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    unresolved_suffix = (
        f"，未解析行 {bom_report.unresolved_rows}" if bom_report.unresolved_rows else ""
    )
    console.print(
        f"[cyan]BOM 离线补全:[/cyan] 匹配 {bom_report.matched_designators} 颗器件，"
        f"补全阻容感参数 {len(bom_report.enriched_values)} 颗，"
        f"补全立创料号 {bom_report.enriched_lcsc_parts} 颗{unresolved_suffix}"
    )
    return enriched


def _load_schematic_with_subcircuit(
    path: Path,
    *,
    seed: list[str] | None = None,
    seed_net: list[str] | None = None,
    max_hops: int = 3,
    bom: Path | None = None,
) -> SchematicModel:
    """Parse schematic/project, optionally enrich from BOM CSV, and optionally extract a subcircuit."""
    import qingpingdiao.cli as cli_pkg

    try:
        model = (
            cli_pkg.parse_esch2_sheet(path)
            if path.is_file() and path.suffix.lower() == ".esch2"
            else cli_pkg.parse_eprj3_project(path)
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]解析失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    model = _apply_optional_bom(model, bom)

    seed_designators = _parse_csv_options(seed)
    seed_nets = _parse_csv_options(seed_net)
    if seed_designators or seed_nets:
        before_comps = len(model.components)
        before_nets = len(model.nets)
        model = extract_analog_subcircuit(
            model,
            seed_designators=seed_designators or None,
            seed_nets=seed_nets or None,
            max_hops=max_hops,
        )
        console.print(
            f"[cyan]子电路提取:[/cyan] 器件 {before_comps} -> {len(model.components)}, "
            f"网络 {before_nets} -> {len(model.nets)} (max_hops={max_hops})"
        )
        if not model.components:
            console.print("[yellow]警告: 未匹配到任何种子器件或网络，提取的子电路为空。[/yellow]")
    return model


def _resolve_cli_registry_dir(project: Path | None) -> Path | None:
    if project is None:
        return None
    base = project.parent if project.is_file() else project
    return base / ".qpd_models"


def _save_verified_eco_best_effort(
    *,
    project_name: str,
    project_path: str,
    summary: str,
    changes: list[dict[str, Any]],
) -> None:
    """Persist verified ECO proposal for JLCEDA Pro `.eext` one-click writeback (best-effort)."""
    if not changes:
        return
    try:
        from qingpingdiao.eda.ext_server import (
            _default_report_dir,
            save_verified_eco_proposal,
        )

        save_verified_eco_proposal(
            _default_report_dir(),
            {
                "project_name": project_name,
                "project_path": project_path,
                "verified_pass": True,
                "summary": summary,
                "changes": changes,
            },
        )
    except (OSError, ValueError):
        return
