"""Offline parser for EasyEDA Pro / JLCEDA Pro .eprj3 projects and .esch2 sheets."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
    StaticIssue,
)

# Ground net names (case-insensitive) normalized to SPICE node "0"
GROUND_NET_NAMES: frozenset[str] = frozenset(
    {
        "GND",
        "AGND",
        "DGND",
        "PGND",
        "GNDA",
        "GNDD",
        "GND_POWER",
        "GND_SIGNAL",
        "VSS",
        "0",
    }
)

# Common power rail naming pattern (case-insensitive)
_POWER_NET_RE = re.compile(
    r"^("
    r"VCC|VDD|VEE|VPP|VBUS|VBAT|VSYS|VREF|VIN|"
    r"AVCC|DVCC|AVDD|DVDD|PVDD|VCC_\w+|VDD_\w+|"
    r"[+-]?\d+(?:\.\d+)?V\d*|"
    r"[+-]?\d+V\d+"
    r")$",
    re.IGNORECASE,
)

# Passive R/C/L designators that must carry a valid engineering value
# (including R_CC1, C_PWR_IN, L_PWR, and polarized/electrolytic cap prefixes CA/CE/CT/CD/CX/CY)
_RCL_DESIGNATOR_RE = re.compile(
    r"^(?:([RCL])(?:\d+|_[A-Za-z0-9_]+)|(C)[AETDXY](?:\d+|_[A-Za-z0-9_]+))",
    re.IGNORECASE,
)


def _rcl_designator_kind(designator: str) -> str | None:
    """Return 'R', 'C', or 'L' if designator denotes a passive component, else None."""
    m = _RCL_DESIGNATOR_RE.match((designator or "").strip())
    if not m:
        return None
    return (m.group(1) or m.group(2)).upper()

# Placeholders that indicate an unset component value
_PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {"", "?", "RES", "CAP", "IND", "R?", "C?", "L?", "TBD", "N/A", "NONE"}
)

from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES as _DNP_COMPONENT_VALUES

# Pin names/types that explicitly denote a No-Connect (NC/DNC) pin
_NC_PIN_NAME_RE = re.compile(r"^(?:NC\d*|N\.?C\.?\d*|DNC\d*|NO[_\s-]?CONN(?:ECT)?)$", re.IGNORECASE)
_NC_PIN_TYPES: frozenset[str] = frozenset({"NC", "NO_CONNECT", "NOCONNECT", "NOT_CONNECTED", "UNCONNECTED"})

# Dynamic EasyEDA Pro attribute template reference, e.g. "={Manufacturer Part}"
_DYNAMIC_ATTR_RE = re.compile(r"^=\{([^}]+)\}$")

# SMD passive MPN decoders (only applied when designator matches R/C/L)
_SMD_RES_EIA_RE = re.compile(
    r"(?:"
    r"(?:0201|0402|0603|0805|1206|1210|2010|2512)W[0-9A-Z]{2}|"  # UNI-ROYAL e.g. 0603WAF5101T5E
    r"(?:FRC|FRH|RC|RT|RL|RM|RS)[-_]?\d{2,4}[A-Z]{1,4}[-]?\d{2}|"  # Yageo/FH e.g. RT0603BRD0720KL
    r"(?:FRC|FRH|RC|RS)[-_]?\d{2,4}[A-Z]|"  # FH e.g. RS-03K103FT, FRC0805J472, FRH0603B1001TS
    r"RS[-_]?\d{2}(?=0{3,4}[A-Z])"  # FH 0-ohm jumper e.g. RS-03000FT
    r")([0-9]+R[0-9]+|[0-9]{3,4})([KMG]?)[A-Z0-9]*$",
    re.IGNORECASE,
)
_SMD_RES_YAGEO_SHORT_RE = re.compile(
    r"(?:RC|RT|RL)(?:0201|0402|0603|0805|1206|2010|2512)[A-Z]{2,3}[-]?\d{2}([0-9]+(?:[RKM][0-9]*)?[KMG]?)[A-Z]$",
    re.IGNORECASE,
)
_SMD_CAP_MPN_RES = (
    # Samsung CL series: CL05A105KA5NQNC, CL10B104KB8NNNC, CL21A106KAYNNNE
    re.compile(r"^CL\d{2}[A-Z](\d{3}|\dR\d)[A-Z]", re.IGNORECASE),
    # Fenghua FCC / FH / 0603B104K500NT / CGA0805X5R106K500MT / CAI0603C0G120J500JT
    re.compile(r"^(?:FCC|FH|CGA|CAI|TCC|HGC)?(?:0201|0402|0603|0805|1206|1210)[A-Z0-9]{1,4}?(\d{3}|\dR\d)[A-Z]", re.IGNORECASE),
    # Walsin / FH FN series: FN18X103K500PSG
    re.compile(r"^FN\d{2}[A-Z](\d{3}|\dR\d)[A-Z]", re.IGNORECASE),
    # Yageo CC series: CC0603KRX7R9BB104, CC0805KRX7R9BB104
    re.compile(r"^CC(?:0201|0402|0603|0805|1206|1210)[A-Z0-9]{4,9}?(\d{3}|\dR\d)(?:$|[A-Z])", re.IGNORECASE),
    # Murata GRM series: GRM155R71C104KA88D
    re.compile(r"^GRM\d{2,3}[A-Z0-9]{3,5}(\d{3}|\dR\d)[A-Z]", re.IGNORECASE),
    # TDK C-series: C1608X7R1H104K080AA
    re.compile(r"^C(?:0603|1005|1608|2012|3216)[A-Z0-9]{4,6}(\d{3}|\dR\d)[A-Z]", re.IGNORECASE),
    # SMD aluminum electrolytic (EIA pF code): HV1H476M0607PZ (47uF), RV1E107M
    re.compile(r"^(?:HV|RV|EM|VT|MV|EV)\d[A-Z](\d{3})[A-Z]", re.IGNORECASE),
    # Radial aluminum electrolytic (EIA pF code): KM107M025D11RR0VH2FP0 (100uF)
    re.compile(
        r"^(?:KM|WH|ER|EK|EG|GF|GT|GL|WL|CD)(\d{3})[MK](?:\d{3}|[0-9][A-Z])[A-Z0-9]{2,}",
        re.IGNORECASE,
    ),
)
# Radial/SMD aluminum electrolytic with direct uF value:
# MA50V100M8X12 (100uF), 50TZV220M10X10.5 (220uF), 35YXJ2200M16X25 (2200uF), 50PX470MEFC10X20 (470uF)
_ALUM_CAP_DIRECT_UF_RES = (
    re.compile(
        r"^[A-Z]{2,4}\d{1,3}V(\d+(?:\.\d+)?|\d+R\d+)[MKJ][A-Z]{0,4}\d+(?:\.\d+)?[X*]\d+(?:\.\d+)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\d{1,3}(?:\.\d+)?[A-Z]{2,4}(\d+(?:\.\d+)?|\d+R\d+)[MKJ][A-Z]{0,4}\d+(?:\.\d+)?[X*]\d+(?:\.\d+)?",
        re.IGNORECASE,
    ),
)
# Radial aluminum electrolytic with EIA 3-digit uF code:
# RC025M101LO6.3*11TH-2A1E / RC025M101L06.3*11TH-2A1E (100uF 25V)
_ALUM_CAP_EIA_UF_RE = re.compile(
    r"^[A-Z]{2,3}\d{3}[MK](\d{3}|\dR\d)[A-Z0-9]{1,3}\d+(?:\.\d+)?[*X]\d+(?:\.\d+)?",
    re.IGNORECASE,
)
# Official plaintext parameter extractor for DEVICE Value / LCSC Part Name
_PLAINTEXT_RES_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(Meg|MEG|meg|M|k|K|m)?\s*(?:Ω|[Oo][Hh][Mm][Ss]?)(?![A-Za-z0-9])",
)
# Alloy shunt resistor milliohm notation (case-sensitive lowercase 'm' to avoid colliding with 'M'=mega)
_PLAINTEXT_RES_MILLIOHM_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*m[Rr](?![A-Za-z0-9])",
)
_PLAINTEXT_CAP_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(p|n|u|µ|μ|m)?\s*F\b",
    re.IGNORECASE,
)
_PLAINTEXT_IND_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(p|n|u|µ|μ|m)?\s*H\b",
    re.IGNORECASE,
)


def extract_plaintext_passive_value(text: str, designator: str = "") -> float | None:
    """Extract official plaintext R/C/L value from DEVICE Value or LCSC Part Name."""
    raw = (text or "").strip()
    if not raw:
        return None
    kind = _rcl_designator_kind(designator)
    if not kind:
        return None
    if kind == "R":
        m = _PLAINTEXT_RES_RE.search(raw)
        if m:
            num_s, unit_s = m.group(1), (m.group(2) or "")
        else:
            m_mr = _PLAINTEXT_RES_MILLIOHM_RE.search(raw)
            if not m_mr:
                return None
            num_s, unit_s = m_mr.group(1), "m"
    else:
        pat = _PLAINTEXT_CAP_RE if kind == "C" else _PLAINTEXT_IND_RE
        m = pat.search(raw)
        if not m:
            return None
        num_s, unit_s = m.group(1), (m.group(2) or "")
    try:
        val = parse_engineering_value(f"{num_s}{unit_s}")
    except ValueError:
        return None
    if kind == "R" and 0.0 < val <= 1e9:
        return val
    if kind == "C" and 1e-13 <= val <= 1.0:
        return val
    if kind == "L" and 1e-12 <= val <= 10.0:
        return val
    return None


_NON_IND_MPN_RE = re.compile(
    r"^(?:NCD\d{4}|WS281\d|SK6812|APA102|FCM\d|BLM\d|MPZ\d|UPZ\d|GZ\d{4}|CBG\d|FBMJ\d|FBMH\d)|LED",
    re.IGNORECASE,
)
_SMD_IND_MPN_RES = (
    # Multilayer chip inductors (Fenghua CMI/CMP, Sunlord SDCL/SDFL, TDK MLK/MLZ):
    # CMI160808J100KT (10uH), CMP321609UD1R0MT (1uH)
    re.compile(
        r"^(?:CMI|CMP|CMH|MLK|MLZ|SDCL|SDFL|MCI)\d{6}[A-Z]{1,2}(\d*R\d+|\d{3})[A-Z0-9]*$",
        re.IGNORECASE,
    ),
    # Molded power inductor series FTC: FTC252012S100MBCA (10uH), FTC252012S4R7MBCA (4.7uH)
    re.compile(r"^FTC\d{6}[A-Z]?(\d*R\d+|\d{3})[A-Z0-9]*$", re.IGNORECASE),
    # Molded power inductor series MPIH / APS: MPIH252010-4R7M-LF (4.7uH), APS0420M2R2A (2.2uH)
    re.compile(r"^(?:MPIH|APS)\d{4,6}[-_A-Z]?(\d*R\d+|\d{3})[A-Z0-9-]*$", re.IGNORECASE),
    # Generic SMD power inductors: FXL0530-4R7-M, SWPA4018S100MT
    re.compile(r"(?:[-_S])(\d+R\d+|\d{3})(?:[-_]?[A-Z]{1,4})?$", re.IGNORECASE),
)


def _decode_eia_code(code: str, base_unit: float) -> float | None:
    """Decode 3-digit (104), 4-digit (5101), or R-decimal (4R7) EIA code."""
    c = code.strip().upper()
    if "R" in c:
        try:
            return float(c.replace("R", ".")) * base_unit
        except ValueError:
            return None
    if c.isdigit() and len(c) in (3, 4):
        sig = int(c[:-1])
        exp = int(c[-1])
        if exp > 8:
            return None
        return float(sig) * (10.0**exp) * base_unit
    return None


def resolve_dynamic_attr_template(
    raw_value: str,
    attrs: dict[str, str],
    extra: dict[str, str] | None = None,
) -> str:
    """Expand EasyEDA Pro dynamic attribute references such as '={Manufacturer Part}'."""
    val = (raw_value or "").strip()
    if not val:
        return ""
    merged = {**(extra or {}), **attrs}
    for _ in range(2):
        m = _DYNAMIC_ATTR_RE.fullmatch(val)
        if not m:
            break
        ref_key = m.group(1).strip()
        target = merged.get(ref_key)
        if not target:
            # Case-insensitive fallback
            ref_low = ref_key.lower()
            for k, v in merged.items():
                if k.strip().lower() == ref_low and v:
                    target = v
                    break
        if not target or target.strip() == val:
            break
        val = target.strip()
    return val


def decode_smd_mpn_value(mpn: str, designator: str = "") -> float | None:
    """Decode resistance (Ohm), capacitance (F), or inductance (H) from common SMD MPNs."""
    token = (mpn or "").strip().split()[0] if mpn and mpn.strip() else ""
    if not token:
        return None
    # Strip appended LCSC part suffixes like CL21A106KAYNNNE_C15850
    token = re.sub(r"_C\d+$", "", token, flags=re.IGNORECASE)
    kind = _rcl_designator_kind(designator)
    if not kind:
        return None

    if kind == "R":
        m_y = _SMD_RES_YAGEO_SHORT_RE.fullmatch(token)
        if m_y:
            try:
                return parse_engineering_value(m_y.group(1))
            except ValueError:
                pass
        m_r = _SMD_RES_EIA_RE.search(token)
        if m_r:
            code, suffix = m_r.group(1), m_r.group(2).upper()
            if suffix:
                try:
                    return parse_engineering_value(f"{code}{suffix}")
                except ValueError:
                    pass
            val = _decode_eia_code(code, 1.0)
            if val is not None and 0.0 <= val <= 1e9:
                return val
        m_mr = _PLAINTEXT_RES_MILLIOHM_RE.search(token) or _PLAINTEXT_RES_MILLIOHM_RE.search(mpn.strip())
        if m_mr:
            try:
                val = parse_engineering_value(f"{m_mr.group(1)}m")
                if 0.0 < val <= 1e9:
                    return val
            except ValueError:
                pass
        return None

    if kind == "C":
        for pat in _SMD_CAP_MPN_RES:
            m_c = pat.search(token)
            if m_c:
                val = _decode_eia_code(m_c.group(1), 1e-12)  # EIA cap code is in pF
                if val is not None and 1e-13 <= val <= 1e-1:
                    return val
        for pat in _ALUM_CAP_DIRECT_UF_RES:
            m_al = pat.match(token)
            if m_al:
                try:
                    raw_uf = m_al.group(1).upper().replace("R", ".")
                    val = float(raw_uf) * 1e-6
                    if 1e-7 <= val <= 1.0:
                        return val
                except ValueError:
                    pass
        m_eia_uf = _ALUM_CAP_EIA_UF_RE.match(token)
        if m_eia_uf:
            val = _decode_eia_code(m_eia_uf.group(1), 1e-6)  # EIA cap code in uF
            if val is not None and 1e-7 <= val <= 1.0:
                return val
        return None

    if kind == "L":
        if _NON_IND_MPN_RE.search(token):
            return None
        for pat in _SMD_IND_MPN_RES:
            m_l = pat.search(token)
            if m_l:
                val = _decode_eia_code(m_l.group(1), 1e-6)  # EIA ind code is in uH
                if val is not None and 1e-10 <= val <= 1.0:
                    return val
        return None

    return None


def _is_truthy_flag(value: Any) -> bool:
    """Return True for EasyEDA Pro boolean flag values such as 'yes', 'true', '1', or True."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"yes", "true", "1", "on"}
    return False


