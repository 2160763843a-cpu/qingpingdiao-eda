"""立创商城 / 嘉立创 SMT 基础库与扩展库离线选型及 BOM ECO CSV 导出器。

提供 100% 离线确定性的嘉立创 SMT 基础库（Basic，免换料费）与常用扩展库（Extended）料号目录，
覆盖 0402 / 0603 / 0805 封装 E24 常用 1% 贴片电阻与常用 MLCC / 钽电容，并支持：
- `is_basic` / `smt_library_type` / `unit_price_cny` 结构化元数据；
- `prefer_basic=True` 优先匹配嘉立创 SMT 基础库（免换料费）；
- `export_lcsc_bom_eco_csv()` 导出带 UTF-8 BOM（``utf-8-sig``）的嘉立创 SMT 导入格式 BOM ECO CSV。
"""
from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from qingpingdiao.analysis.schemas import BomEcoItem
from qingpingdiao.eda.eprj3_parser import parse_engineering_value

SMT_LIBRARY_BASIC = "SMT 基础库 Basic"
SMT_LIBRARY_EXTENDED = "扩展库 Extended"
SMT_LIBRARY_UNLISTED = "未收录（需立创商城人工核对）"

BOM_ECO_CSV_HEADERS: tuple[str, ...] = (
    "Comment",
    "Designator",
    "Footprint",
    "LCSC Part #",
    "SMT库类型",
    "原参数",
    "新参数",
    "变更说明",
)

_PACKAGE_RE = re.compile(r"(0402|0603|0805|1206|3528)")


class LcscCatalogEntry(BaseModel):
    """离线立创料号目录条目（含基础库/扩展库标识与参考单价）。"""

    category: Literal["resistor", "capacitor"]
    package: str
    nominal_value: float
    lcsc_part: str
    mpn: str
    footprint: str
    rating: str
    is_basic: bool = True
    smt_library_type: str = SMT_LIBRARY_BASIC
    unit_price_cny: float | None = None


class LcscBomEcoItem(BomEcoItem):
    """带嘉立创 SMT 库类型与中文变更说明的 BOM ECO 条目（完全兼容 ``BomEcoItem``）。"""

    is_basic: bool = True
    smt_library_type: str = SMT_LIBRARY_BASIC
    change_note: str = ""


# 保留 0603 基础库电阻原始映射（100% 向后兼容）
_LCSC_RESISTOR_0603_BASIC: dict[float, tuple[str, str, float]] = {
    10.0: ("C22859", "0603WAF100JT5E", 0.005),
    22.0: ("C23345", "0603WAF220JT5E", 0.005),
    33.0: ("C23140", "0603WAF330JT5E", 0.005),
    47.0: ("C23182", "0603WAF470JT5E", 0.005),
    51.0: ("C23193", "0603WAF510JT5E", 0.005),
    100.0: ("C22775", "0603WAF1000T5E", 0.005),
    120.0: ("C22787", "0603WAF1200T5E", 0.005),
    150.0: ("C22808", "0603WAF1500T5E", 0.005),
    200.0: ("C8218", "0603WAF2000T5E", 0.005),
    220.0: ("C22962", "0603WAF2200T5E", 0.005),
    330.0: ("C23138", "0603WAF3300T5E", 0.005),
    470.0: ("C23179", "0603WAF4700T5E", 0.005),
    510.0: ("C23191", "0603WAF5100T5E", 0.005),
    620.0: ("C23222", "0603WAF6200T5E", 0.006),
    680.0: ("C23231", "0603WAF6800T5E", 0.005),
    1000.0: ("C21190", "0603WAF1001T5E", 0.005),
    1200.0: ("C22765", "0603WAF1201T5E", 0.005),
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
    200000.0: ("C22958", "0603WAF2003T5E", 0.005),
    470000.0: ("C23178", "0603WAF4703T5E", 0.005),
    1000000.0: ("C22935", "0603WAF1004T5E", 0.005),
}

