"""3-tier SPICE model resolution engine for offline parsed schematics."""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from qingpingdiao.eda.eprj3_parser import format_spice_value, parse_engineering_value
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.builtin_models import lookup_builtin_model
from qingpingdiao.spice.model_registry import lookup_custom_model
from qingpingdiao.spice.schemas import ModelResolutionReport, ResolvedModel
from qingpingdiao.spice.subcircuit import is_digital_boundary_component

# Passive R/C/L designator regex
_PASSIVE_DES_RE = re.compile(r"^([RCL])\d*", re.IGNORECASE)

# Diode / MOSFET / BJT / IC / Interface designator prefixes
_DIODE_DES_RE = re.compile(r"^(?:D|LED|ZD|TVS)\d*", re.IGNORECASE)
_MOSFET_DES_RE = re.compile(r"^M\d+", re.IGNORECASE)
_TRANSISTOR_DES_RE = re.compile(r"^Q\d+", re.IGNORECASE)
_IC_DES_RE = re.compile(r"^(?:U|IC|VR|REG)\d+", re.IGNORECASE)
_CONNECTOR_DES_RE = re.compile(r"^(?:USB|J|P|CON|CONN|H|TP)\d+", re.IGNORECASE)
_SWITCH_DES_RE = re.compile(r"^(?:SW|S|KEY|BTN)\d+", re.IGNORECASE)

# LCSC / EIA passive manufacturer part code patterns (e.g. CC0603KRX7R9BB104 -> 100nF, 0603B103K500NT -> 10nF)
_EIA_CAP_CODE_RE = re.compile(
    r"(?:^|[^0-9])(?:[A-Z]{1,4})?(\d{2})([0-6])(?:[JKMFGBCDZ]\d{2,3}[A-Z0-9]*$|$)",
    re.IGNORECASE,
)
_LCSC_CAP_INLINE_RE = re.compile(r"(?:0402|0603|0805|1206)[A-Z](\d{2})([0-6])[A-Z]", re.IGNORECASE)
_LCSC_RES_CODE_RE = re.compile(r"(?:^|[^0-9])(\d{2,3})([0-5])(?:[FJG]\b|$)", re.IGNORECASE)


def decode_lcsc_passive_value(raw: str, prefix: str) -> str | None:
    """Decode common LCSC / EIA passive part numbers into SPICE engineering strings.

    Examples:
        - ``CC0603KRX7R9BB104`` (C) -> ``100n``
        - ``0603B103K500NT`` (C)    -> ``10n``
        - ``0603WAF1002T5E`` (R)    -> ``10k``
    """
    text = (raw or "").strip().upper()
    if not text:
        return None

    if prefix == "C":
        m = _LCSC_CAP_INLINE_RE.search(text)
        if not m:
            m = _EIA_CAP_CODE_RE.search(text)
        if m:
            sig = int(m.group(1))
            exp = int(m.group(2))
            if 10 <= sig <= 99:
                pf_val = sig * (10**exp)
                return format_spice_value(pf_val * 1e-12)
    elif prefix == "R":
        # UNI-ROYAL 4-digit (0603WAF1002T5E, 0805W8F1002T5E_C17414) -> 100 * 10^2 = 10k
        m_waf4 = re.search(r"W[A842]F(\d{3})(\d)", text)
        if m_waf4:
            ohms = int(m_waf4.group(1)) * (10 ** int(m_waf4.group(2)))
            return format_spice_value(float(ohms))
        # UNI-ROYAL 3-digit (0603WAF220JT5E) -> 22 * 10^0 = 22
        m_waf3 = re.search(r"W[A842]F(\d{2})(\d)[A-Z]", text)
        if m_waf3:
            ohms = int(m_waf3.group(1)) * (10 ** int(m_waf3.group(2)))
            return format_spice_value(float(ohms))
        # Yageo RT/RC series (RT0603BRD0720KL -> 20k, RT0603BRD071KL -> 1k, RC0603FR-074K7L -> 4.7k)
        m_yageo = re.search(r"(?:RT|RC)\d{4}[A-Z]{2,3}-?07(\d+(?:[RKM]\d*)?[RKM]?)L\b", text)
        if m_yageo:
            tok = m_yageo.group(1)
            try:
                return format_spice_value(parse_engineering_value(tok))
            except ValueError:
                pass
        m_r = re.search(r"(?:^|[^A-Z0-9])(\d+)R(\d+)(?:[^A-Z0-9]|$)", text)
        if m_r:
            return format_spice_value(float(f"{m_r.group(1)}.{m_r.group(2)}"))
    return None

