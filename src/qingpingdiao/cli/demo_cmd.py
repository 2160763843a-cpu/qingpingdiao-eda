"""Zero-clone interactive demo command (`qpd demo`) for 3-minute end-to-end verification."""
from __future__ import annotations

import os
import shutil
import webbrowser
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer
from rich.panel import Panel
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.cli.common import console
from qingpingdiao.cli.ext_and_model_cmds import _ensure_ngspice_for_bridge
from qingpingdiao.demo_assets import materialize_demo_epro2


def _default_demo_dir() -> Path:
    env_dir = os.environ.get("QPD_DEMO_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".qingpingdiao" / "demo_run"


def demo_cmd(
    out_dir: Annotated[
        Path | None,
        typer.Option(
            "--out-dir",
            "-o",
            help="演示沙箱与中文 HTML 报告输出目录（默认 ~/.qingpingdiao/demo_run）",
        ),
    ] = None,
    open_browser: Annotated[
        bool,
        typer.Option(
            "--open/--no-open",
            help="完成后自动在浏览器打开中文全板体检与交互式 SVG 报告（默认开启）",
        ),
    ] = True,
    auto_setup_ngspice: Annotated[
        bool,
        typer.Option(
            "--auto-setup-ngspice/--no-auto-setup-ngspice",
            help="若本机未检测到 ngspice，Windows 自动下载配置内置 ngspice-47（默认开启）",
        ),
    ] = True,
) -> None:
    """免克隆 1 行体验：内置故障 `.epro2` 全板体检 → 真实 ngspice 调优 → 原子回写 → 改版对比闭环。"""
    from qingpingdiao.analysis.board_audit import audit_board_project
    from qingpingdiao.analysis.optimizer import optimize_parameters
    from qingpingdiao.analysis.project_diff import diff_projects
    from qingpingdiao.analysis.schemas import MetricEvaluation, MetricTarget
    from qingpingdiao.eda.eprj3_writer import apply_parameter_updates
    from qingpingdiao.eda.epro2_parser import parse_epro2_project
    from qingpingdiao.spice.models import resolve_models
    from qingpingdiao.spice.runner import NgspiceRunner
    from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec

    ng_info = _ensure_ngspice_for_bridge(auto_setup=auto_setup_ngspice, context="演示流程")
    if not ng_info.ready or ng_info.executable is None:
        console.print(
            "[red]无法运行真实 SPICE 演示：未检测到本地 ngspice 仿真内核。[/red]\n"
            "请先执行 `qpd setup-ngspice`（Linux/macOS 请安装系统包 `ngspice`）或配置 `NGSPICE_PATH`。"
        )
        raise typer.Exit(code=1)

    work_dir = out_dir if out_dir is not None else _default_demo_dir()
    work_dir.mkdir(parents=True, exist_ok=True)

    before_epro2 = materialize_demo_epro2(work_dir, filename="sallen_key_before.epro2")
    after_epro2 = work_dir / "sallen_key_after.epro2"
    shutil.copy2(before_epro2, after_epro2)

    audit_html = work_dir / "01_audit_report.html"
    diff_html = work_dir / "02_eco_diff_report.html"

    console.print(
        Panel(
            f"[bold cyan]清平调 · 3 分钟零克隆端到端闭环体验[/bold cyan] v{__version__}\n"
            f"内置样本: [green]sallen_key_demo.epro2[/green]（二阶 Sallen-Key 有源低通滤波器 · 缺去耦电容 + 频响超标）\n"
            f"仿真内核: [green]{ng_info.version or 'ngspice'}[/green] ({ng_info.executable.as_posix()})\n"
            f"输出目录: [cyan]{work_dir.as_posix()}[/cyan]",
            title="[bold green]QingPingDiao Zero-Clone Demo[/bold green]",
            border_style="cyan",
        )
    )

    # Step 1: Zero-config full-board proactive audit on .epro2 (strictly read-only)
    console.print("\n[bold cyan][1/3][/bold cyan] 正在对内置 `.epro2` 工程执行全板主动体检（真实 ngspice + SVG 拓扑 + 拓扑整改指引卡）...")
    audit_report = audit_board_project(
        before_epro2,
        max_modules=4,
        run_eva=True,
        auto_fix=False,
        html_out=audit_html,
    )

    # Step 2: Coupled E24 optimization + atomic .epro2 ECO write-back
    console.print("[bold cyan][2/3][/bold cyan] 正在执行两阶段 E24 耦合调优（目标 fc = 1000 Hz ±5%, peaking ≤ 0.5 dB）并原子写回 `.epro2`...")
    model, _ = parse_epro2_project(before_epro2)
    resolved = resolve_models(model)
    runner = NgspiceRunner()
    ac_req = SimulationRequest(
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
        MetricTarget(name="cutoff_hz", node="VOUT", target_value=1000.0, unit="Hz", tolerance_pct=5.0),
        MetricTarget(
            name="peaking_db",
            node="VOUT",
            target_value=0.0,
            unit="dB",
            max_value=0.5,
        ),
    ]
    opt = optimize_parameters(
        model,
        resolved,
        ac_req,
        targets,
        tunable_designators=["R1", "R2"],
        runner=runner,
        series="E24",
    )
    if not opt.tuned_values:
        console.print("[red]演示调优未找到有效参数解。[/red]")
        raise typer.Exit(code=1)

    eco_res = apply_parameter_updates(after_epro2, opt.tuned_values, backup=True)
    if not eco_res.success:
        console.print(f"[red]`.epro2` 原子 ECO 写回失败:[/red] 未匹配位号 {eco_res.not_found}")
        raise typer.Exit(code=1)

    # Step 3: Full-dimensional Before vs. After diff report
    console.print("[bold cyan][3/3][/bold cyan] 正在生成改版前后全维度对比报告（器件参数 + 真实 ngspice 回归）...")
    diff_report = diff_projects(
        before_epro2,
        after_epro2,
        run_sim=True,
        html_out=diff_html,
    )

    # Present crisp summary table
    def _fmt_ev(metrics: Sequence[MetricEvaluation], name: str, unit: str) -> str:
        ev = next((m for m in metrics if m.name == name), None)
        if ev is None:
            return "-"
        status_str = "PASS" if ev.passed else "FAIL"
        return f"{ev.measured:.2f} {unit} ({status_str})"

    tbl = Table(title="清平调端到端实测闭环结果（100% 真实 ngspice-47）")
    tbl.add_column("阶段 / 指标", style="cyan", no_wrap=True)
    tbl.add_column("调优前 (Baseline)", style="yellow")
    tbl.add_column("调优后 (Verified ECO)", style="green")
    tbl.add_row(
        "截止频率 fc (目标 1000Hz ±5%)",
        _fmt_ev(opt.before_metrics, "cutoff_hz", "Hz"),
        _fmt_ev(opt.after_metrics, "cutoff_hz", "Hz"),
    )
    tbl.add_row(
        "通带增益尖峰 (目标 ≤0.5 dB)",
        _fmt_ev(opt.before_metrics, "peaking_db", "dB"),
        _fmt_ev(opt.after_metrics, "peaking_db", "dB"),
    )
    tbl.add_row(
        "E24 参数原子写回 (.epro2)",
        "R1=10k, R2=10k",
        ", ".join(f"{k}={v}" for k, v in sorted(opt.tuned_values.items())),
    )
    tbl.add_row(
        ".epro2 拓扑整改指引卡",
        f"检出 {len(audit_report.topology_guidance)} 项画布加件指引（如 VCC 100nF 去耦）",
        "已写入中文 HTML 报告（含立创基础库推荐料号）",
    )
    tbl.add_row(
        "改版对比回归 (qpd diff)",
        f"变更器件 {len(diff_report.modified_components)} 颗",
        f"仿真对比项 {len(diff_report.sim_deltas)} 项",
    )
    console.print(tbl)

    console.print(
        f"\n[green]报告已生成（100% 离线零 CDN）:[/green]\n"
        f"  1) 全板主动体检 + SVG 拓扑 + `.epro2` 整改指引卡: [bold]{audit_html.as_posix()}[/bold]\n"
        f"  2) 改版前后全维度对比报告: [bold]{diff_html.as_posix()}[/bold]"
    )

    if open_browser:
        for html_target in (audit_html, diff_html):
            try:
                webbrowser.open_new_tab(html_target.resolve().as_uri())
            except OSError:
                pass
