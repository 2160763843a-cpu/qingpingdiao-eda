---
name: qingpingdiao
description: >-
  清平调 (QingPingDiao) — AI-driven native SPICE simulation, zero-config full-board
  proactive audit, worst-case EVA corner hunting, root-cause SVG topology diagnosis,
  and E24/E96 + SOA + atomic ECO auto-tuning agent for JLCEDA Pro / EasyEDA Pro
  (.epro2 / .epru / .eprj3 / .esch2 / .epcb2) projects via built-in ngspice.
  Use whenever the user asks to inspect, audit, simulate, debug, stress-test, or
  tune a JLCEDA Pro / EasyEDA Pro schematic or PCB board in Claude Code, Cursor,
  Codex, OpenCode, or Antigravity.
---

# 清平调 · QingPingDiao Agent Skill (`v1.2.10`)

Use this skill when working with **JLCEDA Pro / EasyEDA Pro** hardware projects (`.epro2`, `.epru`, `.eprj3`, `.esch2`, `.epcb2`, including schematic-only `.epro2` boards without a PCB). All measurements, risk rankings, and waveforms MUST come from real parsed schematics and real `ngspice` simulations — never fabricate, mock, or silently guess unparsed component values.

> **Simulation Cache**: Deterministic disk SPICE caching (`SimulationCache`) is enabled by default (`4x-5x` faster on repeated analyses). Set `QPD_SIM_CACHE=0` to force fresh `ngspice` runs.

## 1. Environment Preflight

Before running simulations or audits, verify local `ngspice` and CLI readiness:

```bash
uv run qpd version
uv run qpd doctor
```

If `ngspice` is missing, provision it automatically:

```bash
uv run qpd setup-ngspice
```

## 2. Workflow Decision Tree

Choose the workflow that matches the user's goal:

### A. Zero-Config Full-Board Proactive Audit (First Step for Any Unfamiliar Board)

Automatically discovers functional analog/power blocks (op-amp stages, LDO/DC-DC rails, voltage dividers, RC filters), runs real `ngspice` DC/AC + SOA + EVA checks, ranks electrical risks (`CRITICAL` / `HIGH` / `MEDIUM` / `WARN` / `PASS`), and generates a self-contained offline HTML report with interactive SVG topology previews. Pass `--bom <bom.csv>` if the schematic is missing component values or LCSC parts. **Strictly read-only by default**:

```bash
uv run qpd audit <project.epro2|.eprj3> --max-modules 6 --html audit_report.html
# Optional offline BOM CSV/TSV enrichment:
uv run qpd audit <project.epro2|.eprj3> --bom bom.csv --html audit_report.html
```

### B. Large-Board (100+ Parts) Subcircuit Extraction, Simulation & Tuning

For mixed-signal boards containing MCUs, SoCs, Flash, or transceivers, isolate the target analog/power subsystem via BFS over non-supply signal nets using `--seed` (designators), `--seed-net` (nets), and `--max-hops` (`inspect` and `sim` also support `--bom <bom.csv>`):

```bash
# Inspect extracted subcircuit (component/net reduction summary)
uv run qpd inspect <project.epro2|.eprj3> --seed U6 --max-hops 3

# Run OP / AC / TRAN simulation on extracted subcircuit
uv run qpd sim <project.epro2|.eprj3> --type ac --seed U6 --max-hops 3

# Root-cause + E24/E96 + SOA parameter optimization + atomic ECO write-back + HTML/SVG report
uv run qpd tune <project.epro2|.eprj3> --seed U6 --max-hops 3 --target-fc 1000 --tunable R1 --series E24 --report tune_report.html
```

### C. Multi-Domain Partitioned Thermal (`Tj`), Multi-Rail PDN `Z(f)`, & Auto Switching-Node EMI FFT

Compute real junction temperatures ($T_j = T_a + P_d \cdot R_{\theta JA}$ at 85°C worst-case ambient; automatically partitions large boards by power rail in parallel when full-board DC OP does not converge, and reports `N/A` if unconverged rather than a fake `PASS`), automatic multi-rail PDN decoupling impedance $Z(f)$ overlay (or single rail via `--rail`), and automatic switching-node NumPy EMI FFT spectrum (`dBµV`) in one self-contained Chinese offline HTML+SVG report (also supports `--bom <bom.csv>`):

```bash
uv run qpd multidomain <project.epro2|.eprj3> --ambient-c 85.0 --target-z 0.5 --html multidomain_report.html
```

### D. AC Loop Stability Analysis (Bode Plot, Phase Margin PM & Gain Margin GM)