# Keyword heuristics for Tier 2 behavioral macro detection
_MOSFET_KEYWORDS = (
    "MOS",
    "NMOS",
    "PMOS",
    "FET",
    "IRF",
    "IRL",
    "AO34",
    "AO44",
    "SI23",
    "BSS",
    "FQP",
    "DMG",
    "CSD",
    "2N70",
    "FDN",
    "NTR",
    "BS170",
    "NCE",
    "HYG",
    "STP",
    "IPD",
    "BSC",
    "FDS",
    "AON",
    "SUD",
    "CRST",
)
_MOSFET_PREFIX_RE = re.compile(r"(?<![A-Z0-9])AP\d")
_PMOS_KEYWORDS = ("PMOS", "P-CH", "PCH", "AO3401", "SI2301", "BSS84", "IRF9", "FQP27P", "9540")
_PNP_KEYWORDS = ("PNP", "8550", "3906", "2907", "BC55", "BC327", "BC857", "MMBT3906", "A1015")

_OPAMP_KEYWORDS = (
    "OPAMP",
    "OP-AMP",
    "OPA",
    "LM324",
    "LM358",
    "LM741",
    "UA741",
    "TL07",
    "TL08",
    "NE5532",
    "AD8",
    "MCP60",
    "OP07",
    "LMV3",
    "TSV",
    "INA1",
    "INA2",
    "MAX4",
)
_BUCK_KEYWORDS = (
    "BUCK",
    "STEPDOWN",
    "STEP-DOWN",
    "DCDC",
    "DC-DC",
    "MP1584",
    "MP2307",
    "MP2315",
    "TPS54",
    "TPS56",
    "LM2596",
    "LM2576",
    "XL4015",
    "XL1509",
    "SY808",
    "SY812",
    "ETA14",
)
_LDO_KEYWORDS = (
    "LDO",
    "1117",
    "7805",
    "7812",
    "7809",
    "7808",
    "78L",
    "6206",
    "6211",
    "RT9193",
    "LP2985",
    "TPS7",
    "AP2112",
    "XC6206",
    "HT7333",
    "HT7533",
    "HT7550",
    "MCP1700",
    "MIC52",
)


def _safe_spice_name(text: str, prefix: str = "X") -> str:
    """Convert an arbitrary string into a valid ngspice identifier."""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", text.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = "MACRO"
    if not cleaned[0].isalpha() or not cleaned.upper().startswith(f"{prefix.upper()}_"):
        cleaned = f"{prefix}_{cleaned}"
    return cleaned


def _candidate_part_strings(comp: SchematicComponent) -> list[str]:
    """Return ordered non-empty candidate part/value strings for a component."""
    candidates: list[str] = []
    for val in (
        comp.value,
        comp.manufacturer_part,
        comp.attributes.get("Manufacturer Part", ""),
        comp.attributes.get("MPN", ""),
        comp.attributes.get("Device", ""),
        comp.attributes.get("Model", ""),
        comp.attributes.get("Name", ""),
    ):
        s = (val or "").strip()
        if s and s not in candidates:
            candidates.append(s)
    return candidates


def _infer_voltage_from_text(text: str, default: float = 3.3) -> tuple[float, bool]:
    """Infer an output or Zener voltage (in volts) from a part string if present."""
    upper = text.upper()
    # Explicit patterns like "3V3", "5V0", "1V8", "12V", "3.3V", "-3.3", "_5.0"
    m_vkm = re.search(r"(?<![A-Z0-9])(\d+)V(\d+)(?![0-9])", upper)
    if m_vkm:
        return float(f"{m_vkm.group(1)}.{m_vkm.group(2)}"), True

    m_v = re.search(r"(?<![0-9])(\d+(?:\.\d+)?)V(?![A-Z0-9])", upper)
    if m_v:
        return float(m_v.group(1)), True

    m_dash = re.search(r"[-_](\d+\.\d+)(?:[^0-9]|$)", upper)
    if m_dash:
        return float(m_dash.group(1)), True

    # Common fixed-regulator codes
    for pattern, volts in (
        (r"7805|78L05|50M|7550|P502", 5.0),
        (r"7812|78L12", 12.0),
        (r"7809|78L09", 9.0),
        (r"7808|78L08", 8.0),
        (r"P332|7333|7533|C33|A33|33M|33TR", 3.3),
        (r"P182|C18|18M", 1.8),
        (r"P252|C25|25M", 2.5),
    ):
        if re.search(pattern, upper):
            return volts, True

    return default, False


