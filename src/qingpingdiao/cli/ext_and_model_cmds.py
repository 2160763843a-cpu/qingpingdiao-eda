"""SPICE model registry (import/synth) and JLCEDA Pro extension bridge CLI commands."""
from __future__ import annotations

import secrets
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.panel import Panel
from rich.table import Table

from qingpingdiao import __version__
from qingpingdiao.cli.common import _resolve_cli_registry_dir, console
from qingpingdiao.spice.provisioner import NgspiceInfo, find_ngspice, provision_ngspice


def model_import_cmd(
    file: Annotated[
        Path,
        typer.Option("--file", "-f", help="厂商 SPICE 模型文件路径 (.lib / .sub / .mod)"),
    ],
    part: Annotated[
        str,
        typer.Option("--part", "-p", help="器件型号名称（如 OPA2188、TLV9001）"),
    ],
    subckt: Annotated[
        str | None,
        typer.Option("--subckt", help="可选指定库文件内的 .SUBCKT 或 .MODEL 名称"),
    ] = None,
    project: Annotated[
        Path | None,
        typer.Option("--project", help="可选工程目录（将模型写入 <project>/.qpd_models/）"),
    ] = None,
) -> None:
    """导入厂商 .lib/.sub SPICE 模型到 Tier-0 持久化模型库 (.qpd_models/)。"""
    from qingpingdiao.spice.model_registry import (
        get_registry_dir,
        import_vendor_spice_model,
    )

    if not file.is_file():
        console.print(f"[red]SPICE 模型文件不存在:[/red] {file.as_posix()}")
        raise typer.Exit(code=1)

    reg_dir = _resolve_cli_registry_dir(project)
    try:
        entry = import_vendor_spice_model(file, part, registry_dir=reg_dir, subckt_name=subckt)
    except (OSError, ValueError) as exc:
        console.print(f"[red]模型导入失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    resolved_dir = get_registry_dir(reg_dir)
    tbl = Table(title="Tier-0 SPICE 厂商模型导入成功")
    tbl.add_column("字段", style="cyan", no_wrap=True)
    tbl.add_column("取值", style="green")
    tbl.add_row("器件型号", entry.part_name)
    tbl.add_row("规范化键名", entry.canonical_key)
    tbl.add_row("SPICE 模型名", f"{entry.model_name} (前缀 {entry.spice_prefix})")
    tbl.add_row("引脚数 / 顺序", f"{entry.pin_count} ({', '.join(entry.pin_order) or '-'})")
    tbl.add_row("持久化目录", resolved_dir.as_posix())
    tbl.add_row("模型文件", (resolved_dir / entry.file_path).as_posix())
    console.print(tbl)


def model_synth_cmd(
    kind: Annotated[
        str,
        typer.Option("--kind", "-k", help="合成器件类别: opamp / ldo / mosfet / diode"),
    ],
    part: Annotated[
        str,
        typer.Option("--part", "-p", help="器件型号名称（如 TLV9001、ME6211）"),
    ],
    gbw: Annotated[
        str | None,
        typer.Option("--gbw", help="运放增益带宽积 GBW（支持工程后缀，如 10Meg、1M、500k）"),
    ] = None,
    sr: Annotated[
        float | None,
        typer.Option("--sr", help="运放压摆率 Slew Rate (V/µs)"),
    ] = None,
    aol_db: Annotated[
        float | None,
        typer.Option("--aol-db", help="运放直流开环增益 Aol (dB)"),
    ] = None,
    rds_on: Annotated[
        float | None,
        typer.Option("--rds-on", help="MOSFET 导通电阻 Rds(on) (Ω)"),
    ] = None,
    vdrop: Annotated[
        float | None,
        typer.Option("--vdrop", help="LDO 最小压差 Vdrop (V)"),
    ] = None,
    vout: Annotated[
        float | None,
        typer.Option("--vout", help="LDO 标称输出电压 Vout (V)"),
    ] = None,
    vf: Annotated[
        float | None,
        typer.Option("--vf", help="二极管正向压降 Vf (V)"),
    ] = None,
    project: Annotated[
        Path | None,
        typer.Option("--project", help="可选工程目录（将模型写入 <project>/.qpd_models/）"),
    ] = None,
) -> None:
    """根据 Datasheet 关键指标确定性合成 ngspice .subckt 并写入 Tier-0 持久化模型库。"""
    from qingpingdiao.eda.eprj3_parser import parse_engineering_value
    from qingpingdiao.spice.model_registry import (
        SynthKind,
        get_registry_dir,
        synthesize_datasheet_subckt,
    )

    kind_lower = kind.strip().lower()
    if kind_lower not in ("opamp", "ldo", "mosfet", "diode"):
        console.print(f"[red]不支持的合成类别:[/red] {kind} (支持: opamp / ldo / mosfet / diode)")
        raise typer.Exit(code=1)
    typed_kind: SynthKind = kind_lower  # type: ignore[assignment]

    params: dict[str, float] = {}
    if gbw is not None:
        gbw_hz = parse_engineering_value(gbw)
        if gbw_hz is None or gbw_hz <= 0:
            console.print(f"[red]无法解析 --gbw 参数:[/red] {gbw}")
            raise typer.Exit(code=1)
        params["gbw_hz"] = float(gbw_hz)
    if sr is not None:
        params["slew_rate_v_us"] = float(sr)
    if aol_db is not None:
        params["aol_db"] = float(aol_db)
    if rds_on is not None:
        params["rds_on_ohm"] = float(rds_on)
    if vdrop is not None:
        params["vdrop_v"] = float(vdrop)
    if vout is not None:
        params["vout_v"] = float(vout)
    if vf is not None:
        params["vf_v"] = float(vf)

    reg_dir = _resolve_cli_registry_dir(project)
    try:
        entry = synthesize_datasheet_subckt(
            typed_kind,
            part,
            params=params,
            registry_dir=reg_dir,
            verify_with_ngspice=True,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        console.print(f"[red]模型合成失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    resolved_dir = get_registry_dir(reg_dir)
    tbl = Table(title="Tier-0 Datasheet SPICE 模型合成成功")
    tbl.add_column("字段", style="cyan", no_wrap=True)
    tbl.add_column("取值", style="green")
    tbl.add_row("器件型号", entry.part_name)
    tbl.add_row("合成类别", entry.part_type)
    tbl.add_row("SPICE 模型名", entry.model_name)
    tbl.add_row("引脚数 / 顺序", f"{entry.pin_count} ({', '.join(entry.pin_order) or '-'})")
    tbl.add_row("ngspice 冒烟校验", "[green]PASS[/green]" if entry.verified_with_ngspice else "[yellow]SKIPPED[/yellow]")
    tbl.add_row("持久化目录", resolved_dir.as_posix())
    tbl.add_row("模型文件", (resolved_dir / entry.file_path).as_posix())
    console.print(tbl)


def _ensure_ngspice_for_bridge(*, auto_setup: bool, context: str = "桥接服务") -> NgspiceInfo:
    """Verify local ngspice readiness before starting ``qpd serve-ext``.

    On Windows, automatically downloads and provisions built-in ``ngspice-47`` on
    first launch when ``auto_setup=True`` and no working binary is found. Failures
    degrade gracefully to a clear warning so the bridge still starts.
    """
    info = find_ngspice()
    if info.ready and info.executable is not None:
        return info

    if not auto_setup:
        console.print(
            "[yellow]未检测到本地 ngspice 仿真内核（已跳过自动配置）。"
            "请先运行 `qpd setup-ngspice` 或配置 NGSPICE_PATH。[/yellow]"
        )
        return info

    if sys.platform == "win32":
        console.print(
            "[cyan]首次启动未检测到本地 ngspice 仿真内核，正在自动下载并配置内置 ngspice-47...[/cyan]"
        )
        try:
            provisioned = provision_ngspice()
        except RuntimeError as exc:
            console.print(
                f"[yellow]ngspice 自动配置未成功（{context}）：[/yellow]{exc}\n"
                "[dim]可稍后手动执行 `qpd setup-ngspice` 或设置环境变量 `NGSPICE_PATH`。[/dim]"
            )
            return info
        exe_str = provisioned.executable.as_posix() if provisioned.executable else "-"
        console.print(
            f"[green]ngspice 自动配置完成:[/green] {exe_str} ({provisioned.version})"
        )
        return provisioned

    console.print(
        "[yellow]未检测到本地 ngspice 仿真内核。请先安装系统包"
        "（macOS: `brew install ngspice` / Ubuntu: `sudo apt install ngspice`）"
        "或配置 `NGSPICE_PATH` 后重启 `qpd serve-ext`。[/yellow]"
    )
    return info


def serve_ext_cmd(
    host: Annotated[
        str,
        typer.Option("--host", help="监听回环地址（出于安全限制仅支持 127.0.0.1 / localhost）"),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", min=1, max=65535, help="监听端口号（默认 49630）"),
    ] = 49630,
    report_dir: Annotated[
        Path | None,
        typer.Option("--report-dir", help="中文 HTML 报告缓存与访问目录（默认 ~/.qingpingdiao/ext_reports）"),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option("--token", help="可选访问令牌鉴权（传入 auto 自动生成随机令牌；留空则免密回环访问）"),
    ] = None,
    auto_setup_ngspice: Annotated[
        bool,
        typer.Option(
            "--auto-setup-ngspice/--no-auto-setup-ngspice",
            help="启动时若未检测到 ngspice，自动下载配置内置 ngspice-47（Windows 默认开启）",
        ),
    ] = True,
) -> None:
    """启动嘉立创EDA专业版 `.eext` 插件本地 HTTP 桥接守护服务。"""
    from qingpingdiao.eda.ext_server import serve_extension_bridge

    ngspice_info = _ensure_ngspice_for_bridge(auto_setup=auto_setup_ngspice)

    effective_token: str | None = None
    if token is not None and token.strip():
        cleaned = token.strip()
        effective_token = secrets.token_urlsafe(24) if cleaned.lower() == "auto" else cleaned

    effective_dir = (
        report_dir.as_posix()
        if report_dir is not None
        else (Path.home() / ".qingpingdiao" / "ext_reports").as_posix()
    )
    ngspice_status = (
        f"[green]READY[/green] ({ngspice_info.version or 'ngspice'} · {ngspice_info.executable.as_posix()})"
        if ngspice_info.ready and ngspice_info.executable is not None
        else "[yellow]MISSING[/yellow] (请运行 `qpd setup-ngspice` 或配置 NGSPICE_PATH)"
    )
    banner_lines = [
        f"[bold cyan]清平调 · 嘉立创EDA专业版扩展桥接服务[/bold cyan] v{__version__}",
        f"监听地址: [green]http://{host}:{port}[/green] (仅限本机回环安全访问)",
        f"仿真内核: {ngspice_status}",
        f"报告目录: [cyan]{effective_dir}[/cyan]",
    ]
    if effective_token:
        banner_lines.append(
            f"访问令牌 (--token): [bold yellow]{effective_token}[/bold yellow] "
            "(请在 JLCEDA 插件弹窗中粘贴，或通过 X-QPD-Token / ?token= 传递)"
        )
    banner_lines.extend(
        [
            "已开放接口: GET /health | GET /api/latest-eco | POST /api/propose-eco | POST /api/audit | POST /api/multidomain | POST /api/stability | POST /api/diff | GET /reports/<file>",
            "[dim]按 Ctrl+C 优雅停止服务。[/dim]",
        ]
    )
    console.print(
        Panel(
            "\n".join(banner_lines),
            title="[bold green]JLCEDA Pro .eext 本地桥接已启动[/bold green]",
            border_style="green",
        )
    )
    try:
        serve_extension_bridge(
            host=host,
            port=port,
            report_dir=report_dir,
            auth_token=effective_token,
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]扩展桥接服务启动失败:[/red] {exc}")
        raise typer.Exit(code=1) from exc
