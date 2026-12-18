"""v0.8 tests: 385-part convergence boost, SOT-23-5 op-amps, adaptive retry, and Tier-0 registry."""
from __future__ import annotations

from pathlib import Path

import pytest

from qingpingdiao.eda.epro2_parser import parse_epro2_project
from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.builtin_models import lookup_builtin_model
from qingpingdiao.spice.model_registry import (
    import_vendor_spice_model,
    list_custom_models,
    lookup_custom_model,
    synthesize_datasheet_subckt,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner, _inject_adaptive_convergence
from qingpingdiao.spice.schemas import SimulationRequest, StimulusSpec
from qingpingdiao.spice.subcircuit import (
    extract_analog_subcircuit,
    is_digital_boundary_component,
)


def _pin(num: str, net: str) -> PinConnection:
    is_gnd = net.upper() in {"GND", "AGND", "DGND", "0"}
    return PinConnection(
        pin_number=num,
        pin_name=num,
        net_name=net,
        spice_node="0" if is_gnd else net,
        position=(0, 0),
    )


def _comp(des: str, val: str, pins: list[tuple[str, str]], mpn: str = "") -> SchematicComponent:
    return SchematicComponent(
        id=f"id_{des}",
        designator=des,
        value=val,
        manufacturer_part=mpn or val,
        pins=[_pin(n, net) for n, net in pins],
    )


# ---------------------------------------------------------------------------
# 1. INA226 & I2C/SPI digital monitor boundary isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "part",
    [
        "INA226AIDGSR",
        "INA219AIDCNR",
        "INA228AIDGSR",
        "INA238AIDGSR",
        "INA3221AIRGVR",
        "ADS1115IDGSR",
        "MCP4725A0T-E/CH",
        "PCF8574T",
        "PCA9685PW",
    ],
)
def test_i2c_spi_monitors_isolated_as_digital_boundary(part: str) -> None:
    comp = _comp("U20", part, [("1", "SDA"), ("2", "SCL"), ("3", "GND")])
    assert is_digital_boundary_component(comp) is True

    sch = SchematicModel(
        project_name="ina_boundary_test",
        components=[
            _comp("R_SHUNT", "0.01", [("1", "VIN"), ("2", "VLOAD")]),
            _comp("R_LOAD", "10", [("1", "VLOAD"), ("2", "GND")]),
            _comp("U20", part, [("1", "VLOAD"), ("2", "SDA"), ("3", "GND")]),
            _comp("R_PU", "4.7k", [("1", "SDA"), ("2", "VCC")]),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VLOAD": SchematicNet(name="VLOAD", spice_node="VLOAD"),
            "SDA": SchematicNet(name="SDA", spice_node="SDA"),
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    # Must NOT be misclassified as an analog op-amp
    rep = resolve_models(sch)
    by_des = {m.designator: m for m in rep.models}
    assert by_des["U20"].confidence == "tier3_missing"
    assert by_des["U20"].part_type != "opamp"

    # Must be excluded during analog subcircuit BFS extraction
    sub = extract_analog_subcircuit(sch, seed_designators=["R_SHUNT"], max_hops=2)
    des_set = {c.designator for c in sub.components}
    assert {"R_SHUNT", "R_LOAD"}.issubset(des_set)
    assert "U20" not in des_set
    assert "R_PU" not in des_set


# ---------------------------------------------------------------------------
# 2. Tier-1 5-pin SOT-23-5 op-amps (real ngspice simulation)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "part",
    [
        "OPA197IDBVR",
        "OPA333AIDBVR",
        "OPA376AIDBVR",
        "TLV9001IDBVR",
        "SGM8551XN5G",
        "RS8551",
        "TP5551",
        "MCP6001T",
    ],
)
def test_sot23_5_opamp_5pin_resolution_and_ngspice(part: str) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    assert entry.canonical_name == "OPAMP_5PIN"
    assert entry.pin_order == ("1", "2", "3", "4", "5")

    # Standard SOT-23-5 pinout: 1=OUT, 2=V-, 3=IN+, 4=IN-, 5=V+
    # 2x non-inverting amplifier: Vin=1.0V -> Vout ~ 2.0V
    sch = SchematicModel(
        project_name=f"test_{part}",
        components=[
            _comp("U1", part, [("1", "VOUT"), ("2", "VEE"), ("3", "VIN"), ("4", "VFB"), ("5", "VCC")]),
            _comp("R1", "10k", [("1", "VFB"), ("2", "GND")]),
            _comp("RF", "10k", [("1", "VOUT"), ("2", "VFB")]),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VFB": SchematicNet(name="VFB", spice_node="VFB"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
            "VEE": SchematicNet(name="VEE", spice_node="VEE", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    rep = resolve_models(sch)
    assert rep.missing_designators == []

    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="VEE", node_pos="VEE", kind="dc", params={"dc": -5.0}),
            StimulusSpec(name="VIN", node_pos="VIN", kind="dc", params={"dc": 1.0}),
        ],
    )
    res = runner.run_schematic(sch, rep, req)
    assert res.ok, res.error
    assert res.op_voltages["vout"] == pytest.approx(2.0, abs=0.05)


def test_sot23_5_lmv321_unity_gain_follower_ngspice() -> None:
    entry = lookup_builtin_model("LMV321IDBVR_C7972")
    assert entry is not None
    assert entry.canonical_name == "LMV321"
    assert entry.pin_order == ("1", "2", "3", "4", "5")

    # TI LMV321 DBV pinout: 1=IN+, 2=V-, 3=IN-, 4=OUT, 5=V+
    # Unity-gain follower with pin 3 shorted to pin 4
    sch = SchematicModel(
        project_name="test_lmv321_follower",
        components=[
            _comp("U25", "LMV321IDBVR_C7972", [("1", "VIN"), ("2", "GND"), ("3", "VOUT"), ("4", "VOUT"), ("5", "VCC")]),
            _comp("RL", "10k", [("1", "VOUT"), ("2", "GND")]),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "VCC": SchematicNet(name="VCC", spice_node="VCC", is_power=True),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    rep = resolve_models(sch)
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="VCC", node_pos="VCC", kind="dc", params={"dc": 3.3}),
            StimulusSpec(name="VIN", node_pos="VIN", kind="dc", params={"dc": 1.65}),
        ],
    )
    res = runner.run_schematic(sch, rep, req)
    assert res.ok, res.error
    assert res.op_voltages["vout"] == pytest.approx(1.65, abs=0.05)


