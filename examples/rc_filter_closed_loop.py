"""Portable end-to-end closed-loop demo using the `qingpingdiao` package APIs.

Workflow (executed inside an isolated temporary sandbox copy):
1. Copy `benchmarks/case2_opamp_filter/` into a `tempfile.TemporaryDirectory` sandbox.
2. Inspect `.eprj3`/`.esch2` schematic offline (`parse_eprj3_project`).
3. Resolve SPICE models (`resolve_models`) and run initial AC simulation (`NgspiceRunner`).
4. Run 2-stage coupled E24 parameter optimization (`optimize_parameters`) for R1 + R2.
5. Write tuned values back to `.esch2` (`apply_parameter_updates`, with `.bak` backup).
6. Re-parse the modified `.eprj3` from disk and re-simulate to verify PASS.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from qingpingdiao.analysis import MetricTarget, evaluate_targets, optimize_parameters
from qingpingdiao.eda import apply_parameter_updates, parse_eprj3_project
from qingpingdiao.spice import (
    NgspiceRunner,
    SimulationRequest,
    StimulusSpec,
    resolve_models,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_CASE_DIR = REPO_ROOT / "benchmarks" / "case2_opamp_filter"
EPRJ3_FILENAME = "case2_opamp_filter.eprj3"


def main() -> int:
    if not (SOURCE_CASE_DIR / EPRJ3_FILENAME).is_file():
        raise FileNotFoundError(f"Benchmark project not found: {SOURCE_CASE_DIR / EPRJ3_FILENAME}")

    with tempfile.TemporaryDirectory(prefix="qpd_closed_loop_") as tmp_dir:
        sandbox_dir = Path(tmp_dir) / "case2_opamp_filter"
        shutil.copytree(SOURCE_CASE_DIR, sandbox_dir)
        project_path = sandbox_dir / EPRJ3_FILENAME

        print(f"=== Step 1: Inspect .eprj3 in sandbox ({project_path.name}) ===")
        schematic = parse_eprj3_project(project_path)
        print(
            f"  Project: {schematic.project_name} | "
            f"Components: {len(schematic.components)} | Nets: {len(schematic.nets)}"
        )
        for comp in schematic.components:
            pins = [(p.pin_number, p.net_name) for p in comp.pins]
            print(f"  - {comp.designator} = {comp.value} ({comp.footprint or '-'}) | pins: {pins}")

        print("\n=== Step 2: Resolve SPICE models & run baseline AC simulation ===")
        resolved = resolve_models(schematic)
        request = SimulationRequest(
            sim_type="ac",
            stimuli=[
                StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0}),
                StimulusSpec(
                    name="VIN",
                    node_pos="VIN",
                    node_neg="0",
                    kind="ac",
                    params={"dc": 1.5, "mag": 1.0},
                ),
            ],
            probe_nodes=["VIN", "VOUT"],
            ac_points_per_dec=50,
        )
        targets = [
            MetricTarget(
                name="cutoff_hz",
                node="VOUT",
                target_value=1000.0,
                unit="Hz",
                tolerance_pct=5.0,
            ),
            MetricTarget(
                name="peaking_db",
                node="VOUT",
                target_value=0.0,
                unit="dB",
                max_value=0.5,
            ),
        ]

        runner = NgspiceRunner()
        before_sim = runner.run_schematic(schematic, resolved, request)
        if not before_sim.ok:
            raise RuntimeError(f"Baseline simulation failed: {before_sim.error}")

        before_evals = evaluate_targets(before_sim, targets)
        for ev in before_evals:
            status = "PASS" if ev.passed else "FAIL"
            print(f"  Baseline {ev.name}: {ev.measured:.2f} {ev.unit} -> {status}")

        print("\n=== Step 3: Optimize R1 & R2 to E24 standard values ===")
        # Note: Multiple E24 (R1, R2) pairs satisfy fc=1000Hz±5% and peaking<=0.5dB;
        # the optimizer's log-space balance regularization prefers moderate resistor ratios
        # (e.g. R1=20k, R2=1.5k -> ratio 13.3:1) over higher-ratio solutions like 20k/510.
        opt_res = optimize_parameters(
            schematic=schematic,
            resolved=resolved,
            request=request,
            targets=targets,
            tunable_designators=["R1", "R2"],
            runner=runner,
            series="E24",
        )
        print(f"  Iterations: {opt_res.iterations} | Tuned E24 values: {opt_res.tuned_values}")
        for ev in opt_res.after_metrics:
            status = "PASS" if ev.passed else "FAIL"
            print(f"  Optimized {ev.name}: {ev.measured:.2f} {ev.unit} -> {status}")

        print("\n=== Step 4: Write ECO back to .esch2 & re-verify from disk ===")
        eco_report = apply_parameter_updates(project_path, opt_res.tuned_values, backup=True)
        for change in eco_report.changes:
            print(
                f"  ECO updated {change.designator}: {change.old_value} -> {change.new_value} "
                f"(file={Path(change.file_path).name})"
            )
        print(f"  Backups created: {[Path(p).name for p in eco_report.backup_paths]}")

        reloaded = parse_eprj3_project(project_path)
        for des, expected_val in opt_res.tuned_values.items():
            comp = reloaded.get_component(des)
            actual_val = comp.value if comp else None
            print(f"  Reloaded {des} = {actual_val}")
            if actual_val != expected_val:
                raise AssertionError(f"Write-back mismatch for {des}: {actual_val!r} != {expected_val!r}")

        after_sim = runner.run_schematic(reloaded, resolve_models(reloaded), request)
        if not after_sim.ok:
            raise RuntimeError(f"Post-ECO verification simulation failed: {after_sim.error}")

        after_evals = evaluate_targets(after_sim, targets)
        all_passed = True
        for ev in after_evals:
            status = "PASS" if ev.passed else "FAIL"
            print(f"  Verified {ev.name}: {ev.measured:.2f} {ev.unit} -> {status}")
            if not ev.passed:
                all_passed = False

        if not all_passed:
            print("\nClosed-loop verification FAILED.")
            return 1

        print("\nClosed-loop verification PASSED.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