Injects a classic SPICE AC loop-breaker (`1GH` DC-short/AC-open + `1TF` DC-open/AC-short) to preserve the exact DC operating point while extracting open-loop Bode plots, crossover frequency $f_c$, Phase Margin (PM), Gain Margin (GM), and Chinese compensation advice:

```bash
uv run qpd stability <project.epro2|.eprj3> --ic U1 --html stability_report.html
```

### E. Tier-0 Persistent SPICE Model Registry (Vendor `.lib`/`.sub` Import & Datasheet Synthesis)

Import vendor `.lib`/`.sub` SPICE models or synthesize ngspice-verified `.subckt` models from datasheet parameters into project-local `.qpd_models/` (resolved as Tier-0 before built-ins):

```bash
uv run qpd model-import --file vendor.lib --part OPA197 --project .
uv run qpd model-synth --kind opamp --part OPA197 --gbw 10Meg --sr 20 --aol-db 120 --project .
```

### F. Full-Dimensional Project Revision Diff (`qpd diff`)

Compare Before vs. After `.epro2`/`.eprj3`/`.esch2` revisions across component parameters, net/topology wiring, PCB deltas, and real `ngspice` simulation/risk/PDN/phase-margin deltas in one offline Chinese HTML+SVG report:

```bash
uv run qpd diff <before.epro2|.eprj3> <after.epro2|.eprj3> --html diff_report.html
```

### G. JLCEDA Pro `.eext` Extension & Local Bridge (`qpd serve-ext`)

Start the loopback-only (`127.0.0.1:49630`) HTTP bridge for the JLCEDA Pro `.eext` extension (`extensions/jlceda-qingpingdiao/`, menu **「清平调」** auto-captures the currently open project via `getProjectFile()` for one-click full-board audit, multi-domain analysis, Bode stability, and schematic-only **「一键应用改参并对比」** with `Ctrl+Z` undo; automatically provisions `ngspice-47` on Windows if missing, and supports optional `--token auto|<secret>` auth):

```bash
uv run qpd serve-ext --host 127.0.0.1 --port 49630
# With optional constant-time access token protection:
uv run qpd serve-ext --token auto
```

### H. Hardware-Firmware Calibration Patch & JLCPCB Basic-Parts BOM ECO CSV

After tuning/ECO parameter changes (e.g., `R65=16k`), automatically generate a ready-to-compile C/C++ calibration header (`board_cal_patch.h` with before/after ADC & gain macros + `static_assert`) and a JLCPCB SMT Basic-Parts BOM ECO CSV (`utf-8-sig`):

```bash
uv run qpd fw-cal <project.epro2|.eprj3> --eco R65=16k --adc-bits 12 --vref 3.3 --out board_cal_patch.h --bom-csv bom_eco.csv
```

### I. Post-Layout PCB Parasitic & Monte Carlo Yield Analysis

Extract lumped RLC parasitics from routed `.epcb2` traces/vias, compare Pre/Post-Layout waveforms, run Monte Carlo yield/Cpk, and match LCSC basic-library BOM parts:

```bash
uv run qpd post-layout <project.eprj3> --mc-runs 25 --out post_layout_report.html
```

### J. Closed-Loop MCP Server Integration (`qpd-mcp`)

Register `qpd-mcp` in Claude Code, Cursor, Codex, OpenCode, or Antigravity (recommended PyPI zero-clone setup):

```json
{
  "mcpServers": {
    "qingpingdiao": {
      "command": "uvx",
      "args": ["--from", "qingpingdiao", "qpd-mcp"]
    }
  }
}
```

Or from a local source checkout:

```json
{
  "mcpServers": {
    "qingpingdiao": {
      "command": "uv",
      "args": ["--directory", "/path/to/qingpingdiao-eda", "run", "qpd-mcp"]
    }
  }
}
```

