"""Regression tests for large-board SPICE simulation & .epro2 parser fixes:
1. Dual-supply voltage source name sanitization & deduplication (V_5V+ vs V_5V-)
2. Multi-channel (8-pin dual, 14-pin quad) & SOT-23-5 op-amp macro pinout mapping
3. Electrolytic cap / chip inductor MPN decoding + LED exclusion from unparsed inductors
4. .epro2 sheet count & titles population in PCB-backed mode
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from qingpingdiao.eda.eprj3_parser import decode_smd_mpn_value
from qingpingdiao.eda.epro2_parser import parse_epro2_project
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import (
    NgspiceRunner,
    _format_stimulus_line,
    _resolve_dc_sweep_params,
    _sanitize_stimulus_name,
)
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec
from qingpingdiao.spice.subcircuit import extract_analog_subcircuit


def _pin(num: str, net: str, name: str | None = None) -> PinConnection:
    is_gnd = net.upper() in {"GND", "AGND", "DGND", "0"}
    return PinConnection(
        pin_number=num,
        pin_name=num if name is None else name,
        net_name=net,
        spice_node="0" if is_gnd else net,
        position=(0, 0),
    )


def _comp(
    des: str,
    val: str,
    pins: list[tuple[str, str]],
    *,
    footprint: str = "",
    mpn: str = "",
    pin_names: dict[str, str] | None = None,
) -> SchematicComponent:
    pnames = pin_names or {}
    return SchematicComponent(
        id=f"id_{des}",
        designator=des,
        value=val,
        manufacturer_part=mpn or val,
        footprint=footprint,
        pins=[_pin(num, net, name=pnames.get(num)) for num, net in pins],
    )


def _rec(head: dict, body: dict) -> str:
    return f"{json.dumps(head, ensure_ascii=False)}||{json.dumps(body, ensure_ascii=False)}|"


# ---------------------------------------------------------------------------
# 1. Dual-supply stimulus sanitization & deduplication + live ngspice .op
# ---------------------------------------------------------------------------


def test_dual_supply_stimulus_name_sanitization_no_collision() -> None:
    assert _sanitize_stimulus_name("V_5V+") == "V_5V_P"
    assert _sanitize_stimulus_name("V_5V-") == "V_5V_N"
    assert _sanitize_stimulus_name("V_+12V") == "V_P12V"
    assert _sanitize_stimulus_name("V_-12V") == "V_N12V"
    assert _sanitize_stimulus_name("5V+") == "V_5V_P"
    assert _sanitize_stimulus_name("5V-") == "V_5V_N"
    assert _sanitize_stimulus_name("ILOAD-1", is_current=True) == "ILOAD_N1"

    pos_line = _format_stimulus_line(
        StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0})
    )
    neg_line = _format_stimulus_line(
        StimulusSpec(name="V_5V-", node_pos="5V-", node_neg="0", kind="dc", params={"dc": -5.0})
    )
    assert pos_line == "V_5V_P 5V_P 0 DC 5.0"
    assert neg_line == "V_5V_N 5V_N 0 DC -5.0"


def test_dc_sweep_and_tran_branches_preserve_dual_rail_stimulus_names() -> None:
    req = SimulationRequest(
        sim_type="dc",
        stimuli=[
            StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V_5V-", node_pos="5V-", node_neg="0", kind="dc", params={"dc": -5.0}),
        ],
    )
    dc_params = _resolve_dc_sweep_params(req)
    assert dc_params is not None
    assert dc_params[0] == "V_5V_P"

    sch = SchematicModel(
        project_name="dual_rail_tran",
        components=[
            _comp("R1", "10k", [("1", "5V+"), ("2", "MID")]),
            _comp("R2", "10k", [("1", "MID"), ("2", "5V-")]),
        ],
        nets={
            "5V+": SchematicNet(name="5V+", spice_node="5V+"),
            "5V-": SchematicNet(name="5V-", spice_node="5V-"),
            "MID": SchematicNet(name="MID", spice_node="MID"),
        },
    )
    runner = NgspiceRunner()
    tran_req = SimulationRequest(
        sim_type="tran",
        stimuli=req.stimuli,
        probe_nodes=["MID"],
        tran_step="10u",
        tran_stop="100u",
    )
    netlist = runner.build_netlist(sch, resolve_models(sch), tran_req)
    assert "V_5V_P 5V_P 0 DC 5.0" in netlist
    assert "V_5V_N 5V_N 0 DC -5.0" in netlist
    assert "v_5v_p#branch" in netlist
    assert "v_5v_n#branch" in netlist


def test_stimulus_deduplication_prevents_duplicate_names_and_exact_dc_shorts() -> None:
    sch = SchematicModel(
        project_name="stim_dedup",
        components=[
            _comp("R1", "10k", [("1", "5V+"), ("2", "GND")]),
            _comp("R2", "10k", [("1", "AUX"), ("2", "GND")]),
        ],
        nets={
            "5V+": SchematicNet(name="5V+", spice_node="5V+"),
            "AUX": SchematicNet(name="AUX", spice_node="AUX"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            # Same sanitized name (V_5V_P) on two DIFFERENT nodes -> suffix _2
            StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V_5V_P", node_pos="AUX", node_neg="0", kind="dc", params={"dc": 3.3}),
            # Exact duplicate DC stimulus on same (5V+, 0) node -> skipped cleanly
            StimulusSpec(name="V_5V_DUP", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
        ],
    )
    runner = NgspiceRunner()
    netlist = runner.build_netlist(sch, resolve_models(sch), req)
    assert "V_5V_P 5V_P 0 DC 5.0" in netlist
    assert "V_5V_P_2 AUX 0 DC 3.3" in netlist
    assert "SKIPPED duplicate DC stimulus V_5V_DUP" in netlist

    # Verify zero duplicate device names in emitted stimuli
    v_lines = [ln.split()[0].upper() for ln in netlist.splitlines() if ln.startswith("V")]
    assert len(v_lines) == len(set(v_lines))

    if runner.ready:
        res = runner.run_netlist(netlist, req)
        assert res.ok, res.error
        assert res.op_voltages["5v_p"] == pytest.approx(5.0, abs=1e-3)
        assert res.op_voltages["aux"] == pytest.approx(3.3, abs=1e-3)


def test_dual_rail_opamp_live_ngspice_op_convergence() -> None:
    """Dual-rail (+/-5V) OPA197 inverting amplifier with V_5V+/V_5V- converges cleanly."""
    sch = SchematicModel(
        project_name="dual_rail_opa197",
        components=[
            # SOT-23-5 OPA197: 1=OUT, 2=V-, 3=IN+, 4=IN-, 5=V+
            _comp(
                "U33",
                "OPA197IDBVR",
                [("1", "VOUT"), ("2", "5V-"), ("3", "GND"), ("4", "VN"), ("5", "5V+")],
                footprint="SOT-23-5",
            ),
            _comp("R1", "10k", [("1", "VIN"), ("2", "VN")]),
            _comp("RF", "20k", [("1", "VN"), ("2", "VOUT")]),
        ],
        nets={
            "5V+": SchematicNet(name="5V+", spice_node="5V+"),
            "5V-": SchematicNet(name="5V-", spice_node="5V-"),
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VN": SchematicNet(name="VN", spice_node="VN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V_5V-", node_pos="5V-", node_neg="0", kind="dc", params={"dc": -5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 1.0}),
        ],
    )
    res = runner.run_schematic(sch, resolve_models(sch), req)
    assert res.ok, res.error
    assert res.op_voltages["5v_p"] == pytest.approx(5.0, abs=1e-3)
    assert res.op_voltages["5v_n"] == pytest.approx(-5.0, abs=1e-3)
    # Inverting gain -Rf/R1 = -2.0 -> VOUT = -2.0 V
    assert res.op_voltages["vout"] == pytest.approx(-2.0, abs=0.05)


# ---------------------------------------------------------------------------
# 2. Multi-channel op-amp SPICE macro pinout mapping (dual 8-pin, quad 14-pin, SOT-23-5)
# ---------------------------------------------------------------------------


def test_dual_8pin_opamp_numeric_pins_emit_both_channels_and_converge() -> None:
    """8-pin dual LM358/TL072 with numeric PCB pins 1..8 emits Channel A & B accurately."""
    sch = SchematicModel(
        project_name="dual_8pin_tl072",
        components=[
            # Standard 8-pin dual: 1=OUTA, 2=INA-, 3=INA+, 4=VEE, 5=INB+, 6=INB-, 7=OUTB, 8=VCC
            _comp(
                "U1",
                "TL072CDR",
                [
                    ("1", "VOUT_A"),
                    ("2", "FB_A"),
                    ("3", "VIN_A"),
                    ("4", "5V-"),
                    ("5", "VIN_B"),
                    ("6", "VOUT_B"),
                    ("7", "VOUT_B"),
                    ("8", "5V+"),
                ],
                footprint="SOIC-8",
            ),
            # Channel A: 2x non-inverting amplifier (10k / 10k)
            _comp("R1", "10k", [("1", "FB_A"), ("2", "GND")]),
            _comp("R2", "10k", [("1", "VOUT_A"), ("2", "FB_A")]),
            # Channel B: unity-gain voltage follower driving load
            _comp("RL", "10k", [("1", "VOUT_B"), ("2", "GND")]),
        ],
        nets={
            "5V+": SchematicNet(name="5V+", spice_node="5V+"),
            "5V-": SchematicNet(name="5V-", spice_node="5V-"),
            "VIN_A": SchematicNet(name="VIN_A", spice_node="VIN_A"),
            "FB_A": SchematicNet(name="FB_A", spice_node="FB_A"),
            "VOUT_A": SchematicNet(name="VOUT_A", spice_node="VOUT_A"),
            "VIN_B": SchematicNet(name="VIN_B", spice_node="VIN_B"),
            "VOUT_B": SchematicNet(name="VOUT_B", spice_node="VOUT_B"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V_5V-", node_pos="5V-", node_neg="0", kind="dc", params={"dc": -5.0}),
            StimulusSpec(name="VINA", node_pos="VIN_A", node_neg="0", kind="dc", params={"dc": 1.0}),
            StimulusSpec(name="VINB", node_pos="VIN_B", node_neg="0", kind="dc", params={"dc": -1.5}),
        ],
    )
    netlist = runner.build_netlist(sch, resolved, req)
    assert "X_U1_A VIN_A FB_A 5V_P 5V_N VOUT_A X_TL072" in netlist
    assert "X_U1_B VIN_B VOUT_B 5V_P 5V_N VOUT_B X_TL072" in netlist

    if runner.ready:
        res = runner.run_netlist(netlist, req)
        assert res.ok, res.error
        assert res.op_voltages["vout_a"] == pytest.approx(2.0, abs=0.05)
        assert res.op_voltages["vout_b"] == pytest.approx(-1.5, abs=0.05)


def test_quad_14pin_opamp_numeric_pins_emit_active_channels_only() -> None:
    """14-pin quad TL074/LMV324 with numeric PCB pins emits active channels & skips unconnected OUT."""
    sch = SchematicModel(
        project_name="quad_14pin_tl074",
        components=[
            # Standard 14-pin quad (pin 8 / Ch C OUT unconnected, matching XM_POWER_KIT U55):
            # 1=OUTA, 2=INA-, 3=INA+, 4=VCC, 5=INB+, 6=INB-, 7=OUTB,
            # (8=NC), 9=INC-(GND), 10=INC+(GND), 11=VEE, 12=IND+, 13=IND-, 14=OUTD
            _comp(
                "U55",
                "TL074IDR",
                [
                    ("1", "OUT_A"),
                    ("2", "OUT_A"),
                    ("3", "IN_A"),
                    ("4", "5V+"),
                    ("5", "IN_B"),
                    ("6", "OUT_B"),
                    ("7", "OUT_B"),
                    ("9", "GND"),
                    ("10", "GND"),
                    ("11", "5V-"),
                    ("12", "IN_D"),
                    ("13", "FB_D"),
                    ("14", "OUT_D"),
                ],
                footprint="TSSOP-14",
            ),
            _comp("R1", "10k", [("1", "FB_D"), ("2", "GND")]),
            _comp("R2", "10k", [("1", "OUT_D"), ("2", "FB_D")]),
        ],
        nets={
            "5V+": SchematicNet(name="5V+", spice_node="5V+"),
            "5V-": SchematicNet(name="5V-", spice_node="5V-"),
            "IN_A": SchematicNet(name="IN_A", spice_node="IN_A"),
            "OUT_A": SchematicNet(name="OUT_A", spice_node="OUT_A"),
            "IN_B": SchematicNet(name="IN_B", spice_node="IN_B"),
            "OUT_B": SchematicNet(name="OUT_B", spice_node="OUT_B"),
            "IN_D": SchematicNet(name="IN_D", spice_node="IN_D"),
            "FB_D": SchematicNet(name="FB_D", spice_node="FB_D"),
            "OUT_D": SchematicNet(name="OUT_D", spice_node="OUT_D"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch)
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V_5V-", node_pos="5V-", node_neg="0", kind="dc", params={"dc": -5.0}),
            StimulusSpec(name="VINA", node_pos="IN_A", node_neg="0", kind="dc", params={"dc": 1.2}),
            StimulusSpec(name="VINB", node_pos="IN_B", node_neg="0", kind="dc", params={"dc": -0.8}),
            StimulusSpec(name="VIND", node_pos="IN_D", node_neg="0", kind="dc", params={"dc": 1.0}),
        ],
    )
    netlist = runner.build_netlist(sch, resolved, req)
    assert "X_U55_A IN_A OUT_A 5V_P 5V_N OUT_A X_TL072" in netlist
    assert "X_U55_B IN_B OUT_B 5V_P 5V_N OUT_B X_TL072" in netlist
    assert "X_U55_C" not in netlist
    assert "X_U55_D IN_D FB_D 5V_P 5V_N OUT_D X_TL072" in netlist

    if runner.ready:
        res = runner.run_netlist(netlist, req)
        assert res.ok, res.error
        assert res.op_voltages["out_a"] == pytest.approx(1.2, abs=0.05)
        assert res.op_voltages["out_b"] == pytest.approx(-0.8, abs=0.05)
        assert res.op_voltages["out_d"] == pytest.approx(2.0, abs=0.05)


def test_sot23_5_lm321_custom_5pin_macro_maps_dbv_pinout() -> None:
    """FOC U6 (LM321MF/NOPB) with 5-pin semantic macro maps 1=IN+, 2=V-, 3=IN-, 4=OUT, 5=V+."""
    sch = SchematicModel(
        project_name="foc_u6_lm321",
        components=[
            _comp(
                "U6",
                "LM321MF/NOPB",
                [("1", "VIN"), ("2", "AGND"), ("3", "VREF"), ("4", "VREF"), ("5", "AVCC")],
                footprint="SOT-23-5",
            ),
            _comp("R1", "10k", [("1", "VREF"), ("2", "AGND")]),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VREF": SchematicNet(name="VREF", spice_node="VREF"),
            "AVCC": SchematicNet(name="AVCC", spice_node="AVCC"),
            "AGND": SchematicNet(name="AGND", spice_node="0", is_ground=True),
        },
    )
    resolved = resolve_models(sch, custom_specs={"U6": {"part_type": "opamp", "gbw_hz": 1e6}})
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="V_AVCC", node_pos="AVCC", node_neg="0", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V_IN", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 1.65}),
        ],
    )
    netlist = runner.build_netlist(sch, resolved, req)
    assert "X_U6 VIN VREF AVCC 0 VREF " in netlist
    if runner.ready:
        res = runner.run_netlist(netlist, req)
        assert res.ok, res.error
        assert res.op_voltages["vref"] == pytest.approx(1.65, abs=0.05)


# ---------------------------------------------------------------------------
# 3. Electrolytic cap / inductor MPN decoding + LED exclusion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mpn", "designator", "expected"),
    [
        ("50TZV220M10X10.5", "C3", 220e-6),
        ("35YXJ2200M16X25", "CA3", 2200e-6),
        ("50PX470MEFC10X20", "CA4", 470e-6),
        ("KM107M025D11RR0VH2FP0", "CA1", 100e-6),
        ("RC025M101LO6.3*11TH-2A1E", "CA7", 100e-6),
        ("RC025M101L06.3*11TH-2A1E", "CA8", 100e-6),
        ("CMI160808J100KT", "L1", 10e-6),
        ("CMP321609UD1R0MT", "L9", 1e-6),
    ],
)
def test_electrolytic_and_chip_inductor_mpn_decode(mpn: str, designator: str, expected: float) -> None:
    val = decode_smd_mpn_value(mpn, designator)
    assert val is not None
    assert val == pytest.approx(expected, rel=1e-3)


@pytest.mark.parametrize(
    ("mpn", "designator"),
    [
        ("7W14A", "L6"),
        ("FCM1005KF-102T03", "L2"),
        ("FCM1005KV-102T03R100", "L4"),
        ("BLM18PG121SN1D", "L5"),
        ("NCD0603R1_C84263", "L1"),
        ("NCD0603G1", "L6"),
        ("WS2812B", "L3"),
        ("LED-0603R1", "L8"),
    ],
)
def test_unknown_inductors_ferrite_beads_and_leds_never_guessed(mpn: str, designator: str) -> None:
    assert decode_smd_mpn_value(mpn, designator) is None


def test_runner_excludes_led_designators_written_as_L_from_skipped_unparsed() -> None:
    sch = SchematicModel(
        project_name="led_as_L_test",
        components=[
            _comp("L1", "NCD0603R1_C84263", [("1", "VCC"), ("2", "N1")], footprint="LED0603_S"),
            _comp("L2", "WS2812B", [("1", "VCC"), ("2", "GND")]),
            _comp("L3", "SMD_LED_GREEN", [("1", "VCC"), ("2", "N2")]),
            _comp("L6", "7W14A", [("1", "SW"), ("2", "VOUT")]),
            _comp("L7", "FCM1005KF-102T03", [("1", "VCC"), ("2", "AVCC")]),
            _comp("R1", "1k", [("1", "VCC"), ("2", "GND")]),
        ],
        nets={
            "VCC": SchematicNet(name="VCC", spice_node="VCC"),
            "AVCC": SchematicNet(name="AVCC", spice_node="AVCC"),
            "N1": SchematicNet(name="N1", spice_node="N1"),
            "N2": SchematicNet(name="N2", spice_node="N2"),
            "SW": SchematicNet(name="SW", spice_node="SW"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    runner = NgspiceRunner()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="VCC", node_pos="VCC", node_neg="0", kind="dc", params={"dc": 5.0})],
    )
    netlist = runner.build_netlist(sch, resolve_models(sch), req)
    assert "* EXCLUDED non-inductor LED L1" in netlist
    assert "* EXCLUDED non-inductor LED L2" in netlist
    assert "* EXCLUDED non-inductor LED L3" in netlist
    assert "* SKIPPED UNPARSED passive L1" not in netlist
    assert "* SKIPPED UNPARSED passive L2" not in netlist
    assert "* SKIPPED UNPARSED passive L3" not in netlist
    # Unknown inductor & ferrite bead without inductance specs stay honestly skipped
    assert "* SKIPPED UNPARSED passive L6 (7W14A)" in netlist
    assert "* SKIPPED UNPARSED passive L7 (FCM1005KF-102T03)" in netlist


# ---------------------------------------------------------------------------
# 4. .epro2 sheet count in PCB-backed mode + live real-board checks
# ---------------------------------------------------------------------------


def test_epro2_pcb_backed_populates_sheet_names_and_count(tmp_path: Path) -> None:
    epru_lines = [
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH", "uuid": "sch1"}),
        _rec({"type": "META", "ticket": 2}, {"title": "MainSch"}),
        _rec({"type": "DOCHEAD", "ticket": 3}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
        _rec({"type": "META", "ticket": 4}, {"title": "Power", "parent": "sch1"}),
        _rec({"type": "DOCHEAD", "ticket": 5}, {"docType": "SCH_PAGE", "uuid": "pg2"}),
        _rec({"type": "META", "ticket": 6}, {"title": "Analog", "parent": "sch1"}),
        _rec({"type": "DOCHEAD", "ticket": 7}, {"docType": "SCH_PAGE", "uuid": "pg3"}),
        _rec({"type": "META", "ticket": 8}, {"title": "MCU", "parent": "sch1"}),
        _rec({"type": "DOCHEAD", "ticket": 9}, {"docType": "PCB", "uuid": "pcb1"}),
        _rec({"type": "META", "ticket": 10}, {"title": "MainPCB"}),
        _rec({"type": "COMPONENT", "ticket": 11, "id": "pc1"}, {"x": 10, "y": 10}),
        _rec({"type": "ATTR", "ticket": 12, "id": "pa1"}, {"parentId": "pc1", "key": "Designator", "value": "R1"}),
        _rec({"type": "ATTR", "ticket": 13, "id": "pa2"}, {"parentId": "pc1", "key": "Value", "value": "10k"}),
        _rec({"type": "PAD_NET", "ticket": 14, "id": '["PAD","pc1","1"]'}, {"padNet": "VIN"}),
        _rec({"type": "PAD_NET", "ticket": 15, "id": '["PAD","pc1","2"]'}, {"padNet": "GND"}),
    ]
    epro2_path = tmp_path / "multi_sheet_pcb.epro2"
    with zipfile.ZipFile(epro2_path, "w") as zf:
        zf.writestr("project2.json", json.dumps({"title": "MultiSheetPCB"}))
        zf.writestr("MultiSheetPCB.epru", "\n".join(epru_lines) + "\n")

    sch, pcb = parse_epro2_project(epro2_path)
    assert pcb is not None
    assert sch.sheets == ["Power", "Analog", "MCU"]
    assert len(sch.components) == 1


def test_real_oshwhub_large_boards_sheets_passives_and_dual_rail_convergence() -> None:
    """Read-only live check on real 200-385 part OSHWHub .epro2 boards when present."""
    pro_dir = Path("runs/oshwhub_pro")
    xm_files = list(pro_dir.glob("*XM_POWER_KIT*.epro2"))
    foc_files = list(pro_dir.glob("*FOC*.epro2"))
    hifi_files = list(pro_dir.glob("*HiFi*.epro2"))
    if not (xm_files and foc_files and hifi_files):
        pytest.skip("runs/oshwhub_pro real .epro2 archives not present")

    runner = NgspiceRunner()

    # 1. FOC: 1 sheet, C3/C4 decoded to 220u, L* LEDs excluded -> 0 skipped unparsed passives
    sch_foc, _ = parse_epro2_project(foc_files[0])
    assert sch_foc.sheets == ["P1"]
    c3 = sch_foc.get_component("C3")
    c4 = sch_foc.get_component("C4")
    assert c3 is not None and c3.spice_value == "220u"
    assert c4 is not None and c4.spice_value == "220u"
    foc_net = runner.build_netlist(sch_foc, resolve_models(sch_foc), SimulationRequest(sim_type="op"))
    assert "* SKIPPED UNPARSED passive" not in foc_net

    # 2. HiFi: 4 sheets, electrolytic caps & chip inductors decoded accurately
    sch_hifi, _ = parse_epro2_project(hifi_files[0])
    assert len(sch_hifi.sheets) == 4
    assert sch_hifi.get_component("CA1").spice_value == "100u"  # type: ignore[union-attr]
    assert sch_hifi.get_component("CA3").spice_value == "2.2m"  # type: ignore[union-attr]
    assert sch_hifi.get_component("CA4").spice_value == "470u"  # type: ignore[union-attr]
    assert sch_hifi.get_component("CA7").spice_value == "100u"  # type: ignore[union-attr]
    assert sch_hifi.get_component("L1").spice_value == "10u"  # type: ignore[union-attr]
    assert sch_hifi.get_component("L9").spice_value == "1u"  # type: ignore[union-attr]

    # 3. XM_POWER_KIT: 5 sheets, U33/U34/U35/U45/U53 converge cleanly with V_5V+ & V_5V-
    sch_xm, _ = parse_epro2_project(xm_files[0])
    assert len(sch_xm.sheets) == 5
    if runner.ready:
        for des in ("U33", "U34", "U35", "U45", "U53"):
            sub = extract_analog_subcircuit(sch_xm, seed_designators=[des], max_hops=2)
            req = SimulationRequest(
                sim_type="op",
                stimuli=[
                    StimulusSpec(name="V_5V+", node_pos="5V+", node_neg="0", kind="dc", params={"dc": 5.0}),
                    StimulusSpec(name="V_5V-", node_pos="5V-", node_neg="0", kind="dc", params={"dc": -5.0}),
                    StimulusSpec(name="V_DMM_3V3", node_pos="DMM_3V3", node_neg="0", kind="dc", params={"dc": 3.3}),
                    StimulusSpec(name="V_VCC_3.3V", node_pos="VCC_3.3V", node_neg="0", kind="dc", params={"dc": 3.3}),
                ],
            )
            res = runner.run_schematic(sub, resolve_models(sub), req)
            assert res.ok, f"XM_POWER_KIT {des} failed to converge: {res.error}"
            assert "V_5V_P 5V_P 0 DC 5.0" in res.netlist
            assert "V_5V_N 5V_N 0 DC -5.0" in res.netlist
