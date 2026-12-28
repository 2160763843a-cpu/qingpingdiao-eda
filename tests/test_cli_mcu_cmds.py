"""End-to-end tests for `qpd mcu-pin` and `qpd mcu-control` CLI commands."""
from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from qingpingdiao.cli import app

runner = CliRunner()


def test_cli_mcu_pin_adc_overvoltage_fail_and_json_out(tmp_path: Path) -> None:
    """5V source into 3.3V STM32 ADC pin triggers ESD clamp overcurrent FAIL and writes valid JSON."""
    json_path = tmp_path / "adc_fail.json"
    res = runner.invoke(
        app,
        [
            "mcu-pin",
            "--mode",
            "adc",
            "--mcu",
            "STM32F103",
            "--v-source",
            "5.0",
            "--r-source",
            "100.0",
            "--json-out",
            str(json_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "FAIL" in res.output
    assert "STM32" in res.output
    assert json_path.is_file()

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["mode"] == "adc"
    assert data["mcu_family"] == "STM32"
    assert data["vdd_v"] == 3.3
    assert data["status"] == "FAIL"
    assert data["clamp_current_ma"] > 5.0


def test_cli_mcu_pin_adc_nominal_pass() -> None:
    """2.5V source with 1k source impedance into 3.3V CW32 ADC pin passes cleanly."""
    res = runner.invoke(
        app,
        [
            "mcu-pin",
            "--mode",
            "adc",
            "--mcu",
            "CW32F030",
            "--v-source",
            "2.5",
            "--r-source",
            "1000.0",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "PASS" in res.output
    assert "CW32" in res.output


def test_cli_mcu_pin_gpio_50ohm_overcurrent_fail(tmp_path: Path) -> None:
    """Driving a heavy 50 Ohm load from STM32 GPIO exceeds 20 mA limit and reports FAIL."""
    json_path = tmp_path / "gpio_fail.json"
    res = runner.invoke(
        app,
        [
            "mcu-pin",
            "--mode",
            "gpio",
            "--mcu",
            "STM32F103",
            "--r-load",
            "50.0",
            "--c-load-pf",
            "100.0",
            "--freq",
            "20000.0",
            "--json-out",
            str(json_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "FAIL" in res.output
    assert json_path.is_file()

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["mode"] == "gpio"
    assert data["status"] == "FAIL"
    assert data["i_peak_ma"] > 20.0


def test_cli_mcu_control_pid_pass_and_json_out(tmp_path: Path) -> None:
    """Default well-tuned PID closed-loop Buck control passes and exports valid JSON."""
    json_path = tmp_path / "pid_pass.json"
    res = runner.invoke(
        app,
        [
            "mcu-control",
            "--mode",
            "pid",
            "--vin",
            "12.0",
            "--vtarget",
            "5.0",
            "--json-out",
            str(json_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "PASS" in res.output
    assert "v_final" in res.output
    assert json_path.is_file()

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["mode"] == "pid"
    assert data["status"] == "PASS"
    assert abs(data["v_final_v"] - 5.0) < 0.25
    assert data["oscillating"] is False
    assert isinstance(data["advice"], list) and len(data["advice"]) >= 1


def test_cli_mcu_control_aggressive_pid_warn_or_fail(tmp_path: Path) -> None:
    """Overly aggressive PID gains without derivative damping trigger WARN or FAIL."""
    json_path = tmp_path / "pid_aggressive.json"
    res = runner.invoke(
        app,
        [
            "mcu-control",
            "--mode",
            "pid",
            "--vin",
            "12.0",
            "--vtarget",
            "5.0",
            "--kp",
            "5.0",
            "--ki",
            "8000.0",
            "--kd",
            "0.0",
            "--soft-start-ms",
            "0.05",
            "--json-out",
            str(json_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert json_path.is_file()

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["status"] in {"WARN", "FAIL"}
    assert data["status"] in res.output
