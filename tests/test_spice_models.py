"""Unit tests and live ngspice-47 verification for SPICE schemas and 3-tier model resolution."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from qingpingdiao.config import resolve_ngspice_path
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.builtin_models import (
    BUILTIN_MODELS,
    list_builtin_models,
    lookup_builtin_model,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.schemas import (
    BranchStress,
    ConvergenceAttempt,
    ModelResolutionReport,
    ResolvedModel,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)


def _comp(designator: str, value: str, mpn: str = "") -> SchematicComponent:
    return SchematicComponent(
        id=f"id_{designator}",
        designator=designator,
        value=value,
        manufacturer_part=mpn,
    )


def _run_ngspice_op(tmp_path: Path, name: str, netlist: str) -> tuple[int, str, dict[str, float]]:
    """Run ngspice-47 in batch mode on a .op netlist and parse printed node voltages."""
    ngspice = resolve_ngspice_path()
    if ngspice is None:
        pytest.skip("ngspice binary not found")

    cir = tmp_path / f"{name}.cir"
    cir.write_text(netlist, encoding="utf-8")

    proc = subprocess.run(
        [str(ngspice), "-b", str(cir)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    voltages: dict[str, float] = {}
    for m in re.finditer(
        r"v\(([^)]+)\)\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        combined,
        re.IGNORECASE,
    ):
        voltages[m.group(1).lower()] = float(m.group(2))
    return proc.returncode, combined, voltages


# ---------------------------------------------------------------------------
# Schema tests
# ---------------------------------------------------------------------------


def test_schemas_defaults_and_validation() -> None:
    req = SimulationRequest(
        sim_type="tran",
        stimuli=[StimulusSpec(name="V1", node_pos="vin", kind="dc", params={"dc": 5.0})],
        probe_nodes=["vout"],
    )
    assert req.tran_step == "1u"
    assert req.tran_stop == "5m"
    assert req.temperatures == [25.0]
    assert req.mc_runs == 20
    assert req.mc_tolerance == 0.05
    assert req.mc_seed == 42
    assert req.timeout_s == 30

    res = SimulationResult(
        ok=True,
        sim_type="op",
        op_voltages={"vout": 3.3},
        branch_stresses=[BranchStress(designator="R1", power_w=0.05)],
        convergence_attempts=[
            ConvergenceAttempt(stage=1, strategy="default", options=[], succeeded=True)
        ],
    )
    assert res.ok is True
    assert res.op_voltages["vout"] == 3.3
    assert res.branch_stresses[0].power_w == 0.05


# ---------------------------------------------------------------------------
# Passive native resolution tests
# ---------------------------------------------------------------------------


def test_resolve_passives_native() -> None:
    sch = SchematicModel(
        components=[
            _comp("R1", "4k7"),
            _comp("C1", "100nF"),
            _comp("L1", "22uH"),
            _comp("R2", "???"),
        ]
    )
    report = resolve_models(sch)
    assert isinstance(report, ModelResolutionReport)
    by_des = {m.designator: m for m in report.models}

    assert by_des["R1"].confidence == "passive_native"
    assert by_des["R1"].spice_prefix == "R"
    assert by_des["R1"].part_type == "resistor"
    assert by_des["R1"].model_name == "4.7k"

    assert by_des["C1"].confidence == "passive_native"
    assert by_des["C1"].spice_prefix == "C"
    assert by_des["C1"].model_name == "100n"

    assert by_des["L1"].confidence == "passive_native"
    assert by_des["L1"].spice_prefix == "L"
    assert by_des["L1"].model_name == "22u"

    assert by_des["R2"].confidence == "passive_native"
    assert any("R2" in w for w in report.warnings)


# ---------------------------------------------------------------------------
# Tier 1 built-in library tests
# ---------------------------------------------------------------------------


REQUIRED_TIER1_PARTS = [
    # Diodes
    ("D1", "1N4148", "diode"),
    ("D2", "1N5819", "diode"),
    ("D3", "SS14", "diode"),
    ("D4", "BZX84C3V3", "diode"),
    ("D5", "LED_RED", "diode"),
    # MOSFETs
    ("Q1", "2N7002", "mosfet"),
    ("Q2", "AO3400", "mosfet"),
    ("Q3", "AO3401", "mosfet"),
    ("Q4", "IRLZ44N", "mosfet"),
    # BJTs
    ("Q5", "2N2222", "bjt"),
    ("Q6", "2N3904", "bjt"),
    ("Q7", "S8050", "bjt"),
    ("Q8", "S8550", "bjt"),
    # Op-amps
    ("U1", "LM358", "opamp"),
    ("U2", "TL072", "opamp"),
    ("U3", "OPA2376", "opamp"),
    ("U4", "LMV358", "opamp"),
    # LDOs
    ("U5", "AMS1117-3.3", "ldo"),
    ("U6", "ME6211C33", "ldo"),
    ("U7", "LM7805", "ldo"),
    # Buck converters
    ("U8", "TPS5430", "buck"),
    ("U9", "LM2596", "buck"),
]


def test_all_required_tier1_parts_resolved() -> None:
    sch = SchematicModel(components=[_comp(des, val) for des, val, _ in REQUIRED_TIER1_PARTS])
    report = resolve_models(sch)
    assert report.missing_designators == []
    by_des = {m.designator: m for m in report.models}

    for des, _, expected_type in REQUIRED_TIER1_PARTS:
        m = by_des[des]
        assert m.confidence == "tier1_library", f"{des} expected tier1_library, got {m.confidence}"
        assert m.part_type == expected_type
        assert m.subckt_or_model_card.strip() != ""
        assert len(m.pin_order) >= 2


def test_tier1_alias_and_package_normalization() -> None:
    assert lookup_builtin_model("ams1117_3v3") is not None
    assert lookup_builtin_model("LM358DR") is not None
    assert lookup_builtin_model("AO3400A") is not None
    assert lookup_builtin_model("1N4148WS") is not None
    assert lookup_builtin_model("TPS5430DDAR") is not None
    assert len(list_builtin_models()) == len(BUILTIN_MODELS)


# ---------------------------------------------------------------------------
# Tier 2 behavioral macro synthesis tests
# ---------------------------------------------------------------------------


def test_tier2_behavioral_macro_synthesis_all_categories() -> None:
    sch = SchematicModel(
        components=[
            _comp("D10", "BZX84C5V1"),
            _comp("M1", "IRF540N"),
            _comp("Q10", "BSS84"),
            _comp("Q11", "BC547"),
            _comp("U10", "NE5532"),
            _comp("U11", "XC6206P332MR"),
            _comp("U12", "MP1584EN"),
            _comp("U13", "MY_CUSTOM_REG"),
        ]
    )
    custom_specs = {
        "U13": {"part_type": "ldo", "vout": 1.8, "vdrop": 0.2},
    }
    report = resolve_models(sch, custom_specs=custom_specs)
    assert report.missing_designators == []
    by_des = {m.designator: m for m in report.models}

    expected = {
        "D10": "diode",
        "M1": "mosfet",
        "Q10": "mosfet",
        "Q11": "bjt",
        "U10": "opamp",
        "U11": "ldo",
        "U12": "buck",
        "U13": "ldo",
    }
    for des, part_type in expected.items():
        m = by_des[des]
        assert m.confidence == "tier2_behavioral_macro", f"{des}: {m}"
        assert m.part_type == part_type
        assert m.spice_prefix == "X"
        assert ".subckt" in m.subckt_or_model_card
        assert ".ends" in m.subckt_or_model_card
        assert len(m.assumptions) >= 1

    # Verify inferred voltages
    assert "BV=5.1" in by_des["D10"].subckt_or_model_card
    assert "3.3" in by_des["U11"].subckt_or_model_card
    assert "1.8" in by_des["U13"].subckt_or_model_card
    assert "PMOS" in by_des["Q10"].subckt_or_model_card


# ---------------------------------------------------------------------------
# Tier 3 missing IC tests
# ---------------------------------------------------------------------------


def test_tier3_missing_digital_and_proprietary_ics() -> None:
    sch = SchematicModel(
        components=[
            _comp("R1", "10k"),
            _comp("U1", "STM32F103C8T6"),
            _comp("U2", "ESP32-S3-WROOM-1"),
            _comp("U3", "CH340G"),
            _comp("U4", "PROPRIETARY_ASIC_9000"),
        ]
    )
    report = resolve_models(sch)
    by_des = {m.designator: m for m in report.models}

    assert by_des["R1"].confidence == "passive_native"
    for des in ("U1", "U2", "U3", "U4"):
        assert by_des[des].confidence == "tier3_missing"
        assert by_des[des].subckt_or_model_card == ""
        assert des in report.missing_designators
        assert any(des in w for w in report.warnings)


# ---------------------------------------------------------------------------
# Live ngspice-47 verification of Tier 1 built-in models
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("part", "min_v", "max_v", "reverse"),
    [
        ("1N4148", 0.55, 0.90, False),
        ("1N5819", 0.10, 0.45, False),
        ("SS14", 0.10, 0.45, False),
        ("LED_RED", 1.55, 2.25, False),
        ("BZX84C3V3", 3.05, 3.55, True),
    ],
)
def test_ngspice_tier1_diodes(
    tmp_path: Path, part: str, min_v: float, max_v: float, reverse: bool
) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    if reverse:
        # Zener in reverse breakdown from 10V through 1k
        inst = f"D1 0 vnode {entry.model_name}"
        vin = "10"
    else:
        inst = f"D1 vnode 0 {entry.model_name}"
        vin = "5"

    netlist = "\n".join(
        [
            f"* Test {part}",
            entry.card,
            f"V1 vin 0 DC {vin}",
            "R1 vin vnode 1k",
            inst,
            ".op",
            ".control",
            "op",
            "print v(vnode)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    rc, out, voltages = _run_ngspice_op(tmp_path, f"diode_{part}", netlist)
    assert rc == 0, out
    assert "vnode" in voltages, out
    assert min_v <= voltages["vnode"] <= max_v, f"{part}: got {voltages['vnode']}V"


@pytest.mark.parametrize(
    ("part", "is_pmos"),
    [
        ("2N7002", False),
        ("AO3400", False),
        ("IRLZ44N", False),
        ("AO3401", True),
    ],
)
def test_ngspice_tier1_mosfets(tmp_path: Path, part: str, is_pmos: bool) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    if not is_pmos:
        netlist = "\n".join(
            [
                f"* Test NMOS {part}",
                entry.card,
                "Vdd vdd 0 DC 5",
                "Vg gate 0 DC 5",
                "Rload vdd drain 100",
                f"X1 drain gate 0 {entry.model_name}",
                ".control",
                "op",
                "print v(drain)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        rc, out, voltages = _run_ngspice_op(tmp_path, f"mos_{part}", netlist)
        assert rc == 0, out
        assert voltages["drain"] < 0.5, f"{part} failed to turn ON: V(drain)={voltages['drain']}"
    else:
        netlist = "\n".join(
            [
                f"* Test PMOS {part}",
                entry.card,
                "Vdd vdd 0 DC 5",
                "Vg gate 0 DC 0",
                "Rload drain 0 100",
                f"X1 drain gate vdd {entry.model_name}",
                ".control",
                "op",
                "print v(drain)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        rc, out, voltages = _run_ngspice_op(tmp_path, f"mos_{part}", netlist)
        assert rc == 0, out
        assert voltages["drain"] > 4.5, f"{part} failed to turn ON: V(drain)={voltages['drain']}"


@pytest.mark.parametrize(
    ("part", "is_pnp"),
    [
        ("2N2222", False),
        ("2N3904", False),
        ("S8050", False),
        ("S8550", True),
    ],
)
def test_ngspice_tier1_bjts(tmp_path: Path, part: str, is_pnp: bool) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    if not is_pnp:
        netlist = "\n".join(
            [
                f"* Test NPN {part}",
                entry.card,
                "Vcc vcc 0 DC 5",
                "Vb vbin 0 DC 3.3",
                "Rb vbin base 10k",
                "Rc vcc coll 1k",
                f"Q1 coll base 0 {entry.model_name}",
                ".control",
                "op",
                "print v(coll)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        rc, out, voltages = _run_ngspice_op(tmp_path, f"bjt_{part}", netlist)
        assert rc == 0, out
        assert voltages["coll"] < 0.5, f"{part} failed to saturate: V(coll)={voltages['coll']}"
    else:
        netlist = "\n".join(
            [
                f"* Test PNP {part}",
                entry.card,
                "Vcc vcc 0 DC 5",
                "Rb base 0 10k",
                "Rc coll 0 1k",
                f"Q1 coll base vcc {entry.model_name}",
                ".control",
                "op",
                "print v(coll)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        rc, out, voltages = _run_ngspice_op(tmp_path, f"bjt_{part}", netlist)
        assert rc == 0, out
        assert voltages["coll"] > 4.5, f"{part} failed to saturate: V(coll)={voltages['coll']}"


@pytest.mark.parametrize("part", ["LM358", "TL072", "OPA2376", "LMV358"])
def test_ngspice_tier1_opamps(tmp_path: Path, part: str) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    # Non-inverting 2x amplifier: Vin=1.0V -> Vout ~ 2.0V on +/-5V rails
    netlist = "\n".join(
        [
            f"* Test OpAmp {part}",
            entry.card,
            "Vp vcc 0 DC 5",
            "Vn vee 0 DC -5",
            "Vin inp 0 DC 1.0",
            "R1 inn 0 10k",
            "Rf vout inn 10k",
            f"X1 inp inn vcc vee vout {entry.model_name}",
            ".control",
            "op",
            "print v(vout)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    rc, out, voltages = _run_ngspice_op(tmp_path, f"opamp_{part}", netlist)
    assert rc == 0, out
    assert voltages["vout"] == pytest.approx(2.0, abs=0.05), f"{part}: {voltages}"


@pytest.mark.parametrize(
    ("part", "vin", "expected_vout"),
    [
        ("AMS1117-3.3", 5.0, 3.3),
        ("ME6211C33", 5.0, 3.3),
        ("LM7805", 9.0, 5.0),
    ],
)
def test_ngspice_tier1_ldos(tmp_path: Path, part: str, vin: float, expected_vout: float) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    netlist = "\n".join(
        [
            f"* Test LDO {part}",
            entry.card,
            f"Vin vin 0 DC {vin}",
            f"X1 vin 0 vout {entry.model_name}",
            "Rload vout 0 100",
            ".control",
            "op",
            "print v(vout)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    rc, out, voltages = _run_ngspice_op(tmp_path, f"ldo_{part}", netlist)
    assert rc == 0, out
    assert voltages["vout"] == pytest.approx(expected_vout, abs=0.05), f"{part}: {voltages}"


@pytest.mark.parametrize(
    ("part", "vref"),
    [
        ("TPS5430", 1.221),
        ("LM2596", 1.23),
    ],
)
def test_ngspice_tier1_bucks(tmp_path: Path, part: str, vref: float) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    # Feedback divider: Rtop=30k, Rbot=10k -> Vout = Vref * 4
    expected_vout = vref * 4.0
    netlist = "\n".join(
        [
            f"* Test Buck {part}",
            entry.card,
            "Vin vin 0 DC 12",
            f"X1 vin 0 vout fb {entry.model_name}",
            "Rtop vout fb 30k",
            "Rbot fb 0 10k",
            "Rload vout 0 10",
            ".control",
            "op",
            "print v(vout) v(fb)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    rc, out, voltages = _run_ngspice_op(tmp_path, f"buck_{part}", netlist)
    assert rc == 0, out
    assert voltages["fb"] == pytest.approx(vref, abs=0.05), f"{part}: {voltages}"
    assert voltages["vout"] == pytest.approx(expected_vout, abs=0.15), f"{part}: {voltages}"


# ---------------------------------------------------------------------------
# Live ngspice-47 verification of Tier 2 synthesized behavioral macros
# ---------------------------------------------------------------------------


def test_ngspice_tier2_synthesized_macros(tmp_path: Path) -> None:
    sch = SchematicModel(
        components=[
            _comp("D9", "CUSTOM_SI_DIODE"),
            _comp("M9", "CUSTOM_NMOS"),
            _comp("Q9", "CUSTOM_NPN"),
            _comp("U9", "CUSTOM_OPAMP"),
            _comp("U10", "XC6206P332MR"),
            _comp("U11", "MP1584EN"),
        ]
    )
    report = resolve_models(
        sch,
        custom_specs={
            "U9": {"part_type": "opamp", "gbw_hz": 2e6, "aol_db": 100.0},
            "U11": {"part_type": "buck", "vref": 0.8, "eff": 0.90},
        },
    )
    by_des: dict[str, ResolvedModel] = {m.designator: m for m in report.models}

    # Combine all 6 synthesized Tier 2 subcircuits into a single ngspice-47 OP testbench!
    netlist = "\n".join(
        [
            "* Tier 2 behavioral macro combined OP verification",
            by_des["D9"].subckt_or_model_card,
            by_des["M9"].subckt_or_model_card,
            by_des["Q9"].subckt_or_model_card,
            by_des["U9"].subckt_or_model_card,
            by_des["U10"].subckt_or_model_card,
            by_des["U11"].subckt_or_model_card,
            # Supply rails
            "V5 v5 0 DC 5",
            "Vm5 vm5 0 DC -5",
            "V12 v12 0 DC 12",
            # Diode test
            "Rd v5 vd 1k",
            f"XD9 vd 0 {by_des['D9'].model_name}",
            # MOSFET test
            "Rmos v5 vdrain 100",
            f"XM9 vdrain v5 0 {by_des['M9'].model_name}",
            # BJT test
            "Rb v5 vbase 10k",
            "Rc v5 vcoll 1k",
            f"XQ9 vcoll vbase 0 {by_des['Q9'].model_name}",
            # Op-amp 2x non-inverting test
            "Voa_in voa_p 0 DC 1.0",
            "Roa1 voa_n 0 10k",
            "Roaf voa_out voa_n 10k",
            f"XU9 voa_p voa_n v5 vm5 voa_out {by_des['U9'].model_name}",
            # LDO 3.3V test
            f"XU10 v5 0 vldo {by_des['U10'].model_name}",
            "Rldo vldo 0 100",
            # Buck 0.8V * 4 = 3.2V test
            f"XU11 v12 0 vbuck vfb {by_des['U11'].model_name}",
            "Rtop vbuck vfb 30k",
            "Rbot vfb 0 10k",
            "Rbuck vbuck 0 10",
            ".control",
            "op",
            "print v(vd) v(vdrain) v(vcoll) v(voa_out) v(vldo) v(vbuck)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    rc, out, voltages = _run_ngspice_op(tmp_path, "tier2_combined", netlist)
    assert rc == 0, out
    assert 0.55 <= voltages["vd"] <= 0.90
    assert voltages["vdrain"] < 0.5
    assert voltages["vcoll"] < 0.5
    assert voltages["voa_out"] == pytest.approx(2.0, abs=0.05)
    assert voltages["vldo"] == pytest.approx(3.3, abs=0.05)
    assert voltages["vbuck"] == pytest.approx(3.2, abs=0.15)