# ---------------------------------------------------------------------------
# 3. Adaptive convergence retry & 1G DC shunt fallback
# ---------------------------------------------------------------------------


def test_adaptive_convergence_helper_and_shunt_recovery() -> None:
    floating_netlist = (
        "* Floating capacitor island causing singular DC matrix\n"
        "V1 vin 0 DC 5\n"
        "C1 vin n_float 100n\n"
        "C2 n_float 0 100n\n"
        ".end"
    )
    injected = _inject_adaptive_convergence(floating_netlist, add_dc_shunt=True)
    assert ".options gmin=1e-10 abstol=1e-10 reltol=0.005 gminsteps=20 srcsteps=20" in injected
    assert "n_float 0 1G" in injected

    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    req = SimulationRequest(sim_type="op")
    res = runner.run_netlist(floating_netlist, req)
    assert res.ok, res.error
    assert "vin" in res.op_voltages
    assert res.op_voltages["vin"] == pytest.approx(5.0, abs=1e-3)


# ---------------------------------------------------------------------------
# 4. Tier-0 persistent model registry (.lib import + datasheet synthesis + override)
# ---------------------------------------------------------------------------


def test_tier0_vendor_lib_import_and_override(tmp_path: Path) -> None:
    vendor_lib = tmp_path / "custom_ldo.lib"
    vendor_lib.write_text(
        "* Vendor LDO model with 2.5V regulated output\n"
        ".SUBCKT VENDOR_LDO_2V5 VIN GND VOUT\n"
        "Riq VIN GND 50k\n"
        "B_reg n_int GND V = min(2.5, max(0, V(VIN,GND) - 0.2))\n"
        "Rout n_int VOUT 0.05\n"
        ".ENDS VENDOR_LDO_2V5\n",
        encoding="utf-8",
    )
    reg_dir = tmp_path / ".qpd_models"
    # Register under AMS1117-3.3 to prove Tier-0 overrides Tier-1 built-in!
    entry = import_vendor_spice_model(vendor_lib, "AMS1117-3.3", registry_dir=reg_dir)
    assert entry.model_name == "VENDOR_LDO_2V5"
    assert entry.pin_count == 3
    assert entry.pin_order == ["VIN", "GND", "VOUT"]
    assert (reg_dir / "registry.json").is_file()
    assert (reg_dir / entry.file_path).is_file()

    found = lookup_custom_model("AMS1117-3.3", registry_dir=reg_dir)
    assert found is not None
    assert found.model_name == "VENDOR_LDO_2V5"
    assert ".SUBCKT VENDOR_LDO_2V5" in found.card
    assert len(list_custom_models(reg_dir)) == 1

    # Verify resolve_models picks Tier-0 over Tier-1 built-in AMS1117-3.3 (2.5V instead of 3.3V)
    sch = SchematicModel(
        project_name="tier0_override_test",
        components=[
            _comp("U1", "AMS1117-3.3", [("VIN", "VIN"), ("GND", "GND"), ("VOUT", "VOUT")]),
            _comp("RL", "100", [("1", "VOUT"), ("2", "GND")]),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN"),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT"),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True),
        },
    )
    rep = resolve_models(sch, registry_dir=reg_dir)
    by_des = {m.designator: m for m in rep.models}
    assert by_des["U1"].model_name == "VENDOR_LDO_2V5"

    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="VIN", node_pos="VIN", kind="dc", params={"dc": 5.0})],
    )
    res = runner.run_schematic(sch, rep, req)
    assert res.ok, res.error
    assert res.op_voltages["vout"] == pytest.approx(2.5, abs=0.05)