def _is_nc_pin_metadata(pin_name: str, pin_type: str) -> bool:
    """Return True when a symbol pin's own name or electrical type marks it as NC/DNC."""
    if pin_type and pin_type.strip().upper() in _NC_PIN_TYPES:
        return True
    return bool(pin_name and _NC_PIN_NAME_RE.fullmatch(pin_name.strip()))

_SI_MULTIPLIERS: dict[str, float] = {
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "r": 1.0,
    "R": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "Meg": 1e6,
    "MEG": 1e6,
    "meg": 1e6,
    "G": 1e9,
}

# Standard number + optional SI prefix (e.g. "10k", "1.6k", "100n", "2.2Meg")
_STD_VAL_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(Meg|MEG|meg|[fpnuµμmrRkKMG]?)$")

# European/SMD RKM notation (e.g. "4k7", "1R5", "2M2", "4u7", "2n2", "3p3")
_RKM_VAL_RE = re.compile(r"^([0-9]+)(Meg|MEG|meg|[fpnuµμmrRkKMG])([0-9]+)$")

# Scientific notation (e.g. "1e3", "4.7e-6")
_SCI_VAL_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)[eE]([+-]?[0-9]+)$")


def _parse_single_value_token(token: str) -> float:
    s = token.strip()
    if not s:
        raise ValueError("Empty value string")

    # Strip common unit words/symbols (ohms, Farads, Henries)
    s = re.sub(r"(?:ohms?|Ω)$", "", s, flags=re.IGNORECASE).strip()
    # Strip trailing 'F' / 'H' / 'h', lowercase 'f' after SI prefix (e.g. "100nf"),
    # or 'R'/'r' after an SI prefix (e.g. "5mR", "10kR", "10MR", "2MegR").
    if len(s) >= 2 and (
        s[-1] in ("F", "H", "h")
        or (s[-1] == "f" and s[-2] in "pnuµμmkKMG")
        or (
            s[-1] in ("R", "r")
            and (s[-2] in "pnuµμmkKMG" or s[:-1].endswith(("Meg", "MEG", "meg")))
        )
    ):
        s = s[:-1].strip()

    m_sci = _SCI_VAL_RE.fullmatch(s)
    if m_sci:
        val = float(s)
        if val < 0:
            raise ValueError(f"Negative engineering value: {token!r}")
        return val

    m_rkm = _RKM_VAL_RE.fullmatch(s)
    if m_rkm:
        int_part, prefix, frac_part = m_rkm.groups()
        num = float(f"{int_part}.{frac_part}")
        return num * _SI_MULTIPLIERS[prefix]

    m_std = _STD_VAL_RE.fullmatch(s)
    if m_std:
        num = float(m_std.group(1))
        prefix = m_std.group(2)
        return num * _SI_MULTIPLIERS[prefix]

    raise ValueError(f"Unsupported engineering value string: {token!r}")


