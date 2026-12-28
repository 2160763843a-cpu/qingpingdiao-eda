"""Model-agnostic tool registry bridging QingPingDiao MCP tools to OpenAI & Anthropic schemas."""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from qingpingdiao import mcp_server

ToolFunc = Callable[..., dict[str, Any]]

_WAVEFORM_LIST_KEYS = frozenset(
    {
        "x_values",
        "waveforms",
        "before_waveform",
        "after_waveform",
        "corners",
        "frequencies_hz",
        "impedance_ohm",
        "spectrum_dbuv",
        "magnitude_db",
        "phase_deg",
    }
)

_LONG_TEXT_LIMITS: dict[str, int] = {
    "raw_stdout": 400,
    "netlist": 1000,
    "subckt_or_model_card": 400,
    "card": 400,
    "firmware_snippet_c": 800,
    "svg_topology": 200,
    "svg_chart": 200,
    "svg_overlay_chart": 200,
    "svg_bode": 200,
    "header_content": 1500,
}

_PRIORITY_KEYS = frozenset(
    {
        "ok",
        "verified",
        "error",
        "simulation_ok",
        "simulation_error",
        "metrics",
        "before_metrics",
        "after_metrics",
        "tuned_values",
        "ideal_values",
        "standard_series",
        "eco_report",
        "topology_write_result",
        "refused",
        "fatal_findings",
        "topology_findings",
        "sensitivity",
        "soa_checks",
        "model_confidences",
        "output_path",
        "bytes",
        "notes",
        "embedded",
        "format_validation",
        "missing_designators",
        "warnings",
        "version",
        "ngspice_ready",
        "offline_eprj3_ready",
        "risks",
        "risk_counts",
        "modules",
        "html_path",
        "json_path",
        "rail_net",
        "thermal",
        "pdn",
        "multi_pdn",
        "emi",
        "firmware_cal",
        "header_path",
        "bom_eco",
        "bom_csv_path",
        "status",
        "target_ic",
        "break_node",
        "dc_loop_gain_db",
        "crossover_hz",
        "phase_margin_deg",
        "gain_margin_db",
        "recommendation_zh",
        "summary_zh",
        "entry",
        "registry_dir",
        "added_components",
        "removed_components",
        "modified_components",
        "added_nets",
        "removed_nets",
        "changed_nets",
        "pcb_diff",
        "sim_deltas",
        "risk_delta",
        "before_total_risks",
        "after_total_risks",
        "mode",
        "mcu_family",
        "vdd_v",
        "v_pin_v",
        "v_sh_end_v",
        "clamp_current_ma",
        "settling_error_pct",
        "v_high_actual_v",
        "i_peak_ma",
        "rise_time_ns",
        "v_final_v",
        "steady_error_pct",
        "overshoot_pct",
        "undershoot_pct",
        "peak_inductor_current_a",
        "settling_time_ms",
        "oscillating",
        "advice",
        "waveform_points",
        "f_ctrl_hz",
        "pwm_bits",
        "anti_windup",
        "extracted_stage",
        "bode",
        "auto_tune",
        "i_final_a",
        "v_sense_final_v",
        "v_ref_v",
        "adc_saturated",
    }
)

_METRIC_TARGET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": (
                "Metric name, e.g. 'cutoff_hz', 'phase_margin_deg', 'gain_db', "
                "'dc_voltage', 'ripple_vpp', 'overshoot_pct', 'rise_time_s', 'settling_time_s'."
            ),
        },
        "node": {
            "type": "string",
            "description": "Target net or node name, e.g. 'VOUT'.",
        },
        "target_value": {
            "type": "number",
            "description": "Desired numeric target value in the metric's unit.",
        },
        "unit": {
            "type": "string",
            "description": "Unit string, e.g. 'Hz', 'V', 'dB', '%', 's'.",
        },
        "tolerance_pct": {
            "type": "number",
            "description": "Optional allowed percentage error around target_value (e.g. 5.0).",
        },
        "min_value": {
            "type": "number",
            "description": "Optional lower bound.",
        },
        "max_value": {
            "type": "number",
            "description": "Optional upper bound.",
        },
    },
    "required": ["name", "node", "target_value"],
}

_STIMULUS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Source designator, e.g. 'V1'."},
        "node_pos": {"type": "string", "description": "Positive net name, e.g. 'VIN'."},
        "node_neg": {"type": "string", "description": "Negative net name, default '0'."},
        "kind": {
            "type": "string",
            "enum": ["dc", "ac", "pulse", "pwl", "sine", "load_step"],
            "description": "Stimulus waveform kind.",
        },
        "params": {
            "type": "object",
            "description": (
                "Stimulus parameters: use {'dc': 5.0} for dc; for ac with DC bias (required for "
                "single-supply op-amps to avoid 0V rail clamping) use {'dc': 1.0, 'mag': 1.0}."
            ),
            "additionalProperties": True,
        },
    },
    "required": ["name", "node_pos", "kind"],
}