# 0402 嘉立创 SMT 基础库 1% 贴片电阻（厚声 Uni-Royal 0402WGF 系列）
_LCSC_RESISTOR_0402_BASIC: dict[float, tuple[str, str, float]] = {
    10.0: ("C25077", "0402WGF100JTCE", 0.004),
    22.0: ("C25092", "0402WGF220JTCE", 0.004),
    33.0: ("C25105", "0402WGF330JTCE", 0.004),
    47.0: ("C25118", "0402WGF470JTCE", 0.004),
    51.0: ("C25124", "0402WGF510JTCE", 0.004),
    100.0: ("C25076", "0402WGF1000TCE", 0.004),
    220.0: ("C25091", "0402WGF2200TCE", 0.004),
    330.0: ("C25104", "0402WGF3300TCE", 0.004),
    470.0: ("C25117", "0402WGF4700TCE", 0.004),
    510.0: ("C25123", "0402WGF5100TCE", 0.004),
    1000.0: ("C11702", "0402WGF1001TCE", 0.004),
    1500.0: ("C25867", "0402WGF1501TCE", 0.004),
    2000.0: ("C4109", "0402WGF2001TCE", 0.004),
    2200.0: ("C25879", "0402WGF2201TCE", 0.004),
    3300.0: ("C25890", "0402WGF3301TCE", 0.004),
    4700.0: ("C25900", "0402WGF4701TCE", 0.004),
    5100.0: ("C25905", "0402WGF5101TCE", 0.004),
    6800.0: ("C25911", "0402WGF6801TCE", 0.004),
    10000.0: ("C25744", "0402WGF1002TCE", 0.004),
    12000.0: ("C25752", "0402WGF1202TCE", 0.004),
    15000.0: ("C25756", "0402WGF1502TCE", 0.004),
    16000.0: ("C25758", "0402WGF1602TCE", 0.004),
    20000.0: ("C25765", "0402WGF2002TCE", 0.004),
    22000.0: ("C25768", "0402WGF2202TCE", 0.004),
    33000.0: ("C25779", "0402WGF3302TCE", 0.004),
    47000.0: ("C25792", "0402WGF4702TCE", 0.004),
    51000.0: ("C25794", "0402WGF5102TCE", 0.004),
    68000.0: ("C25798", "0402WGF6802TCE", 0.004),
    100000.0: ("C25741", "0402WGF1003TCE", 0.004),
    200000.0: ("C25764", "0402WGF2003TCE", 0.004),
    470000.0: ("C25791", "0402WGF4703TCE", 0.004),
    1000000.0: ("C26083", "0402WGF1004TCE", 0.004),
}

# 0805 嘉立创 SMT 基础库 1% 贴片电阻（厚声 Uni-Royal 0805W8F 系列）
_LCSC_RESISTOR_0805_BASIC: dict[float, tuple[str, str, float]] = {
    10.0: ("C17415", "0805W8F100JT5E", 0.008),
    22.0: ("C17560", "0805W8F220JT5E", 0.008),
    33.0: ("C17632", "0805W8F330JT5E", 0.008),
    47.0: ("C17713", "0805W8F470JT5E", 0.008),
    100.0: ("C17408", "0805W8F1000T5E", 0.008),
    220.0: ("C17557", "0805W8F2200T5E", 0.008),
    330.0: ("C17630", "0805W8F3300T5E", 0.008),
    470.0: ("C17710", "0805W8F4700T5E", 0.008),
    510.0: ("C17735", "0805W8F5100T5E", 0.008),
    1000.0: ("C17513", "0805W8F1001T5E", 0.008),
    1500.0: ("C4310", "0805W8F1501T5E", 0.008),
    2000.0: ("C17596", "0805W8F2001T5E", 0.008),
    2200.0: ("C17520", "0805W8F2201T5E", 0.008),
    3300.0: ("C17600", "0805W8F3301T5E", 0.008),
    4700.0: ("C17673", "0805W8F4701T5E", 0.008),
    5100.0: ("C17731", "0805W8F5101T5E", 0.008),
    10000.0: ("C17414", "0805W8F1002T5E", 0.008),
    15000.0: ("C17471", "0805W8F1502T5E", 0.008),
    16000.0: ("C17475", "0805W8F1602T5E", 0.008),
    20000.0: ("C4328", "0805W8F2002T5E", 0.008),
    22000.0: ("C17561", "0805W8F2202T5E", 0.008),
    33000.0: ("C17633", "0805W8F3302T5E", 0.008),
    47000.0: ("C17714", "0805W8F4702T5E", 0.008),
    51000.0: ("C17736", "0805W8F5102T5E", 0.008),
    100000.0: ("C149504", "0805W8F1003T5E", 0.008),
    1000000.0: ("C17514", "0805W8F1004T5E", 0.008),
}