# ---------------------------------------------------------------------------
# Tier 2 Behavioral Macro Synthesizers (all ngspice-47 verified .subckt cards)
# ---------------------------------------------------------------------------


def synthesize_diode_macro(
    model_name: str,
    spec: dict[str, Any],
    raw_value: str,
) -> tuple[str, list[str], list[str]]:
    """Synthesize a parameterized ngspice-47 diode behavioral .subckt."""
    upper = raw_value.upper()
    subkind = str(spec.get("part_type", "")).lower()
    if subkind not in ("led", "zener", "schottky"):
        if "LED" in upper:
            subkind = "led"
        elif any(k in upper for k in ("ZENER", "BZX", "MMSZ", "1N47", "1N52", "ZD")):
            subkind = "zener"
        elif any(k in upper for k in ("SCHOTTKY", "SS", "MBR", "BAT", "1N58", "SK")):
            subkind = "schottky"
        else:
            subkind = "diode"

    assumptions: list[str] = [
        f"Tier 2 synthesized {subkind} behavioral .subckt macro-model for '{raw_value or model_name}'."
    ]

    if subkind == "led":
        is_val = float(spec.get("is", 1.2e-19))
        n_val = float(spec.get("n", 1.85))
        rs_val = float(spec.get("rs", 4.5))
        bv_val = float(spec.get("bv", 5.0))
        cjo_val = float(spec.get("cjo", 20e-12))
        assumptions.append(f"Assumed LED parameters: Vf~1.9V (IS={is_val:g}, N={n_val}, RS={rs_val}).")
    elif subkind == "zener":
        inferred_vz, found_vz = _infer_voltage_from_text(raw_value, default=5.1)
        bv_val = float(spec.get("bv", spec.get("vz", inferred_vz)))
        is_val = float(spec.get("is", 1e-14))
        n_val = float(spec.get("n", 1.05))
        rs_val = float(spec.get("rs", 5.0))
        cjo_val = float(spec.get("cjo", 150e-12))
        src_note = "inferred from part name" if (found_vz and "bv" not in spec and "vz" not in spec) else (
            "from custom_specs" if ("bv" in spec or "vz" in spec) else "defaulted to 5.1V"
        )
        assumptions.append(f"Assumed Zener breakdown BV={bv_val}V ({src_note}), RS={rs_val} ohm.")
    elif subkind == "schottky":
        is_val = float(spec.get("is", 3.0e-5))
        n_val = float(spec.get("n", 1.08))
        rs_val = float(spec.get("rs", 0.06))
        bv_val = float(spec.get("bv", 40.0))
        cjo_val = float(spec.get("cjo", 100e-12))
        assumptions.append(f"Assumed Schottky parameters: low Vf~0.35V (IS={is_val:g}, BV={bv_val}V).")
    else:
        is_val = float(spec.get("is", 2.5e-9))
        n_val = float(spec.get("n", 1.75))
        rs_val = float(spec.get("rs", 0.5))
        bv_val = float(spec.get("bv", 100.0))
        cjo_val = float(spec.get("cjo", 5e-12))
        assumptions.append(
            f"Assumed generic silicon diode parameters: IS={is_val:g}, N={n_val}, RS={rs_val}, BV={bv_val}V."
        )

    int_model = f"D_{model_name}_INT"
    card = "\n".join(
        [
            f".subckt {model_name} A K",
            f"D1 A K {int_model}",
            (
                f".model {int_model} D(IS={is_val:g} N={n_val:g} RS={rs_val:g} "
                f"BV={bv_val:g} IBV=1m CJO={cjo_val:g})"
            ),
            f".ends {model_name}",
        ]
    )
    return card, ["A", "K"], assumptions


