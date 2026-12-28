"""End-to-end tests for MCU pin-interface and closed-loop control MCP & agent tools."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from qingpingdiao.agent.tool_registry import (
    TOOL_DISPATCH,
    execute_tool,
    get_anthropic_tools,
    get_openai_tools,
)
from qingpingdiao.mcp_server import (
    simulate_mcu_closed_loop,
    simulate_mcu_pin_interface,
)


def test_tool_registry_includes_mcu_tools() -> None:
    """Both MCU simulators are registered in TOOL_DISPATCH, OpenAI, and Anthropic schemas."""
    assert "simulate_mcu_pin_interface" in TOOL_DISPATCH
    assert "simulate_mcu_closed_loop" in TOOL_DISPATCH

    openai_names = {t["function"]["name"] for t in get_openai_tools()}
    anthropic_names = {t["name"] for t in get_anthropic_tools()}
    assert len(openai_names) == 19
    assert len(anthropic_names) == 19
    assert {"simulate_mcu_pin_interface", "simulate_mcu_closed_loop"} <= openai_names
    assert {"simulate_mcu_pin_interface", "simulate_mcu_closed_loop"} <= anthropic_names


def test_mcp_simulate_mcu_pin_interface_adc_and_overvoltage() -> None:
    """MCP `simulate_mcu_pin_interface` runs real ngspice-47 ADC settling and ESD clamp checks."""
    nominal = simulate_mcu_pin_interface(
        mode="adc",
        mcu_model="STM32F103",
        v_source_v=2.0,
        r_source_ohm=1000.0,
        c_ext_pf=0.0,
    )
    assert nominal["ok"] is True
    assert nominal["mode"] == "adc"
    assert nominal["mcu_family"] == "STM32"
    assert nominal["vdd_v"] == pytest.approx(3.3)
    assert nominal["status"] == "PASS"
    assert nominal["v_pin_v"] == pytest.approx(2.0, abs=0.05)
    assert nominal["clamp_current_ma"] < 0.1
    assert nominal["settling_error_pct"] < 1.0
    assert isinstance(nominal["advice"], str) and nominal["advice"]
    json.dumps(nominal)

    overvolt = simulate_mcu_pin_interface(
        mode="adc",
        mcu_model="STM32F103",
        v_source_v=5.0,
        r_source_ohm=100.0,
    )
    assert overvolt["ok"] is True
    assert overvolt["status"] == "FAIL"
    assert overvolt["clamp_current_ma"] > 5.0

    avr_5v = simulate_mcu_pin_interface(
        mode="adc",
        mcu_model="ATmega328P",
        v_source_v=4.5,
        r_source_ohm=1000.0,
    )
    assert avr_5v["ok"] is True
    assert avr_5v["mcu_family"] == "ATMEGA"
    assert avr_5v["vdd_v"] == pytest.approx(5.0)
    assert avr_5v["status"] == "PASS"


def test_mcp_simulate_mcu_pin_interface_gpio() -> None:
    """MCP `simulate_mcu_pin_interface(mode='gpio')` runs real ngspice-47 push-pull GPIO drive."""
    light = simulate_mcu_pin_interface(
        mode="gpio",
        mcu_model="ESP32-S3",
        r_load_ohm=1000.0,
        c_load_pf=20.0,
        freq_hz=20000.0,
    )
    assert light["ok"] is True
    assert light["mode"] == "gpio"
    assert light["mcu_family"] == "ESP32"
    assert light["vdd_v"] == pytest.approx(3.3)
    assert light["status"] == "PASS"
    assert light["v_high_actual_v"] > 3.0
    assert 0.0 < light["i_peak_ma"] <= 20.0
    assert light["rise_time_ns"] > 0.0
    assert isinstance(light["advice"], str) and light["advice"]
    json.dumps(light)

    heavy_cap = simulate_mcu_pin_interface(
        mode="gpio",
        mcu_model="ESP32-S3",
        r_load_ohm=1000.0,
        c_load_pf=100.0,
        freq_hz=20000.0,
    )
    assert heavy_cap["ok"] is True
    assert heavy_cap["status"] == "FAIL"
    assert heavy_cap["i_peak_ma"] > 20.0


def test_mcp_simulate_mcu_pin_interface_invalid_mode() -> None:
    with pytest.raises(ValueError, match="Unsupported mode"):
        simulate_mcu_pin_interface(mode="uart")


def test_mcp_simulate_mcu_closed_loop_pid_hysteretic_and_soft_start() -> None:
    """MCP `simulate_mcu_closed_loop` runs real ngspice-47 control laws with lean summary output."""
    pid_res = simulate_mcu_closed_loop(
        mode="pid",
        v_in_v=12.0,
        v_target_v=5.0,
        kp=0.35,
        ki=280.0,
        kd=0.00015,
        soft_start_ms=1.0,
        load_step_a=0.5,
        load_step_ms=4.0,
        t_stop_ms=8.0,
    )
    assert pid_res["ok"] is True
    assert pid_res["mode"] == "pid"
    assert pid_res["status"] in ("PASS", "WARN", "FAIL")
    assert pid_res["v_final_v"] == pytest.approx(5.0, abs=0.35)
    assert pid_res["peak_inductor_current_a"] > 0.0
    assert pid_res["waveform_points"] > 20
    assert "time_ms" not in pid_res
    assert "vout_v" not in pid_res
    assert isinstance(pid_res["advice"], list) and len(pid_res["advice"]) >= 1
    json.dumps(pid_res)

    hyst_res = simulate_mcu_closed_loop(
        mode="hysteretic",
        v_in_v=12.0,
        v_target_v=5.0,
        hyst_v=0.08,
        t_stop_ms=6.0,
    )
    assert hyst_res["ok"] is True
    assert hyst_res["mode"] == "hysteretic"
    assert hyst_res["waveform_points"] > 20

    ss_res = simulate_mcu_closed_loop(
        mode="soft_start",
        v_in_v=12.0,
        v_target_v=5.0,
        soft_start_ms=1.5,
        t_stop_ms=6.0,
    )
    assert ss_res["ok"] is True
    assert ss_res["mode"] == "soft_start"
    assert ss_res["waveform_points"] > 20


def test_mcp_simulate_mcu_closed_loop_invalid_mode() -> None:
    with pytest.raises(ValueError, match="Unsupported mode"):
        simulate_mcu_closed_loop(mode="mpc")


def test_agent_execute_tool_mcu_simulators() -> None:
    """AI Agent orchestrator `execute_tool` invokes both MCU simulators and returns lean JSON."""
    raw_pin, compact_pin = execute_tool(
        "simulate_mcu_pin_interface",
        {"mode": "adc", "mcu_model": "STM32F407", "v_source_v": 2.5, "r_source_ohm": 1000.0},
    )
    assert raw_pin["ok"] is True
    assert raw_pin["status"] == "PASS"
    parsed_pin = json.loads(compact_pin)
    assert parsed_pin["ok"] is True
    assert parsed_pin["mcu_family"] == "STM32"

    raw_ctrl, compact_ctrl = execute_tool(
        "simulate_mcu_closed_loop",
        {"mode": "pid", "v_in_v": 12.0, "v_target_v": 5.0, "t_stop_ms": 6.0},
    )
    assert raw_ctrl["ok"] is True
    assert raw_ctrl["waveform_points"] > 20
    parsed_ctrl = json.loads(compact_ctrl)
    assert parsed_ctrl["ok"] is True
    assert "time_ms" not in parsed_ctrl
    assert "vout_v" not in parsed_ctrl
    assert len(compact_ctrl) < 1500


def test_analysis_public_reexports_mcu_control_and_stage_extractor() -> None:
    """All 6 MCU control upgrades are cleanly re-exported from `qingpingdiao.analysis`."""
    from qingpingdiao import analysis

    expected = [
        "ExtractedPowerStage",
        "McuFocCurrentLoopResult",
        "McuLoopStabilityResult",
        "McuPidTuneResult",
        "autotune_mcu_pid",
        "extract_power_stage_from_project",
        "extract_power_stage_from_schematic",
        "render_foc_pi_c_header",
        "render_pid_c_header",
        "simulate_mcu_control_bode",
        "simulate_mcu_foc_current_loop",
    ]
    for name in expected:
        assert hasattr(analysis, name), f"Missing re-export: {name}"
        assert name in analysis.__all__


def test_mcp_simulate_mcu_closed_loop_project_autotune_bode_and_header(tmp_path: Path) -> None:
    """MCP `simulate_mcu_closed_loop` supports project extraction, auto-tune, Bode, and C99 header export."""
    project_path = (
        Path(__file__).resolve().parents[1]
        / "benchmarks"
        / "case6_buck_pdn_4layer"
        / "case6_buck_pdn_4layer.eprj3"
    )
    header_path = tmp_path / "mcp_pid_cfg.h"
    res = simulate_mcu_closed_loop(
        project_path=str(project_path),
        auto_tune=True,
        run_bode=True,
        export_header_path=str(header_path),
    )
    assert res["ok"] is True
    assert res["status"] == "PASS"
    assert res["v_in_v"] == pytest.approx(24.0)
    assert res["v_target_v"] == pytest.approx(5.0)
    assert res["extracted_stage"]["detected"] is True
    assert res["extracted_stage"]["stage_kind"] == "buck"
    assert res["bode"]["crossover_hz"] is not None
    assert res["bode"]["phase_margin_deg"] is not None
    assert res["auto_tune"]["kp"] > 0
    assert res["header_path"] == header_path.as_posix()
    assert "time_ms" not in res
    assert "vout_v" not in res
    assert header_path.is_file()
    assert "QPD_PID_B0" in header_path.read_text(encoding="utf-8")
    json.dumps(res)


def test_mcp_simulate_mcu_closed_loop_bode_and_foc_current(tmp_path: Path) -> None:
    """MCP `simulate_mcu_closed_loop` supports standalone Bode and `mode='foc_current'` via agent registry."""
    bode_res = simulate_mcu_closed_loop(
        mode="pid",
        v_in_v=12.0,
        v_target_v=5.0,
        kp=0.015,
        ki=120.0,
        kd=0.0,
        f_ctrl_hz=20000.0,
        run_bode=True,
    )
    assert bode_res["ok"] is True
    assert bode_res["f_ctrl_hz"] == pytest.approx(20000.0)
    assert bode_res["bode"]["crossover_hz"] is not None
    assert bode_res["bode"]["phase_margin_deg"] is not None
    assert "time_ms" not in bode_res
    json.dumps(bode_res)

    foc_header = tmp_path / "mcp_foc_pi_cfg.h"
    raw_foc, compact_foc = execute_tool(
        "simulate_mcu_closed_loop",
        {
            "mode": "foc_current",
            "i_target_a": 20.0,
            "r_shunt_ohm": 0.005,
            "csa_gain": 20.0,
            "export_header_path": str(foc_header),
        },
    )
    assert raw_foc["ok"] is True
    assert raw_foc["mode"] == "foc_current"
    assert raw_foc["status"] == "PASS"
    assert raw_foc["i_final_a"] == pytest.approx(20.0, abs=1.0)
    assert raw_foc["adc_saturated"] is False
    assert foc_header.is_file()
    assert "QPD_FOC_PI_CFG_H" in foc_header.read_text(encoding="utf-8")
    parsed_foc = json.loads(compact_foc)
    assert parsed_foc["mode"] == "foc_current"
    assert parsed_foc["status"] == "PASS"
    assert len(compact_foc) < 2000