def parse_engineering_value(text: str) -> float:
    """Parse an engineering value string (e.g. '10k', '100nF', '4k7', '1R5') into SI float."""
    if not isinstance(text, str):
        raise TypeError(f"Expected string, got {type(text).__name__}")
    raw = text.strip()
    if not raw:
        raise ValueError("Empty engineering value string")

    try:
        return _parse_single_value_token(raw)
    except ValueError:
        # Handle annotations like "100nF 50V" or "10k 1%"
        parts = raw.split()
        if len(parts) > 1:
            return _parse_single_value_token(parts[0])
        raise


def format_spice_value(text: str | float) -> str:
    """Format an engineering value string or float into an ngspice-compatible value string."""
    val = float(text) if isinstance(text, (int, float)) else parse_engineering_value(text)
    if val < 0:
        raise ValueError(f"SPICE passive value must be non-negative, got {val}")
    if val == 0.0:
        return "0"
    if val >= 1e9:
        return f"{val / 1e9:g}G"
    if val >= 1e6:
        return f"{val / 1e6:g}Meg"
    if val >= 1e3:
        return f"{val / 1e3:g}k"
    if val >= 1.0:
        return f"{val:g}"
    if val >= 1e-3:
        return f"{val * 1e3:g}m"
    if val >= 1e-6:
        return f"{val * 1e6:g}u"
    if val >= 1e-9:
        return f"{val * 1e9:g}n"
    if val >= 1e-12:
        return f"{val * 1e12:g}p"
    return f"{val * 1e15:g}f"


def is_ground_net(name: str) -> bool:
    """Return True if the net name represents a ground reference domain."""
    return name.strip().upper() in GROUND_NET_NAMES


def is_power_net(name: str) -> bool:
    """Return True if the net name looks like a power rail (and is not ground)."""
    cleaned = name.strip()
    if not cleaned or is_ground_net(cleaned):
        return False
    return bool(_POWER_NET_RE.fullmatch(cleaned))