# 0603 扩展库精密 E96 / 0.1% 薄膜电阻（用于非基础库阻值回退及 prefer_basic=False 对比）
_LCSC_RESISTOR_0603_EXTENDED: dict[float, tuple[str, str, str, float]] = {
    49.9: ("C22731", "0603WAF499JT5E", "1/10W ±1% 75V 扩展库", 0.012),
    12400.0: ("C22792", "0603WAF1242T5E", "1/10W ±1% 75V 扩展库", 0.012),
    16200.0: ("C22815", "0603WAF1622T5E", "1/10W ±1% 75V 扩展库", 0.012),
    24900.0: ("C22963", "0603WAF2492T5E", "1/10W ±1% 75V 扩展库", 0.012),
    49900.0: ("C23180", "0603WAF4992T5E", "1/10W ±1% 75V 扩展库", 0.012),
}

# 保留旧版电容基础库映射（默认封装兼容）
_LCSC_CAPACITOR_BASIC: dict[float, tuple[str, str, str, str, float]] = {
    1e-9: ("C1588", "CL10B102KB8NNNC", "C0603", "50V X7R ±10%", 0.012),
    10e-9: ("C57112", "0603B103K500NT", "C0603", "50V X7R ±10%", 0.012),
    100e-9: ("C14663", "CC0603KRX7R9BB104", "C0603", "50V X7R ±10%", 0.015),
    1e-6: ("C15849", "CL10A105KB8NNNC", "C0603", "50V X5R ±10%", 0.025),
    10e-6: ("C15850", "CL21A106KAYNNNE", "C0805", "25V X5R ±10%", 0.065),
    22e-6: ("C45783", "CL21A226MAQNNNE", "C0805", "25V X5R ±20%", 0.120),
    100e-6: ("C16133", "TAJB107K006RNJ", "CASE-B_3528", "6.3V 钽电容 ±10%", 0.650),
}

# 0402 / 0603 / 0805 扩展电容基础库表
_LCSC_CAPACITOR_0402_BASIC: dict[float, tuple[str, str, str, float]] = {
    10e-12: ("C32949", "CL05C100JB5NNNC", "50V C0G ±5%", 0.010),
    22e-12: ("C1555", "CL05C220JB5NNNC", "50V C0G ±5%", 0.010),
    100e-12: ("C1546", "CL05C101JB5NNNC", "50V C0G ±5%", 0.010),
    1e-9: ("C1523", "CL05B102KB5NNNC", "50V X7R ±10%", 0.010),
    10e-9: ("C15195", "CL05B103KB5NNNC", "50V X7R ±10%", 0.010),
    100e-9: ("C1525", "CL05B104KO5NNNC", "16V X7R ±10%", 0.010),
    1e-6: ("C52923", "CL05A105KA5NQNC", "25V X5R ±10%", 0.018),
    4.7e-6: ("C23733", "CL05A475MP5NRNC", "10V X5R ±20%", 0.032),
    10e-6: ("C15525", "CL05A106MQ5NUNC", "6.3V X5R ±20%", 0.045),
}

_LCSC_CAPACITOR_0603_EXTRA_BASIC: dict[float, tuple[str, str, str, float]] = {
    10e-12: ("C1644", "CL10C100JB8NNNC", "50V C0G ±5%", 0.012),
    22e-12: ("C1653", "CL10C220JB8NNNC", "50V C0G ±5%", 0.012),
    100e-12: ("C14858", "CL10C101JB8NNNC", "50V C0G ±5%", 0.012),
    4.7e-6: ("C19666", "CL10A475KO8NNNC", "16V X5R ±10%", 0.038),
    10e-6: ("C19702", "CL10A106KP8NNNC", "10V X5R ±10%", 0.048),
}

_LCSC_CAPACITOR_0805_EXTRA_BASIC: dict[float, tuple[str, str, str, float]] = {
    100e-9: ("C49678", "CL21B104KBCNNNC", "50V X7R ±10%", 0.018),
    1e-6: ("C28323", "CL21B105KBFNNNE", "50V X7R ±10%", 0.035),
    4.7e-6: ("C1779", "CL21A475KAFNNNE", "25V X5R ±10%", 0.055),
}