def synthesize_mosfet_macro(
    model_name: str,
    spec: dict[str, Any],
    raw_value: str,
) -> tuple[str, list[str], list[str]]:
    """Synthesize a parameterized ngspice-47 3-pin NMOS/PMOS behavioral .subckt."""
    upper = raw_value.upper()
    pt = str(spec.get("part_type", "")).lower()
    channel = str(spec.get("channel", "")).lower()
    if channel not in ("n", "p"):
        if pt == "pmos" or any(k in upper for k in _PMOS_KEYWORDS):
            channel = "p"
        else:
            channel = "n"

    is_pmos = channel == "p"
    mos_type = "PMOS" if is_pmos else "NMOS"
    default_vto = -1.5 if is_pmos else 1.5
    vto = float(spec.get("vto", default_vto))
    if is_pmos and vto > 0:
        vto = -vto
    kp = float(spec.get("kp", 5.0))
    rd = float(spec.get("rds_on", 0.05)) * 0.5
    rg = float(spec.get("rg", 5.0))
    bv = float(spec.get("bv", 40.0))
    cgso = float(spec.get("cgs", 200e-12))
    cgdo = float(spec.get("cgd", 50e-12))

    int_mos = f"M_{model_name}_INT"
    int_bd = f"D_{model_name}_BD"
    body_diode = f"Dbody D S {int_bd}" if is_pmos else f"Dbody S D {int_bd}"

    card = "\n".join(
        [
            f".subckt {model_name} D G S",
            f"Rg G Gi {rg:g}",
            "Rgs Gi S 1e10",
            f"M1 Di Gi S S {int_mos}",
            f"Rd D Di {max(1e-4, rd):g}",
            body_diode,
            (
                f".model {int_mos} {mos_type}(LEVEL=1 VTO={vto:g} KP={kp:g} LAMBDA=0.015 "
                f"CGSO={cgso:g} CGDO={cgdo:g})"
            ),
            f".model {int_bd} D(IS=1e-11 RS=0.05 N=1.1 BV={bv:g} IBV=250u CJO=80p)",
            f".ends {model_name}",
        ]
    )
    assumptions = [
        f"Tier 2 synthesized {mos_type} behavioral .subckt macro-model for '{raw_value or model_name}'.",
        f"Assumed VTO={vto:g}V, KP={kp:g} A/V^2, Rd={rd:g} ohm, BV={bv:g}V.",
    ]
    return card, ["D", "G", "S"], assumptions


def synthesize_bjt_macro(
    model_name: str,
    spec: dict[str, Any],
    raw_value: str,
) -> tuple[str, list[str], list[str]]:
    """Synthesize a parameterized ngspice-47 3-pin NPN/PNP behavioral .subckt."""
    upper = raw_value.upper()
    pt = str(spec.get("part_type", "")).lower()
    polarity = str(spec.get("polarity", "")).lower()
    if polarity not in ("npn", "pnp"):
        if pt == "pnp" or any(k in upper for k in _PNP_KEYWORDS):
            polarity = "pnp"
        else:
            polarity = "npn"

    bf = float(spec.get("bf", 200.0))
    vaf = float(spec.get("vaf", 70.0))
    is_val = float(spec.get("is", 1.5e-14))
    int_q = f"Q_{model_name}_INT"

    card = "\n".join(
        [
            f".subckt {model_name} C B E",
            f"Q1 C B E {int_q}",
            (
                f".model {int_q} {polarity.upper()}(IS={is_val:g} BF={bf:g} VAF={vaf:g} "
                "RB=10 RC=1 RE=0.2 CJE=15p CJC=8p TF=400p)"
            ),
            f".ends {model_name}",
        ]
    )
    assumptions = [
        f"Tier 2 synthesized {polarity.upper()} BJT behavioral .subckt macro-model for '{raw_value or model_name}'.",
        f"Assumed BF={bf:g}, VAF={vaf:g}V, IS={is_val:g}A.",
    ]
    return card, ["C", "B", "E"], assumptions


