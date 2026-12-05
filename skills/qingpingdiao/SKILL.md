---
name: qingpingdiao
description: >-
  清平调 (QingPingDiao) — AI circuit simulation, worst-case corner hunting,
  root-cause diagnosis, and E24/E96 + SOA + topology auto-tuning agent for
  JLCEDA Pro / EasyEDA Pro (.eprj3) schematics via built-in ngspice and CLI.
---

# 清平调 · QingPingDiao Agent Skill

Use this skill when the user wants to simulate, diagnose, stress-test, or
automatically optimize an EasyEDA Pro / JLCEDA Pro (`.eprj3`) schematic.

## Standard Closed-Loop Workflow

1. **Check environment**: Call `check_environment` to verify local `ngspice` and optional `lceda-pro` CLI status.
2. **Inspect schematic**: Call `inspect_eprj3` to extract netlist, components, footprints, values, and static wiring faults.
3. **Resolve SPICE models**: Call `resolve_spice_models` to map components to Tier-1 models or Tier-2 behavioral macro-models (always surface confidence tags).
4. **Simulate & hunt corners**: Call `run_circuit_simulation` (tran / ac / temp / Monte Carlo / PWM mixed-signal) with automatic convergence self-healing.
5. **Diagnose root cause**: Call `diagnose_root_cause` to locate culprit components/nets via sensitivity ranking, check SOA derating, and flag topology defects.
6. **Optimize & patch**: Call `optimize_circuit` to snap tuned values to E24/E96 standard parts, enforce SOA derating, and derive embedded firmware parameters if applicable.
7. **Write back & re-verify**: Call `apply_eco_and_verify` for surgical parameter ECO updates, or `apply_topology_patch_and_verify` for real schematic-level topology write-back (inserting decoupling capacitors, RC snubbers, bias dividers, or series damping resistors directly into `.esch2` with automatic fatal-defect refusal), then re-parse and re-simulate from disk to confirm all target metrics pass.
8. **Deliver report**: Call `generate_diagnostic_report` to emit the offline interactive HTML diagnostic report, ECO diff, and reproducible SPICE deck.