def sanitize_spice_node(name: str) -> str:
    """Convert a net name into a SPICE-safe node identifier."""
    if is_ground_net(name):
        return "0"
    return re.sub(r"\s+", "_", name.strip())


def _parse_y_axis_direction(body: dict[str, Any]) -> bool | None:
    """Return True for 'up', False for 'down', or None when yAxisDirection is absent."""
    raw = body.get("yAxisDirection")
    if not isinstance(raw, str):
        return None
    norm = raw.strip().lower()
    if norm == "up":
        return True
    if norm == "down":
        return False
    return None


def transform_pin_point(
    pin_x: float,
    pin_y: float,
    comp_x: float,
    comp_y: float,
    rotation: float = 0.0,
    is_mirror: bool = False,
    *,
    page_y_up: bool = True,
    sym_y_up: bool | None = None,
) -> tuple[int, int]:
    """Transform a symbol-local pin coordinate into sheet world coordinates.

    EasyEDA Pro `.esch2` sheets use Y-UP coordinates with counter-clockwise positive
    rotation, while `.epro2`/`.epru` archives use Y-DOWN coordinates with clockwise
    rotation (``-rotation``) and world-X mirroring after rotation. When symbol and
    page Y-axis directions differ, ``pin_y`` is inverted into the page's axis first.
    """
    effective_sym_y_up = page_y_up if sym_y_up is None else sym_y_up
    y = pin_y if (effective_sym_y_up == page_y_up) else -pin_y

    if page_y_up:
        x = -pin_x if is_mirror else pin_x
        rad = math.radians(rotation)
        rx = x * math.cos(rad) - y * math.sin(rad)
        ry = x * math.sin(rad) + y * math.cos(rad)
    else:
        rad = math.radians(-rotation)
        rx = pin_x * math.cos(rad) - y * math.sin(rad)
        ry = pin_x * math.sin(rad) + y * math.cos(rad)
        if is_mirror:
            rx = -rx

    return round(comp_x) + round(rx), round(comp_y) + round(ry)


@dataclass
class Esch2Record:
    """Single parsed line record from an .esch2 file."""

    line_index: int
    head: dict[str, Any]
    body: Any
    raw: str


@dataclass
class Esch2Document:
    """Single embedded document delimited by a DOCHEAD record."""

    head: dict[str, Any]
    records: list[Esch2Record] = field(default_factory=list)


@dataclass
class _SymbolPin:
    pin_id: str
    number: str
    name: str
    pin_type: str
    x: float
    y: float
    y_up: bool | None = None


@dataclass
class _SymbolInfo:
    uuid: str
    title: str = ""
    doc_type: int | None = None
    y_up: bool | None = None
    pins: list[_SymbolPin] = field(default_factory=list)


def parse_esch2_lines(path: Path) -> list[Esch2Record]:
    """Parse all non-empty .esch2 records, splitting on ONLY the first '||'."""
    records: list[Esch2Record] = []
    text = path.read_text(encoding="utf-8")
    for line_idx, raw in enumerate(text.splitlines()):
        if not raw.strip():
            continue
        sep = raw.find("||")
        if sep < 0:
            continue
        head = json.loads(raw[:sep])
        rest = raw[sep + 2 :].removesuffix("|")
        body = json.loads(rest) if rest else None
        records.append(Esch2Record(line_index=line_idx, head=head, body=body, raw=raw))
    return records


def split_documents(records: list[Esch2Record]) -> list[Esch2Document]:
    """Split a flat list of .esch2 records into DOCHEAD-delimited documents."""
    docs: list[Esch2Document] = []
    current: Esch2Document | None = None
    for rec in records:
        if rec.head.get("type") == "DOCHEAD":
            current = Esch2Document(head=rec.body if isinstance(rec.body, dict) else {})
            docs.append(current)
        elif current is not None:
            current.records.append(rec)
    return docs


def _point_on_segment(
    pt: tuple[int, int], a: tuple[int, int], b: tuple[int, int]
) -> bool:
    """Return True if integer point pt lies collinearly on segment a-b."""
    px, py = pt
    ax, ay = a
    bx, by = b
    if px < min(ax, bx) or px > max(ax, bx) or py < min(ay, by) or py > max(ay, by):
        return False
    # Cross product == 0 for collinearity
    return (bx - ax) * (py - ay) == (by - ay) * (px - ax)


class _PointUnionFind:
    """Disjoint-set structure over 2D integer schematic grid points."""

    def __init__(self) -> None:
        self._parent: dict[tuple[int, int], tuple[int, int]] = {}

    def find(self, pt: tuple[int, int]) -> tuple[int, int]:
        self._parent.setdefault(pt, pt)
        while self._parent[pt] != pt:
            self._parent[pt] = self._parent[self._parent[pt]]
            pt = self._parent[pt]
        return pt

    def union(self, a: tuple[int, int], b: tuple[int, int]) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # Deterministic root selection
            if ra < rb:
                self._parent[rb] = ra
            else:
                self._parent[ra] = rb

    def all_points(self) -> list[tuple[int, int]]:
        return list(self._parent.keys())


def _extract_embedded_libraries(
    docs: list[Esch2Document],
) -> tuple[dict[str, _SymbolInfo], dict[str, str], dict[str, dict[str, Any]]]:
    """Index embedded SYMBOL, FOOTPRINT, and DEVICE documents."""
    symbols: dict[str, _SymbolInfo] = {}
    footprints: dict[str, str] = {}
    devices: dict[str, dict[str, Any]] = {}

    for doc in docs:
        doc_type_str = doc.head.get("docType")
        uuid = str(doc.head.get("uuid") or "")
        if not uuid:
            continue

        if doc_type_str == "SYMBOL":
            info = _SymbolInfo(uuid=uuid)
            raw_pins: dict[str, tuple[float, float]] = {}
            pin_y_ups: dict[str, bool | None] = {}
            pin_nums: dict[str, str] = {}
            pin_names: dict[str, str] = {}
            pin_types: dict[str, str] = {}
            has_canvas = False
            canvas_y_up: bool | None = None

            for rec in doc.records:
                rtype = rec.head.get("type")
                body = rec.body
                if rtype == "META" and isinstance(body, dict):
                    info.title = str(body.get("title") or "")
                    dt = body.get("docType")
                    if isinstance(dt, int):
                        info.doc_type = dt
                elif rtype == "CANVAS" and isinstance(body, dict):
                    has_canvas = True
                    canvas_y_up = _parse_y_axis_direction(body) is True
                elif rtype == "PIN" and isinstance(body, dict):
                    pid = str(rec.head.get("id") or "")
                    raw_pins[pid] = (float(body.get("x", 0)), float(body.get("y", 0)))
                    pin_y_ups[pid] = _parse_y_axis_direction(body)
                elif rtype == "ATTR" and isinstance(body, dict):
                    parent_id = str(body.get("parentId") or "")
                    key = body.get("key")
                    val = body.get("value")
                    if parent_id and val is not None:
                        if key == "Pin Number":
                            pin_nums[parent_id] = str(val)
                        elif key == "Pin Name":
                            pin_names[parent_id] = str(val)
                        elif key == "Pin Type":
                            pin_types[parent_id] = str(val)

            if has_canvas:
                info.y_up = canvas_y_up
            else:
                explicit_pin_dirs = [d for d in pin_y_ups.values() if d is not None]
                if True in explicit_pin_dirs:
                    info.y_up = True
                elif False in explicit_pin_dirs:
                    info.y_up = False

            for idx, (pid, (px, py)) in enumerate(raw_pins.items(), start=1):
                pin_dir = pin_y_ups.get(pid)
                info.pins.append(
                    _SymbolPin(
                        pin_id=pid,
                        number=pin_nums.get(pid, str(idx)),
                        name=pin_names.get(pid, ""),
                        pin_type=pin_types.get(pid, ""),
                        x=px,
                        y=py,
                        y_up=pin_dir if pin_dir is not None else info.y_up,
                    )
                )
            symbols[uuid] = info

        elif doc_type_str == "FOOTPRINT":
            for rec in doc.records:
                if rec.head.get("type") == "META" and isinstance(rec.body, dict):
                    title = str(rec.body.get("title") or "")
                    if title:
                        footprints[uuid] = title
                    break

        elif doc_type_str == "DEVICE":
            for rec in doc.records:
                if rec.head.get("type") == "META" and isinstance(rec.body, dict):
                    devices[uuid] = rec.body
                    break

    return symbols, footprints, devices


