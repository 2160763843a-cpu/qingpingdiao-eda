"""MCP server entry point (`qpd-mcp`) for QingPingDiao."""
from __future__ import annotations

import inspect
import logging
from pathlib import Path
from typing import Any, Literal

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[assignment]

from qingpingdiao import __version__
from qingpingdiao.analysis import (
    DiagnosticReportData,
    MetricTarget,
    SensitivityItem,
    check_soa_derating,
    derive_firmware_recommendations,
    diagnose_topology,
    evaluate_targets,
    hunt_worst_corners,
    optimize_parameters,
    rank_sensitivity,
    write_html_report,
)
from qingpingdiao.analysis.embedded import simulate_adc_firmware_cosim
from qingpingdiao.analysis.post_layout import run_post_layout_comparison
from qingpingdiao.analysis.root_cause import run_monte_carlo_yield
from qingpingdiao.config import load_config
from qingpingdiao.eda import (
    EdaCliClient,
    EdaCliError,
    SchematicModel,
    TopologyPatchAction,
    apply_parameter_updates,
    apply_topology_patch_to_esch2,
    detect_eda_cli,
    parse_engineering_value,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.eda.epcb2_parser import find_project_pcb, parse_epcb2
from qingpingdiao.eda.lcsc_catalog import build_bom_eco_items, export_lcsc_bom_eco_csv
from qingpingdiao.pipelines import (
    build_report_netlist_cir,
    capture_report_eva_waveforms,
)
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    SimulationType,
    StimulusSpec,
    resolve_models,
)
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit

_mcp_init_params = inspect.signature(MCPServer.__init__).parameters
mcp = (
    MCPServer("qingpingdiao", version=__version__)
    if "version" in _mcp_init_params
    else MCPServer("qingpingdiao")
)

logger = logging.getLogger(__name__)

# Per-project session cache keyed by resolved project path so consecutive or multi-project
# runs never cross-contaminate waveforms, corners, SOA checks, netlists, or ECO diffs.
_PROJECT_SESSION_CACHES: dict[str, dict[str, Any]] = {}
_LAST_PROJECT_KEY: str | None = None
# Backward-compatible mirror of the most recently active project's session cache.
_SESSION_CACHE: dict[str, Any] = {}


def _project_cache_key(path: str | Path) -> str:
    """Normalize a project/sheet path into a stable per-project cache key."""
    resolved = Path(path).resolve()
    if resolved.is_file() and resolved.suffix.lower() == ".eprj3":
        return str(resolved.parent)
    return str(resolved)


def _get_project_cache(
    path: str | Path | None = None,
    *,
    reset: bool = False,
) -> dict[str, Any]:
    """Return the isolated session cache dict for ``path`` (or last active project)."""
    global _LAST_PROJECT_KEY
    if path is not None:
        key = _project_cache_key(path)
        _LAST_PROJECT_KEY = key
        if reset or key not in _PROJECT_SESSION_CACHES:
            _PROJECT_SESSION_CACHES[key] = {}
        return _PROJECT_SESSION_CACHES[key]
    if _LAST_PROJECT_KEY is not None and _LAST_PROJECT_KEY in _PROJECT_SESSION_CACHES:
        return _PROJECT_SESSION_CACHES[_LAST_PROJECT_KEY]
    return _SESSION_CACHE


def _sync_legacy_cache(cache: dict[str, Any]) -> None:
    """Keep the legacy `_SESSION_CACHE` dict synchronized with the active project cache."""
    if cache is not _SESSION_CACHE:
        _SESSION_CACHE.clear()
        _SESSION_CACHE.update(cache)


def _load_cached_sensitivity(cache: dict[str, Any]) -> list[SensitivityItem]:
    """Rehydrate cached sensitivity rows safely without failing on stale payloads."""
    items: list[SensitivityItem] = []
    for raw_item in cache.get("sensitivity") or []:
        try:
            items.append(SensitivityItem.model_validate(raw_item))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Skipping unparseable cached sensitivity item: %s", exc)
    return items


def _format_convergence_summary(attempts: list[Any]) -> str:
    if not attempts:
        return ""
    last = attempts[-1]
    stage = getattr(last, "stage", 0)
    strategy = getattr(last, "strategy", "default")
    return f"Stage {stage} ({strategy})"


def _load_schematic(
    path: str | Path,
    *,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
) -> SchematicModel:
    target = Path(path)
    model = (
        parse_esch2_sheet(target)
        if target.is_file() and target.suffix.lower() == ".esch2"
        else parse_eprj3_project(target)
    )
    if seed_designators or seed_nets:
        model = extract_analog_subcircuit(
            model,
            seed_designators=seed_designators,
            seed_nets=seed_nets,
            max_hops=max_hops,
        )
    return model


_SUPPLY_RAIL_NAMES = frozenset({"VCC", "VDD", "VBUS", "VSUPPLY", "V+", "VCC_5V", "VDD_3V3", "V3V3", "V5V"})
_OVERSHOOT_PCT_METRIC_NAMES = frozenset({"overshoot_pct", "peak_overshoot_pct", "tran_overshoot_pct"})


def _normalize_metric_targets(targets: list[dict[str, Any]] | None) -> list[MetricTarget]:
    """Validate MetricTarget dicts and apply sensible defaults for omitted bounds.

    In particular, when an ``overshoot_pct`` target omits ``max_value`` (as well as
    ``min_value`` and ``tolerance_pct``), applies a sensible upper bound (``target_value``
    if positive, else ``50.0%``) so verification does not fail unexpectedly with a strict
    zero-tolerance check.
    """
    parsed: list[MetricTarget] = []
    for item in targets or []:
        t = MetricTarget.model_validate(item)
        if (
            t.name.strip().lower() in _OVERSHOOT_PCT_METRIC_NAMES
            and t.max_value is None
            and t.min_value is None
            and t.tolerance_pct is None
        ):
            default_max = float(t.target_value) if t.target_value > 0.0 else 50.0
            t = t.model_copy(update={"max_value": default_max})
        parsed.append(t)
    return parsed


def _remember_supply_stimuli(path: str | Path, stimuli: list[dict[str, Any]] | None) -> None:
    """Cache DC supply rail stimuli per project so follow-up ECO/topology verify calls don't drop them."""
    if not stimuli:
        return
    supply_items = [
        item
        for item in stimuli
        if isinstance(item, dict)
        and str(item.get("kind", "")).lower() == "dc"
        and str(item.get("node_pos", "")).upper() in _SUPPLY_RAIL_NAMES
    ]
    if supply_items:
        cache = _get_project_cache(path)
        cache["supply_stimuli"] = list(supply_items)
        _sync_legacy_cache(cache)


