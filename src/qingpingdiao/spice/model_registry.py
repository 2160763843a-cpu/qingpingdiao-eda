"""Tier-0 persistent SPICE model registry (vendor .lib/.sub imports & datasheet synthesis)."""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from qingpingdiao.spice.builtin_models import normalize_part_key
from qingpingdiao.spice.provisioner import find_ngspice

DEFAULT_REGISTRY_DIR = Path(".qpd_models")
REGISTRY_INDEX_FILE = "registry.json"

SynthKind = Literal["opamp", "ldo", "mosfet", "diode"]
ModelSource = Literal["vendor_import", "datasheet_synthesis"]

_SUBCKT_HEADER_RE = re.compile(r"^\s*\.subckt\s+(\S+)(.*)$", re.IGNORECASE)
_MODEL_HEADER_RE = re.compile(r"^\s*\.model\s+(\S+)\s+([A-Za-z0-9_]+)", re.IGNORECASE)
_OP_VAL_RE = re.compile(
    r"v\(([^)]+)\)\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
    re.IGNORECASE,
)


class CustomModelEntry(BaseModel):
    """Persistent Tier-0 SPICE model entry stored in ``.qpd_models/registry.json``."""

    part_name: str
    canonical_key: str
    model_name: str
    part_type: str = "custom"
    spice_prefix: str = "X"
    pin_order: list[str] = Field(default_factory=list)
    pin_count: int = 0
    source: ModelSource = "vendor_import"
    file_path: str = ""
    card: str = ""
    params: dict[str, float] = Field(default_factory=dict)
    verified_with_ngspice: bool = False
    notes: list[str] = Field(default_factory=list)


def get_registry_dir(registry_dir: Path | None = None) -> Path:
    """Resolve the Tier-0 persistent SPICE model registry directory."""
    return Path(registry_dir) if registry_dir is not None else DEFAULT_REGISTRY_DIR


def _safe_filename(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw.strip())
    return cleaned.strip("._") or "custom_model"


def _safe_spice_ident(raw: str, prefix: str = "X") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", raw.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = "CUSTOM"
    if not cleaned[0].isalpha() or not cleaned.upper().startswith(f"{prefix.upper()}_"):
        cleaned = f"{prefix}_{cleaned}"
    return cleaned


def _unfold_spice_lines(text: str) -> list[str]:
    """Join SPICE ``+`` continuation lines onto their preceding logical card."""
    unfolded: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        if stripped.startswith("+") and unfolded:
            unfolded[-1] = f"{unfolded[-1]} {stripped[1:].strip()}"
        else:
            unfolded.append(stripped)
    return unfolded


def _parse_spice_definitions(
    text: str,
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str]]]:
    """Parse ``.SUBCKT <name> <pins...>`` and ``.MODEL <name> <type>`` definitions."""
    subckts: list[tuple[str, list[str]]] = []
    models: list[tuple[str, str]] = []

    for line in _unfold_spice_lines(text):
        # Strip inline comment starting with ; or $
        code_part = re.split(r"[;$]", line, maxsplit=1)[0].strip()
        m_sub = _SUBCKT_HEADER_RE.match(code_part)
        if m_sub:
            name = m_sub.group(1).strip()
            rest = m_sub.group(2).strip()
            # Drop optional PARAMS: section and any key=value default params
            rest_no_params = re.split(r"\bparams\s*:", rest, maxsplit=1, flags=re.IGNORECASE)[0]
            pins = [tok for tok in rest_no_params.split() if tok and "=" not in tok]
            subckts.append((name, pins))
            continue

        m_mod = _MODEL_HEADER_RE.match(code_part)
        if m_mod:
            models.append((m_mod.group(1).strip(), m_mod.group(2).strip().upper()))

    return subckts, models


