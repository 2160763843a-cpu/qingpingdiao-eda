"""Unit and live ngspice-47 tests for topology diagnosis/patching and embedded co-design."""
from __future__ import annotations

import math

import pytest

from qingpingdiao.analysis.embedded import (
    STANDARD_ADC_SAMPLE_CYCLES,
    build_load_step_stimulus,
    build_pwm_stimulus,
    derive_firmware_recommendations,
)
from qingpingdiao.analysis.topology import (
    apply_topology_patch_to_netlist,
    diagnose_topology,
)
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
    StaticIssue,
)
from qingpingdiao.spice.runner import NgspiceRunner, _format_stimulus_line
from qingpingdiao.spice.schemas import SimulationRequest, SimulationResult


def _pin(num: str, name: str, net: str, node: str) -> PinConnection:
    return PinConnection(
        pin_number=num,
        pin_name=name,
        net_name=net,
        spice_node=node,
        position=(0, 0),
    )


# ---------------------------------------------------------------------------
# Topology diagnosis & safe refusal tests
# ---------------------------------------------------------------------------


def test_fatal_power_gnd_short_and_floating_pin_safe_refusal() -> None:
    schematic = SchematicModel(
        project_name="fatal_demo",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="LM358",
                pins=[_pin("8", "VCC", "VCC", "VCC")],
            )
        ],
        nets={
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
        issues=[
            StaticIssue(
                severity="error",
                code="POWER_GND_SHORT",
                message="Net VCC is shorted to GND",
                net="VCC",
            ),
            StaticIssue(
                severity="error",
                code="FLOATING_PIN",
                message="U1.8 (VCC) is unconnected",
                component="U1",
                pin="8",
                net="N$1",
            ),
        ],
    )

    findings = diagnose_topology(schematic)
    codes = {f.code for f in findings}
    assert "POWER_GND_SHORT" in codes
    assert "FLOATING_PIN" in codes

    fatal = [f for f in findings if f.severity == "fatal"]
    assert len(fatal) >= 2
    assert all(not f.safe_to_auto_fix for f in fatal)

    base_netlist = "* test\nV1 VCC 0 DC 5\nR1 VCC 0 1k\n.end\n"
    patched, notes = apply_topology_patch_to_netlist(base_netlist, findings)
    assert patched == base_netlist
    assert any("REFUSED (fatal)" in n for n in notes)