_SUBCIRCUIT_PROPERTIES: dict[str, Any] = {
    "seed_designators": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Optional seed component designators (e.g. ['U1', 'Q1']) for BFS analog/power "
            "subcircuit extraction on large mixed-signal boards."
        ),
    },
    "seed_nets": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Optional seed net names (e.g. ['VOUT', 'SW']) for BFS analog/power "
            "subcircuit extraction on large mixed-signal boards."
        ),
    },
    "max_hops": {
        "type": "integer",
        "description": "Maximum BFS hop count when seed_designators or seed_nets is specified (default 3).",
    },
}


@dataclass(frozen=True)
class ToolSpec:
    """Internal specification for a single QingPingDiao agent tool."""

    name: str
    description: str
    parameters: dict[str, Any]
    func: ToolFunc


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="check_environment",
        description=(
            "Check local JLCEDA Pro CLI and ngspice simulation engine availability, "
            "plus QingPingDiao version."
        ),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        func=mcp_server.check_environment,
    ),
    ToolSpec(
        name="inspect_eprj3",
        description=(
            "Parse an offline .eprj3 project directory/file or .esch2 schematic sheet "
            "and return components, values, footprints, and net connectivity."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory/file or .esch2 sheet.",
                },
                **_SUBCIRCUIT_PROPERTIES,
            },
            "required": ["path"],
        },
        func=mcp_server.inspect_eprj3,
    ),
    ToolSpec(
        name="resolve_spice_models",
        description=(
            "Resolve 3-tier SPICE models (native passive, built-in library, or behavioral macro) "
            "for all components in a schematic and report confidence levels."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project or .esch2 sheet.",
                },
                "custom_specs": {
                    "type": "object",
                    "description": "Optional per-designator custom SPICE model overrides.",
                    "additionalProperties": {"type": "object"},
                },
            },
            "required": ["path"],
        },
        func=mcp_server.resolve_spice_models,
    ),
    ToolSpec(
        name="run_circuit_simulation",
        description=(
            "Parse schematic, resolve SPICE models, and run ngspice simulation "
            "(ac, tran, op, dc, temp_sweep, or monte_carlo) with automatic convergence healing."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project or .esch2 sheet.",
                },
                "sim_type": {
                    "type": "string",
                    "enum": ["op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"],
                    "description": "Simulation analysis type (default 'ac').",
                },
                "stimuli": {
                    "type": "array",
                    "items": _STIMULUS_SCHEMA,
                    "description": "Optional explicit voltage/current stimuli.",
                },
                "probe_nodes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of node names to probe.",
                },
                "param_overrides": {
                    "type": "object",
                    "description": "Optional temporary component value overrides, e.g. {'R1': '1.6k'}.",
                    "additionalProperties": {"type": "string"},
                },
                "custom_specs": {
                    "type": "object",
                    "description": "Optional per-designator custom SPICE specs.",
                    "additionalProperties": {"type": "object"},
                },
                **_SUBCIRCUIT_PROPERTIES,
            },
            "required": ["path"],
        },
        func=mcp_server.run_circuit_simulation,
    ),
    ToolSpec(
        name="diagnose_root_cause",
        description=(
            "Run baseline simulation, evaluate target metrics, rank passive component sensitivity, "
            "check SOA derating, and diagnose structural/topology defects."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project or .esch2 sheet.",
                },
                "targets": {
                    "type": "array",
                    "items": _METRIC_TARGET_SCHEMA,
                    "description": "List of metric targets to evaluate.",
                },
                "sim_type": {
                    "type": "string",
                    "enum": ["op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"],
                    "description": "Simulation type (default 'ac').",
                },
                "stimuli": {
                    "type": "array",
                    "items": _STIMULUS_SCHEMA,
                    "description": "Optional explicit stimuli.",
                },
                "supply_v": {
                    "type": "number",
                    "description": "Nominal supply voltage in Volts for topology checks (default 5.0).",
                },
                **_SUBCIRCUIT_PROPERTIES,
            },
            "required": ["path", "targets"],
        },
        func=mcp_server.diagnose_root_cause,
    ),
    ToolSpec(
        name="optimize_circuit",
        description=(
            "Optimize tunable passive component values in log-space, snap to standard E12/E24/E96 "
            "values, and verify achieved metrics and SOA with ngspice."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project or .esch2 sheet.",
                },
                "targets": {
                    "type": "array",
                    "items": _METRIC_TARGET_SCHEMA,
                    "description": "Metric targets to optimize toward.",
                },
                "tunable_designators": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Passive component designators allowed to be tuned, e.g. ['R1'].",
                },
                "sim_type": {
                    "type": "string",
                    "enum": ["op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"],
                    "description": "Simulation type (default 'ac').",
                },
                "stimuli": {
                    "type": "array",
                    "items": _STIMULUS_SCHEMA,
                    "description": "Optional explicit stimuli.",
                },
                "series": {
                    "type": "string",
                    "enum": ["E12", "E24", "E96"],
                    "description": "Preferred standard value series (default 'E24').",
                },
                "include_embedded": {
                    "type": "boolean",
                    "description": "Whether to also compute MCU ADC/firmware recommendations.",
                },
                **_SUBCIRCUIT_PROPERTIES,
            },
            "required": ["path", "targets", "tunable_designators"],
        },
        func=mcp_server.optimize_circuit,
    ),
    ToolSpec(
        name="apply_eco_and_verify",
        description=(
            "Write ECO component value updates back to the .eprj3/.esch2 schematic on disk, "
            "re-parse from disk, and re-simulate to verify that target metrics pass."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project or .esch2 sheet.",
                },
                "updates": {
                    "type": "object",
                    "description": "Mapping of designator to new engineering value, e.g. {'R1': '1.6k'}.",
                    "additionalProperties": {"type": "string"},
                },
                "targets": {
                    "type": "array",
                    "items": _METRIC_TARGET_SCHEMA,
                    "description": "Optional metric targets to verify after writing ECO.",
                },
                "sim_type": {
                    "type": "string",
                    "enum": ["op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"],
                    "description": "Simulation type for verification (default 'ac').",
                },
                "stimuli": {
                    "type": "array",
                    "items": _STIMULUS_SCHEMA,
                    "description": "Optional explicit stimuli.",
                },
                "backup": {
                    "type": "boolean",
                    "description": "Whether to save a backup before editing (default true).",
                },
                **_SUBCIRCUIT_PROPERTIES,
            },
            "required": ["path", "updates"],
        },
        func=mcp_server.apply_eco_and_verify,
    ),
    ToolSpec(
        name="apply_topology_patch_and_verify",
        description=(
            "Insert real schematic-level topology patches (decoupling_cap, rc_snubber, "
            "bias_divider, series_damping) into an .eprj3/.esch2 file, re-parse from disk, "
            "and re-simulate to verify. Refuses write-back if any fatal topology defect exists."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project or .esch2 sheet.",
                },
                "actions": {
                    "type": "array",
                    "description": "List of topology patch actions to insert into the schematic.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": [
                                    "decoupling_cap",
                                    "rc_snubber",
                                    "bias_divider",
                                    "series_damping",
                                ],
                                "description": "Topology patch kind.",
                            },
                            "target_net": {
                                "type": "string",
                                "description": "Target net name to attach the patch to (e.g. 'VCC', 'VOUT').",
                            },
                            "return_net": {
                                "type": "string",
                                "description": "Return reference net name (default 'GND').",
                            },
                            "values": {
                                "type": "object",
                                "description": "Optional component values dict (e.g. {'C': '100nF'} or {'R': '22', 'C': '1nF'}).",
                                "additionalProperties": {"type": "string"},
                            },
                            "designator_prefix": {
                                "type": "string",
                                "description": "Optional designator prefix override.",
                            },
                            "reason": {
                                "type": "string",
                                "description": "Engineering justification for the topology patch.",
                            },
                        },
                        "required": ["kind", "target_net"],
                    },
                },
                "targets": {
                    "type": "array",
                    "items": _METRIC_TARGET_SCHEMA,
                    "description": "Optional metric targets to verify after topology write-back.",
                },
                "sim_type": {
                    "type": "string",
                    "enum": ["op", "tran", "ac", "dc", "temp_sweep", "monte_carlo"],
                    "description": "Simulation type for verification (default 'ac').",
                },
                "stimuli": {
                    "type": "array",
                    "items": _STIMULUS_SCHEMA,
                    "description": "Optional explicit stimuli.",
                },
                "backup": {
                    "type": "boolean",
                    "description": "Whether to save a .bak backup before editing (default true).",
                },
            },
            "required": ["path", "actions"],
        },
        func=mcp_server.apply_topology_patch_and_verify,
    ),
    ToolSpec(
        name="analyze_post_layout_and_yield",
        description=(
            "Extract real PCB trace/via RLC parasitics from .epcb2, run Pre-Layout vs Post-Layout "
            "comparison with PCB layout ECO advice, compute Monte Carlo mass-production Yield % and Cpk, "
            "and optionally run 12-bit ADC + C99 IIR firmware co-simulation overlay."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to .eprj3 project or .esch2 sheet."},
                "targets": {
                    "type": "array",
                    "items": _METRIC_TARGET_SCHEMA,
                    "description": "Metric targets to evaluate in Post-Layout and Monte Carlo yield.",
                },
                "sim_type": {
                    "type": "string",
                    "enum": ["op", "tran", "ac", "dc"],
                    "description": "Simulation type (default 'ac').",
                },
                "stimuli": {"type": "array", "items": _STIMULUS_SCHEMA},
                "pcb_path": {"type": "string", "description": "Optional explicit .epcb2 file path."},
                "mc_runs": {"type": "integer", "description": "Monte Carlo trial count (default 30)."},
                "run_adc_cosim": {"type": "boolean", "description": "Run 12-bit ADC + C99 IIR co-sim."},
                "adc_node": {"type": "string", "description": "ADC input node name (default 'ADC_PIN')."},
                "param_overrides": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["path", "targets"],
        },
        func=mcp_server.analyze_post_layout_and_yield,
    ),
    ToolSpec(
        name="generate_diagnostic_report",
        description=(
            "Render and write a single-file offline interactive HTML diagnostic report. "
            "Keep report_data minimal — pass ONLY project_name, goal_summary, and passed; "
            "full waveforms, metrics, sensitivity, corners, SOA checks, topology findings, "
            "and ECO changes are automatically hydrated from the session cache."
        ),
        parameters={
            "type": "object",
            "properties": {
                "report_data": {
                    "type": "object",
                    "description": (
                        "DiagnosticReportData payload with required keys: "
                        "project_name (str), goal_summary (str), passed (bool), "
                        "and optional before_metrics, after_metrics, sensitivity, "
                        "soa_checks, topology_findings, eco_changes, model_confidences."
                    ),
                    "properties": {
                        "project_name": {"type": "string"},
                        "goal_summary": {"type": "string"},
                        "passed": {"type": "boolean"},
                    },
                    "required": ["project_name", "goal_summary", "passed"],
                    "additionalProperties": True,
                },
                "output_path": {
                    "type": "string",
                    "description": "Destination file path for the generated .html report.",
                },
            },
            "required": ["report_data", "output_path"],
        },
        func=mcp_server.generate_diagnostic_report,
    ),
    ToolSpec(
        name="audit_board",
        description=(
            "Run zero-config Full-Board Proactive Audit on an .eprj3/.epro2/.esch2 project. "
            "Discovers analog/power sub-modules, runs real ngspice DC/AC/SOA/EVA simulations, "
            "ranks electrical risks, and optionally outputs an offline HTML/JSON audit report. "
            "Read-only by default (auto_fix=False)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory/file, .epro2 archive, or .esch2 sheet.",
                },
                "max_modules": {
                    "type": "integer",
                    "description": "Maximum number of functional analog/power modules to discover and simulate (default 6).",
                },
                "run_eva": {
                    "type": "boolean",
                    "description": "Whether to run worst-case EVA temperature & passive tolerance corners (default true).",
                },
                "auto_fix": {
                    "type": "boolean",
                    "description": "Whether to allow safe auto-fix (default false — strictly read-only).",
                },
                "html_out": {
                    "type": "string",
                    "description": "Optional destination path for the offline HTML Full-Board Audit Report.",
                },
                "json_out": {
                    "type": "string",
                    "description": "Optional destination path for the structured JSON audit report.",
                },
            },
            "required": ["path"],
        },
        func=mcp_server.audit_board,
    ),
    ToolSpec(
        name="analyze_multidomain",
        description=(
            "Run real ngspice DC operating-point junction thermal audit (Tj = Ta + Pd * RthJA), "
            "multi-rail Power Delivery Network (PDN) Z(f) impedance auto-scan (or single rail when "
            "rail_net is given), and automatic switching-node transient EMI FFT analysis, "
            "optionally rendering an offline Chinese HTML+SVG report."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory/file, .epro2 archive, or .esch2 sheet.",
                },
                "rail_net": {
                    "type": "string",
                    "description": "Optional power rail net name (when omitted, scans all main rails + auto switching EMI).",
                },
                "ambient_temp_c": {
                    "type": "number",
                    "description": "Worst-case ambient temperature in Celsius for Tj calculation (default 85.0).",
                },
                "target_z_ohm": {
                    "type": "number",
                    "description": "PDN target impedance threshold in Ohms (default 0.5).",
                },
                **_SUBCIRCUIT_PROPERTIES,
                "html_out": {
                    "type": "string",
                    "description": "Optional destination path for the offline Chinese HTML+SVG multidomain report.",
                },
            },
            "required": ["path"],
        },
        func=mcp_server.analyze_multidomain,
    ),
    ToolSpec(
        name="export_firmware_cal_and_bom",
        description=(
            "Generate a ready-to-compile C/C++ firmware calibration header (board_cal_patch.h) "
            "from hardware ECO resistor updates (voltage dividers & op-amp gain stages) and "
            "export a JLCPCB SMT Basic-Parts BOM ECO CSV (utf-8-sig)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory/file, .epro2 archive, or .esch2 sheet.",
                },
                "eco_updates": {
                    "type": "object",
                    "description": "Mapping of component designators to new engineering values, e.g. {'R1': '16k'}.",
                    "additionalProperties": {"type": "string"},
                },
                "adc_bits": {
                    "type": "integer",
                    "description": "MCU ADC resolution in bits (default 12).",
                },
                "vref_v": {
                    "type": "number",
                    "description": "ADC reference voltage in Volts (default 3.3).",
                },
                "header_out": {
                    "type": "string",
                    "description": "Optional output path for the generated C/C++ calibration header (.h).",
                },
                "bom_csv_out": {
                    "type": "string",
                    "description": "Optional output path for the JLCPCB SMT BOM ECO CSV file.",
                },
            },
            "required": ["path", "eco_updates"],
        },
        func=mcp_server.export_firmware_cal_and_bom,
    ),
    ToolSpec(
        name="analyze_loop_stability_tool",
        description=(
            "Run real ngspice AC loop-breaking stability analysis (1GH/1TF injection) on an op-amp "
            "or LDO feedback loop to measure open-loop Bode plot, crossover frequency fc, Phase Margin "
            "(PM), and Gain Margin (GM), with Chinese compensation advice and optional HTML+SVG report."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory/file, .epro2 archive, or .esch2 sheet.",
                },
                "target_ic": {
                    "type": "string",
                    "description": "Optional op-amp or regulator designator (e.g. 'U1') to analyze.",
                },
                "break_node": {
                    "type": "string",
                    "description": "Optional feedback net name where the AC loop breaker should be injected.",
                },
                **_SUBCIRCUIT_PROPERTIES,
                "html_out": {
                    "type": "string",
                    "description": "Optional destination path for the offline Chinese HTML+SVG Bode stability report.",
                },
            },
            "required": ["path"],
        },
        func=mcp_server.analyze_loop_stability_tool,
    ),
    ToolSpec(
        name="import_spice_model",
        description=(
            "Import a vendor `.lib`/`.sub`/`.mod` SPICE subcircuit or model file into the "
            "Tier-0 persistent `.qpd_models/` registry so future simulations automatically resolve it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "lib_path": {
                    "type": "string",
                    "description": "Path to vendor SPICE `.lib`, `.sub`, or `.mod` file.",
                },
                "part_name": {
                    "type": "string",
                    "description": "Component part name to register under (e.g. 'OPA2188').",
                },
                "project_dir": {
                    "type": "string",
                    "description": "Optional project directory whose `.qpd_models/` registry will be updated.",
                },
                "subckt_name": {
                    "type": "string",
                    "description": "Optional explicit `.SUBCKT` or `.MODEL` name inside the library file.",
                },
            },
            "required": ["lib_path", "part_name"],
        },
        func=mcp_server.import_spice_model,
    ),
    ToolSpec(
        name="synthesize_spice_model",
        description=(
            "Deterministically synthesize an ngspice-verified `.subckt` from datasheet specs "
            "(opamp/ldo/mosfet/diode) and persist it into the Tier-0 `.qpd_models/` registry."
        ),
        parameters={
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["opamp", "ldo", "mosfet", "diode"],
                    "description": "Device category to synthesize.",
                },
                "part_name": {
                    "type": "string",
                    "description": "Component part name to register under (e.g. 'TLV9001').",
                },
                "params": {
                    "type": "object",
                    "description": (
                        "Datasheet parameters dict, e.g. opamp: {gbw_hz, aol_db, slew_rate_v_us, rout_ohm}; "
                        "ldo: {vout_v, vdrop_v, iq_a, rout_ohm}; mosfet: {vth_v, rds_on_ohm}; "
                        "diode: {vf_v, rs_ohm}."
                    ),
                    "additionalProperties": {"type": "number"},
                },
                "project_dir": {
                    "type": "string",
                    "description": "Optional project directory whose `.qpd_models/` registry will be updated.",
                },
            },
            "required": ["kind", "part_name", "params"],
        },
        func=mcp_server.synthesize_spice_model,
    ),
    ToolSpec(
        name="diff_projects_tool",
        description=(
            "Compare two JLCEDA Pro project revisions (before vs after ECO) to compute exact "
            "component/net/PCB diffs and real ngspice Before->After regression deltas (risks, "
            "PDN impedance, loop phase margin, key DC/AC metrics), optionally writing offline "
            "Chinese HTML+SVG and JSON reports."
        ),
        parameters={
            "type": "object",
            "properties": {
                "before_path": {
                    "type": "string",
                    "description": "Path to the baseline (before) .eprj3/.epro2/.esch2 project or directory.",
                },
                "after_path": {
                    "type": "string",
                    "description": "Path to the revised (after) .eprj3/.epro2/.esch2 project or directory.",
                },
                "run_sim": {
                    "type": "boolean",
                    "description": "Whether to run real ngspice audit/PDN/stability regression on both revisions (default true).",
                },
                "html_out": {
                    "type": "string",
                    "description": "Optional output path for the offline Chinese HTML+SVG project diff report.",
                },
                "json_out": {
                    "type": "string",
                    "description": "Optional output path for the structured JSON project diff report.",
                },
            },
            "required": ["before_path", "after_path"],
        },
        func=mcp_server.diff_projects_tool,
    ),
    ToolSpec(
        name="simulate_mcu_pin_interface",
        description=(
            "Run real ngspice-47 MCU pin-level electrical boundary simulation: "
            "mode='adc' checks ESD clamp diode injection current and SAR ADC sampling-capacitor "
            "settling error; mode='gpio' checks push-pull GPIO high-level droop, peak IO current, "
            "and 10%-90% rise time; mode='backpower' checks dual-rail power-on sequencing and "
            "parasitic VDD ghost voltage from IO ESD back-powering."
        ),
        parameters={
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["adc", "gpio", "backpower"],
                    "description": "Simulation mode: 'adc', 'gpio', or 'backpower' (power-on sequencing & IO back-powering). Default 'adc'.",
                },
                "mcu_model": {
                    "type": "string",
                    "description": "MCU/SoC part number used to infer VDD/ESD/GPIO/ADC profile (e.g. 'STM32F103', 'ESP32', 'ATmega328P'). Default 'STM32F103'.",
                },
                "v_source_v": {
                    "type": "number",
                    "description": "Analog source open-circuit voltage in Volts for mode='adc' (default 3.3).",
                },
                "r_source_ohm": {
                    "type": "number",
                    "description": "Analog source output impedance in Ohms for mode='adc' (default 1000.0).",
                },
                "c_ext_pf": {
                    "type": "number",
                    "description": "Optional external filter capacitance at ADC pin in pF for mode='adc' (default 0.0).",
                },
                "r_load_ohm": {
                    "type": "number",
                    "description": "Resistive load on GPIO pin in Ohms for mode='gpio' (default 1000.0).",
                },
                "c_load_pf": {
                    "type": "number",
                    "description": "Capacitive load on GPIO pin in pF for mode='gpio' (default 100.0).",
                },
                "freq_hz": {
                    "type": "number",
                    "description": "GPIO switching frequency in Hz for mode='gpio' (default 20000.0).",
                },
                "t_ext_on_ms": {
                    "type": "number",
                    "description": "External peripheral power-on time in ms for mode='backpower' (default 0.5).",
                },
                "t_mcu_on_ms": {
                    "type": "number",
                    "description": "MCU VDD power-on time in ms for mode='backpower' (default 4.0).",
                },
            },
            "required": [],
        },
        func=mcp_server.simulate_mcu_pin_interface,
    ),
    ToolSpec(
        name="simulate_mcu_closed_loop",
        description=(
            "Run real ngspice-47 MCU digital closed-loop control simulation "
            "(digital PID with 1-cycle delay/PWM quantization/anti-windup, hysteretic, "
            "soft-start, or STM32G4 FOC current loop), optionally auto-extracting real "
            "Buck/FOC power-stage parameters from a JLCEDA project, running open-loop AC "
            "Bode PM/GM stability analysis, auto-tuning PID gains, and exporting a C99 header."
        ),
        parameters={
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["pid", "hysteretic", "soft_start", "foc_current"],
                    "description": "MCU control law mode (default 'pid').",
                },
                "project_path": {
                    "type": "string",
                    "description": "Optional JLCEDA .epro2/.eprj3/.esch2 project path to auto-extract Buck LC or FOC shunt/CSA parameters.",
                },
                "v_in_v": {
                    "type": "number",
                    "description": "Input/bus supply voltage in Volts (default 12.0 for Buck, 24.0 for FOC, or auto-extracted from project_path).",
                },
                "v_target_v": {
                    "type": "number",
                    "description": "Desired regulated Buck output voltage in Volts, 0 < v_target_v < v_in_v (default 5.0 or auto-extracted).",
                },
                "kp": {
                    "type": "number",
                    "description": "PID proportional gain for mode='pid' (default 0.025).",
                },
                "ki": {
                    "type": "number",
                    "description": "PID integral gain for mode='pid' (default 180.0).",
                },
                "kd": {
                    "type": "number",
                    "description": "PID derivative gain for mode='pid' (default 0.0000025).",
                },
                "hyst_v": {
                    "type": "number",
                    "description": "Hysteresis window in Volts for mode='hysteretic' (default 0.08).",
                },
                "soft_start_ms": {
                    "type": "number",
                    "description": "Reference/duty soft-start ramp time in ms (default 1.0).",
                },
                "load_step_a": {
                    "type": "number",
                    "description": "Optional dynamic load current step in Amperes (default 0.0).",
                },
                "load_step_ms": {
                    "type": "number",
                    "description": "Time in ms when the load step is applied (default 4.0).",
                },
                "t_stop_ms": {
                    "type": "number",
                    "description": "Total transient simulation duration in ms (default 8.0).",
                },
                "f_ctrl_hz": {
                    "type": "number",
                    "description": "Digital control loop update rate in Hz (default 50000.0 across all modes).",
                },
                "pwm_bits": {
                    "type": "integer",
                    "description": "MCU PWM timer resolution in bits (default 12).",
                },
                "anti_windup": {
                    "type": "boolean",
                    "description": "Enable conditional integrator anti-windup clamping (default true).",
                },
                "auto_tune": {
                    "type": "boolean",
                    "description": "Auto-tune digital PID gains via real ngspice grid search + Bode verification (default false).",
                },
                "run_bode": {
                    "type": "boolean",
                    "description": "Run real ngspice .ac open-loop Bode sweep for PM/GM/crossover_hz (default false).",
                },
                "export_header_path": {
                    "type": "string",
                    "description": "Optional output path for the generated C99 firmware header (pid_cfg.h or foc_pi_cfg.h).",
                },
                "i_target_a": {
                    "type": "number",
                    "description": "Target phase current step in Amperes for mode='foc_current' (default 20.0).",
                },
                "r_shunt_ohm": {
                    "type": "number",
                    "description": "Current-sense shunt resistance in Ohms for mode='foc_current' (default 0.005 or auto-extracted).",
                },
                "csa_gain": {
                    "type": "number",
                    "description": "Current-sense amplifier gain for mode='foc_current' (default 20.0 or auto-extracted).",
                },
                "v_ref_v": {
                    "type": "number",
                    "description": "Mid-rail CSA bias voltage in Volts for mode='foc_current' (e.g. 1.65 for bidirectional FOC; auto-extracted from VREF net when project_path is provided, else 0.0).",
                },
            },
            "required": [],
        },
        func=mcp_server.simulate_mcu_closed_loop,
    ),
)

