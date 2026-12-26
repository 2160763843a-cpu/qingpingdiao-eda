"""Tier-1 registry resolution and live ngspice-47 verification for Chinese domestic IC models."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from qingpingdiao.config import resolve_ngspice_path
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.builtin_models import lookup_builtin_model
from qingpingdiao.spice.models import resolve_models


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
# 1. Registry resolution (canonical names + realistic LCSC / OSHWHub MPNs)
# ---------------------------------------------------------------------------


DOMESTIC_RESOLUTION_CASES = [
    # Domestic LDOs
    ("ME6211", "ME6211C33", "ldo"),
    ("ME6211C33M5G", "ME6211C33", "ldo"),
    ("ME6211C33", "ME6211C33", "ldo"),
    ("ME6211A33", "ME6211C33", "ldo"),
    ("RT9013-33", "RT9013-33", "ldo"),
    ("RT9013-33GB", "RT9013-33", "ldo"),
    ("RT9013", "RT9013-33", "ldo"),
    ("SGM2019-3.3", "SGM2019-3.3", "ldo"),
    ("SGM2019-3.3YN5G", "SGM2019-3.3", "ldo"),
    ("SGM2019-3.3YN5G/TR", "SGM2019-3.3", "ldo"),
    ("XC6206", "XC6206P33", "ldo"),
    ("XC6206P332MR", "XC6206P33", "ldo"),
    ("XC6206P33", "XC6206P33", "ldo"),
    ("HT7333", "HT7333", "ldo"),
    ("HT7333-A", "HT7333", "ldo"),
    ("HT7333-1", "HT7333", "ldo"),
    # Domestic DC-DC (Buck / Boost)
    ("SY8089", "SY8089", "buck"),
    ("SY8089AAAC", "SY8089", "buck"),
    ("SY8089A", "SY8089", "buck"),
    ("SY8113", "SY8113", "buck"),
    ("SY8113BADC", "SY8113", "buck"),
    ("SY8113B", "SY8113", "buck"),
    ("MT3608", "MT3608", "boost"),
    ("B628", "MT3608", "boost"),
    ("B6286", "MT3608", "boost"),
    ("XL4015", "XL4015", "buck"),
    ("XL4015E1", "XL4015", "buck"),
    # Domestic Op-Amps (rail-to-rail / zero-drift)
    ("GS8552", "GS8552", "opamp"),
    ("GS8552-SR", "GS8552", "opamp"),
    ("GS8554", "GS8552", "opamp"),
    ("GS8551", "OPAMP_5PIN", "opamp"),
    ("GS8551-TR", "OPAMP_5PIN", "opamp"),
    ("TP1542", "TP1542", "opamp"),
    ("TP1542-SR", "TP1542", "opamp"),
    ("TP1544", "TP1542", "opamp"),
    ("TP1541", "OPAMP_5PIN", "opamp"),
    ("TP1541-TR", "OPAMP_5PIN", "opamp"),
    ("SGM8552", "SGM8552", "opamp"),
    ("SGM8552XS8G", "SGM8552", "opamp"),
    ("SGM8554", "SGM8552", "opamp"),
    ("SGM8551", "OPAMP_5PIN", "opamp"),
    ("SGM8551XN5G", "OPAMP_5PIN", "opamp"),
    ("SGM321", "LMV321", "opamp"),
    ("SGM321XN5G", "LMV321", "opamp"),
    ("LMV321", "LMV321", "opamp"),
]

# Cross-spec / different-current-rating / different-vendor parts must NOT alias
# onto another canonical model.
REJECTED_CROSS_SPEC_SUBSTITUTES = [
    "SY8088",
    "SY8088AAC",
    "SY8120",
    "SY8120B1ABC",
    "SX1308",
    "FP6291",
    "XL4016",
    "XL4016E1",
]

DOMESTIC_TIER1_CANONICALS = [
    "RT9013-33",
    "SGM2019-3.3",
    "XC6206P33",
    "HT7333",
    "SY8089",
    "SY8113",
    "MT3608",
    "XL4015",
    "GS8552",
    "TP1542",
    "SGM8552",
]


@pytest.mark.parametrize("mpn", REJECTED_CROSS_SPEC_SUBSTITUTES)
def test_cross_spec_substitutes_not_falsely_aliased(mpn: str) -> None:
    assert lookup_builtin_model(mpn) is None, f"{mpn!r} must not alias onto a different-spec model"


@pytest.mark.parametrize("canonical", DOMESTIC_TIER1_CANONICALS)
def test_domestic_ic_notes_disclose_behavioral_macro_scope(canonical: str) -> None:
    entry = lookup_builtin_model(canonical)
    assert entry is not None
    joined = " ".join(entry.notes).lower()
    assert "averaged behavioral" in joined
    assert "dc/ac/startup" in joined
    assert "switching ripple" in joined
    assert "current-limit foldback" in joined
    assert "thermal shutdown" in joined


def test_mt3608_notes_document_silkscreen_marking() -> None:
    entry = lookup_builtin_model("MT3608")
    assert entry is not None
    joined = " ".join(entry.notes)
    assert "B628" in joined and "silkscreen" in joined.lower()


@pytest.mark.parametrize(
    ("canonical", "quad_variant"),
    [("GS8552", "GS8554"), ("TP1542", "TP1544"), ("SGM8552", "SGM8554")],
)
def test_domestic_opamp_notes_document_quad_per_channel_macro(
    canonical: str, quad_variant: str
) -> None:
    entry = lookup_builtin_model(canonical)
    assert entry is not None
    joined = " ".join(entry.notes)
    assert quad_variant in joined
    assert "per-channel" in joined.lower()


@pytest.mark.parametrize(("mpn", "expected_canonical", "expected_type"), DOMESTIC_RESOLUTION_CASES)
def test_domestic_ic_tier1_resolution(
    mpn: str, expected_canonical: str, expected_type: str
) -> None:
    entry = lookup_builtin_model(mpn)
    assert entry is not None, f"Failed to resolve {mpn!r} in Tier-1 builtin library"
    assert entry.canonical_name == expected_canonical
    assert entry.part_type == expected_type

    sch = SchematicModel(components=[_comp("U1", mpn, mpn=mpn)])
    report = resolve_models(sch)
    assert report.missing_designators == []
    assert len(report.models) == 1
    m = report.models[0]
    assert m.confidence == "tier1_library", f"{mpn} resolved as {m.confidence}"
    assert m.part_type == expected_type
    assert ".subckt" in m.subckt_or_model_card
    assert ".ends" in m.subckt_or_model_card


# ---------------------------------------------------------------------------
# 2. Live ngspice-47 simulation smoke tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("part", "vin", "expected_vout"),
    [
        ("ME6211C33M5G", 5.0, 3.3),
        ("RT9013-33GB", 5.0, 3.3),
        ("SGM2019-3.3YN5G", 5.0, 3.3),
        ("XC6206P332MR", 5.0, 3.3),
        ("HT7333-A", 5.0, 3.3),
    ],
)
def test_ngspice_domestic_ldos_regulation_and_dropout(
    tmp_path: Path, part: str, vin: float, expected_vout: float
) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    netlist = "\n".join(
        [
            f"* Domestic LDO smoke test: {part}",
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
    ("part", "vin", "vref", "rtop", "rbot"),
    [
        # SY8089: Vin=5V, Vref=0.6V, Rtop=45k/Rbot=10k -> Vout = 0.6 * 5.5 = 3.3V
        ("SY8089AAAC", 5.0, 0.6, "45k", "10k"),
        # SY8113: Vin=12V, Vref=0.6V, Rtop=73.3k/Rbot=10k -> Vout = 0.6 * 8.33 = 5.0V
        ("SY8113BADC", 12.0, 0.6, "73.3k", "10k"),
        # XL4015: Vin=24V, Vref=1.25V, Rtop=30k/Rbot=10k -> Vout = 1.25 * 4 = 5.0V
        ("XL4015E1", 24.0, 1.25, "30k", "10k"),
    ],
)
def test_ngspice_domestic_buck_converters(
    tmp_path: Path, part: str, vin: float, vref: float, rtop: str, rbot: str
) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    rtop_val = float(rtop.rstrip("k"))
    rbot_val = float(rbot.rstrip("k"))
    expected_vout = vref * (1.0 + rtop_val / rbot_val)

    netlist = "\n".join(
        [
            f"* Domestic Buck smoke test: {part}",
            entry.card,
            f"Vin vin 0 DC {vin}",
            f"X1 vin 0 vout fb {entry.model_name}",
            f"Rtop vout fb {rtop}",
            f"Rbot fb 0 {rbot}",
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


def test_ngspice_domestic_boost_mt3608(tmp_path: Path) -> None:
    entry = lookup_builtin_model("MT3608")
    assert entry is not None
    # Vin=5V, Vref=0.6V, Rtop=190k, Rbot=10k -> Vout = 0.6 * 20 = 12.0V
    netlist = "\n".join(
        [
            "* Domestic Boost smoke test: MT3608 (5V -> 12V)",
            entry.card,
            "Vin vin 0 DC 5.0",
            f"X1 vin 0 vout fb {entry.model_name}",
            "Rtop vout fb 190k",
            "Rbot fb 0 10k",
            "Rload vout 0 100",
            ".control",
            "op",
            "print v(vout) v(fb)",
            "quit",
            ".endc",
            ".end",
        ]
    )
    rc, out, voltages = _run_ngspice_op(tmp_path, "boost_MT3608", netlist)
    assert rc == 0, out
    assert voltages["fb"] == pytest.approx(0.6, abs=0.05), voltages
    assert voltages["vout"] == pytest.approx(12.0, abs=0.25), voltages


@pytest.mark.parametrize("part", ["GS8552-SR", "TP1542-SR", "SGM8552XS8G"])
def test_ngspice_domestic_opamps(tmp_path: Path, part: str) -> None:
    entry = lookup_builtin_model(part)
    assert entry is not None
    # Single-supply 5V non-inverting 2x amplifier: Vin=1.5V -> Vout ~ 3.0V
    netlist = "\n".join(
        [
            f"* Domestic Op-Amp smoke test: {part}",
            entry.card,
            "Vp vcc 0 DC 5.0",
            "Vin inp 0 DC 1.5",
            "R1 inn 0 10k",
            "Rf vout inn 10k",
            f"X1 inp inn vcc 0 vout {entry.model_name}",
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
    assert voltages["vout"] == pytest.approx(3.0, abs=0.05), f"{part}: {voltages}"


@pytest.mark.parametrize(
    ("part", "vin", "rtop", "rbot", "expected_vout"),
    [
        ("SY8089AAAC", 5.0, "45k", "10k", 3.3),
        ("SY8113BADC", 12.0, "73.3k", "10k", 5.0),
        ("MT3608", 5.0, "190k", "10k", 12.0),
        ("XL4015E1", 24.0, "30k", "10k", 5.0),
    ],
)
def test_ngspice_domestic_dcdc_tran_convergence(
    tmp_path: Path, part: str, vin: float, rtop: str, rbot: str, expected_vout: float
) -> None:
    ngspice = resolve_ngspice_path()
    if ngspice is None:
        pytest.skip("ngspice binary not found")

    entry = lookup_builtin_model(part)
    assert entry is not None
    netlist = "\n".join(
        [
            f"* Domestic DC-DC TRAN convergence test: {part}",
            entry.card,
            f"Vin vin 0 PWL(0 0 100u {vin})",
            f"X1 vin 0 vout fb {entry.model_name}",
            f"Rtop vout fb {rtop}",
            f"Rbot fb 0 {rbot}",
            "Cout vout 0 10u",
            "Rload vout 0 50",
            ".control",
            "tran 5u 1m",
            "let v_final = v(vout)[length(v(vout))-1]",
            "print v_final",
            "quit",
            ".endc",
            ".end",
        ]
    )
    cir = tmp_path / f"tran_{part}.cir"
    cir.write_text(netlist, encoding="utf-8")
    proc = subprocess.run(
        [str(ngspice), "-b", str(cir)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    assert proc.returncode == 0, combined
    m = re.search(
        r"v_final\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        combined,
        re.IGNORECASE,
    )
    assert m is not None, combined
    assert float(m.group(1)) == pytest.approx(expected_vout, abs=0.35), f"{part}: {m.group(1)}"