**17 Standard MCP Tools**:
1. `check_environment` — Verify `ngspice` and optional `lceda-pro` CLI readiness.
2. `audit_board` — Zero-config full-board proactive audit (real `ngspice` + SOA + EVA + HTML/SVG report, optional `bom_csv_path`, read-only by default).
3. `inspect_eprj3` — Parse `.epro2`/`.eprj3` netlist, components, footprints, and static ERC (supports `seed_designators`, `seed_nets`, `max_hops`, `bom_csv_path`).
4. `resolve_spice_models` — 4-tier SPICE model resolution (Tier-0 persistent custom `.qpd_models/`, Tier-1 built-in, Tier-2 behavioral macro with confidence tag, Tier-3 missing alert).
5. `run_circuit_simulation` — Run `.op` / `.ac` / `.tran` / temp sweep / Monte Carlo with multi-stage & adaptive convergence self-healing (supports `seed_designators`, `seed_nets`, `max_hops`).
6. `diagnose_root_cause` — Tornado sensitivity ranking, opposite-sign `EVA_Worst_Low`/`EVA_Worst_High` corners, SOA derating, and static topology defect detection (supports `seed_designators`, `seed_nets`, `max_hops`).
7. `optimize_circuit` — 2-stage coupled LHS + Powell + E12/E24/E96 optimization with SOA derating and optional MCU ADC/C99 co-design.
8. `apply_eco_and_verify` — Atomic parameter ECO write-back (with first-time `.bak` backup) and disk reload re-verification.
9. `apply_topology_patch_and_verify` — Schematic-level topology write-back (`decoupling_cap`, `rc_snubber`, `bias_divider`, `series_damping`) with strict fatal-hazard refusal.
10. `analyze_post_layout_and_yield` — `.epcb2` trace/via lumped RLC back-annotation, Pre/Post-Layout comparison, Monte Carlo Cpk, and LCSC BOM diff.
11. `generate_diagnostic_report` — Emit self-contained offline HTML report with interactive SVG root-cause topology map, waveforms, SOA table, and reproducible `.cir` deck.
12. `analyze_multidomain` — Partitioned real junction thermal ($T_j$), multi-rail PDN impedance $Z(f)$ overlay, and auto switching-node EMI FFT multi-domain analysis with Chinese offline HTML+SVG report (supports `bom_csv_path`).
13. `export_firmware_cal_and_bom` — Generate C/C++ firmware calibration header (`board_cal_patch.h`) and JLCPCB SMT Basic-Parts BOM ECO CSV from hardware ECO updates.
14. `analyze_loop_stability_tool` — Classic `1GH`/`1TF` AC loop-breaking Bode plot, Phase Margin (PM), Gain Margin (GM), and Chinese compensation advice HTML+SVG report.
15. `import_spice_model` — Import vendor `.lib`/`.sub` SPICE models into persistent Tier-0 `.qpd_models/` registry.
16. `synthesize_spice_model` — Deterministically synthesize ngspice-verified `.subckt` models (`opamp`/`ldo`/`mosfet`/`diode`) from datasheet parameters into Tier-0 `.qpd_models/`.
17. `diff_projects_tool` — Full-dimensional Before vs. After project diff (component, net/topology, PCB, and real `ngspice` audit/PDN/PM deltas) with Chinese HTML+SVG report.

## 3. Explicit Engineering Boundaries & Safety Rules

- **`.epro2` / `.epru` V3 Archive Support**: Native parsing (`DEVICE` & `FOOTPRINT` + `PCB PAD_NET` cross-sheet connectivity + schematic-only Y-DOWN coordinate/rotation/mirror parsing), BFS subcircuit extraction, real `ngspice` simulation, **atomic parameter write-back** (preserving unrelated ZIP entries byte-for-byte with first-time `.epro2.bak` or `--out` + round-trip verification), offline HTML + interactive SVG report delivery, and actionable **`.epro2` Topology Guidance Cards** (`topology_guidance` with recommended designators, JLCPCB SMT Basic Parts, target nets, and canvas lookup steps for defects requiring new parts or rewiring).
- **Zero-Clone Demo**: Run `uvx --from qingpingdiao qpd demo` (or `qpd demo --no-open`) to verify the full `.epro2` audit → E24 optimization → atomic ECO write-back → diff closed loop on the bundled `sallen_key_demo.epro2`.
- **No Silent Value Guessing / No Fake PASS**: Unparsed passive R/C/L components are explicitly skipped and reported in `SimulationResult.skipped_unparsed` (never defaulted to `10k`/`100n`/`10u`); unconverged thermal audits report `N/A` rather than `PASS`.
- **Topology Patch Insertion**: Adding new schematic components and wires (e.g., `rc_snubber`, `decoupling_cap`) targets `.eprj3` / `.esch2` projects.
- **Strict Fatal-Hazard Refusal**: Projects with fatal electrical faults such as `POWER_GND_SHORT` or unmarked `FLOATING_PIN` (e.g., `case4_fault_tolerance`) MUST be refused (`safe_to_auto_fix=False`) — never auto-modify disk files on fatal hazards.
- **Model Scope Transparency**: Built-in `LM2596` and `TP4056` are steady-state/averaged behavioral macro-models (for DC loop & PDN drop analysis, not high-frequency switching ripple); `.epcb2` post-layout uses lumped RLC extraction on critical nets (not 3D full-wave EM); unknown SMD footprints report `WARN` rather than `PASS` in SOA checks.
