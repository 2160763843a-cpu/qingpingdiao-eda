"""LCSC SMT Basic-Library part matching & BOM ECO diff builder (curated offline catalog).

Provides verified LCSC C-part numbers for common JLCEDA / JLCPCB SMT Basic Parts (0603
E24 resistors and MLCC/tantalum capacitors) using a curated built-in offline catalog.
When ``prefer_online=True``, safely probes local ``lceda-pro`` CLI readiness and
gracefully falls back to the offline catalog without raising errors.
"""
from __future__ import annotations

from typing import Any

from qingpingdiao.analysis.schemas import BomEcoItem
from qingpingdiao.eda.eprj3_parser import parse_engineering_value

# Curated JLCPCB / LCSC SMT Basic Library catalog (verified C-numbers, 1% 0603 resistors & MLCC)
_LCSC_RESISTOR_0603_BASIC: dict[float, tuple[str, str, float]] = {
    10.0: ("C22859", "0603WAF100JT5E", 0.005),
    22.0: ("C23345", "0603WAF220JT5E", 0.005),
    33.0: ("C23140", "0603WAF330JT5E", 0.005),
    47.0: ("C23182", "0603WAF470JT5E", 0.005),
    51.0: ("C23193", "0603WAF510JT5E", 0.005),
    100.0: ("C22775", "0603WAF1000T5E", 0.005),
    220.0: ("C22962", "0603WAF2200T5E", 0.005),
    330.0: ("C23138", "0603WAF3300T5E", 0.005),
    470.0: ("C23179", "0603WAF4700T5E", 0.005),
    510.0: ("C23191", "0603WAF5100T5E", 0.005),
    620.0: ("C23222", "0603WAF6200T5E", 0.006),
    680.0: ("C23231", "0603WAF6800T5E", 0.005),
    1000.0: ("C21190", "0603WAF1001T5E", 0.005),
    1500.0: ("C22843", "0603WAF1501T5E", 0.005),
    1600.0: ("C22813", "0603WAF1601T5E", 0.006),
    2000.0: ("C22975", "0603WAF2001T5E", 0.005),
    2200.0: ("C4190", "0603WAF2201T5E", 0.005),
    2400.0: ("C22995", "0603WAF2401T5E", 0.006),
    2700.0: ("C13167", "0603WAF2701T5E", 0.005),
    3000.0: ("C22979", "0603WAF3001T5E", 0.005),
    3300.0: ("C22978", "0603WAF3301T5E", 0.005),
    3900.0: ("C23018", "0603WAF3901T5E", 0.005),
    4700.0: ("C23162", "0603WAF4701T5E", 0.005),
    5100.0: ("C23186", "0603WAF5101T5E", 0.005),
    6800.0: ("C23212", "0603WAF6801T5E", 0.005),
    7500.0: ("C23241", "0603WAF7501T5E", 0.005),
    8200.0: ("C23254", "0603WAF8201T5E", 0.005),
    10000.0: ("C25804", "0603WAF1002T5E", 0.005),
    12000.0: ("C22790", "0603WAF1202T5E", 0.005),
    13000.0: ("C22797", "0603WAF1302T5E", 0.005),
    15000.0: ("C22809", "0603WAF1502T5E", 0.005),
    16000.0: ("C22814", "0603WAF1602T5E", 0.005),
    18000.0: ("C22828", "0603WAF1802T5E", 0.005),
    20000.0: ("C4184", "0603WAF2002T5E", 0.005),
    22000.0: ("C31850", "0603WAF2202T5E", 0.005),
    24000.0: ("C22959", "0603WAF2402T5E", 0.005),
    27000.0: ("C22967", "0603WAF2702T5E", 0.005),
    30000.0: ("C22977", "0603WAF3002T5E", 0.005),
    33000.0: ("C4216", "0603WAF3302T5E", 0.005),
    39000.0: ("C23017", "0603WAF3902T5E", 0.005),
    43000.0: ("C23151", "0603WAF4302T5E", 0.005),
    47000.0: ("C25819", "0603WAF4702T5E", 0.005),
    51000.0: ("C23183", "0603WAF5102T5E", 0.005),
    68000.0: ("C23230", "0603WAF6802T5E", 0.005),
    75000.0: ("C23240", "0603WAF7502T5E", 0.005),
    82000.0: ("C23253", "0603WAF8202T5E", 0.005),
    100000.0: ("C25803", "0603WAF1003T5E", 0.005),
}