def synthesize_opamp_macro(
    model_name: str,
    spec: dict[str, Any],
    raw_value: str,
) -> tuple[str, list[str], list[str]]:
    """Synthesize a parameterized ngspice-47 5-pin op-amp behavioral .subckt."""
    gbw_hz = float(spec.get("gbw_hz", 1e6))
    aol_db = float(spec.get("aol_db", 100.0))
    rin = float(spec.get("rin", 1e9))
    rout = float(spec.get("rout", 50.0))
    v_head = float(spec.get("v_headroom", 0.5))
    v_foot = float(spec.get("v_footroom", 0.1))
    rq = float(spec.get("rq", 10e3))

    aol_lin = 10.0 ** (aol_db / 20.0)
    rpole = 1e6
    gm = aol_lin / rpole
    f_pole = max(0.1, gbw_hz / aol_lin)
    cpole = 1.0 / (2.0 * math.pi * rpole * f_pole)

    card = "\n".join(
        [
            f".subckt {model_name} inp inn vcc vee out",
            f"Rin inp inn {rin:g}",
            f"Ricmp inp vee {max(rin, 1e9):g}",
            f"Ricmn inn vee {max(rin, 1e9):g}",
            f"Rq vcc vee {rq:g}",
            f"G1 0 n_gain inp inn {gm:.6g}",
            f"Rpole n_gain 0 {rpole:g}",
            f"Cpole n_gain 0 {cpole:.6g}",
            (
                f"B_out n_drv 0 V = 0.5*((V(vcc)-{v_head:g})+(V(vee)+{v_foot:g})) + "
                f"0.5*max(0.1, (V(vcc)-{v_head:g})-(V(vee)+{v_foot:g}))*"
                f"tanh(V(n_gain)/max(0.05, 0.5*((V(vcc)-{v_head:g})-(V(vee)+{v_foot:g}))))"
            ),
            f"Rout n_drv out {rout:g}",
            f".ends {model_name}",
        ]
    )
    assumptions = [
        f"Tier 2 synthesized op-amp behavioral .subckt macro-model for '{raw_value or model_name}'.",
        (
            f"Assumed GBW={gbw_hz:g}Hz, Aol={aol_db:g}dB, Rin={rin:g} ohm, Rout={rout:g} ohm, "
            f"output headroom=({v_head:g}V, {v_foot:g}V)."
        ),
    ]
    return card, ["IN+", "IN-", "VCC", "VEE", "OUT"], assumptions


def synthesize_ldo_macro(
    model_name: str,
    spec: dict[str, Any],
    raw_value: str,
) -> tuple[str, list[str], list[str]]:
    """Synthesize a parameterized ngspice-47 3-pin LDO behavioral .subckt."""
    inferred_vout, found_v = _infer_voltage_from_text(raw_value, default=3.3)
    vout = float(spec.get("vout", inferred_vout))
    vdrop = float(spec.get("vdrop", 0.3))
    rout = float(spec.get("rout", 0.05))
    riq = float(spec.get("riq", 10e3))

    v_src = (
        "from custom_specs"
        if "vout" in spec
        else ("inferred from part name" if found_v else "defaulted to 3.3V")
    )
    card = "\n".join(
        [
            f".subckt {model_name} vin gnd vout",
            f"Riq vin gnd {riq:g}",
            (
                f"B_vreg n_reg gnd V = 0.5*("
                f"0.5*((V(vin,gnd)-{vdrop:g})+{vout:g} - "
                f"sqrt(((V(vin,gnd)-{vdrop:g})-{vout:g})^2 + 1e-4)) + "
                f"sqrt((0.5*((V(vin,gnd)-{vdrop:g})+{vout:g} - "
                f"sqrt(((V(vin,gnd)-{vdrop:g})-{vout:g})^2 + 1e-4)))^2 + 1e-6))"
            ),
            "Vsense n_reg n_int DC 0",
            f"Rout n_int vout {rout:g}",
            "B_iin vin gnd I = max(0, I(Vsense))",
            f".ends {model_name}",
        ]
    )
    assumptions = [
        f"Tier 2 synthesized LDO behavioral .subckt macro-model for '{raw_value or model_name}'.",
        f"Assumed Vout={vout:g}V ({v_src}), Vdrop={vdrop:g}V, Rout={rout:g} ohm.",
    ]
    return card, ["IN", "GND", "OUT"], assumptions