TOOL_DISPATCH: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


def get_openai_tools() -> list[dict[str, Any]]:
    """Return all 19 QingPingDiao tools formatted for OpenAI-compatible chat completions."""
    return [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
            },
        }
        for spec in TOOL_SPECS
    ]


def get_anthropic_tools() -> list[dict[str, Any]]:
    """Return all 19 QingPingDiao tools formatted for Anthropic Messages API."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.parameters,
        }
        for spec in TOOL_SPECS
    ]


def _sanitize_number(value: float) -> float | None:
    """Convert non-finite floats (NaN/Inf) to None for strict JSON serialization."""
    if not math.isfinite(value):
        return None
    return value


def _summarize_list(
    items: list[Any],
    *,
    max_items: int = 8,
    aggressive: bool = False,
) -> Any:
    """Compact long lists, especially numeric waveform arrays, while preserving bounds."""
    n = len(items)
    if n <= max_items:
        return [_compact_value(item, key_hint="", aggressive=aggressive) for item in items]

    # Check if this is a numeric array (e.g. waveform vector or frequency axis)
    sample = items[: min(n, 20)]
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in sample):
        finite = [float(x) for x in items if isinstance(x, (int, float)) and math.isfinite(x)]
        summary: dict[str, Any] = {
            "_truncated_waveform": True,
            "count": n,
            "head": [_sanitize_number(float(x)) for x in items[:3]],
            "tail": [_sanitize_number(float(x)) for x in items[-2:]],
        }
        if finite:
            summary["min"] = min(finite)
            summary["max"] = max(finite)
        return summary

    head = [_compact_value(item, key_hint="", aggressive=aggressive) for item in items[:max_items]]
    head.append(f"... ({n - max_items} more items truncated)")
    return head


def _compact_value(
    value: Any,
    *,
    key_hint: str = "",
    aggressive: bool = False,
) -> Any:
    """Recursively compact a tool result dict to keep LLM context bounded."""
    if isinstance(value, float):
        return _sanitize_number(value)
    if isinstance(value, (str, int, bool)) or value is None:
        if isinstance(value, str):
            limit = _LONG_TEXT_LIMITS.get(key_hint, 1200 if not aggressive else 300)
            if len(value) > limit:
                return f"{value[:limit]}... [truncated {len(value) - limit} chars]"
        return value

    if isinstance(value, list):
        max_items = 4 if aggressive else 10
        if key_hint in _WAVEFORM_LIST_KEYS:
            max_items = 4
        return _summarize_list(value, max_items=max_items, aggressive=aggressive)

    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if aggressive and (key_str in _WAVEFORM_LIST_KEYS or key_str == "capacitors"):
                if isinstance(v, list):
                    compacted[key_str] = f"<omitted {len(v)} items>"
                elif isinstance(v, dict):
                    compacted[key_str] = f"<omitted {len(v)} waveform series>"
                else:
                    compacted[key_str] = "<omitted>"
                continue
            if aggressive and key_str in (
                "raw_stdout",
                "netlist",
                "svg_chart",
                "svg_overlay_chart",
                "svg_bode",
                "svg_topology",
            ):
                if isinstance(v, str) and v:
                    compacted[key_str] = f"<omitted {len(v)} chars>"
                continue
            compacted[key_str] = _compact_value(v, key_hint=key_str, aggressive=aggressive)
        return compacted

    return str(value)


def truncate_tool_result(result: dict[str, Any], max_chars: int = 6000) -> str:
    """Serialize a tool result dict to context-safe JSON within ``max_chars``.

    Long waveform arrays and raw ngspice logs are compacted first so structured
    metrics, topology findings, sensitivity rankings, and ECO reports remain intact.
    """
    compacted = _compact_value(result, aggressive=False)
    serialized = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) <= max_chars:
        return serialized

    # Second pass: aggressively strip bulky waveform/log fields while keeping findings/metrics/eco.
    aggressive = _compact_value(result, aggressive=True)
    serialized = json.dumps(aggressive, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) <= max_chars:
        return serialized

    # Third pass: keep priority keys only.
    if isinstance(aggressive, dict):
        priority_only = {k: v for k, v in aggressive.items() if k in _PRIORITY_KEYS}
        if priority_only:
            priority_only["_truncated"] = True
            serialized = json.dumps(priority_only, ensure_ascii=False, separators=(",", ":"))
            if len(serialized) <= max_chars:
                return serialized

    # Final hard guard so caller never overflows context window while staying valid JSON.
    overhead = 64
    preview_budget = max(0, max_chars - overhead)
    while True:
        wrapper = {
            "_truncated": True,
            "preview": serialized[:preview_budget],
        }
        encoded = json.dumps(wrapper, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) <= max_chars or preview_budget == 0:
            return encoded
        excess = len(encoded) - max_chars
        preview_budget = max(0, preview_budget - max(excess, 32))


def execute_tool(
    name: str,
    arguments: dict[str, Any] | None,
    max_chars: int = 6000,
) -> tuple[dict[str, Any], str]:
    """Execute a registered QingPingDiao tool and return ``(raw_dict, truncated_json)``."""
    spec = TOOL_DISPATCH.get(name)
    if spec is None:
        err = {
            "ok": False,
            "error": f"Unknown tool '{name}'. Available tools: {sorted(TOOL_DISPATCH.keys())}",
        }
        return err, truncate_tool_result(err, max_chars=max_chars)

    if arguments is None:
        kwargs: dict[str, Any] = {}
    elif isinstance(arguments, dict):
        kwargs = arguments
    else:
        err = {
            "ok": False,
            "error": f"Tool '{name}' arguments must be a JSON object, got {type(arguments).__name__}.",
        }
        return err, truncate_tool_result(err, max_chars=max_chars)

    try:
        raw = spec.func(**kwargs)
        if not isinstance(raw, dict):
            raw = {"ok": True, "result": raw}
    except Exception as exc:  # noqa: BLE001
        raw = {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
        }

    return raw, truncate_tool_result(raw, max_chars=max_chars)