def _resolve_footprint_name(
    footprint_attr: str,
    device_uuid: str,
    footprints: dict[str, str],
    devices: dict[str, dict[str, Any]],
) -> str:
    if footprint_attr and footprint_attr in footprints:
        return footprints[footprint_attr]
    dev = devices.get(device_uuid, {})
    dev_attrs = dev.get("attributes") if isinstance(dev.get("attributes"), dict) else {}
    fp_json = dev_attrs.get("FootprintName")
    if isinstance(fp_json, str) and fp_json.strip().startswith("{"):
        try:
            parsed = json.loads(fp_json)
            if isinstance(parsed, dict) and parsed.get("name"):
                return str(parsed["name"])
        except json.JSONDecodeError:
            pass
    return footprint_attr


def _parse_single_sheet(
    esch2_path: Path,
    *,
    sheet_name_override: str | None = None,
    scope_unnamed_nets: bool = False,
    default_page_y_up: bool = True,
) -> tuple[SchematicModel, set[str]]:
    """Parse a single .esch2 sheet and return (SchematicModel, explicit_net_names)."""
    records = parse_esch2_lines(esch2_path)
    docs = split_documents(records)
    symbols, footprints, devices = _extract_embedded_libraries(docs)

    sch_pages = [d for d in docs if d.head.get("docType") == "SCH_PAGE"]
    if not sch_pages:
        raise ValueError(f"No SCH_PAGE document found in {esch2_path}")
    sch_page = sch_pages[-1]

    sheet_name = sheet_name_override or esch2_path.stem
    attrs_by_parent: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}
    components_raw: list[tuple[str, dict[str, Any]]] = []
    wires: dict[str, list[tuple[tuple[int, int], tuple[int, int]]]] = {}
    no_connect_parent_ids: set[str] = set()
    no_connect_points: set[tuple[int, int]] = set()
    has_page_canvas = False
    page_canvas_y_up: bool | None = None
    saw_page_up = False
    saw_page_down = False

    for rec in sch_page.records:
        rtype = rec.head.get("type")
        body = rec.body
        if rtype == "META" and isinstance(body, dict):
            if not sheet_name_override and body.get("title"):
                sheet_name = str(body["title"])
        elif rtype == "CANVAS" and isinstance(body, dict):
            has_page_canvas = True
            page_canvas_y_up = _parse_y_axis_direction(body) is True
        elif rtype == "WIRE" and isinstance(body, dict):
            # WIRE is a coordinate-less grouping wrapper; real JLCEDA Pro .epro2/.epru
            # exports often leave stale ``"yAxisDirection": "up"`` on WIRE records even
            # after converting CANVAS/COMPONENT/LINE/SYMBOL geometry to Y-DOWN. Never
            # let WIRE override the sheet coordinate axis.
            pass
        elif rtype == "ATTR" and isinstance(body, dict) and body.get("parentId"):
            parent_id = str(body["parentId"])
            key = body.get("key")
            if isinstance(key, str) and key:
                attrs_by_parent.setdefault(parent_id, {})[key] = (rec.line_index, body)
                if key.strip().upper() == "NO_CONNECT" and _is_truthy_flag(body.get("value")):
                    no_connect_parent_ids.add(parent_id)
                    if body.get("x") is not None and body.get("y") is not None:
                        try:
                            no_connect_points.add(
                                (round(float(body["x"])), round(float(body["y"])))
                            )
                        except (TypeError, ValueError):
                            pass
        elif rtype in {"NO_CONNECT", "NOCONNECT", "NOT_CONNECTED"} and isinstance(body, dict):
            if body.get("x") is not None and body.get("y") is not None:
                try:
                    no_connect_points.add((round(float(body["x"])), round(float(body["y"]))))
                except (TypeError, ValueError):
                    pass
        elif rtype == "COMPONENT" and isinstance(body, dict):
            ydir = _parse_y_axis_direction(body)
            if ydir is True:
                saw_page_up = True
            elif ydir is False:
                saw_page_down = True
            components_raw.append((str(rec.head.get("id") or ""), body))
        elif rtype == "LINE" and isinstance(body, dict) and body.get("lineGroup"):
            ydir = _parse_y_axis_direction(body)
            if ydir is True:
                saw_page_up = True
            elif ydir is False:
                saw_page_down = True
            lg = str(body["lineGroup"])
            p1 = (round(float(body["startX"])), round(float(body["startY"])))
            p2 = (round(float(body["endX"])), round(float(body["endY"])))
            wires.setdefault(lg, []).append((p1, p2))

    if page_canvas_y_up is True or saw_page_up:
        page_y_up = True
    elif has_page_canvas or saw_page_down:
        page_y_up = False
    else:
        page_y_up = default_page_y_up

    uf = _PointUnionFind()
    point_net_names: dict[tuple[int, int], set[str]] = {}
    point_global_names: dict[tuple[int, int], set[str]] = {}
    point_power_flag_names: dict[tuple[int, int], set[str]] = {}
    connected_points: set[tuple[int, int]] = set()
    all_segments: list[tuple[tuple[int, int], tuple[int, int]]] = []

    # 1. Process wires & wire NET attributes
    for wid, segs in wires.items():
        wire_net: str | None = None
        net_attr = attrs_by_parent.get(wid, {}).get("NET")
        if net_attr is not None:
            raw_val = net_attr[1].get("value")
            if raw_val is not None and str(raw_val).strip():
                wire_net = str(raw_val).strip()

        for p1, p2 in segs:
            uf.union(p1, p2)
            connected_points.add(p1)
            connected_points.add(p2)
            all_segments.append((p1, p2))
            if wire_net:
                point_net_names.setdefault(p1, set()).add(wire_net)
                point_net_names.setdefault(p2, set()).add(wire_net)

    # 2. Classify components: power flags (docType 18) / net ports (docType 19) vs real parts
    parsed_parts_raw: list[dict[str, Any]] = []
    pin_coords_count: dict[tuple[int, int], int] = {}

    for cid, cbody in components_raw:
        cattrs = attrs_by_parent.get(cid, {})
        sym_uuid = str(cattrs["Symbol"][1].get("value") or "") if "Symbol" in cattrs else ""
        sym_info = symbols.get(sym_uuid)
        sym_doc_type = sym_info.doc_type if sym_info else None

        is_global_symbol = (
            "Global Net Name" in cattrs
            or sym_doc_type in (18, 19)
        )
        if is_global_symbol:
            gname_val = None
            if "Global Net Name" in cattrs:
                gname_val = cattrs["Global Net Name"][1].get("value")
            if not gname_val and "Name" in cattrs:
                gname_val = cattrs["Name"][1].get("value")
            gname = str(gname_val).strip() if gname_val is not None else ""

            cx = float(cbody.get("x", 0.0))
            cy = float(cbody.get("y", 0.0))
            rot = float(cbody.get("rotation", 0.0))
            mirror = bool(cbody.get("isMirror", False))

            anchor_pts: list[tuple[int, int]] = []
            if sym_info and sym_info.pins:
                for p in sym_info.pins:
                    anchor_pts.append(
                        transform_pin_point(
                            p.x,
                            p.y,
                            cx,
                            cy,
                            rot,
                            mirror,
                            page_y_up=page_y_up,
                            sym_y_up=p.y_up if p.y_up is not None else sym_info.y_up,
                        )
                    )
            else:
                anchor_pts.append((round(cx), round(cy)))

            for pt in anchor_pts:
                uf.find(pt)
                connected_points.add(pt)
                if gname:
                    point_net_names.setdefault(pt, set()).add(gname)
                    point_global_names.setdefault(pt, set()).add(gname)
                    if sym_doc_type == 18 and not is_ground_net(gname):
                        point_power_flag_names.setdefault(pt, set()).add(gname)
            continue

        # Skip drawing frames / title blocks without a Designator
        if "Designator" not in cattrs:
            continue
        des_val = cattrs["Designator"][1].get("value")
        designator = str(des_val).strip() if des_val is not None else ""
        if not designator:
            continue

        # Extract Value (prefer non-empty Value ATTR, else Name ATTR)
        value_attr_key = "Name"
        value_attr_line_index: int | None = None
        value_str = ""

        val_entry = cattrs.get("Value")
        name_entry = cattrs.get("Name")
        val_text = (
            str(val_entry[1].get("value")).strip()
            if val_entry and val_entry[1].get("value") is not None
            else ""
        )
        name_text = (
            str(name_entry[1].get("value")).strip()
            if name_entry and name_entry[1].get("value") is not None
            else ""
        )

        if val_entry and val_text:
            value_attr_key = "Value"
            value_attr_line_index = val_entry[0]
            value_str = val_text
        elif name_entry:
            value_attr_key = "Name"
            value_attr_line_index = name_entry[0]
            value_str = name_text
        elif val_entry:
            value_attr_key = "Value"
            value_attr_line_index = val_entry[0]
            value_str = val_text

        device_uuid = str(cattrs["Device"][1].get("value") or "") if "Device" in cattrs else ""
        fp_raw = str(cattrs["Footprint"][1].get("value") or "") if "Footprint" in cattrs else ""
        footprint = _resolve_footprint_name(fp_raw, device_uuid, footprints, devices)

        mfr_part = (
            str(cattrs["Manufacturer Part"][1].get("value") or "")
            if "Manufacturer Part" in cattrs
            else ""
        )
        sup_part = (
            str(cattrs["Supplier Part"][1].get("value") or "")
            if "Supplier Part" in cattrs
            else ""
        )

        attr_map: dict[str, str] = {}
        for k, (_, abody) in cattrs.items():
            v = abody.get("value")
            if v is not None and str(v) != "":
                attr_map[k] = str(v)

        dev_info = devices.get(device_uuid, {}) if device_uuid else {}
        dev_title = str(dev_info.get("title") or "")
        extra_refs = {
            "Manufacturer Part": mfr_part,
            "Supplier Part": sup_part,
            "Device": dev_title,
        }
        value_str = resolve_dynamic_attr_template(value_str, attr_map, extra_refs)
        if not value_str and mfr_part:
            value_str = mfr_part
        elif not value_str and dev_title:
            value_str = dev_title
        for ak in list(attr_map.keys()):
            if attr_map[ak].startswith("={"):
                attr_map[ak] = resolve_dynamic_attr_template(attr_map[ak], attr_map, extra_refs)

        cx = float(cbody.get("x", 0.0))
        cy = float(cbody.get("y", 0.0))
        rot = float(cbody.get("rotation", 0.0))
        mirror = bool(cbody.get("isMirror", False))

        pins_world: list[tuple[_SymbolPin, tuple[int, int]]] = []
        if sym_info:
            for p in sym_info.pins:
                wpt = transform_pin_point(
                    p.x,
                    p.y,
                    cx,
                    cy,
                    rot,
                    mirror,
                    page_y_up=page_y_up,
                    sym_y_up=p.y_up if p.y_up is not None else sym_info.y_up,
                )
                uf.find(wpt)
                pin_coords_count[wpt] = pin_coords_count.get(wpt, 0) + 1
                pins_world.append((p, wpt))

        numeric_val: float | None = None
        spice_val: str | None = None
        if value_str:
            try:
                numeric_val = parse_engineering_value(value_str)
                spice_val = format_spice_value(numeric_val)
            except ValueError:
                pass
        # 1) Prefer official plaintext parameters from DEVICE Value / LCSC Part Name / component attrs
        if numeric_val is None:
            for pt_cand in (
                attr_map.get("Value", ""),
                attr_map.get("LCSC Part Name", ""),
                str(dev_info.get("Value") or ""),
                str(dev_info.get("LCSC Part Name") or ""),
                str(dev_info.get("Resistance") or ""),
                str(dev_info.get("Capacitance") or ""),
                str(dev_info.get("Inductance") or ""),
                str(dev_info.get("Description") or ""),
                value_str,
            ):
                if not pt_cand:
                    continue
                try:
                    numeric_val = parse_engineering_value(pt_cand)
                except ValueError:
                    numeric_val = extract_plaintext_passive_value(pt_cand, designator)
                if numeric_val is not None:
                    spice_val = format_spice_value(numeric_val)
                    if not value_str:
                        value_str = spice_val
                    break
        # 2) Fallback to SMD MPN decoder
        if numeric_val is None:
            for candidate in (value_str, mfr_part, dev_title, sym_info.title if sym_info else ""):
                decoded = decode_smd_mpn_value(candidate, designator)
                if decoded is not None:
                    numeric_val = decoded
                    spice_val = format_spice_value(decoded)
                    if not value_str:
                        value_str = spice_val
                    break

        parsed_parts_raw.append(
            {
                "id": cid,
                "designator": designator,
                "value": value_str,
                "value_attr_key": value_attr_key,
                "value_attr_line_index": value_attr_line_index,
                "numeric_value": numeric_val,
                "spice_value": spice_val,
                "footprint": footprint,
                "symbol_uuid": sym_uuid,
                "device_uuid": device_uuid,
                "manufacturer_part": mfr_part,
                "supplier_part": sup_part,
                "position": (cx, cy),
                "rotation": rot,
                "is_mirror": mirror,
                "attributes": attr_map,
                "pins_world": pins_world,
            }
        )

    # 3. Union T-junctions: any point landing on the interior of a wire segment
    if all_segments:
        for pt in uf.all_points():
            for a, b in all_segments:
                if pt != a and pt != b and _point_on_segment(pt, a, b):
                    uf.union(pt, a)
                    connected_points.add(pt)

    # 4. Aggregate net names per connected island (root)
    root_net_names: dict[tuple[int, int], set[str]] = {}
    root_global_names: dict[tuple[int, int], set[str]] = {}
    root_power_flag_names: dict[tuple[int, int], set[str]] = {}

    for pt, names in point_net_names.items():
        root_net_names.setdefault(uf.find(pt), set()).update(names)
    for pt, names in point_global_names.items():
        root_global_names.setdefault(uf.find(pt), set()).update(names)
    for pt, names in point_power_flag_names.items():
        root_power_flag_names.setdefault(uf.find(pt), set()).update(names)

    issues: list[StaticIssue] = []
    root_canonical_name: dict[tuple[int, int], str] = {}
    explicit_net_names: set[str] = set()
    net_is_global: dict[str, bool] = {}
    net_is_power_flag: dict[str, bool] = {}

    for root in sorted({uf.find(pt) for pt in uf.all_points()}):
        names = root_net_names.get(root, set())
        gnames = root_global_names.get(root, set())
        pflags = root_power_flag_names.get(root, set())

        # Detect direct power-to-GND short on the same electrical island
        gnd_names = sorted(n for n in names if is_ground_net(n))
        pwr_names = sorted(n for n in names if is_power_net(n) or n in pflags)
        if gnd_names and pwr_names:
            issues.append(
                StaticIssue(
                    severity="error",
                    code="POWER_GND_SHORT",
                    message=(
                        f"Direct power-to-ground short detected between "
                        f"{', '.join(pwr_names)} and {', '.join(gnd_names)}"
                    ),
                    net=f"{pwr_names[0]}/{gnd_names[0]}",
                    sheet=sheet_name,
                )
            )

        if gnd_names:
            canonical = "GND" if "GND" in gnd_names else gnd_names[0]
            explicit_net_names.add(canonical)
        elif gnames:
            canonical = min(gnames)
            explicit_net_names.add(canonical)
        elif names:
            canonical = min(names)
            explicit_net_names.add(canonical)
        else:
            prefix = f"N_{sheet_name}" if scope_unnamed_nets else "N"
            canonical = f"{prefix}_{root[0]}_{root[1]}"

        root_canonical_name[root] = canonical
        if gnames:
            net_is_global[canonical] = True
        if pflags or is_power_net(canonical):
            net_is_power_flag[canonical] = True

    # 5. Build SchematicComponent and SchematicNet objects
    components: list[SchematicComponent] = []
    nets: dict[str, SchematicNet] = {}

    for part in parsed_parts_raw:
        pin_conns: list[PinConnection] = []
        for sym_pin, wpt in part["pins_world"]:
            root = uf.find(wpt)
            net_name = root_canonical_name[root]
            is_conn = (wpt in connected_points) or (pin_coords_count.get(wpt, 0) > 1)
            spice_node = sanitize_spice_node(net_name)

            pin_parent_id = f"{part['id']}-{sym_pin.pin_id}" if sym_pin.pin_id else ""
            is_no_connect = (
                (bool(pin_parent_id) and pin_parent_id in no_connect_parent_ids)
                or (wpt in no_connect_points)
                or _is_nc_pin_metadata(sym_pin.name, sym_pin.pin_type)
            )
            pin_conns.append(
                PinConnection(
                    pin_number=sym_pin.number,
                    pin_name=sym_pin.name,
                    pin_type=sym_pin.pin_type,
                    net_name=net_name,
                    spice_node=spice_node,
                    position=wpt,
                    connected=is_conn,
                    no_connect=is_no_connect,
                )
            )

            if net_name not in nets:
                gnd = is_ground_net(net_name)
                nets[net_name] = SchematicNet(
                    name=net_name,
                    spice_node=spice_node,
                    is_ground=gnd,
                    normalized_ground_domain="GND" if gnd else None,
                    is_power=(not gnd) and bool(net_is_power_flag.get(net_name, False)),
                    is_global=bool(net_is_global.get(net_name, False)),
                    members=[],
                    sheets=[sheet_name],
                )
            member_ref = f"{part['designator']}.{sym_pin.number}"
            if member_ref not in nets[net_name].members:
                nets[net_name].members.append(member_ref)

        # Sort pins deterministically by numeric pin number when possible
        pin_conns.sort(
            key=lambda p: (0, int(p.pin_number)) if p.pin_number.isdigit() else (1, p.pin_number)
        )

        comp = SchematicComponent(
            id=part["id"],
            designator=part["designator"],
            value=part["value"],
            value_attr_key=part["value_attr_key"],
            value_attr_line_index=part["value_attr_line_index"],
            numeric_value=part["numeric_value"],
            spice_value=part["spice_value"],
            footprint=part["footprint"],
            symbol_uuid=part["symbol_uuid"],
            device_uuid=part["device_uuid"],
            manufacturer_part=part["manufacturer_part"],
            supplier_part=part["supplier_part"],
            sheet_name=sheet_name,
            sheet_path=str(esch2_path),
            position=part["position"],
            rotation=part["rotation"],
            is_mirror=part["is_mirror"],
            pins=pin_conns,
            attributes=part["attributes"],
        )
        components.append(comp)

        # Static check: missing or unparseable value on passive R/C/L components
        # (explicit NC/DNP/DNI unpopulated markers are intentional and skipped)
        val_upper = comp.value.strip().upper()
        if (
            _RCL_DESIGNATOR_RE.match(comp.designator)
            and val_upper not in _DNP_COMPONENT_VALUES
            and (val_upper in _PLACEHOLDER_VALUES or comp.numeric_value is None)
        ):
                issues.append(
                    StaticIssue(
                        severity="warning",
                        code="MISSING_VALUE",
                        message=(
                            f"Passive component {comp.designator} has missing or "
                            f"unparseable value {comp.value!r}"
                        ),
                        component=comp.designator,
                        sheet=sheet_name,
                    )
                )

    for net in nets.values():
        net.members.sort()

    # Static check: floating pins (unconnected, or dangling unnamed stub wire with 1 pin)
    # Pins explicitly marked with EDA NO_CONNECT ('X') or named NC/DNC are exempt.
    for comp in components:
        for pin in comp.pins:
            if pin.no_connect:
                continue
            net_obj = nets.get(pin.net_name)
            is_unnamed_dangling = (
                pin.net_name not in explicit_net_names
                and net_obj is not None
                and len(net_obj.members) <= 1
                and not net_obj.is_global
            )
            if not pin.connected or is_unnamed_dangling:
                issues.append(
                    StaticIssue(
                        severity="warning",
                        code="FLOATING_PIN",
                        message=(
                            f"Pin {comp.designator}.{pin.pin_number} at {pin.position} "
                            f"is floating (unconnected)"
                        ),
                        component=comp.designator,
                        pin=pin.pin_number,
                        net=pin.net_name,
                        sheet=sheet_name,
                    )
                )

    model = SchematicModel(
        project_name=sheet_name,
        project_path=str(esch2_path),
        sheets=[sheet_name],
        components=components,
        nets=nets,
        issues=issues,
    )
    return model, explicit_net_names