def _build_offline_catalog() -> list[LcscCatalogEntry]:
    """构建结构化的离线立创料号目录列表（供统一查询与单测校验）。"""
    entries: list[LcscCatalogEntry] = []

    for val, (cid, mpn, price) in _LCSC_RESISTOR_0603_BASIC.items():
        entries.append(
            LcscCatalogEntry(
                category="resistor",
                package="0603",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="R0603",
                rating="1/10W ±1% 75V",
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    for val, (cid, mpn, price) in _LCSC_RESISTOR_0402_BASIC.items():
        entries.append(
            LcscCatalogEntry(
                category="resistor",
                package="0402",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="R0402",
                rating="1/16W ±1% 50V",
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    for val, (cid, mpn, price) in _LCSC_RESISTOR_0805_BASIC.items():
        entries.append(
            LcscCatalogEntry(
                category="resistor",
                package="0805",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="R0805",
                rating="1/8W ±1% 150V",
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    for val, (cid, mpn, rating, price) in _LCSC_RESISTOR_0603_EXTENDED.items():
        entries.append(
            LcscCatalogEntry(
                category="resistor",
                package="0603",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="R0603",
                rating=rating,
                is_basic=False,
                smt_library_type=SMT_LIBRARY_EXTENDED,
                unit_price_cny=price,
            )
        )

    # 电容默认基础库（保持原始优先顺序）
    for val, (cid, mpn, fp, rating, price) in _LCSC_CAPACITOR_BASIC.items():
        pkg = extract_package_code(fp) or "0603"
        entries.append(
            LcscCatalogEntry(
                category="capacitor",
                package=pkg,
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint=fp,
                rating=rating,
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    for val, (cid, mpn, rating, price) in _LCSC_CAPACITOR_0402_BASIC.items():
        entries.append(
            LcscCatalogEntry(
                category="capacitor",
                package="0402",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="C0402",
                rating=rating,
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    for val, (cid, mpn, rating, price) in _LCSC_CAPACITOR_0603_EXTRA_BASIC.items():
        entries.append(
            LcscCatalogEntry(
                category="capacitor",
                package="0603",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="C0603",
                rating=rating,
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    for val, (cid, mpn, rating, price) in _LCSC_CAPACITOR_0805_EXTRA_BASIC.items():
        entries.append(
            LcscCatalogEntry(
                category="capacitor",
                package="0805",
                nominal_value=val,
                lcsc_part=cid,
                mpn=mpn,
                footprint="C0805",
                rating=rating,
                is_basic=True,
                smt_library_type=SMT_LIBRARY_BASIC,
                unit_price_cny=price,
            )
        )
    return entries


def extract_package_code(footprint: str) -> str:
    """从封装名（如 ``R0603``、``C0402``、``RES-SMD_0805``）中提取标准贴片封装代号。"""
    if not footprint:
        return ""
    m = _PACKAGE_RE.search(footprint)
    return m.group(1) if m else ""


OFFLINE_LCSC_CATALOG: tuple[LcscCatalogEntry, ...] = tuple(_build_offline_catalog())


def _closest_entry(
    target: float,
    entries: Sequence[LcscCatalogEntry],
    *,
    max_rel_err: float,
    prefer_basic: bool = True,
) -> LcscCatalogEntry | None:
    """按相对误差与基础库优先级从候选目录条目中选择最佳料号。"""
    if target <= 0 or not entries:
        return None

    within: list[tuple[float, int, LcscCatalogEntry]] = []
    for idx, entry in enumerate(entries):
        err = abs(entry.nominal_value - target) / target
        if err <= max_rel_err:
            within.append((err, idx, entry))
    if not within:
        return None

    if prefer_basic:
        # 优先在嘉立创 SMT 基础库（免换料费）内匹配，无基础库候选时再回退扩展库
        basic_within = [item for item in within if item[2].is_basic]
        pool = basic_within if basic_within else within
    else:
        pool = within

    pool.sort(
        key=lambda item: (
            round(item[0], 9),
            0 if item[2].is_basic else 1,
            item[1],
        )
    )
    return pool[0][2]


def lookup_lcsc_catalog(
    category: Literal["resistor", "capacitor"],
    value_num: float,
    *,
    package: str = "",
    prefer_basic: bool = True,
    max_rel_err: float | None = None,
) -> LcscCatalogEntry | None:
    """在离线立创目录中按器件类别、数值与封装检索最佳料号。

    当 ``prefer_basic=True``（默认）时，优先匹配嘉立创 SMT 基础库（免换料费）；
    当指定封装未命中时，电阻默认回退至 0603，电容回退至全封装默认目录。
    """
    if value_num <= 0:
        return None

    tol = max_rel_err if max_rel_err is not None else (0.06 if category == "resistor" else 0.12)
    pkg = extract_package_code(package)

    cat_entries = [e for e in OFFLINE_LCSC_CATALOG if e.category == category]
    if pkg:
        pkg_entries = [e for e in cat_entries if e.package == pkg]
        hit = _closest_entry(value_num, pkg_entries, max_rel_err=tol, prefer_basic=prefer_basic)
        if hit is not None:
            return hit
        # 若指定封装为 0402/0805 且未命中精确值，允许在 0603 基础库/全目录做回退提示前先返回 None
        if pkg in {"0402", "0603", "0805"}:
            return None

    if category == "resistor":
        default_entries = [e for e in cat_entries if e.package == "0603"]
        return _closest_entry(value_num, default_entries, max_rel_err=tol, prefer_basic=prefer_basic)

    return _closest_entry(value_num, cat_entries, max_rel_err=tol, prefer_basic=prefer_basic)


def _format_default_change_note(
    old_value: str,
    new_value: str,
    smt_library_type: str,
    unit_price_cny: float | None,
) -> str:
    """生成规范的中文 BOM ECO 变更说明。"""
    price_part = f"，参考单价约 ¥{unit_price_cny:.3f}" if unit_price_cny is not None else ""
    if old_value and old_value != new_value:
        return f"参数变更：{old_value} -> {new_value}（{smt_library_type}{price_part}）"
    return f"ECO 指定料号：{new_value}（{smt_library_type}{price_part}）"


def match_lcsc_part(
    designator: str,
    new_value: str,
    *,
    old_value: str = "",
    footprint: str = "",
    prefer_online: bool = False,
    prefer_basic: bool = True,
    change_note: str = "",
) -> LcscBomEcoItem:
    """将硬件 ECO 器件参数匹配到离线立创商城（嘉立创 SMT）料号条目。"""
    prefix = ""
    for ch in designator.strip():
        if ch.isalpha():
            prefix = ch.upper()
            break

    # 当 prefer_online=True 时，安全探测本地 lceda-pro CLI 就绪状态，并平滑回退至离线目录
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
        entry = lookup_lcsc_catalog(
            "resistor",
            val_num,
            package=footprint,
            prefer_basic=prefer_basic,
            max_rel_err=0.06,
        )
        if entry is not None:
            note = change_note or _format_default_change_note(
                old_value, new_value, entry.smt_library_type, entry.unit_price_cny
            )
            return LcscBomEcoItem(
                designator=designator,
                old_value=old_value,
                new_value=new_value,
                footprint=footprint or entry.footprint,
                lcsc_part=entry.lcsc_part,
                mpn=entry.mpn,
                basic_library=entry.is_basic,
                is_basic=entry.is_basic,
                smt_library_type=entry.smt_library_type,
                unit_price_cny=entry.unit_price_cny,
                rating=entry.rating,
                source="offline_catalog",
                change_note=note,
            )
        # 绝不伪造 C 编号，诚实标记为离线库未收录
        pkg = extract_package_code(footprint) or "0603"
        return LcscBomEcoItem(
            designator=designator,
            old_value=old_value,
            new_value=new_value,
            footprint=footprint or f"R{pkg}",
            lcsc_part="UNLISTED",
            mpn=f"{pkg} 1% 贴片电阻（{new_value}，请于立创商城核对料号）",
            basic_library=False,
            is_basic=False,
            smt_library_type=SMT_LIBRARY_UNLISTED,
            unit_price_cny=None,
            rating="1/10W ±1% 75V",
            source="offline_catalog",
            change_note=change_note
            or _format_default_change_note(old_value, new_value, SMT_LIBRARY_UNLISTED, None),
        )

    if prefix == "C" and val_num is not None:
        entry = lookup_lcsc_catalog(
            "capacitor",
            val_num,
            package=footprint,
            prefer_basic=prefer_basic,
            max_rel_err=0.12,
        )
        if entry is not None:
            note = change_note or _format_default_change_note(
                old_value, new_value, entry.smt_library_type, entry.unit_price_cny
            )
            return LcscBomEcoItem(
                designator=designator,
                old_value=old_value,
                new_value=new_value,
                footprint=footprint or entry.footprint,
                lcsc_part=entry.lcsc_part,
                mpn=entry.mpn,
                basic_library=entry.is_basic,
                is_basic=entry.is_basic,
                smt_library_type=entry.smt_library_type,
                unit_price_cny=entry.unit_price_cny,
                rating=entry.rating,
                source="offline_catalog",
                change_note=note,
            )

    return LcscBomEcoItem(
        designator=designator,
        old_value=old_value,
        new_value=new_value,
        footprint=footprint or "SMD",
        lcsc_part="MANUAL_SELECT",
        mpn=f"{designator}（{new_value}，需人工选型）",
        basic_library=False,
        is_basic=False,
        smt_library_type=SMT_LIBRARY_UNLISTED,
        unit_price_cny=None,
        rating="请在立创商城核对耐压与功率规格",
        source="offline_catalog",
        change_note=change_note
        or _format_default_change_note(old_value, new_value, SMT_LIBRARY_UNLISTED, None),
    )


def build_bom_eco_items(
    eco_changes: list[dict[str, Any]],
    *,
    footprints: dict[str, str] | None = None,
    prefer_online: bool = False,
    prefer_basic: bool = True,
) -> list[LcscBomEcoItem]:
    """将原始 ECO 差异字典列表转换为带立创 SMT 料号元数据的 ``LcscBomEcoItem`` 列表。"""
    fp_map = {k.upper(): v for k, v in (footprints or {}).items()}
    items: list[LcscBomEcoItem] = []
    for ch in eco_changes:
        if not isinstance(ch, dict):
            continue
        des = str(ch.get("designator") or "").strip()
        new_v = str(ch.get("new_value") or ch.get("after") or ch.get("value") or "").strip()
        old_v = str(ch.get("old_value") or ch.get("before") or "").strip()
        note = str(ch.get("change_note") or ch.get("note") or "").strip()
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
                prefer_basic=prefer_basic,
                change_note=note,
            )
        )
    return items


def _infer_smt_library_type(item: BomEcoItem | dict[str, Any]) -> str:
    """从 BomEcoItem 或字典中统一提取中文 SMT 库类型标签。"""
    if isinstance(item, dict):
        explicit = str(item.get("smt_library_type") or "").strip()
        if explicit:
            return explicit
        part = str(item.get("lcsc_part") or "").strip()
        is_basic = item.get("is_basic", item.get("basic_library", False))
    else:
        explicit = str(getattr(item, "smt_library_type", "") or "").strip()
        if explicit:
            return explicit
        part = str(item.lcsc_part or "").strip()
        is_basic = getattr(item, "is_basic", item.basic_library)

    if is_basic:
        return SMT_LIBRARY_BASIC
    if part in {"", "UNLISTED", "MANUAL_SELECT"}:
        return SMT_LIBRARY_UNLISTED
    return SMT_LIBRARY_EXTENDED


def export_lcsc_bom_eco_csv(
    bom_items: Sequence[BomEcoItem | dict[str, Any]],
    out_path: Path,
) -> Path:
    """导出可直接导入嘉立创 SMT 贴片系统的 UTF-8 BOM（``utf-8-sig``）CSV 文件。

    固定列头：
    ``Comment,Designator,Footprint,LCSC Part #,SMT库类型,原参数,新参数,变更说明``
    """
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(BOM_ECO_CSV_HEADERS)

        for item in bom_items:
            if isinstance(item, dict):
                designator = str(item.get("designator") or "").strip()
                old_value = str(item.get("old_value") or item.get("before") or "").strip()
                new_value = str(
                    item.get("new_value") or item.get("after") or item.get("value") or ""
                ).strip()
                footprint = str(item.get("footprint") or "").strip()
                lcsc_part = str(item.get("lcsc_part") or "").strip()
                mpn = str(item.get("mpn") or "").strip()
                price_raw = item.get("unit_price_cny")
                price = float(price_raw) if price_raw is not None else None
                note = str(item.get("change_note") or item.get("note") or "").strip()
            else:
                designator = item.designator
                old_value = item.old_value
                new_value = item.new_value
                footprint = item.footprint
                lcsc_part = item.lcsc_part
                mpn = item.mpn
                price = item.unit_price_cny
                note = str(getattr(item, "change_note", "") or "").strip()

            smt_type = _infer_smt_library_type(item)
            comment = new_value or mpn or designator
            if not note:
                note = _format_default_change_note(old_value, new_value, smt_type, price)

            writer.writerow(
                [
                    comment,
                    designator,
                    footprint,
                    lcsc_part,
                    smt_type,
                    old_value,
                    new_value,
                    note,
                ]
            )

    return target