def _load_registry_index(reg_dir: Path) -> dict[str, CustomModelEntry]:
    """Load ``registry.json`` from ``reg_dir`` as a mapping ``canonical_key -> entry``."""
    index_path = reg_dir / REGISTRY_INDEX_FILE
    if not index_path.is_file():
        return {}
    raw = json.loads(index_path.read_text(encoding="utf-8"))
    entries_raw = raw.get("models", {}) if isinstance(raw, dict) else {}
    entries: dict[str, CustomModelEntry] = {}
    for key, payload in entries_raw.items():
        if isinstance(payload, dict):
            entries[key] = CustomModelEntry.model_validate(payload)
    return entries


def _save_registry_index(reg_dir: Path, entries: dict[str, CustomModelEntry]) -> None:
    """Persist ``registry.json`` atomically to ``reg_dir``."""
    reg_dir.mkdir(parents=True, exist_ok=True)
    index_path = reg_dir / REGISTRY_INDEX_FILE
    serialized = {
        "version": 1,
        "models": {
            key: entry.model_dump(exclude={"card"})
            for key, entry in sorted(entries.items())
        },
    }
    index_path.write_text(json.dumps(serialized, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _hydrate_card(entry: CustomModelEntry, reg_dir: Path) -> CustomModelEntry:
    """Ensure ``entry.card`` is populated from its stored ``.sub``/``.lib`` file."""
    if entry.card.strip():
        return entry
    if entry.file_path:
        target = reg_dir / entry.file_path
        if target.is_file():
            return entry.model_copy(update={"card": target.read_text(encoding="utf-8", errors="replace").strip()})
    return entry


def import_vendor_spice_model(
    lib_path: Path,
    part_name: str,
    *,
    registry_dir: Path | None = None,
    subckt_name: str | None = None,
) -> CustomModelEntry:
    """Import a vendor ``.lib``/``.sub``/``.mod`` SPICE file into the Tier-0 registry.

    Parses ``.SUBCKT <name> <pins...>`` or ``.MODEL <name> <type>``, stores the model
    file inside ``registry_dir`` (default ``.qpd_models/``), and updates ``registry.json``.
    """
    src_path = Path(lib_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Vendor SPICE library file not found: {src_path}")

    canonical_key = normalize_part_key(part_name)
    if not canonical_key:
        raise ValueError(f"Invalid part_name: {part_name!r}")

    content = src_path.read_text(encoding="utf-8", errors="replace").strip()
    subckts, models = _parse_spice_definitions(content)

    selected_model_name = ""
    pin_order: list[str] = []
    spice_prefix = "X"
    part_type = "custom"

    if subckt_name is not None:
        wanted = subckt_name.strip().lower()
        match = next((item for item in subckts if item[0].lower() == wanted), None)
        if match is None:
            available = [name for name, _ in subckts]
            raise ValueError(
                f"Subcircuit {subckt_name!r} not found in {src_path.name}. Available: {available}"
            )
        selected_model_name, pin_order = match
        spice_prefix = "X"
    elif subckts:
        # Prefer a subckt matching part_name, otherwise the first subckt in the file
        exact = next(
            (item for item in subckts if normalize_part_key(item[0]) == canonical_key),
            None,
        )
        selected_model_name, pin_order = exact or subckts[0]
        spice_prefix = "X"
    elif models:
        selected_model_name, mod_type = models[0]
        if mod_type == "D":
            spice_prefix, part_type, pin_order = "D", "diode", ["A", "K"]
        elif mod_type in ("NPN", "PNP"):
            spice_prefix, part_type, pin_order = "Q", "bjt", ["C", "B", "E"]
        elif mod_type in ("NMOS", "PMOS"):
            spice_prefix, part_type, pin_order = "M", "mosfet", ["D", "G", "S", "S"]
        else:
            spice_prefix, part_type, pin_order = "X", "custom", []
    else:
        raise ValueError(f"No .SUBCKT or .MODEL definition found in {src_path}")

    reg_dir = get_registry_dir(registry_dir)
    reg_dir.mkdir(parents=True, exist_ok=True)
    ext = src_path.suffix.lower() if src_path.suffix.lower() in (".lib", ".sub", ".mod", ".cir") else ".lib"
    stored_filename = f"{_safe_filename(part_name)}{ext}"
    (reg_dir / stored_filename).write_text(content + "\n", encoding="utf-8")

    entry = CustomModelEntry(
        part_name=part_name.strip(),
        canonical_key=canonical_key,
        model_name=selected_model_name,
        part_type=part_type,
        spice_prefix=spice_prefix,
        pin_order=pin_order,
        pin_count=len(pin_order),
        source="vendor_import",
        file_path=stored_filename,
        card=content,
        verified_with_ngspice=False,
        notes=[f"Tier-0 vendor SPICE model imported from {src_path.name} ({selected_model_name})."],
    )

    entries = _load_registry_index(reg_dir)
    entries[canonical_key] = entry
    _save_registry_index(reg_dir, entries)
    return entry


def _smoke_test_subckt(
    kind: SynthKind,
    model_name: str,
    card: str,
    params: dict[str, float],
) -> None:
    """Run a real ``ngspice`` ``.op`` smoke test on a synthesized subcircuit."""
    info = find_ngspice()
    if not info.ready or info.executable is None:
        raise RuntimeError(
            "ngspice executable not found or not ready; cannot verify synthesized subcircuit."
        )

    if kind == "opamp":
        # 2x non-inverting amplifier on +/-5V rails: Vin=1.0V -> Vout ~ 2.0V
        testbench = "\n".join(
            [
                f"* Smoke test opamp {model_name}",
                card,
                "Vp vcc 0 DC 5",
                "Vn vee 0 DC -5",
                "Vin inp 0 DC 1.0",
                "R1 inn 0 10k",
                "Rf vout inn 10k",
                f"X1 inp inn vcc vee vout {model_name}",
                ".control",
                "op",
                "print v(vout)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        expected_node = "vout"
        expected_range = (1.8, 2.2)
    elif kind == "ldo":
        vout_v = float(params.get("vout_v", 3.3))
        vdrop_v = float(params.get("vdrop_v", 0.3))
        vin_v = vout_v + vdrop_v + 2.0
        testbench = "\n".join(
            [
                f"* Smoke test ldo {model_name}",
                card,
                f"Vin vin 0 DC {vin_v:g}",
                f"X1 vin 0 vout {model_name}",
                "Rload vout 0 100",
                ".control",
                "op",
                "print v(vout)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        expected_node = "vout"
        expected_range = (vout_v - 0.15, vout_v + 0.15)
    elif kind == "mosfet":
        vth_v = float(params.get("vth_v", 1.5))
        if vth_v >= 0:
            testbench = "\n".join(
                [
                    f"* Smoke test NMOS {model_name}",
                    card,
                    "Vdd vdd 0 DC 5",
                    f"Vg gate 0 DC {max(5.0, vth_v + 3.0):g}",
                    "Rload vdd drain 100",
                    f"X1 drain gate 0 {model_name}",
                    ".control",
                    "op",
                    "print v(drain)",
                    "quit",
                    ".endc",
                    ".end",
                ]
            )
            expected_node = "drain"
            expected_range = (-0.1, 1.0)
        else:
            testbench = "\n".join(
                [
                    f"* Smoke test PMOS {model_name}",
                    card,
                    "Vdd vdd 0 DC 5",
                    "Vg gate 0 DC 0",
                    "Rload drain 0 100",
                    f"X1 drain gate vdd {model_name}",
                    ".control",
                    "op",
                    "print v(drain)",
                    "quit",
                    ".endc",
                    ".end",
                ]
            )
            expected_node = "drain"
            expected_range = (4.0, 5.1)
    else:  # diode
        vf_v = float(params.get("vf_v", 0.7))
        vin_v = vf_v + 3.0
        testbench = "\n".join(
            [
                f"* Smoke test diode {model_name}",
                card,
                f"Vin vin 0 DC {vin_v:g}",
                "R1 vin vd 300",
                f"X1 vd 0 {model_name}",
                ".control",
                "op",
                "print v(vd)",
                "quit",
                ".endc",
                ".end",
            ]
        )
        expected_node = "vd"
        expected_range = (max(0.05, vf_v - 0.3), vf_v + 0.35)

    with tempfile.TemporaryDirectory(prefix="qpd_synth_verify_") as tmp_dir:
        cir = Path(tmp_dir) / "smoke.cir"
        cir.write_text(testbench + "\n", encoding="utf-8")
        proc = subprocess.run(
            [str(info.executable), "-b", str(cir)],
            cwd=tmp_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )

    combined = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode != 0:
        raise RuntimeError(
            f"ngspice smoke test failed for synthesized {kind} {model_name} (rc={proc.returncode}): {combined.strip()}"
        )
    voltages = {m.group(1).lower(): float(m.group(2)) for m in _OP_VAL_RE.finditer(combined)}
    if expected_node not in voltages:
        raise RuntimeError(
            f"ngspice smoke test produced no v({expected_node}) for {model_name}: {combined.strip()}"
        )
    measured = voltages[expected_node]
    lo, hi = expected_range
    if not (lo <= measured <= hi):
        raise RuntimeError(
            f"ngspice smoke test out-of-range for {model_name}: v({expected_node})={measured:.4f}V not in [{lo:.3f}, {hi:.3f}]"
        )


def synthesize_datasheet_subckt(
    kind: SynthKind,
    part_name: str,
    *,
    params: dict[str, float],
    registry_dir: Path | None = None,
    verify_with_ngspice: bool = True,
) -> CustomModelEntry:
    """Deterministically synthesize a valid ``ngspice`` ``.subckt`` from datasheet specs.

    Supported ``kind`` values and expected ``params``:
    - ``opamp``: ``gbw_hz``, ``aol_db``, ``slew_rate_v_us``, ``rout_ohm``
    - ``ldo``: ``vout_v``, ``vdrop_v``, ``iq_a``, ``rout_ohm``
    - ``mosfet``: ``vth_v``, ``rds_on_ohm``
    - ``diode``: ``vf_v``, ``rs_ohm``
    """
    canonical_key = normalize_part_key(part_name)
    if not canonical_key:
        raise ValueError(f"Invalid part_name: {part_name!r}")

    model_name = _safe_spice_ident(f"{part_name}_{kind}", "X")
    clean_params = {k: float(v) for k, v in params.items()}

    if kind == "opamp":
        gbw_hz = max(1e3, float(clean_params.get("gbw_hz", 1e6)))
        aol_db = max(40.0, float(clean_params.get("aol_db", 100.0)))
        slew_v_us = max(0.01, float(clean_params.get("slew_rate_v_us", 1.0)))
        rout_ohm = max(1.0, float(clean_params.get("rout_ohm", 50.0)))

        aol_lin = 10.0 ** (aol_db / 20.0)
        rpole = 1e6
        gm = aol_lin / rpole
        f_pole = max(0.05, gbw_hz / aol_lin)
        cpole = 1.0 / (2.0 * math.pi * rpole * f_pole)
        # Slew-rate current limit: I_max = Cpole * (SR in V/s)
        imax = max(1e-6, cpole * (slew_v_us * 1e6))

        pin_order = ["IN+", "IN-", "VCC", "VEE", "OUT"]
        card = "\n".join(
            [
                f"* Datasheet-synthesized op-amp {part_name} (GBW={gbw_hz:g}Hz, Aol={aol_db:g}dB, SR={slew_v_us:g}V/us, Rout={rout_ohm:g}ohm)",
                f".subckt {model_name} inp inn vcc vee out",
                "Rin inp inn 1e12",
                "Ricmp inp vee 1e12",
                "Ricmn inn vee 1e12",
                "Rq vcc vee 10k",
                f"B_gm 0 n_gain I = {imax:.6g} * tanh(({gm:.6g} / {imax:.6g}) * V(inp, inn))",
                f"Rpole n_gain 0 {rpole:g}",
                f"Cpole n_gain 0 {cpole:.6g}",
                "B_out n_drv 0 V = 0.5*((V(vcc)-0.05)+(V(vee)+0.05)) + 0.5*max(0.1, (V(vcc)-0.05)-(V(vee)+0.05))*tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-0.05)-(V(vee)+0.05))))",
                f"Rout n_drv out {rout_ohm:g}",
                f".ends {model_name}",
            ]
        )
        note = (
            f"Tier-0 datasheet-synthesized opamp (GBW={gbw_hz:g}Hz, Aol={aol_db:g}dB, "
            f"SR={slew_v_us:g}V/us, Rout={rout_ohm:g}ohm)."
        )
    elif kind == "ldo":
        vout_v = max(0.5, float(clean_params.get("vout_v", 3.3)))
        vdrop_v = max(0.02, float(clean_params.get("vdrop_v", 0.3)))
        iq_a = max(1e-7, float(clean_params.get("iq_a", 1e-4)))
        rout_ohm = max(1e-3, float(clean_params.get("rout_ohm", 0.05)))
        riq_ohm = max(100.0, (vout_v + vdrop_v) / iq_a)

        pin_order = ["IN", "GND", "OUT"]
        card = "\n".join(
            [
                f"* Datasheet-synthesized LDO {part_name} (Vout={vout_v:g}V, Vdrop={vdrop_v:g}V, Iq={iq_a:g}A, Rout={rout_ohm:g}ohm)",
                f".subckt {model_name} vin gnd vout",
                f"Riq vin gnd {riq_ohm:.6g}",
                (
                    f"B_vreg n_reg gnd V = 0.5*("
                    f"0.5*((V(vin,gnd)-{vdrop_v:g})+{vout_v:g} - "
                    f"sqrt(((V(vin,gnd)-{vdrop_v:g})-{vout_v:g})^2 + 1e-4)) + "
                    f"sqrt((0.5*((V(vin,gnd)-{vdrop_v:g})+{vout_v:g} - "
                    f"sqrt(((V(vin,gnd)-{vdrop_v:g})-{vout_v:g})^2 + 1e-4)))^2 + 1e-6))"
                ),
                "Vsense n_reg n_int DC 0",
                f"Rout n_int vout {rout_ohm:g}",
                "B_iin vin gnd I = max(0, I(Vsense))",
                f".ends {model_name}",
            ]
        )
        note = (
            f"Tier-0 datasheet-synthesized LDO (Vout={vout_v:g}V, Vdrop={vdrop_v:g}V, "
            f"Iq={iq_a:g}A, Rout={rout_ohm:g}ohm)."
        )
    elif kind == "mosfet":
        vth_v = float(clean_params.get("vth_v", 1.5))
        rds_on_ohm = max(1e-3, float(clean_params.get("rds_on_ohm", 0.05)))
        is_pmos = vth_v < 0.0
        mos_type = "PMOS" if is_pmos else "NMOS"
        rd = max(5e-4, rds_on_ohm * 0.5)
        kp = max(0.05, 1.0 / (rd * 3.0))
        int_mos = f"M_{model_name}_INT"
        int_bd = f"D_{model_name}_BD"
        body_diode = f"Dbody D S {int_bd}" if is_pmos else f"Dbody S D {int_bd}"

        pin_order = ["D", "G", "S"]
        card = "\n".join(
            [
                f"* Datasheet-synthesized {mos_type} {part_name} (Vth={vth_v:g}V, Rds_on={rds_on_ohm:g}ohm)",
                f".subckt {model_name} D G S",
                "Rg G Gi 3.0",
                "Rgs Gi S 1e10",
                f"M1 Di Gi S S {int_mos}",
                f"Rd D Di {rd:.6g}",
                body_diode,
                f".model {int_mos} {mos_type}(LEVEL=1 VTO={vth_v:g} KP={kp:.6g} LAMBDA=0.015 CGSO=250p CGDO=60p)",
                f".model {int_bd} D(IS=1e-11 RS=0.05 N=1.1 BV=40 IBV=250u CJO=80p)",
                f".ends {model_name}",
            ]
        )
        note = f"Tier-0 datasheet-synthesized {mos_type} (Vth={vth_v:g}V, Rds_on={rds_on_ohm:g}ohm)."
    elif kind == "diode":
        vf_v = max(0.15, float(clean_params.get("vf_v", 0.7)))
        rs_ohm = max(1e-3, float(clean_params.get("rs_ohm", 0.5)))
        n_val = 1.1 if vf_v < 0.45 else 1.5
        i_ref = 0.01
        vt = 0.02585
        v_j = max(0.05, vf_v - i_ref * rs_ohm)
        is_val = min(1e-3, max(1e-24, i_ref / math.exp(min(50.0, v_j / (n_val * vt)))))
        int_d = f"D_{model_name}_INT"

        pin_order = ["A", "K"]
        card = "\n".join(
            [
                f"* Datasheet-synthesized diode {part_name} (Vf={vf_v:g}V, Rs={rs_ohm:g}ohm)",
                f".subckt {model_name} A K",
                f"D1 A K {int_d}",
                f".model {int_d} D(IS={is_val:.4e} N={n_val:g} RS={rs_ohm:g} BV=100 IBV=1m CJO=15p)",
                f".ends {model_name}",
            ]
        )
        note = f"Tier-0 datasheet-synthesized diode (Vf={vf_v:g}V, Rs={rs_ohm:g}ohm)."
    else:
        raise ValueError(f"Unsupported datasheet synthesis kind: {kind!r}")

    verified = False
    if verify_with_ngspice:
        _smoke_test_subckt(kind, model_name, card, clean_params)
        verified = True

    reg_dir = get_registry_dir(registry_dir)
    reg_dir.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{_safe_filename(part_name)}_{kind}.sub"
    (reg_dir / stored_filename).write_text(card + "\n", encoding="utf-8")

    entry = CustomModelEntry(
        part_name=part_name.strip(),
        canonical_key=canonical_key,
        model_name=model_name,
        part_type=kind,
        spice_prefix="X",
        pin_order=pin_order,
        pin_count=len(pin_order),
        source="datasheet_synthesis",
        file_path=stored_filename,
        card=card,
        params=clean_params,
        verified_with_ngspice=verified,
        notes=[note],
    )

    entries = _load_registry_index(reg_dir)
    entries[canonical_key] = entry
    _save_registry_index(reg_dir, entries)
    return entry


def lookup_custom_model(
    part_name: str,
    *,
    registry_dir: Path | None = None,
) -> CustomModelEntry | None:
    """Look up a Tier-0 custom model in ``registry_dir`` (default ``.qpd_models/``)."""
    if not part_name or not part_name.strip():
        return None
    key = normalize_part_key(part_name)
    if not key:
        return None

    reg_dir = get_registry_dir(registry_dir)
    entries = _load_registry_index(reg_dir)
    if not entries:
        return None

    if key in entries:
        return _hydrate_card(entries[key], reg_dir)

    # Secondary check: longest canonical prefix match (len >= 4)
    best_entry: CustomModelEntry | None = None
    best_len = 0
    for alias_key, entry in entries.items():
        if len(alias_key) >= 4 and key.startswith(alias_key) and len(alias_key) > best_len:
            best_entry = entry
            best_len = len(alias_key)

    if best_entry is not None:
        return _hydrate_card(best_entry, reg_dir)
    return None


def list_custom_models(registry_dir: Path | None = None) -> list[CustomModelEntry]:
    """Return all registered Tier-0 custom SPICE models in ``registry_dir``."""
    reg_dir = get_registry_dir(registry_dir)
    entries = _load_registry_index(reg_dir)
    return [_hydrate_card(entry, reg_dir) for entry in entries.values()]
