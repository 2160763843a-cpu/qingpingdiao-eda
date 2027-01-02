"""Command-line interface (`qpd`) package for QingPingDiao."""
from __future__ import annotations

import contextlib
import sys

import typer

from qingpingdiao.cli.analysis_cmds import (
    audit_cmd,
    diff_cmd,
    fw_cal_cmd,
    stability_cmd,
)
from qingpingdiao.cli.common import (
    _load_dotenv_if_present,
    _load_schematic_with_subcircuit,
    _parse_csv_options,
    _parse_eco_options,
    _probe_version,
    _resolve_cli_registry_dir,
    console,
)
from qingpingdiao.cli.core_cmds import (
    doctor,
    export_cir,
    inspect,
    setup_ngspice,
    sim,
    version,
)
from qingpingdiao.cli.demo_cmd import demo_cmd
from qingpingdiao.cli.ext_and_model_cmds import (
    model_import_cmd,
    model_synth_cmd,
    serve_ext_cmd,
)
from qingpingdiao.cli.mcu_cmds import (
    mcu_control_cmd,
    mcu_pin_cmd,
)
from qingpingdiao.cli.multidomain_cmds import (
    multidomain_cmd,
    post_layout_cmd,
)
from qingpingdiao.cli.workflow_cmds import (
    bench,
    run,
    tune,
)
from qingpingdiao.eda import (
    EdaCliClient,
    detect_eda_cli,
    parse_eprj3_project,
    parse_esch2_sheet,
)
from qingpingdiao.spice import NgspiceRunner

app = typer.Typer(
    name="qpd",
    help="清平调 (QingPingDiao) — 面向嘉立创EDA专业版的 AI 电路仿真与参数/拓扑自动调优 Agent",
    no_args_is_help=True,
)

app.command()(version)
app.command()(doctor)
app.command()(inspect)
app.command(name="setup-ngspice")(setup_ngspice)
app.command()(sim)
app.command(name="export-cir")(export_cir)
app.command()(tune)
app.command()(run)
app.command()(bench)
app.command(name="post-layout")(post_layout_cmd)
app.command(name="audit")(audit_cmd)
app.command(name="multidomain")(multidomain_cmd)
app.command(name="fw-cal")(fw_cal_cmd)
app.command(name="stability")(stability_cmd)
app.command(name="model-import")(model_import_cmd)
app.command(name="model-synth")(model_synth_cmd)
app.command(name="diff")(diff_cmd)
app.command(name="serve-ext")(serve_ext_cmd)
app.command(name="demo")(demo_cmd)
app.command(name="mcu-pin")(mcu_pin_cmd)
app.command(name="mcu-control")(mcu_control_cmd)


def main() -> None:
    """CLI entry point configured in pyproject.toml (`qingpingdiao.cli:main`)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(OSError, ValueError):
                stream.reconfigure(encoding="utf-8", errors="replace")
    app()


__all__ = [
    "EdaCliClient",
    "NgspiceRunner",
    "_load_dotenv_if_present",
    "_load_schematic_with_subcircuit",
    "_parse_csv_options",
    "_parse_eco_options",
    "_probe_version",
    "_resolve_cli_registry_dir",
    "app",
    "audit_cmd",
    "bench",
    "console",
    "demo_cmd",
    "detect_eda_cli",
    "diff_cmd",
    "doctor",
    "export_cir",
    "fw_cal_cmd",
    "inspect",
    "main",
    "mcu_control_cmd",
    "mcu_pin_cmd",
    "model_import_cmd",
    "model_synth_cmd",
    "multidomain_cmd",
    "parse_eprj3_project",
    "parse_esch2_sheet",
    "post_layout_cmd",
    "run",
    "serve_ext_cmd",
    "setup_ngspice",
    "sim",
    "stability_cmd",
    "tune",
    "version",
]