def parse_esch2_sheet(esch2_path: str | Path) -> SchematicModel:
    """Parse a single EasyEDA Pro .esch2 schematic sheet into a SchematicModel."""
    path = Path(esch2_path)
    if not path.is_file():
        raise FileNotFoundError(f"Schematic sheet not found: {path}")
    model, _ = _parse_single_sheet(path, scope_unnamed_nets=False)
    return model


def resolve_project_sheets(project_path: str | Path) -> tuple[str, Path, list[tuple[str, Path]]]:
    """Resolve an .eprj3 file or project directory into (project_name, eprj3_file, sheets)."""
    p = Path(project_path)
    if p.is_dir():
        eprj_files = sorted(p.glob("*.eprj3"))
        if not eprj_files:
            raise FileNotFoundError(f"No .eprj3 file found in directory: {p}")
        eprj_file = eprj_files[0]
        project_dir = p
    elif p.is_file():
        eprj_file = p
        project_dir = p.parent
    else:
        raise FileNotFoundError(f"Project path not found: {p}")

    data = json.loads(eprj_file.read_text(encoding="utf-8"))
    project_name = str(data.get("name") or eprj_file.stem)
    profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
    schematics = profile.get("schematics") if isinstance(profile.get("schematics"), dict) else {}
    sheets_meta = profile.get("sheets") if isinstance(profile.get("sheets"), dict) else {}

    ordered_sheets: list[tuple[str, int, str, Path]] = []
    seen_paths: set[Path] = set()

    for sheet_info in sheets_meta.values():
        if not isinstance(sheet_info, dict):
            continue
        title = str(sheet_info.get("title") or "")
        sch_uuid = str(sheet_info.get("schematic_uuid") or "")
        z_index = int(sheet_info.get("zIndex", 0))
        sch_info = schematics.get(sch_uuid, {})
        sch_name = str(sch_info.get("name") or "Schematic1") if isinstance(sch_info, dict) else "Schematic1"
        if not title:
            continue
        candidate = project_dir / "sch" / sch_name / f"{title}.esch2"
        if candidate.is_file():
            resolved = candidate.resolve()
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                sheet_label = f"{sch_name}/{title}" if len(schematics) > 1 else title
                ordered_sheets.append((sch_name, z_index, sheet_label, candidate))

    ordered_sheets.sort(key=lambda item: (item[0], item[1], item[2]))
    result: list[tuple[str, Path]] = [(label, path) for _, _, label, path in ordered_sheets]

    # Fallback discovery if any .esch2 files exist under sch/ not indexed in profile
    sch_dir = project_dir / "sch"
    if sch_dir.is_dir():
        for cand in sorted(sch_dir.rglob("*.esch2")):
            resolved = cand.resolve()
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                rel_label = cand.relative_to(sch_dir).with_suffix("").as_posix()
                result.append((rel_label, cand))

    if not result:
        raise FileNotFoundError(f"No .esch2 schematic sheets found for project: {eprj_file}")

    return project_name, eprj_file, result