def _merge_cached_supply_stimuli(
    path: str | Path,
    stimuli: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """Re-attach any previously used DC supply rail omitted by an LLM on a follow-up verify call."""
    cache = _get_project_cache(path)
    cached_supplies = cache.get("supply_stimuli") or []
    if not cached_supplies or not stimuli:
        return stimuli
    present_nodes = {
        str(item.get("node_pos", "")).upper()
        for item in stimuli
        if isinstance(item, dict)
    }
    merged = list(stimuli)
    for sup in cached_supplies:
        node = str(sup.get("node_pos", "")).upper()
        if node and node not in present_nodes:
            merged.append(dict(sup))
            present_nodes.add(node)
    return merged


def _build_simulation_request(
    model: SchematicModel,
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    probe_nodes: list[str] | None = None,
) -> SimulationRequest:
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
                    StimulusSpec(
                        name="V1",
                        node_pos=in_node,
                        node_neg="0",
                        kind="ac",
                        params={"mag": 1.0},
                    )
                )
            elif sim_type == "tran":
                stim_specs.append(
                    StimulusSpec(
                        name="V1",
                        node_pos=in_node,
                        node_neg="0",
                        kind="pulse",
                        params={
                            "v1": 0,
                            "v2": 3.3,
                            "td": 0,
                            "tr": "1n",
                            "tf": "1n",
                            "pw": "5m",
                            "per": "10m",
                        },
                    )
                )
            else:
                stim_specs.append(
                    StimulusSpec(
                        name="V1",
                        node_pos=in_node,
                        node_neg="0",
                        kind="dc",
                        params={"dc": 3.3},
                    )
                )

    tran_kwargs: dict[str, Any] = {}
    if sim_type == "tran" and stim_specs:
        for spec in stim_specs:
            if spec.kind == "pulse":
                per_val = (
                    parse_engineering_value(str(spec.params["per"]))
                    if "per" in spec.params
                    else None
                )
                if per_val is None and "freq" in spec.params:
                    freq_val = parse_engineering_value(str(spec.params["freq"]))
                    if freq_val and freq_val > 0:
                        per_val = 1.0 / freq_val
                if per_val is not None and 0.0 < per_val <= 200e-6:
                    tran_stop_s = per_val * 2.0
                    tran_step_s = max(per_val / 2500.0, 5e-9)
                    tran_kwargs["tran_stop"] = f"{tran_stop_s:.4g}"
                    tran_kwargs["tran_step"] = f"{tran_step_s:.4g}"
                    break

    typed_sim: SimulationType = sim_type  # type: ignore[assignment]
    return SimulationRequest(
        sim_type=typed_sim,
        stimuli=stim_specs,
        probe_nodes=list(probe_nodes) if probe_nodes else [],
        **tran_kwargs,
    )


def _estimate_source_impedance(
    model: SchematicModel,
    tuned_values: dict[str, str],
    target_node: str | None = None,
) -> float:
    """Estimate output source impedance (Ohms) from series resistors connected to target_node."""
    node_upper = (target_node or "").strip().upper()
    for comp in model.components:
        if not comp.designator.upper().startswith("R"):
            continue
        pin_nets = {(p.net_name or p.spice_node).upper() for p in comp.pins}
        if not node_upper or node_upper in pin_nets:
            val_str = tuned_values.get(comp.designator) or comp.value
            val = parse_engineering_value(val_str) if val_str else comp.numeric_value
            if val is not None and val > 0:
                return float(val)
    return 1000.0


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


def _apply_optional_bom(
    model: SchematicModel,
    bom_csv_path: str | None,
) -> tuple[SchematicModel, dict[str, Any] | None]:
    """Enrich ``model`` from an optional offline BOM CSV/TSV file."""
    if not bom_csv_path or not bom_csv_path.strip():
        return model, None
    from qingpingdiao.eda.bom_enrichment import enrich_schematic_from_bom_csv

    enriched, bom_report = enrich_schematic_from_bom_csv(model, bom_csv_path.strip())
    return enriched, bom_report.model_dump(mode="json")