def synthesize_buck_macro(
    model_name: str,
    spec: dict[str, Any],
    raw_value: str,
) -> tuple[str, list[str], list[str]]:
    """Synthesize a parameterized ngspice-47 4-pin averaged Buck converter .subckt."""
    vref = float(spec.get("vref", 0.8))
    eff = min(0.99, max(0.5, float(spec.get("eff", 0.88))))
    max_duty = min(0.98, max(0.5, float(spec.get("max_duty", 0.90))))
    rout = float(spec.get("rout", 0.05))
    riq = float(spec.get("riq", 10e3))

    card = "\n".join(
        [
            f".subckt {model_name} vin gnd vout fb",
            "Rfb_in fb gnd 1e7",
            f"Riq vin gnd {riq:g}",
            f"B_err n_err gnd V = 1000*({vref:g} - V(fb,gnd))",
            "Rcomp n_err n_ctrl 1k",
            "Ccomp n_ctrl gnd 10n",
            (
                f"B_vout n_reg gnd V = 0.5*max(0.05, {max_duty:g}*max(0, V(vin,gnd)))*"
                f"(1 + tanh((V(n_ctrl,gnd) - 0.5*max(0.05, {max_duty:g}*max(0, V(vin,gnd))))/"
                f"max(0.05, 0.5*{max_duty:g}*max(0, V(vin,gnd)))))"
            ),
            "Vsense n_reg n_int DC 0",
            f"Rout n_int vout {rout:g}",
            (
                f"B_iin vin gnd I = max(0, I(Vsense)*max(0, V(vout,gnd))/"
                f"({eff:g}*max(1.0, V(vin,gnd))))"
            ),
            f".ends {model_name}",
        ]
    )
    assumptions = [
        f"Tier 2 synthesized averaged Buck converter behavioral .subckt macro-model for '{raw_value or model_name}'.",
        f"Assumed Vref={vref:g}V, efficiency={eff * 100:.1f}%, max_duty={max_duty:g}, Rout={rout:g} ohm.",
    ]
    return card, ["VIN", "GND", "VOUT", "FB"], assumptions


# ---------------------------------------------------------------------------
# Classification & Resolution Engine
# ---------------------------------------------------------------------------


def _detect_tier2_category(
    comp: SchematicComponent,
    spec: dict[str, Any],
) -> str | None:
    """Detect whether a component maps to a supported Tier 2 behavioral macro category."""
    hint = str(spec.get("part_type") or spec.get("type") or spec.get("category") or "").strip().lower()
    if hint in ("diode", "led", "zener", "schottky"):
        return "diode"
    if hint in ("mosfet", "nmos", "pmos", "fet"):
        return "mosfet"
    if hint in ("bjt", "npn", "pnp"):
        return "bjt"
    if hint in ("opamp", "op-amp", "op_amp", "amplifier"):
        return "opamp"
    if hint in ("ldo", "regulator", "linear_regulator"):
        return "ldo"
    if hint in ("buck", "dcdc", "dc-dc", "step_down", "converter"):
        return "buck"

    # Digital boundary ICs (MCUs, I2C/SPI current/ADC/DAC monitors like INA226, ADS1115)
    # must never be misclassified as pure analog Tier-2 macros.
    if is_digital_boundary_component(comp):
        return None

    des = comp.designator.strip()
    combined_upper = " ".join(_candidate_part_strings(comp)).upper()

    if _DIODE_DES_RE.match(des):
        return "diode"
    if _MOSFET_DES_RE.match(des):
        return "mosfet"
    if _TRANSISTOR_DES_RE.match(des):
        if any(k in combined_upper for k in _MOSFET_KEYWORDS) or _MOSFET_PREFIX_RE.search(combined_upper):
            return "mosfet"
        return "bjt"

    if _IC_DES_RE.match(des) or combined_upper:
        if any(k in combined_upper for k in _OPAMP_KEYWORDS):
            return "opamp"
        if any(k in combined_upper for k in _BUCK_KEYWORDS):
            return "buck"
        if any(k in combined_upper for k in _LDO_KEYWORDS):
            return "ldo"

    return None


def _resolve_passive(
    comp: SchematicComponent,
    prefix: str,
    warnings: list[str],
) -> ResolvedModel:
    part_type_map = {"R": "resistor", "C": "capacitor", "L": "inductor"}
    raw_val = (comp.value or comp.spice_value or "").strip()
    spice_val = comp.spice_value or ""
    assumptions: list[str] = []

    if not spice_val:
        candidates = [raw_val, *_candidate_part_strings(comp)]
        for cand in candidates:
            if not cand:
                continue
            try:
                numeric = parse_engineering_value(cand)
                spice_val = format_spice_value(numeric)
                break
            except ValueError:
                decoded = decode_lcsc_passive_value(cand, prefix)
                if decoded:
                    spice_val = decoded
                    assumptions.append(
                        f"Decoded LCSC/EIA passive code {cand!r} -> {decoded}."
                    )
                    break

    if not spice_val and raw_val:
        warnings.append(
            f"{comp.designator}: passive {part_type_map[prefix]} has unparseable value {raw_val!r}."
        )
        assumptions.append(f"Unparseable passive value {raw_val!r}; manual value required.")
    elif not spice_val and not raw_val:
        warnings.append(f"{comp.designator}: passive {part_type_map[prefix]} is missing a value.")
        assumptions.append("Missing passive value.")

    return ResolvedModel(
        designator=comp.designator,
        raw_value=raw_val,
        part_type=part_type_map[prefix],
        spice_prefix=prefix,
        model_name=spice_val,
        subckt_or_model_card="",
        confidence="passive_native",
        assumptions=assumptions,
        pin_order=["1", "2"],
    )