def test_tier0_datasheet_synthesis_all_four_kinds_with_ngspice(tmp_path: Path) -> None:
    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    reg_dir = tmp_path / ".qpd_models"
    e_op = synthesize_datasheet_subckt(
        "opamp",
        "OPA999_CUSTOM",
        params={"gbw_hz": 5e6, "aol_db": 110.0, "slew_rate_v_us": 10.0, "rout_ohm": 30.0},
        registry_dir=reg_dir,
        verify_with_ngspice=True,
    )
    e_ldo = synthesize_datasheet_subckt(
        "ldo",
        "TPS7A2018_CUSTOM",
        params={"vout_v": 1.8, "vdrop_v": 0.15, "iq_a": 5e-5, "rout_ohm": 0.04},
        registry_dir=reg_dir,
        verify_with_ngspice=True,
    )
    e_mos = synthesize_datasheet_subckt(
        "mosfet",
        "CSD17579_CUSTOM",
        params={"vth_v": 1.4, "rds_on_ohm": 0.02},
        registry_dir=reg_dir,
        verify_with_ngspice=True,
    )
    e_dio = synthesize_datasheet_subckt(
        "diode",
        "BAT54_CUSTOM",
        params={"vf_v": 0.35, "rs_ohm": 0.25},
        registry_dir=reg_dir,
        verify_with_ngspice=True,
    )

    for entry in (e_op, e_ldo, e_mos, e_dio):
        assert entry.verified_with_ngspice is True
        assert ".subckt" in entry.card.lower()
        assert (reg_dir / entry.file_path).is_file()

    assert len(list_custom_models(reg_dir)) == 4
    assert lookup_custom_model("TPS7A2018_CUSTOM", registry_dir=reg_dir) is not None


# ---------------------------------------------------------------------------
# 5. Real 385-part XM_POWER_KIT .epro2 convergence & pinout verification
# ---------------------------------------------------------------------------


def test_real_xm_power_kit_385part_convergence_and_isolation() -> None:
    epro2_files = list(Path("runs/oshwhub_pro").glob("*XM_POWER_KIT*.epro2"))
    if not epro2_files:
        pytest.skip("runs/oshwhub_pro XM_POWER_KIT .epro2 not present in workspace")

    sch, _ = parse_epro2_project(epro2_files[0])
    assert len(sch.components) >= 350

    # 1. INA226AIDGSR (U20) must be digital boundary and NOT classified as an op-amp
    u20 = sch.get_component("U20")
    assert u20 is not None
    assert is_digital_boundary_component(u20) is True

    rep_full = resolve_models(sch)
    by_des = {m.designator: m for m in rep_full.models}
    assert by_des["U20"].confidence == "tier3_missing"
    assert by_des["U20"].part_type != "opamp"

    # 2. OPA197IDBVR (U33) -> Tier-1 X_OPAMP_5PIN; LMV321IDBVR_C7972 (U25, U53) -> Tier-1 X_LMV321_5PIN
    assert by_des["U33"].confidence == "tier1_library"
    assert by_des["U33"].model_name == "X_OPAMP_5PIN"
    assert by_des["U33"].pin_order == ["1", "2", "3", "4", "5"]

    for des in ("U25", "U35", "U45", "U53"):
        assert by_des[des].confidence == "tier1_library"
        assert by_des[des].model_name == "X_LMV321_5PIN"
        assert by_des[des].pin_order == ["1", "2", "3", "4", "5"]

    runner = NgspiceRunner()
    if not runner.ready:
        pytest.skip("ngspice not installed")

    # 3. Real ngspice convergence on extracted analog subcircuit around U53 (V_OFFSET buffer)
    sub = extract_analog_subcircuit(sch, seed_designators=["U53"], max_hops=2)
    assert "U20" not in {c.designator for c in sub.components}
    sub_rep = resolve_models(sub)
    req = SimulationRequest(
        sim_type="op",
        stimuli=[
            StimulusSpec(name="V5P", node_pos="5V+", kind="dc", params={"dc": 5.0}),
            StimulusSpec(name="V5N", node_pos="5V-", kind="dc", params={"dc": -5.0}),
            StimulusSpec(name="V3V3A", node_pos="3V3A", kind="dc", params={"dc": 3.3}),
            StimulusSpec(name="VREF_DIV", node_pos="$3N2227", kind="dc", params={"dc": 3.3}),
        ],
    )
    res = runner.run_schematic(sub, sub_rep, req)
    assert res.ok, res.error
    # U53 is a unity-gain follower buffering R136/R137 midpoint ($3N18067 ~ 1.65V) onto V_OFFSET
    assert "v_offset" in res.op_voltages
    assert "3n18067" in res.op_voltages
    assert res.op_voltages["3n18067"] == pytest.approx(1.65, abs=0.05)
    assert res.op_voltages["v_offset"] == pytest.approx(res.op_voltages["3n18067"], abs=0.05)