@mcp.tool()
def inspect_eprj3(
    path: str,
    run_online_drc: bool = False,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
    bom_csv_path: str | None = None,
) -> dict[str, Any]:
    """Parse an offline .eprj3/.epro2 project or .esch2 schematic sheet and return structured topology.

    When ``run_online_drc=True``, also attempts to run online schematic DRC via ``EdaCliClient``
    (gracefully degrading when offline or when JLCEDA Pro CLI is unavailable).
    When ``seed_designators`` or ``seed_nets`` is provided, extracts the connected analog/power
    subcircuit up to ``max_hops`` before returning.
    When ``bom_csv_path`` is provided, enriches missing component values and LCSC parts from BOM CSV/TSV.
    """
    model = _load_schematic(
        path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    model, bom_report = _apply_optional_bom(model, bom_csv_path)
    payload = model.model_dump(mode="json")
    if bom_report is not None:
        payload["bom_enrichment"] = bom_report
    if run_online_drc:
        eda_install = detect_eda_cli()
        if eda_install is None or eda_install.executable is None:
            payload["online_drc"] = {
                "ok": False,
                "available": False,
                "error": "JLCEDA Pro / EasyEDA Pro CLI not found.",
            }
        else:
            try:
                client = EdaCliClient(eda_install.executable)
                doctor_info = client.doctor()
                is_connected = bool(
                    isinstance(doctor_info, dict)
                    and (
                        doctor_info.get("connected") is True
                        or doctor_info.get("ok") is True
                        or doctor_info.get("ready") is True
                    )
                )
                if not is_connected:
                    payload["online_drc"] = {
                        "ok": False,
                        "available": False,
                        "error": "JLCEDA Pro CLI bridge is not connected.",
                    }
                else:
                    with client.session_context(project_path=Path(path), headless=True) as sid:
                        drc_result = client.run_sch_drc(sid)
                    payload["online_drc"] = {
                        "ok": True,
                        "available": True,
                        "result": drc_result,
                    }
            except (EdaCliError, OSError, RuntimeError) as exc:
                payload["online_drc"] = {
                    "ok": False,
                    "available": False,
                    "error": str(exc),
                }
    return payload


@mcp.tool()
def resolve_spice_models(
    path: str,
    custom_specs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve 3-tier SPICE models for all components in a .eprj3 project or .esch2 sheet."""
    model = _load_schematic(path)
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
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
) -> dict[str, Any]:
    """Parse schematic, resolve SPICE models, and run ngspice simulation with self-healing."""
    model = _load_schematic(
        path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    resolved = resolve_models(model, custom_specs=custom_specs)
    req = _build_simulation_request(model, sim_type=sim_type, stimuli=stimuli, probe_nodes=probe_nodes)
    sim_runner = NgspiceRunner()
    result = sim_runner.run_schematic(model, resolved, req, param_overrides=param_overrides)
    if result.netlist:
        cache = _get_project_cache(path)
        cache["netlist_text"] = result.netlist
        netlist_cir = build_report_netlist_cir(
            model,
            req,
            resolved=resolved,
            module_name=model.project_name or Path(path).stem,
            param_overrides=param_overrides,
            runner=sim_runner,
        )
        if netlist_cir:
            cache["netlist_cir"] = netlist_cir
        _sync_legacy_cache(cache)
    return result.model_dump(mode="json")


@mcp.tool()
def diagnose_root_cause(
    path: str,
    targets: list[dict[str, Any]],
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    supply_v: float = 5.0,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
) -> dict[str, Any]:
    """Run simulation, passive sensitivity ranking, SOA derating, and topology defect diagnosis."""
    model = _load_schematic(
        path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    resolved = resolve_models(model)
    parsed_targets = _normalize_metric_targets(targets)
    probe_nodes = sorted({t.node for t in parsed_targets if t.node})
    _remember_supply_stimuli(path, stimuli)
    req = _build_simulation_request(
        model,
        sim_type=sim_type,
        stimuli=stimuli,
        probe_nodes=probe_nodes or None,
    )
    sim_runner = NgspiceRunner()
    sim_res = sim_runner.run_schematic(model, resolved, req)
    metrics = evaluate_targets(sim_res, parsed_targets)
    sensitivity = (
        rank_sensitivity(model, resolved, req, parsed_targets[0], sim_runner)
        if parsed_targets and sim_res.ok
        else []
    )
    soa_sim = sim_res
    if sim_res.ok and not sim_res.branch_stresses:
        op_req = _build_simulation_request(model, sim_type="op", stimuli=stimuli, probe_nodes=probe_nodes or None)
        op_res = sim_runner.run_schematic(model, resolved, op_req)
        if op_res.ok and op_res.branch_stresses:
            soa_sim = op_res
    soa_checks = check_soa_derating(model, soa_sim) if soa_sim.ok else []
    corners = (
        hunt_worst_corners(
            model,
            resolved,
            req.model_copy(update={"temperatures": [-40.0, 25.0, 85.0]}),
            parsed_targets,
            sim_runner,
            sensitivity=sensitivity,
        )
        if parsed_targets and sim_res.ok
        else []
    )
    report_x, eva_waveforms = (
        capture_report_eva_waveforms(
            model,
            resolved,
            req,
            sim_runner,
            sensitivity=sensitivity,
            target_nodes=probe_nodes or None,
            base_sim=sim_res,
            reference_x=sim_res.x_values,
        )
        if sim_res.ok
        else (list(sim_res.x_values), {})
    )
    netlist_cir = build_report_netlist_cir(
        model,
        req,
        resolved=resolved,
        module_name=model.project_name or Path(path).stem,
        runner=sim_runner,
    )
    topology_findings = diagnose_topology(model, sim_result=sim_res, supply_v=supply_v)

    model_conf = {m.designator: m.confidence for m in resolved.models}
    conv_summary = _format_convergence_summary(sim_res.convergence_attempts)

    cache = _get_project_cache(path, reset=True)
    cache.update(
        {
            "before_metrics": [m.model_dump(mode="json") for m in metrics],
            "before_waveform": dict(sim_res.waveforms),
            "eva_waveforms": eva_waveforms,
            "x_name": sim_res.x_name or ("freq" if sim_type == "ac" else "time"),
            "x_values": report_x,
            "netlist_cir": netlist_cir,
            "sensitivity": [s.model_dump(mode="json") for s in sensitivity],
            "corners": [c.model_dump(mode="json") for c in corners],
            "soa_checks": [s.model_dump(mode="json") for s in soa_checks],
            "topology_findings": [f.model_dump(mode="json") for f in topology_findings],
            "model_confidences": model_conf,
            "convergence_summary": conv_summary,
        }
    )
    if sim_res.netlist:
        cache["netlist_text"] = sim_res.netlist
    _sync_legacy_cache(cache)

    return {
        "ok": sim_res.ok,
        "error": sim_res.error,
        "metrics": [m.model_dump(mode="json") for m in metrics],
        "sensitivity": [s.model_dump(mode="json") for s in sensitivity],
        "corners": [c.model_dump(mode="json") for c in corners],
        "soa_checks": [s.model_dump(mode="json") for s in soa_checks],
        "topology_findings": [f.model_dump(mode="json") for f in topology_findings],
        "model_confidences": model_conf,
        "convergence_attempts": [a.model_dump(mode="json") for a in sim_res.convergence_attempts],
    }


@mcp.tool()
def optimize_circuit(
    path: str,
    targets: list[dict[str, Any]],
    tunable_designators: list[str],
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    series: str = "E24",
    include_embedded: bool = False,
    param_bounds: dict[str, list[float]] | None = None,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
) -> dict[str, Any]:
    """Optimize tunable passive values in log-space, snap to E12/E24/E96, and verify with ngspice."""
    model = _load_schematic(
        path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    resolved = resolve_models(model)
    parsed_targets = _normalize_metric_targets(targets)
    probe_nodes = sorted({t.node for t in parsed_targets if t.node})
    _remember_supply_stimuli(path, stimuli)
    req = _build_simulation_request(
        model,
        sim_type=sim_type,
        stimuli=stimuli,
        probe_nodes=probe_nodes or None,
    )
    typed_series: Literal["E12", "E24", "E96"] = series  # type: ignore[assignment]
    parsed_bounds: dict[str, tuple[float, float]] | None = None
    if param_bounds:
        parsed_bounds = {
            k: (float(v[0]), float(v[1]))
            for k, v in param_bounds.items()
            if isinstance(v, (list, tuple)) and len(v) == 2
        }
    opt_res = optimize_parameters(
        schematic=model,
        resolved=resolved,
        request=req,
        targets=parsed_targets,
        tunable_designators=tunable_designators,
        runner=NgspiceRunner(),
        series=typed_series,
        param_bounds=parsed_bounds,
    )
    payload = opt_res.model_dump(mode="json")
    cache = _get_project_cache(path)
    if include_embedded:
        first_target = parsed_targets[0] if parsed_targets else None
        r_src = _estimate_source_impedance(
            model,
            opt_res.tuned_values,
            target_node=first_target.node if first_target else None,
        )
        target_fc = (
            first_target.target_value
            if first_target and "cutoff" in first_target.name.lower()
            else None
        )
        emb = derive_firmware_recommendations(
            source_impedance_ohm=r_src,
            target_cutoff_hz=target_fc,
        )
        payload["embedded"] = emb.model_dump(mode="json")
        cache["embedded"] = payload["embedded"]
    if opt_res.soa_checks:
        cache["soa_checks"] = [s.model_dump(mode="json") for s in opt_res.soa_checks]
    _sync_legacy_cache(cache)
    return payload


@mcp.tool()
def apply_eco_and_verify(
    path: str,
    updates: dict[str, str],
    targets: list[dict[str, Any]] | None = None,
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    backup: bool = True,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
) -> dict[str, Any]:
    """Apply ECO parameter updates to .eprj3/.esch2/.epro2, re-parse from disk, and re-simulate to verify."""
    target_path = Path(path)
    eco_report = apply_parameter_updates(target_path, updates, backup=backup)
    reloaded = _load_schematic(
        target_path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    resolved = resolve_models(reloaded)

    parsed_targets = _normalize_metric_targets(targets)
    probe_nodes = sorted({t.node for t in parsed_targets if t.node})
    effective_stimuli = _merge_cached_supply_stimuli(target_path, stimuli)
    req = _build_simulation_request(
        reloaded,
        sim_type=sim_type,
        stimuli=effective_stimuli,
        probe_nodes=probe_nodes or None,
    )
    sim_runner = NgspiceRunner()
    sim_res = sim_runner.run_schematic(reloaded, resolved, req)
    metrics = evaluate_targets(sim_res, parsed_targets) if parsed_targets else []

    cache = _get_project_cache(target_path)
    cached_sens = _load_cached_sensitivity(cache)

    if parsed_targets and sim_res.ok:
        after_corners = hunt_worst_corners(
            reloaded,
            resolved,
            req.model_copy(update={"temperatures": [-40.0, 25.0, 85.0]}),
            parsed_targets,
            sim_runner,
            sensitivity=cached_sens or None,
        )
        cache["corners"] = [c.model_dump(mode="json") for c in after_corners]
        soa_sim = sim_res
        if not sim_res.branch_stresses:
            op_req = _build_simulation_request(reloaded, sim_type="op", stimuli=stimuli, probe_nodes=probe_nodes or None)
            op_res = sim_runner.run_schematic(reloaded, resolved, op_req)
            if op_res.ok and op_res.branch_stresses:
                soa_sim = op_res
        if soa_sim.ok:
            cache["soa_checks"] = [s.model_dump(mode="json") for s in check_soa_derating(reloaded, soa_sim)]

    format_validation: dict[str, Any] | None = None
    eda_install = detect_eda_cli()
    if eda_install is not None and eda_install.executable is not None and eco_report.files_modified:
        try:
            client = EdaCliClient(eda_install.executable)
            format_validation = client.format_validate(eco_report.files_modified[0])
        except (EdaCliError, OSError) as exc:
            format_validation = {"ok": False, "error": str(exc)}

    verified = (
        eco_report.success
        and sim_res.ok
        and (all(m.passed for m in metrics) if metrics else True)
    )
    cache["after_waveform"] = dict(sim_res.waveforms)
    if metrics:
        cache["after_metrics"] = [m.model_dump(mode="json") for m in metrics]
    if sim_res.x_values and not cache.get("x_values"):
        cache["x_values"] = list(sim_res.x_values)
        cache["x_name"] = sim_res.x_name or ("freq" if sim_type == "ac" else "time")
    if sim_res.ok and cached_sens and req.sim_type in ("ac", "tran"):
        _, eva_waveforms = capture_report_eva_waveforms(
            reloaded,
            resolved,
            req,
            sim_runner,
            sensitivity=cached_sens,
            target_nodes=probe_nodes or None,
            base_sim=sim_res,
            reference_x=cache.get("x_values") or sim_res.x_values,
        )
        if eva_waveforms:
            cache["eva_waveforms"] = eva_waveforms
    if eco_report.changes:
        cache["eco_changes"] = [c.model_dump(mode="json") for c in eco_report.changes]
    if sim_res.convergence_attempts:
        cache["convergence_summary"] = _format_convergence_summary(sim_res.convergence_attempts)
    if sim_res.netlist:
        cache["netlist_text"] = sim_res.netlist
    netlist_cir = build_report_netlist_cir(
        reloaded,
        req,
        resolved=resolved,
        module_name=reloaded.project_name or target_path.stem,
        runner=sim_runner,
    )
    if netlist_cir:
        cache["netlist_cir"] = netlist_cir
    _sync_legacy_cache(cache)

    return {
        "verified": verified,
        "eco_report": eco_report.model_dump(mode="json"),
        "simulation_ok": sim_res.ok,
        "simulation_error": sim_res.error,
        "metrics": [m.model_dump(mode="json") for m in metrics],
        "format_validation": format_validation,
    }


@mcp.tool()
def apply_topology_patch_and_verify(
    path: str,
    actions: list[dict[str, Any]],
    targets: list[dict[str, Any]] | None = None,
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    backup: bool = True,
    prefer_online_cli: bool = False,
) -> dict[str, Any]:
    """Apply real schematic-level topology patches to .eprj3/.esch2, re-parse, and re-simulate.

    Refuses to write if `diagnose_topology` detects any fatal (`safe_to_auto_fix=False`) defect.
    When ``prefer_online_cli=True``, attempts online ``lceda-pro`` CLI write-back first and
    cleanly falls back to offline ``.esch2`` write-back if unavailable.
    """
    target_path = Path(path)
    cache = _get_project_cache(target_path)
    initial_model = _load_schematic(target_path)
    pre_findings = diagnose_topology(initial_model)
    fatal_findings = [f for f in pre_findings if f.severity == "fatal" and not f.safe_to_auto_fix]
    if fatal_findings:
        cache["topology_findings"] = [f.model_dump(mode="json") for f in pre_findings]
        _sync_legacy_cache(cache)
        return {
            "ok": False,
            "refused": True,
            "verified": False,
            "error": (
                f"Refused topology write-back: {len(fatal_findings)} fatal defect(s) detected "
                f"({', '.join(f.code for f in fatal_findings)})."
            ),
            "fatal_findings": [f.model_dump(mode="json") for f in fatal_findings],
            "topology_findings": [f.model_dump(mode="json") for f in pre_findings],
        }

    parsed_actions = [TopologyPatchAction.model_validate(item) for item in actions]
    write_result = apply_topology_patch_to_esch2(
        target_path,
        parsed_actions,
        backup=backup,
        prefer_online_cli=prefer_online_cli,
    )

    reloaded = _load_schematic(target_path)
    resolved = resolve_models(reloaded)
    parsed_targets = _normalize_metric_targets(targets)
    probe_nodes = sorted({t.node for t in parsed_targets if t.node})
    effective_stimuli = _merge_cached_supply_stimuli(target_path, stimuli)
    req = _build_simulation_request(
        reloaded,
        sim_type=sim_type,
        stimuli=effective_stimuli,
        probe_nodes=probe_nodes or None,
    )
    sim_runner = NgspiceRunner()
    sim_res = sim_runner.run_schematic(reloaded, resolved, req)
    metrics = evaluate_targets(sim_res, parsed_targets) if parsed_targets else []
    post_findings = diagnose_topology(reloaded, sim_result=sim_res)

    format_validation: dict[str, Any] | None = None
    eda_install = detect_eda_cli()
    if eda_install is not None and eda_install.executable is not None and write_result.file_modified:
        try:
            client = EdaCliClient(eda_install.executable)
            format_validation = client.format_validate(write_result.file_modified)
        except (EdaCliError, OSError) as exc:
            format_validation = {"ok": False, "error": str(exc)}

    verified = (
        write_result.ok
        and sim_res.ok
        and (all(m.passed for m in metrics) if metrics else True)
    )

    cache["after_waveform"] = dict(sim_res.waveforms)
    if metrics:
        cache["after_metrics"] = [m.model_dump(mode="json") for m in metrics]
    if sim_res.x_values and not cache.get("x_values"):
        cache["x_values"] = list(sim_res.x_values)
        cache["x_name"] = sim_res.x_name or ("freq" if sim_type == "ac" else "time")
    if sim_res.ok and req.sim_type in ("ac", "tran") and cache.get("sensitivity"):
        topo_sens = _load_cached_sensitivity(cache)
        if topo_sens:
            _, eva_waveforms = capture_report_eva_waveforms(
                reloaded,
                resolved,
                req,
                sim_runner,
                sensitivity=topo_sens,
                target_nodes=probe_nodes or None,
                base_sim=sim_res,
                reference_x=cache.get("x_values") or sim_res.x_values,
            )
            if eva_waveforms:
                cache["eva_waveforms"] = eva_waveforms
    cache["topology_findings"] = [f.model_dump(mode="json") for f in post_findings]

    existing_eco = list(cache.get("eco_changes") or [])
    for des in write_result.added_designators:
        comp = reloaded.get_component(des)
        existing_eco.append(
            {
                "designator": des,
                "attribute_key": "Topology",
                "old_value": "(absent)",
                "new_value": comp.value if comp is not None else "added",
                "file_path": write_result.file_modified,
                "line_index": 0,
            }
        )
    if existing_eco:
        cache["eco_changes"] = existing_eco
    if sim_res.convergence_attempts:
        cache["convergence_summary"] = _format_convergence_summary(sim_res.convergence_attempts)
    if sim_res.netlist:
        cache["netlist_text"] = sim_res.netlist
    netlist_cir = build_report_netlist_cir(
        reloaded,
        req,
        resolved=resolved,
        module_name=reloaded.project_name or target_path.stem,
        runner=sim_runner,
    )
    if netlist_cir:
        cache["netlist_cir"] = netlist_cir
    _sync_legacy_cache(cache)

    return {
        "ok": write_result.ok and sim_res.ok,
        "refused": False,
        "verified": verified,
        "topology_write_result": write_result.model_dump(mode="json"),
        "simulation_ok": sim_res.ok,
        "simulation_error": sim_res.error,
        "metrics": [m.model_dump(mode="json") for m in metrics],
        "topology_findings": [f.model_dump(mode="json") for f in post_findings],
        "format_validation": format_validation,
    }


@mcp.tool()
def analyze_post_layout_and_yield(
    path: str,
    targets: list[dict[str, Any]],
    sim_type: str = "ac",
    stimuli: list[dict[str, Any]] | None = None,
    pcb_path: str | None = None,
    mc_runs: int = 30,
    run_adc_cosim: bool = False,
    adc_node: str = "ADC_PIN",
    param_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run Post-Layout .epcb2 RLC back-annotation, Monte Carlo mass-production Yield/Cpk, and optional ADC/C99 co-sim.

    Results are automatically cached per project so `generate_diagnostic_report` embeds all
    v0.3 visual cards (Post-Layout table, Monte Carlo Yield histogram, ADC/C99 3-curve overlay).
    """
    target_path = Path(path)
    model = _load_schematic(target_path)
    resolved = resolve_models(model)
    parsed_targets = [MetricTarget.model_validate(t) for t in targets]
    probe_nodes = sorted({t.node for t in parsed_targets if t.node})
    if run_adc_cosim and adc_node not in probe_nodes:
        probe_nodes.append(adc_node)

    effective_stimuli = _merge_cached_supply_stimuli(target_path, stimuli)
    _remember_supply_stimuli(target_path, effective_stimuli)
    req = _build_simulation_request(
        model,
        sim_type=sim_type,
        stimuli=effective_stimuli,
        probe_nodes=probe_nodes or None,
    )
    sim_runner = NgspiceRunner()
    cache = _get_project_cache(target_path)

    # 1. Post-Layout PCB parasitic comparison (.epcb2)
    resolved_pcb = Path(pcb_path) if pcb_path else find_project_pcb(target_path)
    post_layout_dict: dict[str, Any] | None = None
    if resolved_pcb is not None and resolved_pcb.is_file():
        pcb_model = parse_epcb2(resolved_pcb)
        pl_res = run_post_layout_comparison(
            model,
            resolved,
            req,
            parsed_targets,
            pcb_model,
            sim_runner,
            param_overrides=param_overrides,
        )
        post_layout_dict = pl_res.model_dump(mode="json")
        cache["post_layout"] = post_layout_dict

    # 2. Monte Carlo Mass-Production Yield & Cpk
    mc_reports = []
    if mc_runs > 0 and parsed_targets:
        mc_list = run_monte_carlo_yield(
            model,
            resolved,
            req,
            parsed_targets,
            sim_runner,
            n_runs=mc_runs,
            param_overrides=param_overrides,
        )
        mc_reports = [r.model_dump(mode="json") for r in mc_list]
        if param_overrides or cache.get("eco_changes"):
            cache["monte_carlo_after"] = mc_reports
        else:
            cache["monte_carlo_before"] = mc_reports

    # 3. Optional 12-bit ADC + C99 IIR co-simulation overlay
    adc_cosim_dict: dict[str, Any] | None = None
    if run_adc_cosim:
        # If stimuli only contain DC/AC sources (no time-varying sin/pulse/pwl), convert the AC
        # stimulus into a realistic transient sine ripple source around its DC bias so ngspice
        # produces a genuine time-domain waveform instead of a flat DC line.
        has_time_varying = any(
            str(s.get("kind", "")).lower() in {"sin", "sine", "pulse", "pwl"}
            for s in effective_stimuli
        )
        tran_stimuli: list[dict[str, Any]] = []
        for s in effective_stimuli:
            if not has_time_varying and str(s.get("kind", "")).lower() == "ac":
                p = dict(s.get("params") or {})
                dc_bias = float(p.get("dc", 1.65))
                tran_stimuli.append(
                    {
                        "name": s.get("name", "VSIG"),
                        "node_pos": s.get("node_pos", "VIN"),
                        "node_neg": s.get("node_neg", "0"),
                        "kind": "sine",
                        "params": {"vo": dc_bias, "va": 0.35, "freq": 800.0},
                    }
                )
            else:
                tran_stimuli.append(s)

        tran_req = _build_simulation_request(
            model,
            sim_type="tran",
            stimuli=tran_stimuli,
            probe_nodes=[adc_node],
        )
        tran_res = sim_runner.run_schematic(model, resolved, tran_req, param_overrides=param_overrides)
        if tran_res.ok and tran_res.x_values:
            # Find matching waveform vector for adc_node
            wave_y: list[float] = []
            for k, vals in tran_res.waveforms.items():
                if adc_node.lower() in k.lower():
                    wave_y = vals
                    break
            if not wave_y and tran_res.waveforms:
                wave_y = next(iter(tran_res.waveforms.values()))
            if wave_y:
                emb_cached = cache.get("embedded") or {}
                alpha = float(emb_cached.get("iir_alpha") or 0.15)
                cosim = simulate_adc_firmware_cosim(
                    tran_res.x_values,
                    wave_y,
                    node_name=adc_node,
                    iir_alpha=alpha,
                )
                adc_cosim_dict = cosim.model_dump(mode="json")
                cache["adc_cosim"] = adc_cosim_dict

    _sync_legacy_cache(cache)
    return {
        "ok": True,
        "pcb_found": resolved_pcb.as_posix() if (resolved_pcb and resolved_pcb.is_file()) else None,
        "post_layout": post_layout_dict,
        "monte_carlo": mc_reports,
        "adc_cosim": adc_cosim_dict,
    }


@mcp.tool()
def generate_diagnostic_report(
    report_data: dict[str, Any],
    output_path: str,
    project_path: str | None = None,
) -> dict[str, Any]:
    """Render and write a single-file offline interactive HTML diagnostic report.

    Automatically hydrates full-resolution waveforms, corners, SOA checks, sensitivity,
    topology findings, ECO changes, and reproducible SPICE netlist from the per-project
    session cache when omitted.
    """
    merged = dict(report_data)
    resolved_proj = project_path or merged.pop("project_path", None)
    cache = _get_project_cache(resolved_proj)
    had_custom_x = bool(merged.get("x_values"))

    for key in (
        "before_metrics",
        "after_metrics",
        "before_waveform",
        "after_waveform",
        "x_values",
        "netlist_cir",
        "sensitivity",
        "corners",
        "soa_checks",
        "topology_findings",
        "eco_changes",
        "model_confidences",
        "convergence_summary",
        "embedded",
        "post_layout",
        "monte_carlo_before",
        "monte_carlo_after",
        "adc_cosim",
        "bom_eco",
    ):
        if not merged.get(key) and cache.get(key):
            merged[key] = cache[key]
    if not merged.get("eva_waveforms") and cache.get("eva_waveforms"):
        cached_eva = cache["eva_waveforms"]
        x_vals = merged.get("x_values") or []
        if not had_custom_x or all(
            isinstance(curves, dict) and all(len(v) == len(x_vals) for v in curves.values())
            for curves in cached_eva.values()
        ):
            merged["eva_waveforms"] = cached_eva
    if not merged.get("bom_eco") and merged.get("eco_changes"):
        bom_items = build_bom_eco_items(merged["eco_changes"])
        if bom_items:
            merged["bom_eco"] = [b.model_dump(mode="json") for b in bom_items]
    if not merged.get("x_name") and cache.get("x_name"):
        merged["x_name"] = cache["x_name"]

    explicit_netlist = merged.pop("netlist_text", None)
    data = DiagnosticReportData.model_validate(merged)
    netlist_text = (
        explicit_netlist
        if explicit_netlist is not None
        else (data.netlist_cir if data.netlist_cir.strip() else cache.get("netlist_text"))
    )

    out_path = Path(output_path)
    sig = inspect.signature(write_html_report)
    if "netlist_text" in sig.parameters:
        written = write_html_report(data, out_path, netlist_text=netlist_text)
    else:
        written = write_html_report(data, out_path)
        if netlist_text:
            cir_fallback = written.with_suffix(".cir")
            cir_fallback.write_text(str(netlist_text), encoding="utf-8")

    cir_path = written.with_suffix(".cir")
    return {
        "ok": True,
        "output_path": written.as_posix(),
        "cir_path": cir_path.as_posix() if cir_path.is_file() else None,
        "bytes": written.stat().st_size,
    }


@mcp.tool()
def audit_board(
    path: str,
    max_modules: int = 6,
    run_eva: bool = True,
    auto_fix: bool = False,
    html_out: str | None = None,
    json_out: str | None = None,
    bom_csv_path: str | None = None,
) -> dict[str, Any]:
    """Run zero-config Full-Board Proactive Audit using real JLCEDA parsing and real ngspice simulations.

    Discovers analog/power sub-blocks (op-amp stages, LDO/DC-DC rails, voltage dividers/ADC sense,
    RC filters), runs real ngspice DC/AC/SOA/EVA checks, ranks electrical risks, and optionally
    writes an offline HTML and/or JSON report. Strictly read-only by default (``auto_fix=False``).
    """
    from qingpingdiao.analysis.board_audit import audit_board_project

    report = audit_board_project(
        Path(path),
        max_modules=max_modules,
        run_eva=run_eva,
        auto_fix=auto_fix,
        html_out=Path(html_out) if html_out else None,
        json_out=Path(json_out) if json_out else None,
        bom_csv_path=Path(bom_csv_path) if bom_csv_path else None,
    )
    payload = report.model_dump(mode="json")
    payload["ok"] = True
    return payload


from qingpingdiao.pipelines import (
    load_optional_pcb as _load_optional_pcb,
)
from qingpingdiao.pipelines import (
    pick_primary_pdn_rail as _pick_primary_pdn_rail,
)


def _build_multidomain_op_request(model: SchematicModel) -> SimulationRequest:
    """Build a DC .op simulation request with realistic supply rail excitation."""
    from qingpingdiao.pipelines import build_multidomain_op_request

    req = build_multidomain_op_request(model)
    if req.stimuli:
        return req
    return _build_simulation_request(model, sim_type="op")


@mcp.tool()
def analyze_multidomain(
    path: str,
    rail_net: str | None = None,
    ambient_temp_c: float = 85.0,
    target_z_ohm: float = 0.5,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
    html_out: str | None = None,
    bom_csv_path: str | None = None,
) -> dict[str, Any]:
    """Run real ngspice DC thermal audit (Tj), multi-rail PDN Z(f) scan, and auto switching-node EMI FFT.

    When ``rail_net`` is omitted, automatically scans all discovered power rails via
    ``analyze_multirail_pdn`` and attempts real transient switching-node EMI FFT via
    ``auto_analyze_switching_emi``. Optionally renders an offline Chinese HTML+SVG report.
    """
    from qingpingdiao.analysis.multidomain import (
        analyze_multirail_pdn,
        analyze_pdn_impedance,
        auto_analyze_switching_emi,
        render_multidomain_html,
        run_partitioned_thermal_audit,
    )

    target_path = Path(path)
    model = _load_schematic(
        target_path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    model, bom_report = _apply_optional_bom(model, bom_csv_path)
    pcb_model = _load_optional_pcb(target_path)
    resolved = resolve_models(model)
    sim_runner = NgspiceRunner()
    thermal = run_partitioned_thermal_audit(
        model,
        resolved,
        sim_runner,
        ambient_temp_c=ambient_temp_c,
    )
    sim_ok = thermal.status != "N/A"
    sim_error = None if sim_ok else thermal.summary

    explicit_rail = (rail_net or "").strip()
    multi_pdn = None
    emi = None
    if explicit_rail:
        selected_rail = explicit_rail
        pdn = analyze_pdn_impedance(
            model,
            selected_rail,
            pcb_model=pcb_model,
            target_z_ohm=target_z_ohm,
        )
    else:
        multi_pdn = analyze_multirail_pdn(
            model,
            pcb_model=pcb_model,
            target_z_ohm=target_z_ohm,
        )
        emi = auto_analyze_switching_emi(model, sim_runner, resolved=resolved)
        preferred_rail = _pick_primary_pdn_rail(model)
        matched_pdn = next(
            (item for item in multi_pdn.results if item.rail_net == preferred_rail),
            None,
        )
        if matched_pdn is not None:
            selected_rail = matched_pdn.rail_net
            pdn = matched_pdn
        elif multi_pdn.results:
            pdn = multi_pdn.results[0]
            selected_rail = pdn.rail_net
        else:
            selected_rail = preferred_rail
            pdn = analyze_pdn_impedance(
                model,
                selected_rail,
                pcb_model=pcb_model,
                target_z_ohm=target_z_ohm,
            )

    html_written: Path | None = None
    if html_out:
        html_written = Path(html_out)
        html_written.parent.mkdir(parents=True, exist_ok=True)
        html_text = render_multidomain_html(
            model.project_name or target_path.stem,
            thermal=thermal,
            pdn=pdn,
            multi_pdn=multi_pdn,
            emi=emi,
            project_path=target_path.as_posix(),
        )
        html_written.write_text(html_text, encoding="utf-8")

    result_payload: dict[str, Any] = {
        "ok": True,
        "project_name": model.project_name or target_path.stem,
        "simulation_ok": sim_ok,
        "simulation_error": sim_error,
        "rail_net": selected_rail,
        "pcb_found": pcb_model.pcb_path if pcb_model is not None else None,
        "thermal": thermal.model_dump(mode="json"),
        "pdn": pdn.model_dump(mode="json"),
        "multi_pdn": multi_pdn.model_dump(mode="json") if multi_pdn is not None else None,
        "emi": emi.model_dump(mode="json") if emi is not None else None,
        "html_path": html_written.as_posix() if html_written is not None else None,
    }
    if bom_report is not None:
        result_payload["bom_enrichment"] = bom_report
    return result_payload


@mcp.tool()
def export_firmware_cal_and_bom(
    path: str,
    eco_updates: dict[str, str],
    adc_bits: int = 12,
    vref_v: float = 3.3,
    header_out: str | None = None,
    bom_csv_out: str | None = None,
) -> dict[str, Any]:
    """Generate C/C++ firmware calibration header (`board_cal_patch.h`) and JLCPCB Basic-Parts BOM ECO CSV."""
    from qingpingdiao.analysis.firmware_cal import generate_firmware_cal_patch

    target_path = Path(path)
    model = _load_schematic(target_path)
    patch = generate_firmware_cal_patch(
        model,
        eco_updates,
        adc_bits=adc_bits,
        vref_v=vref_v,
        out_path=Path(header_out) if header_out else None,
    )

    orig_vals = {c.designator.upper(): c.value for c in model.components}
    orig_fps = {c.designator.upper(): c.footprint for c in model.components}
    eco_changes = [
        {
            "designator": des,
            "old_value": orig_vals.get(des.upper(), ""),
            "new_value": new_val,
            "footprint": orig_fps.get(des.upper(), ""),
        }
        for des, new_val in eco_updates.items()
    ]
    bom_items = build_bom_eco_items(eco_changes, footprints=orig_fps, prefer_basic=True)

    csv_written: Path | None = None
    if bom_csv_out:
        csv_written = export_lcsc_bom_eco_csv(bom_items, Path(bom_csv_out))

    return {
        "ok": True,
        "project_name": patch.project_name or target_path.stem,
        "firmware_cal": patch.model_dump(mode="json"),
        "header_path": patch.output_path,
        "bom_eco": [item.model_dump(mode="json") for item in bom_items],
        "bom_csv_path": csv_written.as_posix() if csv_written is not None else None,
    }


def _resolve_model_registry_dir(project_dir: str | None) -> Path | None:
    """Resolve `.qpd_models` registry directory from an optional project path."""
    if not project_dir:
        return None
    base = Path(project_dir)
    if base.is_file():
        base = base.parent
    return base / ".qpd_models"


@mcp.tool()
def analyze_loop_stability_tool(
    path: str,
    target_ic: str | None = None,
    break_node: str | None = None,
    seed_designators: list[str] | None = None,
    seed_nets: list[str] | None = None,
    max_hops: int = 3,
    html_out: str | None = None,
) -> dict[str, Any]:
    """Run real ngspice AC loop-breaking stability analysis (open-loop Bode, PM/GM) on an op-amp/LDO loop."""
    from qingpingdiao.analysis.stability import (
        analyze_loop_stability,
        render_stability_html,
    )

    target_path = Path(path)
    model = _load_schematic(
        target_path,
        seed_designators=seed_designators,
        seed_nets=seed_nets,
        max_hops=max_hops,
    )
    result = analyze_loop_stability(
        model,
        target_ic=target_ic,
        break_node=break_node,
    )

    project_title = model.project_name or target_path.stem
    html_written: Path | None = None
    if html_out:
        html_written = Path(html_out)
        html_written.parent.mkdir(parents=True, exist_ok=True)
        html_text = render_stability_html(
            project_title,
            result,
            project_path=target_path.as_posix(),
        )
        html_written.write_text(html_text, encoding="utf-8")

    payload = result.model_dump(mode="json")
    payload["project_name"] = project_title
    payload["html_path"] = html_written.as_posix() if html_written is not None else None
    return payload


@mcp.tool()
def import_spice_model(
    lib_path: str,
    part_name: str,
    project_dir: str | None = None,
    subckt_name: str | None = None,
) -> dict[str, Any]:
    """Import a vendor `.lib`/`.sub`/`.mod` SPICE model into the Tier-0 persistent `.qpd_models/` registry."""
    from qingpingdiao.spice.model_registry import (
        get_registry_dir,
        import_vendor_spice_model,
    )

    reg_dir = _resolve_model_registry_dir(project_dir)
    entry = import_vendor_spice_model(
        Path(lib_path),
        part_name,
        registry_dir=reg_dir,
        subckt_name=subckt_name,
    )
    resolved_dir = get_registry_dir(reg_dir)
    return {
        "ok": True,
        "registry_dir": resolved_dir.as_posix(),
        "entry": entry.model_dump(mode="json"),
    }


@mcp.tool()
def synthesize_spice_model(
    kind: str,
    part_name: str,
    params: dict[str, float] | None = None,
    project_dir: str | None = None,
) -> dict[str, Any]:
    """Synthesize a datasheet-driven ngspice `.subckt` (opamp/ldo/mosfet/diode) into the Tier-0 registry."""
    from qingpingdiao.spice.model_registry import (
        SynthKind,
        get_registry_dir,
        synthesize_datasheet_subckt,
    )

    kind_lower = kind.strip().lower()
    if kind_lower not in ("opamp", "ldo", "mosfet", "diode"):
        raise ValueError(f"Unsupported kind '{kind}'. Expected one of: opamp, ldo, mosfet, diode.")
    typed_kind: SynthKind = kind_lower  # type: ignore[assignment]

    reg_dir = _resolve_model_registry_dir(project_dir)
    clean_params = {str(k): float(v) for k, v in (params or {}).items()}
    entry = synthesize_datasheet_subckt(
        typed_kind,
        part_name,
        params=clean_params,
        registry_dir=reg_dir,
        verify_with_ngspice=True,
    )
    resolved_dir = get_registry_dir(reg_dir)
    return {
        "ok": True,
        "registry_dir": resolved_dir.as_posix(),
        "entry": entry.model_dump(mode="json"),
    }


@mcp.tool()
def diff_projects_tool(
    before_path: str,
    after_path: str,
    run_sim: bool = True,
    html_out: str | None = None,
    json_out: str | None = None,
) -> dict[str, Any]:
    """Compare two JLCEDA Pro projects (before vs after ECO) with real component/net/PCB diff and ngspice regression."""
    from qingpingdiao.analysis.project_diff import diff_projects

    report = diff_projects(
        Path(before_path),
        Path(after_path),
        run_sim=run_sim,
        html_out=Path(html_out) if html_out else None,
        json_out=Path(json_out) if json_out else None,
    )
    payload = report.model_dump(mode="json")
    payload["ok"] = True
    return payload


@mcp.tool()
def simulate_mcu_pin_interface(
    mode: str = "adc",
    mcu_model: str = "STM32F103",
    v_source_v: float = 3.3,
    r_source_ohm: float = 1000.0,
    c_ext_pf: float = 0.0,
    r_load_ohm: float = 1000.0,
    c_load_pf: float = 100.0,
    freq_hz: float = 20000.0,
    t_ext_on_ms: float = 0.5,
    t_mcu_on_ms: float = 4.0,
) -> dict[str, Any]:
    """Run real ngspice-47 MCU pin-level simulation for ADC interface, GPIO drive, or power-on back-powering."""
    from qingpingdiao.analysis.embedded import (
        simulate_mcu_adc_pin_interface,
        simulate_mcu_back_powering,
        simulate_mcu_gpio_drive,
    )
    from qingpingdiao.eda.models import SchematicComponent
    from qingpingdiao.spice.mcu_pins import McuElectricalProfile, infer_mcu_profile

    mode_lower = mode.strip().lower()
    if mode_lower not in ("adc", "gpio", "backpower"):
        raise ValueError(f"Unsupported mode '{mode}'. Expected one of: adc, gpio, backpower.")

    probe_comp = SchematicComponent(
        id="mcu_probe",
        designator="U1",
        value=mcu_model,
        manufacturer_part=mcu_model,
    )
    profile = infer_mcu_profile(probe_comp) or McuElectricalProfile(
        family=mcu_model.strip() or "STM32",
        vdd_v=3.3,
    )

    if mode_lower == "adc":
        res = simulate_mcu_adc_pin_interface(
            v_source_v=v_source_v,
            r_source_ohm=r_source_ohm,
            profile=profile,
            c_ext_pf=c_ext_pf,
        )
        return {
            "ok": bool(res.op_ok and res.tran_ok),
            "mode": "adc",
            "mcu_model": mcu_model,
            "mcu_family": res.mcu_family,
            "vdd_v": res.vdd_v,
            "status": res.status,
            "v_source_v": res.v_source_v,
            "r_source_ohm": res.r_source_ohm,
            "c_ext_pf": res.c_ext_pf,
            "sample_time_us": res.sample_time_us,
            "v_pin_v": res.v_pin_v,
            "v_sh_end_v": res.v_sh_end_v,
            "clamp_current_ma": res.clamp_current_ma,
            "settling_error_pct": res.settling_error_pct,
            "op_ok": res.op_ok,
            "tran_ok": res.tran_ok,
            "advice": res.advice,
        }

    if mode_lower == "backpower":
        bp_res = simulate_mcu_back_powering(
            v_ext_v=v_source_v,
            r_series_ohm=r_source_ohm,
            profile=profile,
            t_ext_on_ms=t_ext_on_ms,
            t_mcu_on_ms=t_mcu_on_ms,
        )
        return {
            "ok": bool(bp_res.ok),
            "mode": "backpower",
            "mcu_model": mcu_model,
            "mcu_family": bp_res.mcu_family,
            "vdd_v": bp_res.vdd_target_v,
            "v_ext_v": bp_res.v_ext_v,
            "r_series_ohm": bp_res.r_series_ohm,
            "t_ext_on_ms": bp_res.t_ext_on_ms,
            "t_mcu_on_ms": bp_res.t_mcu_on_ms,
            "peak_backpower_ma": bp_res.peak_backpower_ma,
            "vdd_ghost_peak_v": bp_res.vdd_ghost_peak_v,
            "status": bp_res.status,
            "advice": bp_res.advice,
        }

    gpio_res = simulate_mcu_gpio_drive(
        r_load_ohm=r_load_ohm,
        c_load_pf=c_load_pf,
        profile=profile,
        freq_hz=freq_hz,
    )
    return {
        "ok": bool(gpio_res.ok),
        "mode": "gpio",
        "mcu_model": mcu_model,
        "mcu_family": gpio_res.mcu_family,
        "vdd_v": gpio_res.vdd_v,
        "status": gpio_res.status,
        "r_out_ohm": gpio_res.r_out_ohm,
        "r_load_ohm": gpio_res.r_load_ohm,
        "c_load_pf": gpio_res.c_load_pf,
        "freq_hz": freq_hz,
        "v_high_actual_v": gpio_res.v_high_actual_v,
        "i_peak_ma": gpio_res.i_peak_ma,
        "rise_time_ns": gpio_res.rise_time_ns,
        "advice": gpio_res.advice,
    }


@mcp.tool()
def simulate_mcu_closed_loop(
    mode: str = "pid",
    v_in_v: float | None = None,
    v_target_v: float | None = None,
    kp: float = 0.025,
    ki: float = 180.0,
    kd: float = 0.0000025,
    hyst_v: float = 0.08,
    soft_start_ms: float = 1.0,
    load_step_a: float = 0.0,
    load_step_ms: float = 4.0,
    t_stop_ms: float = 8.0,
    project_path: str | None = None,
    f_ctrl_hz: float = 50_000.0,
    pwm_bits: int = 12,
    anti_windup: bool = True,
    auto_tune: bool = False,
    run_bode: bool = False,
    export_header_path: str | None = None,
    i_target_a: float = 20.0,
    r_shunt_ohm: float | None = None,
    csa_gain: float | None = None,
    v_ref_v: float | None = None,
) -> dict[str, Any]:
    """Run real ngspice-47 MCU closed-loop control simulation (digital PID, hysteretic, soft-start, Bode, auto-tune, or FOC current loop)."""
    from dataclasses import asdict

    from qingpingdiao.analysis.mcu_control import (
        ControlMode,
        McuLoopStabilityResult,
        McuPidTuneResult,
        autotune_mcu_pid,
        render_pid_c_header,
        simulate_mcu_closed_loop_control,
        simulate_mcu_control_bode,
        simulate_mcu_foc_current_loop,
    )
    from qingpingdiao.analysis.power_stage_extract import (
        ExtractedPowerStage,
        extract_power_stage_from_project,
    )

    mode_lower = mode.strip().lower()
    if mode_lower not in ("pid", "hysteretic", "soft_start", "foc_current"):
        raise ValueError(
            f"Unsupported mode '{mode}'. Expected one of: pid, hysteretic, soft_start, foc_current."
        )

    stage: ExtractedPowerStage | None = None
    if project_path is not None and project_path.strip():
        stage = extract_power_stage_from_project(project_path.strip())

    effective_f_ctrl_hz = f_ctrl_hz

    if mode_lower == "foc_current":
        eff_v_bus = v_in_v if v_in_v is not None else (stage.v_in_v if stage and stage.detected else 24.0)
        eff_r_shunt = (
            r_shunt_ohm
            if r_shunt_ohm is not None
            else (stage.r_shunt_ohm if stage and stage.r_shunt_ohm is not None else 0.005)
        )
        eff_csa_gain = (
            csa_gain
            if csa_gain is not None
            else (stage.csa_gain if stage and stage.csa_gain is not None else 20.0)
        )
        eff_v_ref = (
            v_ref_v
            if v_ref_v is not None
            else (stage.v_ref_v if stage and stage.v_ref_v is not None else 0.0)
        )
        foc_res = simulate_mcu_foc_current_loop(
            v_bus_v=eff_v_bus,
            r_shunt_ohm=eff_r_shunt,
            csa_gain=eff_csa_gain,
            v_ref_v=eff_v_ref,
            i_target_a=i_target_a,
            f_ctrl_hz=effective_f_ctrl_hz,
            t_stop_ms=t_stop_ms if t_stop_ms != 8.0 else 4.0,
        )
        header_path_str: str | None = None
        if export_header_path:
            out_path = Path(export_header_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(foc_res.c_header, encoding="utf-8")
            header_path_str = out_path.as_posix()
        payload_foc: dict[str, Any] = {
            "ok": True,
            "mode": "foc_current",
            "v_bus_v": foc_res.v_bus_v,
            "r_phase_ohm": foc_res.r_phase_ohm,
            "l_phase_uh": foc_res.l_phase_uh,
            "r_shunt_ohm": foc_res.r_shunt_ohm,
            "csa_gain": foc_res.csa_gain,
            "v_ref_v": foc_res.v_ref_v,
            "i_target_a": foc_res.i_target_a,
            "f_ctrl_hz": foc_res.f_ctrl_hz,
            "kp_i": foc_res.kp_i,
            "ki_i": foc_res.ki_i,
            "i_final_a": foc_res.i_final_a,
            "steady_error_pct": foc_res.steady_error_pct,
            "overshoot_pct": foc_res.overshoot_pct,
            "settling_time_ms": foc_res.settling_time_ms,
            "v_sense_final_v": foc_res.v_sense_final_v,
            "adc_saturated": foc_res.adc_saturated,
            "status": foc_res.status,
            "advice": list(foc_res.advice),
        }
        if header_path_str is not None:
            payload_foc["header_path"] = header_path_str
        if stage is not None:
            payload_foc["extracted_stage"] = asdict(stage)
        return payload_foc

    eff_vin = v_in_v if v_in_v is not None else (stage.v_in_v if stage and stage.detected else 12.0)
    eff_vtarget = (
        v_target_v if v_target_v is not None else (stage.v_target_v if stage and stage.detected else 5.0)
    )
    eff_l_uh = stage.l_uh if stage and stage.detected else 47.0
    eff_c_uf = stage.c_uf if stage and stage.detected else 100.0
    eff_r_esr = stage.r_esr_ohm if stage and stage.detected else 0.05
    eff_r_dcr = stage.r_dcr_ohm if stage and stage.detected else 0.08

    typed_mode: ControlMode = mode_lower  # type: ignore[assignment]
    tune_res: McuPidTuneResult | None = None
    bode_res: McuLoopStabilityResult | None = None
    header_path_str = None

    if auto_tune:
        tune_res = autotune_mcu_pid(
            v_in_v=eff_vin,
            v_target_v=eff_vtarget,
            l_uh=eff_l_uh,
            c_uf=eff_c_uf,
            r_esr_ohm=eff_r_esr,
            r_dcr_ohm=eff_r_dcr,
            load_step_a=load_step_a,
            load_step_ms=load_step_ms,
            f_ctrl_hz=effective_f_ctrl_hz,
            pwm_bits=pwm_bits,
            soft_start_ms=soft_start_ms,
            t_stop_ms=t_stop_ms,
            export_header_path=export_header_path,
        )
        res = tune_res.sim_result
        bode_res = tune_res.bode_result
        header_path_str = (
            Path(tune_res.header_path).as_posix() if tune_res.header_path else None
        )
    else:
        res = simulate_mcu_closed_loop_control(
            mode=typed_mode,
            v_in_v=eff_vin,
            v_target_v=eff_vtarget,
            l_uh=eff_l_uh,
            c_uf=eff_c_uf,
            r_esr_ohm=eff_r_esr,
            r_dcr_ohm=eff_r_dcr,
            kp=kp,
            ki=ki,
            kd=kd,
            hyst_v=hyst_v,
            soft_start_ms=soft_start_ms,
            load_step_a=load_step_a,
            load_step_ms=load_step_ms,
            t_stop_ms=t_stop_ms,
            f_ctrl_hz=effective_f_ctrl_hz,
            pwm_bits=pwm_bits,
            anti_windup=anti_windup,
        )
        if run_bode:
            bode_res = simulate_mcu_control_bode(
                v_in_v=eff_vin,
                l_uh=eff_l_uh,
                c_uf=eff_c_uf,
                r_esr_ohm=eff_r_esr,
                r_dcr_ohm=eff_r_dcr,
                kp=kp,
                ki=ki,
                kd=kd,
                f_ctrl_hz=effective_f_ctrl_hz,
            )
        if export_header_path:
            c_hdr = render_pid_c_header(
                kp=kp,
                ki=ki,
                kd=kd,
                f_ctrl_hz=effective_f_ctrl_hz,
                pwm_bits=pwm_bits,
                v_target_v=eff_vtarget,
            )
            out_path = Path(export_header_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(c_hdr, encoding="utf-8")
            header_path_str = out_path.as_posix()

    payload: dict[str, Any] = {
        "ok": True,
        "mode": res.mode,
        "v_in_v": res.v_in_v,
        "v_target_v": res.v_target_v,
        "v_final_v": res.v_final_v,
        "steady_error_pct": res.steady_error_pct,
        "overshoot_pct": res.overshoot_pct,
        "undershoot_pct": res.undershoot_pct,
        "peak_inductor_current_a": res.peak_inductor_current_a,
        "settling_time_ms": res.settling_time_ms,
        "oscillating": res.oscillating,
        "f_ctrl_hz": res.f_ctrl_hz,
        "pwm_bits": res.pwm_bits,
        "anti_windup": res.anti_windup,
        "status": res.status,
        "advice": list(res.advice),
        "waveform_points": len(res.time_ms),
    }
    if stage is not None:
        payload["extracted_stage"] = asdict(stage)
    if bode_res is not None:
        payload["bode"] = asdict(bode_res)
    if tune_res is not None:
        payload["auto_tune"] = {
            "kp": tune_res.kp,
            "ki": tune_res.ki,
            "kd": tune_res.kd,
            "f_ctrl_hz": tune_res.f_ctrl_hz,
            "pwm_bits": tune_res.pwm_bits,
            "b0": tune_res.b0,
            "b1": tune_res.b1,
            "b2": tune_res.b2,
            "u_min": tune_res.u_min,
            "u_max": tune_res.u_max,
        }
    if header_path_str is not None:
        payload["header_path"] = header_path_str
    return payload


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