def test_reversed_polarity_diode_and_cap_detected_as_fatal() -> None:
    schematic = SchematicModel(
        project_name="polarity_demo",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100uF",
                footprint="CP_Radial_D6.3mm",
                pins=[
                    _pin("1", "+", "GND", "0"),
                    _pin("2", "-", "5V", "5V"),
                ],
            ),
            SchematicComponent(
                id="d1",
                designator="D1",
                value="1N4148",
                attributes={"polarity": "reversed"},
                pins=[
                    _pin("1", "A", "5V", "5V"),
                    _pin("2", "K", "GND", "0"),
                ],
            ),
        ],
        nets={
            "5V": SchematicNet(name="5V", spice_node="5V", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    findings = diagnose_topology(schematic)
    rev = [f for f in findings if f.code == "REVERSED_POLARITY"]
    assert len(rev) == 2
    assert all(f.severity == "fatal" and not f.safe_to_auto_fix for f in rev)
    assert {f.affected_designators[0] for f in rev} == {"C1", "D1"}


def test_opamp_single_supply_rail_clipping_and_patch() -> None:
    schematic = SchematicModel(
        project_name="opamp_clip",
        components=[
            SchematicComponent(
                id="u1",
                designator="U1",
                value="LM358",
                pins=[
                    _pin("1", "OUT", "VOUT", "vout"),
                    _pin("2", "IN-", "VIN", "vin"),
                    _pin("3", "IN+", "GND", "0"),
                ],
            ),
            SchematicComponent(
                id="c_dec",
                designator="C_DEC",
                value="100nF",
                pins=[
                    _pin("1", "1", "VCC", "vcc"),
                    _pin("2", "2", "GND", "0"),
                ],
            ),
        ],
        nets={
            "VCC": SchematicNet(name="VCC", spice_node="vcc", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
            "VOUT": SchematicNet(name="VOUT", spice_node="vout"),
        },
    )

    # Half-wave clipped sine: 50% of samples clamped at 0.0V
    t_vals = [i * 1e-4 for i in range(100)]
    vout = [max(0.0, 2.5 * math.sin(2 * math.pi * i / 25.0)) for i in range(100)]
    sim = SimulationResult(
        ok=True,
        sim_type="tran",
        x_name="time",
        x_values=t_vals,
        waveforms={"v(vout)": vout},
    )

    findings = diagnose_topology(schematic, sim_result=sim, supply_v=5.0)
    clip_findings = [f for f in findings if f.code == "OPAMP_RAIL_CLIPPING"]
    assert len(clip_findings) == 1
    cf = clip_findings[0]
    assert cf.safe_to_auto_fix is True
    assert "U1" in cf.affected_designators
    assert any("vref_mid" in ln for ln in cf.patch_spice_lines)

    netlist = (
        "* OpAmp test\n"
        "VCC vcc 0 DC 5\n"
        ".control\n"
        "tran 1u 1m\n"
        ".endc\n"
        ".end\n"
    )
    patched, notes = apply_topology_patch_to_netlist(netlist, findings)
    assert any("APPLIED: OPAMP_RAIL_CLIPPING" in n for n in notes)
    assert "R_QPD_BIAS_TOP vcc vref_mid 100k" in patched
    assert patched.index("R_QPD_BIAS_TOP") < patched.index(".control")


def test_missing_decoupling_detection_and_clean_rail() -> None:
    schematic = SchematicModel(
        project_name="decap_check",
        components=[
            SchematicComponent(
                id="c1",
                designator="C1",
                value="100nF",
                pins=[
                    _pin("1", "1", "3V3", "v3v3"),
                    _pin("2", "2", "GND", "0"),
                ],
            )
        ],
        nets={
            "3V3": SchematicNet(name="3V3", spice_node="v3v3", is_power=True),
            "5V": SchematicNet(name="5V", spice_node="v5v", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    findings = diagnose_topology(schematic)
    decap = [f for f in findings if f.code == "MISSING_DECOUPLING"]
    assert len(decap) == 1
    assert decap[0].affected_nets == ["5V"]
    assert decap[0].safe_to_auto_fix is True
    assert any("100n" in ln for ln in decap[0].patch_spice_lines)

    netlist = "* Rail test\nV1 v5v 0 DC 5\n.end\n"
    patched, notes = apply_topology_patch_to_netlist(netlist, decap)
    assert any("APPLIED: MISSING_DECOUPLING" in n for n in notes)
    assert "C_QPD_DECAP_v5v v5v 0 100n" in patched
    assert patched.index("C_QPD_DECAP_v5v") < patched.index(".end")


def test_live_ngspice_ringing_lc_damping_patch() -> None:
    """Live ngspice-47 test: underdamped LC ringing overshoot drops sharply after RC snubber."""
    runner = NgspiceRunner()
    assert runner.ready, "Local ngspice-47 installation is required"

    schematic = SchematicModel(
        project_name="lc_ringing_demo",
        components=[
            SchematicComponent(
                id="l1",
                designator="L1",
                value="10uH",
                numeric_value=10e-6,
                pins=[
                    _pin("1", "1", "SW", "sw"),
                    _pin("2", "2", "OUT", "out"),
                ],
            ),
            SchematicComponent(
                id="c1",
                designator="C1",
                value="1uF",
                numeric_value=1e-6,
                pins=[
                    _pin("1", "1", "OUT", "out"),
                    _pin("2", "2", "GND", "0"),
                ],
            ),
        ],
        nets={
            "SW": SchematicNet(name="SW", spice_node="sw"),
            "OUT": SchematicNet(name="OUT", spice_node="out"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )

    base_netlist = (
        "* Underdamped LC step response\n"
        "VIN in 0 PULSE(0 5 1u 100n 100n 1m 2m)\n"
        "RPAR in sw 0.2\n"
        "L1 sw out 10u\n"
        "C1 out 0 1u\n"
        "RLOAD out 0 1k\n"
        ".end\n"
    )
    req = SimulationRequest(
        sim_type="tran",
        probe_nodes=["out"],
        tran_step="0.5u",
        tran_stop="200u",
    )

    res_before = runner.run_netlist(base_netlist, req)
    assert res_before.ok, res_before.error
    wf_key = next(k for k in res_before.waveforms if "out" in k.lower())
    ys_before = res_before.waveforms[wf_key]
    overshoot_before_pct = (max(ys_before) - 5.0) / 5.0 * 100.0
    assert overshoot_before_pct > 50.0, f"Expected heavy LC ringing, got {overshoot_before_pct:.1f}%"

    findings = diagnose_topology(schematic, sim_result=res_before, supply_v=5.0)
    ringing = [f for f in findings if f.code == "EXCESSIVE_RINGING"]
    assert len(ringing) >= 1
    assert ringing[0].safe_to_auto_fix is True

    patched_netlist, notes = apply_topology_patch_to_netlist(base_netlist, ringing)
    assert any("APPLIED: EXCESSIVE_RINGING" in n for n in notes)
    assert "R_QPD_SNUB_out" in patched_netlist
    assert "C_QPD_SNUB_out" in patched_netlist

    res_after = runner.run_netlist(patched_netlist, req)
    assert res_after.ok, res_after.error
    wf_key_after = next(k for k in res_after.waveforms if "out" in k.lower())
    ys_after = res_after.waveforms[wf_key_after]
    overshoot_after_pct = (max(ys_after) - 5.0) / 5.0 * 100.0

    # Snubber should cut overshoot dramatically (from >70% down to <25%)
    assert overshoot_after_pct < overshoot_before_pct * 0.4
    assert overshoot_after_pct < 25.0


# ---------------------------------------------------------------------------
# Embedded / mixed-signal co-design tests
# ---------------------------------------------------------------------------


def test_build_pwm_stimulus_and_spice_formatting() -> None:
    spec = build_pwm_stimulus(
        node_pos="pwm_in",
        freq_hz=20_000.0,
        duty=0.25,
        v_high=3.3,
        v_low=0.0,
        rise_ns=15.0,
        fall_ns=25.0,
        name="VPWM1",
    )
    assert spec.kind == "pulse"
    assert spec.node_pos == "pwm_in"
    assert spec.node_neg == "0"
    assert spec.params["v1"] == 0.0
    assert spec.params["v2"] == 3.3
    assert spec.params["per"] == "50u"
    assert spec.params["pw"] == "12.5u"

    spice_card = _format_stimulus_line(spec)
    assert spice_card.startswith("VPWM1 pwm_in 0 PULSE(")
    assert "50u" in spice_card and "12.5u" in spice_card

    with pytest.raises(ValueError, match="freq_hz"):
        build_pwm_stimulus("pwm", freq_hz=0)
    with pytest.raises(ValueError, match="duty"):
        build_pwm_stimulus("pwm", freq_hz=1000, duty=1.0)


def test_build_load_step_stimulus_and_spice_formatting() -> None:
    spec = build_load_step_stimulus(
        node_pos="vout",
        i_low_a=0.1,
        i_high_a=1.5,
        step_time_s=1e-3,
        pulse_width_s=2e-3,
        name="ILOAD_MAIN",
    )
    assert spec.kind == "load_step"
    assert spec.node_pos == "vout"
    assert spec.params["i1"] == 0.1
    assert spec.params["i2"] == 1.5
    assert spec.params["td"] == "1m"
    assert spec.params["pw"] == "2m"

    spice_card = _format_stimulus_line(spec)
    assert spice_card.startswith("ILOAD_MAIN vout 0 PULSE(0.1 1.5 1m ")

    with pytest.raises(ValueError, match="pulse_width_s"):
        build_load_step_stimulus("vout", 0.0, 1.0, pulse_width_s=0.0)


def test_derive_firmware_recommendations_math_and_c_snippet() -> None:
    r_src = 10_000.0
    c_sh_pf = 8.0
    bits = 12
    adc_clk_mhz = 14.0
    fs = 10_000.0
    fc = 500.0

    rec = derive_firmware_recommendations(
        source_impedance_ohm=r_src,
        adc_cap_pf=c_sh_pf,
        adc_bits=bits,
        adc_clock_mhz=adc_clk_mhz,
        target_cutoff_hz=fc,
        sample_rate_hz=fs,
    )

    expected_tau_s = r_src * (c_sh_pf * 1e-12)
    expected_t_settle_us = (bits + 1) * math.log(2.0) * expected_tau_s * 1e6
    assert rec.settling_time_us == pytest.approx(expected_t_settle_us, rel=1e-5)

    # 0.72087 us * 14 MHz = 10.09 cycles -> next standard discrete cycle is 15
    assert rec.recommended_sample_cycles == 15
    assert rec.recommended_sample_cycles in STANDARD_ADC_SAMPLE_CYCLES

    expected_omega_t = 2.0 * math.pi * fc / fs
    expected_alpha = expected_omega_t / (1.0 + expected_omega_t)
    assert rec.iir_alpha == pytest.approx(expected_alpha, rel=1e-5)
    assert rec.moving_avg_window == round(0.443 * fs / fc)

    assert "#define QPD_ADC_SAMPLE_CYCLES    (15u)" in rec.firmware_snippet_c
    assert "qpd_iir_update" in rec.firmware_snippet_c
    assert "qpd_ma_update" in rec.firmware_snippet_c


def test_derive_firmware_recommendations_high_impedance_and_measured_override() -> None:
    # Very high source impedance should saturate at 480 cycles with op-amp buffer warning
    rec_high_z = derive_firmware_recommendations(
        source_impedance_ohm=1_000_000.0,
        adc_cap_pf=10.0,
        adc_bits=12,
        adc_clock_mhz=14.0,
    )
    assert rec_high_z.recommended_sample_cycles == 480
    assert any("buffer" in note.lower() for note in rec_high_z.notes)

    # Measured settling time longer than analytical RC should govern cycle selection
    rec_meas = derive_firmware_recommendations(
        source_impedance_ohm=100.0,
        adc_cap_pf=8.0,
        adc_bits=12,
        adc_clock_mhz=14.0,
        measured_settling_us=5.0,
    )
    # 5.0 us * 14 MHz = 70 cycles -> next standard cycle is 84
    assert rec_meas.settling_time_us == pytest.approx(5.0, rel=1e-6)
    assert rec_meas.recommended_sample_cycles == 84
