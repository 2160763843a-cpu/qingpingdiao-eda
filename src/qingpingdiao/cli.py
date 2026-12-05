"""Command-line interface (`qpd`) for QingPingDiao."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.config import load_config
from qingpingdiao.eda import parse_eprj3_project, parse_esch2_sheet

app = typer.Typer(
    name="qpd",
    help="清平调 (QingPingDiao) — 面向嘉立创EDA专业版的 AI 电路仿真与参数/拓扑自动调优 Agent",
    no_args_is_help=True,
)
console = Console()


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


@app.command()
def version() -> None:
    """显示清平调版本号。"""
    console.print(f"[bold cyan]清平调 · QingPingDiao[/bold cyan] v{__version__}")


@app.command()
def doctor() -> None:
    """检测本地 JLCEDA Pro CLI 与 ngspice 仿真引擎状态。"""
    cfg = load_config()
    table = Table(title="清平调 (QingPingDiao) 环境自检")
    table.add_column("组件", style="cyan", no_wrap=True)
    table.add_column("状态", style="bold")
    table.add_column("路径 / 版本")

    if cfg.lceda_cli_path:
        ver = _probe_version(str(cfg.lceda_cli_path), ["--help"]) or "已找到"
        table.add_row("JLCEDA Pro CLI", "[green]READY[/green]", f"{cfg.lceda_cli_path.as_posix()} ({ver})")
    else:
        table.add_row("JLCEDA Pro CLI", "[yellow]NOT FOUND[/yellow]", "离线 .eprj3 模式仍可用；安装 v4.1.118+ 可开启在线桥接")

    if cfg.ngspice_path:
        ver = _probe_version(str(cfg.ngspice_path), ["--version"]) or "已找到"
        table.add_row("ngspice 仿真内核", "[green]READY[/green]", f"{cfg.ngspice_path.as_posix()} ({ver})")
    else:
        table.add_row("ngspice 仿真内核", "[red]MISSING[/red]", "请配置 NGSPICE_PATH 或运行后续 `qpd setup-ngspice`")

    console.print(table)


@app.command()
def inspect(
    path: Annotated[Path, typer.Argument(help="工程目录、.eprj3 或 .esch2 文件路径")],
) -> None:
    """离线解析 .eprj3 / .esch2 原理图并输出器件、网络与静态规则检查摘要。"""
    if not path.exists():
        console.print(f"[red]路径不存在:[/red] {path.as_posix()}")
        raise typer.Exit(code=1)

    try:
        model = (
            parse_esch2_sheet(path)
            if path.is_file() and path.suffix.lower() == ".esch2"
            else parse_eprj3_project(path)
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]解析失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    comp_table = Table(title=f"器件列表 ({len(model.components)}) — {model.project_name or path.name}")
    comp_table.add_column("位号", style="cyan", no_wrap=True)
    comp_table.add_column("值 / 型号", style="green")
    comp_table.add_column("封装")
    comp_table.add_column("引脚连接")
    for comp in model.components:
        pins_str = ", ".join(f"{p.pin_number}:{p.net_name}" for p in comp.pins) or "-"
        comp_table.add_row(comp.designator, comp.value or "-", comp.footprint or "-", pins_str)
    console.print(comp_table)

    net_table = Table(title=f"电气网络 ({len(model.nets)})")
    net_table.add_column("网络名", style="cyan", no_wrap=True)
    net_table.add_column("SPICE 节点", style="magenta", no_wrap=True)
    net_table.add_column("成员")
    for net in model.nets.values():
        net_table.add_row(net.name, net.spice_node, ", ".join(net.members) or "-")
    console.print(net_table)

    issue_table = Table(title=f"静态规则检查 ({len(model.issues)})")
    issue_table.add_column("级别", style="bold", no_wrap=True)
    issue_table.add_column("代码", style="yellow", no_wrap=True)
    issue_table.add_column("详情")
    if model.issues:
        for issue in model.issues:
            color = {"error": "red", "warning": "yellow", "info": "blue"}.get(issue.severity, "white")
            issue_table.add_row(f"[{color}]{issue.severity.upper()}[/{color}]", issue.code, issue.message)
    else:
        issue_table.add_row("[green]OK[/green]", "-", "未发现静态电气异常")
    console.print(issue_table)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