_LCSC_CAPACITOR_BASIC: dict[float, tuple[str, str, str, str, float]] = {
    1e-9: ("C1588", "CL10B102KB8NNNC", "C0603", "50V X7R 10%", 0.012),
    10e-9: ("C57112", "0603B103K500NT", "C0603", "50V X7R 10%", 0.012),
    100e-9: ("C14663", "CC0603KRX7R9BB104", "C0603", "50V X7R 10%", 0.015),
    1e-6: ("C15849", "CL10A105KB8NNNC", "C0603", "50V X5R 10%", 0.025),
    10e-6: ("C15850", "CL21A106KAYNNNE", "C0805", "25V X5R 10%", 0.065),
    22e-6: ("C45783", "CL21A226MAQNNNE", "C0805", "25V X5R 20%", 0.12),
    100e-6: ("C16133", "TAJB107K006RNJ", "CASE-B_3528", "6.3V Tantalum", 0.65),
}


def _closest_key(target: float, table: dict[float, Any], max_rel_err: float = 0.06) -> float | None:
    if target <= 0:
        return None
    best_k: float | None = None
    best_err = float("inf")
    for k in table:
        err = abs(k - target) / target
        if err < best_err:
            best_err = err
            best_k = k
    return best_k if (best_k is not None and best_err <= max_rel_err) else None


def match_lcsc_part(
    designator: str,
    new_value: str,
    *,
    old_value: str = "",
    footprint: str = "",
    prefer_online: bool = False,
) -> BomEcoItem:
    """Match an ECO component value to a verified LCSC SMT Basic-Library part number."""
    prefix = ""
    for ch in designator.strip():
        if ch.isalpha():
            prefix = ch.upper()
            break

    # When prefer_online=True, safely probe local lceda-pro CLI availability and fall back
    # cleanly to the curated offline LCSC SMT Basic-Library catalog.
    if prefer_online:
        try:
            from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
            from qingpingdiao.eda.detector import detect_eda_cli

            install = detect_eda_cli()
            if install is not None:
                client = EdaCliClient(install.executable)
                _ = client.doctor()
        except (EdaCliError, OSError, RuntimeError):
            pass

    val_num = parse_engineering_value(new_value)

    if prefix == "R" and val_num is not None:
        k = _closest_key(val_num, _LCSC_RESISTOR_0603_BASIC, max_rel_err=0.06)
        if k is not None:
            cid, mpn, price = _LCSC_RESISTOR_0603_BASIC[k]
            return BomEcoItem(
                designator=designator,
                old_value=old_value,
                new_value=new_value,
                footprint=footprint or "R0603",
                lcsc_part=cid,
                mpn=mpn,
                basic_library=True,
                unit_price_cny=price,
                rating="1/10W ±1% 75V",
                source="offline_catalog",
            )
        # Never fabricate a synthetic C-part number; honestly mark as unlisted in offline catalog.
        return BomEcoItem(
            designator=designator,
            old_value=old_value,
            new_value=new_value,
            footprint=footprint or "R0603",
            lcsc_part="UNLISTED",
            mpn=f"0603 1% Resistor ({new_value}, verify C-part in LCSC)",
            basic_library=False,
            unit_price_cny=None,
            rating="1/10W ±1% 75V",
            source="offline_catalog",
        )

    if prefix == "C" and val_num is not None:
        k = _closest_key(val_num, _LCSC_CAPACITOR_BASIC, max_rel_err=0.12)
        if k is not None:
            cid, mpn, fp, rating, price = _LCSC_CAPACITOR_BASIC[k]
            return BomEcoItem(
                designator=designator,
                old_value=old_value,
                new_value=new_value,
                footprint=footprint or fp,
                lcsc_part=cid,
                mpn=mpn,
                basic_library=True,
                unit_price_cny=price,
                rating=rating,
                source="offline_catalog",
            )

    return BomEcoItem(
        designator=designator,
        old_value=old_value,
        new_value=new_value,
        footprint=footprint or "SMD",
        lcsc_part="MANUAL_SELECT",
        mpn=f"{designator} ({new_value})",
        basic_library=False,
        unit_price_cny=None,
        rating="Verify rating in LCSC",
        source="offline_catalog",
    )


def build_bom_eco_items(
    eco_changes: list[dict[str, Any]],
    *,
    footprints: dict[str, str] | None = None,
    prefer_online: bool = False,
) -> list[BomEcoItem]:
    """Convert raw ECO diff entries into LCSC-enriched BomEcoItem records."""
    fp_map = {k.upper(): v for k, v in (footprints or {}).items()}
    items: list[BomEcoItem] = []
    for ch in eco_changes:
        if not isinstance(ch, dict):
            continue
        des = str(ch.get("designator") or "").strip()
        new_v = str(ch.get("new_value") or ch.get("after") or ch.get("value") or "").strip()
        old_v = str(ch.get("old_value") or ch.get("before") or "").strip()
        if not des or not new_v:
            continue
        fp = str(ch.get("footprint") or fp_map.get(des.upper()) or "")
        items.append(
            match_lcsc_part(
                des,
                new_v,
                old_value=old_v,
                footprint=fp,
                prefer_online=prefer_online,
            )
        )
    return items