def resolve_models(
    schematic: SchematicModel,
    custom_specs: dict[str, dict[str, Any]] | None = None,
    *,
    registry_dir: Path | None = None,
) -> ModelResolutionReport:
    """Resolve SPICE models for every component in a schematic using the tiered engine.

    Tiers:
    - passive_native: Native R/C/L components with engineering values.
    - Tier 0 (custom registry): Persistent vendor ``.lib``/``.sub`` or datasheet-synthesized
      models in ``.qpd_models/`` (checked before Tier 1 built-ins).
    - tier1_library: Curated, ngspice-47-verified .model/.subckt library matches.
    - tier2_behavioral_macro: Parameterized behavioral .subckt macro-model for unknown
      diodes, MOSFETs, BJTs, op-amps, LDOs, or Buck converters.
    - tier3_missing: Unknown digital/proprietary ICs with no specs (never silently guessed).
    """
    specs_map = custom_specs or {}
    models: list[ResolvedModel] = []
    missing_designators: list[str] = []
    warnings: list[str] = []

    for comp in schematic.components:
        des = comp.designator.strip()
        spec: dict[str, Any] = specs_map.get(des) or specs_map.get(comp.value) or {}
        raw_val = (comp.value or comp.manufacturer_part or "").strip()

        # 0. Native passives (R, C, L) and mechanical interfaces (connectors / switches)
        explicit_pt = str(spec.get("part_type") or "").strip().lower()
        passive_hint = {"resistor": "R", "capacitor": "C", "inductor": "L"}.get(explicit_pt)
        m_passive = _PASSIVE_DES_RE.match(des)
        if passive_hint or (m_passive and not explicit_pt and not _CONNECTOR_DES_RE.match(des) and not _DIODE_DES_RE.match(des)):
            prefix = passive_hint or m_passive.group(1).upper()  # type: ignore[union-attr]
            models.append(_resolve_passive(comp, prefix, warnings))
            continue

        if _CONNECTOR_DES_RE.match(des) and not explicit_pt and "card" not in spec:
            models.append(
                ResolvedModel(
                    designator=des,
                    raw_value=raw_val or comp.footprint or "connector",
                    part_type="connector",
                    spice_prefix="",
                    model_name="",
                    subckt_or_model_card="",
                    confidence="passive_native",
                    assumptions=[f"Mechanical connector/header {des}: passive interface excluded from active SPICE netlist."],
                    pin_order=[p.pin_number for p in comp.pins],
                )
            )
            continue

        if _SWITCH_DES_RE.match(des) and not explicit_pt and "card" not in spec:
            r_on = str(spec.get("ron", "0.05"))
            models.append(
                ResolvedModel(
                    designator=des,
                    raw_value=raw_val or "SW_CLOSED",
                    part_type="switch",
                    spice_prefix="R",
                    model_name=r_on,
                    subckt_or_model_card="",
                    confidence="passive_native",
                    assumptions=[f"Mechanical switch {des} modeled as closed contact resistance ({r_on} ohm between pins 1-2)."],
                    pin_order=["1", "2"],
                )
            )
            continue

        # 1. Explicit user-supplied raw SPICE card in custom_specs
        if "card" in spec and isinstance(spec["card"], str) and spec["card"].strip():
            model_name = str(spec.get("model_name") or _safe_spice_name(des, "X"))
            spice_prefix = str(spec.get("spice_prefix") or "X")
            pin_order = [str(p) for p in spec.get("pin_order", [])]
            models.append(
                ResolvedModel(
                    designator=des,
                    raw_value=raw_val,
                    part_type=explicit_pt or "custom",
                    spice_prefix=spice_prefix,
                    model_name=model_name,
                    subckt_or_model_card=spec["card"].strip(),
                    confidence="tier2_behavioral_macro",
                    assumptions=[f"User-provided SPICE card via custom_specs for {des}."],
                    pin_order=pin_order,
                )
            )
            continue

        # 2. Tier 0 persistent custom registry & Tier 1 curated library match
        # (unless custom_specs overrides behavioral params)
        has_behavioral_override = bool(
            spec and any(k not in ("part_name", "model_name") for k in spec)
        )
        if not has_behavioral_override:
            lookup_candidates = list(_candidate_part_strings(comp))
            if "part_name" in spec:
                lookup_candidates.insert(0, str(spec["part_name"]))

            # Tier 0: persistent custom SPICE model registry (overrides Tier 1 built-ins)
            tier0_entry = None
            for cand in lookup_candidates:
                tier0_entry = lookup_custom_model(cand, registry_dir=registry_dir)
                if tier0_entry is not None:
                    break

            if tier0_entry is not None:
                models.append(
                    ResolvedModel(
                        designator=des,
                        raw_value=raw_val or tier0_entry.part_name,
                        part_type=tier0_entry.part_type,
                        spice_prefix=tier0_entry.spice_prefix,
                        model_name=tier0_entry.model_name,
                        subckt_or_model_card=tier0_entry.card,
                        confidence="tier1_library",
                        assumptions=list(tier0_entry.notes)
                        or [
                            f"Tier-0 custom registry model ({tier0_entry.source}) for {tier0_entry.part_name}."
                        ],
                        pin_order=list(tier0_entry.pin_order),
                    )
                )
                continue

            # Tier 1: curated built-in library
            tier1_entry = None
            for cand in lookup_candidates:
                tier1_entry = lookup_builtin_model(cand)
                if tier1_entry is not None:
                    break

            if tier1_entry is not None:
                models.append(
                    ResolvedModel(
                        designator=des,
                        raw_value=raw_val or tier1_entry.canonical_name,
                        part_type=tier1_entry.part_type,
                        spice_prefix=tier1_entry.spice_prefix,
                        model_name=tier1_entry.model_name,
                        subckt_or_model_card=tier1_entry.card,
                        confidence="tier1_library",
                        assumptions=list(tier1_entry.notes),
                        pin_order=list(tier1_entry.pin_order),
                    )
                )
                continue

        # 3. Tier 2 behavioral macro synthesis
        category = _detect_tier2_category(comp, spec)
        if category is not None:
            model_name = _safe_spice_name(f"{des}_{raw_val or category}", "X")
            if category == "diode":
                card, pins, assumptions = synthesize_diode_macro(model_name, spec, raw_val)
            elif category == "mosfet":
                card, pins, assumptions = synthesize_mosfet_macro(model_name, spec, raw_val)
            elif category == "bjt":
                card, pins, assumptions = synthesize_bjt_macro(model_name, spec, raw_val)
            elif category == "opamp":
                card, pins, assumptions = synthesize_opamp_macro(model_name, spec, raw_val)
            elif category == "ldo":
                card, pins, assumptions = synthesize_ldo_macro(model_name, spec, raw_val)
            else:
                card, pins, assumptions = synthesize_buck_macro(model_name, spec, raw_val)

            models.append(
                ResolvedModel(
                    designator=des,
                    raw_value=raw_val,
                    part_type=category,
                    spice_prefix="X",
                    model_name=model_name,
                    subckt_or_model_card=card,
                    confidence="tier2_behavioral_macro",
                    assumptions=assumptions,
                    pin_order=pins,
                )
            )
            continue

        # 4. Tier 3 missing (unknown complex digital/proprietary IC — never silently guess)
        missing_designators.append(des)
        warn_msg = (
            f"{des} ({raw_val or 'unknown part'}): no SPICE model available (tier3_missing). "
            f"Provide custom_specs['{des}'] with behavioral parameters or an external SPICE card."
        )
        warnings.append(warn_msg)
        models.append(
            ResolvedModel(
                designator=des,
                raw_value=raw_val,
                part_type="unknown_ic",
                spice_prefix="",
                model_name="",
                subckt_or_model_card="",
                confidence="tier3_missing",
                assumptions=[
                    "No Tier 1 library match and cannot safely infer a behavioral macro-model."
                ],
                pin_order=[p.pin_name or p.pin_number for p in comp.pins],
            )
        )

    return ModelResolutionReport(
        models=models,
        missing_designators=missing_designators,
        warnings=warnings,
    )
