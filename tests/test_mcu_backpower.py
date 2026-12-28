"""Real ngspice-47 tests for MCU power-on sequencing & IO back-powering simulation."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qingpingdiao import mcp_server
from qingpingdiao.analysis import McuBackPowerSimResult, simulate_mcu_back_powering
from qingpingdiao.cli import app
from qingpingdiao.spice.mcu_pins import McuElectricalProfile
from qingpingdiao.spice.runner import NgspiceRunner

_runner = CliRunner()


@pytest.mark.skipif(not NgspiceRunner().ready, reason="ngspice not available")
class TestMcuBackPoweringSpice:
    def test_early_5v_peripheral_triggers_severe_backpower_fail(self) -> None:
        res = simulate_mcu_back_powering(
            v_ext_v=5.0,
            r_series_ohm=100.0,
            profile=McuElectricalProfile(family="STM32", vdd_v=3.3),
            t_ext_on_ms=0.5,
            t_mcu_on_ms=4.0,
        )
        assert isinstance(res, McuBackPowerSimResult)
        assert res.ok is True
        assert res.status == "FAIL"
        assert res.peak_backpower_ma > 5.0
        assert res.vdd_ghost_peak_v > 1.2

    def test_10k_series_resistor_suppresses_backpower_to_pass(self) -> None:
        res = simulate_mcu_back_powering(
            v_ext_v=5.0,
            r_series_ohm=10_000.0,
            profile=McuElectricalProfile(family="CW32", vdd_v=3.3),
            t_ext_on_ms=0.5,
            t_mcu_on_ms=4.0,
        )
        assert res.ok is True
        assert res.status == "PASS"
        assert res.peak_backpower_ma < 1.0
        assert res.vdd_ghost_peak_v < 0.6

    def test_mcu_powered_before_3v3_peripheral_is_safe_pass(self) -> None:
        res = simulate_mcu_back_powering(
            v_ext_v=3.3,
            r_series_ohm=100.0,
            profile=McuElectricalProfile(family="STM32", vdd_v=3.3),
            t_ext_on_ms=2.5,
            t_mcu_on_ms=0.2,
        )
        assert res.ok is True
        assert res.status == "PASS"
        assert res.peak_backpower_ma < 0.1
        assert res.vdd_ghost_peak_v == 0.0

    def test_cli_and_mcp_backpower_endpoints(self, tmp_path: Path) -> None:
        out_json = tmp_path / "bp.json"
        cli_res = _runner.invoke(
            app,
            [
                "mcu-pin",
                "--mode",
                "backpower",
                "--mcu",
                "CW32F030",
                "--v-source",
                "5.0",
                "--r-source",
                "100",
                "--t-ext-on-ms",
                "0.5",
                "--t-mcu-on-ms",
                "4.0",
                "--json-out",
                str(out_json),
            ],
        )
        assert cli_res.exit_code == 0, cli_res.output
        data = json.loads(out_json.read_text(encoding="utf-8"))
        assert data["mode"] == "backpower"
        assert data["status"] == "FAIL"
        assert data["peak_backpower_ma"] > 5.0

        mcp_res = mcp_server.simulate_mcu_pin_interface(
            mode="backpower",
            mcu_model="STM32F103",
            v_source_v=5.0,
            r_source_ohm=10_000.0,
            t_ext_on_ms=0.5,
            t_mcu_on_ms=4.0,
        )
        assert mcp_res["ok"] is True
        assert mcp_res["mode"] == "backpower"
        assert mcp_res["status"] == "PASS"