def parse_eprj3_project(project_path: str | Path) -> SchematicModel:
    """Parse an EasyEDA Pro .eprj3 project (or .epro2/.epru V3 archive) into a SchematicModel."""
    p = Path(project_path)
    if p.is_file() and p.suffix.lower() in {".epro2", ".epru"}:
        from qingpingdiao.eda.epro2_parser import parse_epro2_project

        sch, _ = parse_epro2_project(p)
        return sch

    project_name, eprj_file, sheet_entries = resolve_project_sheets(project_path)
    multi_sheet = len(sheet_entries) > 1

    all_sheets: list[str] = []
    all_components: list[SchematicComponent] = []
    merged_nets: dict[str, SchematicNet] = {}
    all_issues: list[StaticIssue] = []

    for sheet_label, esch2_path in sheet_entries:
        sheet_model, _ = _parse_single_sheet(
            esch2_path,
            sheet_name_override=sheet_label,
            scope_unnamed_nets=multi_sheet,
        )
        all_sheets.append(sheet_label)
        all_components.extend(sheet_model.components)
        all_issues.extend(sheet_model.issues)

        for net_name, net in sheet_model.nets.items():
            if net_name not in merged_nets:
                merged_nets[net_name] = net.model_copy(deep=True)
            else:
                existing = merged_nets[net_name]
                existing.is_global = existing.is_global or net.is_global
                existing.is_power = existing.is_power or net.is_power
                existing.is_ground = existing.is_ground or net.is_ground
                if existing.is_ground:
                    existing.normalized_ground_domain = "GND"
                    existing.spice_node = "0"
                for m in net.members:
                    if m not in existing.members:
                        existing.members.append(m)
                for s in net.sheets:
                    if s not in existing.sheets:
                        existing.sheets.append(s)

    for net in merged_nets.values():
        net.members.sort()

    return SchematicModel(
        project_name=project_name,
        project_path=str(eprj_file),
        sheets=all_sheets,
        components=all_components,
        nets=merged_nets,
        issues=all_issues,
    )
