"""硬件 ECO 到嵌入式固件标定头文件（C/C++）离线生成器。

根据真实的 ``SchematicModel`` 网表拓扑与硬件电阻 ECO 变更列表（例如 ``{"R65": "16k"}``），
自动识别受影响的：
1. 电阻分压采样网络（``R_top`` / ``R_bot``）：计算分压比 ``G = R_bot / (R_top + R_bot)``、
   满量程输入电压 ``V_fs = V_ref / G`` 与每 LSB 换算系数 ``LSB_SCALE = V_fs / (2^N - 1)``；
2. 运放同相 / 反相比例放大级（``1 + Rf/Rg`` 或 ``Rf/Rg``）：计算变更前后的增益、
   输入折算比例系数、满量程与每 LSB 换算系数及百分比变化；

输出可直接纳入 MCU 固件工程编译的 C/C++ 头文件（带中文 Doxygen 注释、前后对照宏定义与
``_Static_assert`` / ``static_assert`` 编译期守护），100% 离线确定性运行。
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from qingpingdiao.eda.eprj3_parser import is_ground_net, is_power_net, parse_engineering_value
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel
from qingpingdiao.spice.models import decode_lcsc_passive_value

StageType = Literal["voltage_divider", "opamp_noninverting", "opamp_inverting"]

_OPAMP_HINT_RE = re.compile(
    r"(?:NE553[24]|LM358|LM324|TLV237\d|RS62\d|OPA\d+|OP07|OP27|TL07[124]|TL08[124]|"
    r"MCP6\d+|AD8\d+|INA\d+|LMV\d+|LMC6\d+|GS8\d+|TP2\d+|OPAMP|OP-AMP)",
    re.IGNORECASE,
)
_REF_BIAS_NET_RE = re.compile(
    r"(?:VREF|VMID|VBIAS|REF|AGND|VGND|MID|BR_P|BR_N)",
    re.IGNORECASE,
)


class StageEcoDiff(BaseModel):
    """单个电阻在某一模拟前端级中的硬件 ECO 参数差异。"""

    designator: str
    role: str
    old_value: str
    new_value: str
    old_ohm: float
    new_ohm: float


class FirmwareCalStage(BaseModel):
    """受硬件 ECO 影响的单个模拟采样/放大级及其固件标定前后对比。"""

    stage_id: str
    stage_type: StageType
    stage_label_zh: str
    opamp_designator: str = ""
    input_net: str = ""
    output_net: str = ""
    primary_resistor: str
    secondary_resistor: str
    eco_diffs: list[StageEcoDiff] = Field(default_factory=list)
    gain_before: float
    gain_after: float
    gain_change_pct: float
    scale_before: float
    scale_after: float
    scale_change_pct: float
    full_scale_before_v: float
    full_scale_after_v: float
    lsb_scale_before_v: float
    lsb_scale_after_v: float
    formula_zh: str
    diagnostic_zh: str


class FirmwareCalPatch(BaseModel):
    """离线生成的嵌入式固件 ADC/增益标定补丁汇总与 C/C++ 头文件内容。"""

    project_name: str = ""
    adc_bits: int = 12
    vref_v: float = 3.3
    adc_max_code: int = 4095
    eco_updates: dict[str, str] = Field(default_factory=dict)
    stages: list[FirmwareCalStage] = Field(default_factory=list)
    unmatched_designators: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    header_content: str = ""
    output_path: str | None = None


def _sanitize_c_ident(raw: str) -> str:
    """将网络名或位号规范化为合法的大写 C 标识符片段。"""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw.strip()).strip("_").upper()
    if not cleaned:
        return "STAGE"
    if cleaned[0].isdigit():
        cleaned = f"N_{cleaned}"
    return cleaned


def _format_ohm_zh(ohm: float) -> str:
    """将欧姆数值格式化为紧凑易读的阻值字符串。"""
    if ohm >= 1e6:
        val = ohm / 1e6
        return f"{val:g}MΩ"
    if ohm >= 1e3:
        val = ohm / 1e3
        return f"{val:g}kΩ"
    return f"{ohm:g}Ω"


def _is_ground(schematic: SchematicModel, net_name: str) -> bool:
    """判断给定网络在原理图拓扑中是否为参考地网络。"""
    if not net_name:
        return False
    net = schematic.nets.get(net_name)
    if net is not None and (net.is_ground or net.spice_node == "0"):
        return True
    return is_ground_net(net_name)


def _is_power(schematic: SchematicModel, net_name: str) -> bool:
    """判断给定网络是否为电源供电轨（非地）。"""
    if not net_name or _is_ground(schematic, net_name):
        return False
    net = schematic.nets.get(net_name)
    if net is not None and net.is_power:
        return True
    return is_power_net(net_name)


def _is_resistor(comp: SchematicComponent) -> bool:
    """判断器件是否为两引脚电阻。"""
    des = comp.designator.strip().upper()
    if not des.startswith("R") or des.startswith("RN"):
        return False
    return _two_pin_nets(comp) is not None


def _two_pin_nets(comp: SchematicComponent) -> tuple[str, str] | None:
    """返回两端口无源器件的两个不同连接网络名。"""
    nets = [p.net_name for p in comp.pins if p.connected and p.net_name]
    unique: list[str] = []
    for n in nets:
        if n not in unique:
            unique.append(n)
    if len(unique) == 2:
        return unique[0], unique[1]
    return None


def _safe_parse_resistor_ohm(raw: str) -> float | None:
    """安全解析电阻工程阻值或厂商料号 MPN（如 ``RT0603BRD0720KL``、``0603WAF1002T5E``）。"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = parse_engineering_value(text)
        if parsed is not None and parsed > 0:
            return float(parsed)
    except ValueError:
        pass

    decoded = decode_lcsc_passive_value(text, "R")
    if decoded:
        try:
            parsed = parse_engineering_value(decoded)
            if parsed is not None and parsed > 0:
                return float(parsed)
        except ValueError:
            pass
    return None


def _resistor_ohm(comp: SchematicComponent) -> float | None:
    """提取电阻的标称阻值（欧姆），自动兼容厂商 MPN 编码。"""
    if comp.numeric_value is not None and comp.numeric_value > 0:
        return float(comp.numeric_value)
    for candidate in (
        comp.value,
        comp.manufacturer_part,
        comp.attributes.get("Value", ""),
        comp.attributes.get("value", ""),
        comp.attributes.get("device_title", ""),
    ):
        ohm = _safe_parse_resistor_ohm(candidate)
        if ohm is not None:
            return ohm
    return None


def _format_old_resistor_label(comp: SchematicComponent, old_ohm: float) -> str:
    """格式化变更前电阻标签，若原理图原值为 MPN 则附带解码后的阻值。"""
    raw = (comp.value or "").strip()
    if not raw:
        return _format_ohm_zh(old_ohm)
    try:
        parse_engineering_value(raw)
        return raw
    except ValueError:
        return f"{_format_ohm_zh(old_ohm)} ({raw})"


def _is_opamp(comp: SchematicComponent) -> bool:
    """判断器件是否为运算放大器。"""
    text = " ".join(
        [
            comp.value,
            comp.manufacturer_part,
            comp.footprint,
            " ".join(comp.attributes.values()),
        ]
    )
    if _OPAMP_HINT_RE.search(text):
        return True
    pin_names = {p.pin_name.strip().upper() for p in comp.pins if p.pin_name}
    has_inputs = (
        {"IN+", "IN-"} <= pin_names
        or {"+", "-"} <= pin_names
        or {"VIP", "VIN"} <= pin_names
        or {"INP", "INN"} <= pin_names
        or {"NONINV", "INV"} <= pin_names
    )
    has_out = bool(pin_names & {"OUT", "VOUT", "VO", "OUT1", "OUTA", "1OUT"})
    return has_inputs and has_out


def _extract_opamp_channels(
    schematic: SchematicModel,
    comp: SchematicComponent,
) -> list[tuple[str, str, str]]:
    """提取运放各通道的 ``(inp_net, inn_net, out_net)`` 三元组。"""
    connected_pins = [p for p in comp.pins if p.connected and p.net_name]
    if len(connected_pins) < 3:
        return []

    by_num: dict[str, PinConnection] = {p.pin_number.strip(): p for p in connected_pins}
    channels: list[tuple[str, str, str]] = []

    # 1) 优先按引脚名称匹配（支持单通道及双/四通道运放）
    channel_buckets: dict[str, dict[str, str]] = {}
    for p in connected_pins:
        pname = p.pin_name.strip().upper()
        if not pname:
            continue
        # 通道前缀/后缀识别：如 IN1+/1IN+/INA+ -> 通道 "1"/"A"
        m_ch = re.match(r"^(?:IN|VIN)?([1-4A-D])(?:IN)?([+-])$", pname)
        if m_ch:
            ch_id, pol = m_ch.group(1), m_ch.group(2)
            channel_buckets.setdefault(ch_id, {})["inp" if pol == "+" else "inn"] = p.net_name
            continue
        m_ch_pre = re.match(r"^([1-4A-D])?(?:IN|VIN)([+-])$", pname)
        if m_ch_pre:
            ch_id = m_ch_pre.group(1) or "0"
            pol = m_ch_pre.group(2)
            channel_buckets.setdefault(ch_id, {})["inp" if pol == "+" else "inn"] = p.net_name
            continue
        m_out = re.match(r"^(?:V?OUT|VO)([1-4A-D])?$|^([1-4A-D])(?:V?OUT|VO)$", pname)
        if m_out:
            ch_id = m_out.group(1) or m_out.group(2) or "0"
            channel_buckets.setdefault(ch_id, {})["out"] = p.net_name
            continue
        if pname in {"+", "IN+", "VIP", "INP", "NONINV", "VIN+"}:
            channel_buckets.setdefault("0", {})["inp"] = p.net_name
        elif pname in {"-", "IN-", "VIN", "INN", "INV", "VIN-"}:
            channel_buckets.setdefault("0", {})["inn"] = p.net_name

    for ch_id in sorted(channel_buckets):
        b = channel_buckets[ch_id]
        if {"inp", "inn", "out"} <= set(b):
            channels.append((b["inp"], b["inn"], b["out"]))
    if channels:
        return channels

    # 2) 引脚未命名时，按标准 5 引脚 SPICE / SOT-23-5 或 8 引脚双运放引脚号推断
    if len(by_num) == 5 and {"1", "2", "3", "4", "5"} <= set(by_num):
        p3_pwr = _is_power(schematic, by_num["3"].net_name) or _is_ground(schematic, by_num["3"].net_name)
        p4_pwr = _is_power(schematic, by_num["4"].net_name) or _is_ground(schematic, by_num["4"].net_name)
        if p3_pwr and p4_pwr:
            # 经典 5 引脚 SPICE 运放顺序：1=IN+, 2=IN-, 3=VCC, 4=VEE, 5=OUT
            channels.append((by_num["1"].net_name, by_num["2"].net_name, by_num["5"].net_name))
        else:
            # SOT-23-5 常见引脚顺序：1=OUT, 2=V-, 3=IN+, 4=IN-, 5=V+
            channels.append((by_num["3"].net_name, by_num["4"].net_name, by_num["1"].net_name))
        return channels

    if {"1", "2", "3"} <= set(by_num):
        channels.append((by_num["3"].net_name, by_num["2"].net_name, by_num["1"].net_name))
    if {"5", "6", "7"} <= set(by_num):
        channels.append((by_num["5"].net_name, by_num["6"].net_name, by_num["7"].net_name))
    # 标准 14 引脚四运放（如 LM324 / RS624 / TL074）第 3/4 通道：10=IN+, 9=IN-, 8=OUT；12=IN+, 13=IN-, 14=OUT
    if {"8", "9", "10"} <= set(by_num):
        channels.append((by_num["10"].net_name, by_num["9"].net_name, by_num["8"].net_name))
    if {"12", "13", "14"} <= set(by_num):
        channels.append((by_num["12"].net_name, by_num["13"].net_name, by_num["14"].net_name))
    return channels


def _build_stage_metrics(
    *,
    stage_id: str,
    stage_type: StageType,
    stage_label_zh: str,
    opamp_designator: str,
    input_net: str,
    output_net: str,
    primary_resistor: str,
    secondary_resistor: str,
    eco_diffs: list[StageEcoDiff],
    gain_before: float,
    gain_after: float,
    adc_bits: int,
    vref_v: float,
    formula_zh: str,
) -> FirmwareCalStage:
    """根据变更前后增益计算满量程、每 LSB 换算系数与中文诊断说明。"""
    adc_max = (1 << adc_bits) - 1
    scale_before = 1.0 / gain_before
    scale_after = 1.0 / gain_after
    vfs_before = vref_v * scale_before
    vfs_after = vref_v * scale_after
    lsb_before = vfs_before / adc_max
    lsb_after = vfs_after / adc_max
    gain_change_pct = ((gain_after - gain_before) / gain_before) * 100.0
    scale_change_pct = ((scale_after - scale_before) / scale_before) * 100.0

    diff_summary = "、".join(
        f"{d.designator}({d.role}): {d.old_value} -> {d.new_value}" for d in eco_diffs
    )
    if stage_type == "voltage_divider":
        diagnostic_zh = (
            f"检测到电阻分压采样级（{input_net} -> {output_net}），ECO 变更：{diff_summary}。"
            f"分压比由 {gain_before:.6f} 变为 {gain_after:.6f}（{gain_change_pct:+.2f}%），"
            f"满量程输入电压由 {vfs_before:.4f}V 调整为 {vfs_after:.4f}V，"
            f"请将固件 LSB 换算系数更新为 {lsb_after:.8f} V/LSB。"
        )
    elif stage_type == "opamp_noninverting":
        diagnostic_zh = (
            f"检测到运放 {opamp_designator} 同相比例放大级（{input_net} -> {output_net}），"
            f"ECO 变更：{diff_summary}。闭环增益由 {gain_before:.6f} 倍变为 {gain_after:.6f} 倍"
            f"（{gain_change_pct:+.2f}%），输入满量程由 {vfs_before:.4f}V 调整为 {vfs_after:.4f}V，"
            f"请将固件 LSB 换算系数更新为 {lsb_after:.8f} V/LSB。"
        )
    else:
        diagnostic_zh = (
            f"检测到运放 {opamp_designator} 反相比例放大级（{input_net} -> {output_net}），"
            f"ECO 变更：{diff_summary}。闭环增益幅值由 {gain_before:.6f} 倍变为 {gain_after:.6f} 倍"
            f"（{gain_change_pct:+.2f}%，反相输出），输入满量程幅值由 {vfs_before:.4f}V 调整为 "
            f"{vfs_after:.4f}V，请将固件 LSB 换算系数更新为 {lsb_after:.8f} V/LSB。"
        )

    return FirmwareCalStage(
        stage_id=stage_id,
        stage_type=stage_type,
        stage_label_zh=stage_label_zh,
        opamp_designator=opamp_designator,
        input_net=input_net,
        output_net=output_net,
        primary_resistor=primary_resistor,
        secondary_resistor=secondary_resistor,
        eco_diffs=eco_diffs,
        gain_before=gain_before,
        gain_after=gain_after,
        gain_change_pct=gain_change_pct,
        scale_before=scale_before,
        scale_after=scale_after,
        scale_change_pct=scale_change_pct,
        full_scale_before_v=vfs_before,
        full_scale_after_v=vfs_after,
        lsb_scale_before_v=lsb_before,
        lsb_scale_after_v=lsb_after,
        formula_zh=formula_zh,
        diagnostic_zh=diagnostic_zh,
    )


def _render_cal_header(patch: FirmwareCalPatch) -> str:
    """渲染可直接编译的 C/C++ 固件标定头文件（带中文 Doxygen 注释与静态断言）。"""
    eco_lines = [
        f" *   - {des}: {val}" for des, val in patch.eco_updates.items()
    ] or [" *   - （无有效硬件 ECO 变更项）"]

    stage_doc_lines: list[str] = []
    for st in patch.stages:
        diffs_str = ", ".join(f"{d.designator}: {d.old_value} -> {d.new_value}" for d in st.eco_diffs)
        stage_doc_lines.append(
            f" *   - [{st.stage_label_zh}] {st.stage_id} ({diffs_str}): "
            f"增益 {st.gain_before:.6f} -> {st.gain_after:.6f} ({st.gain_change_pct:+.2f}%), "
            f"满量程 {st.full_scale_before_v:.4f}V -> {st.full_scale_after_v:.4f}V"
        )
    if not stage_doc_lines:
        stage_doc_lines.append(" *   - 未在原理图中匹配到受影响的分压或运放增益级。")

    lines: list[str] = [
        "/**",
        " * @file qpd_board_cal_patch.h",
        " * @brief 清平调（QingPingDiao）离线自动生成的硬件 ECO 固件标定头文件",
        f" * @details 目标工程：{patch.project_name or '未命名工程'}",
        (
            f" *          ADC 分辨率：{patch.adc_bits} 位（满量程码值 {patch.adc_max_code}），"
            f"参考电压 VREF = {patch.vref_v:.4f} V。"
        ),
        " *",
        " * @note 硬件 ECO 变更清单：",
        *eco_lines,
        " *",
        " * @note 受影响的模拟前端级标定汇总：",
        *stage_doc_lines,
        " */",
        "#ifndef QPD_BOARD_CAL_PATCH_H",
        "#define QPD_BOARD_CAL_PATCH_H",
        "",
        "#include <stdint.h>",
        "",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
        "",
        "/** @brief 兼容 C11 _Static_assert 与 C++11 static_assert 的编译期断言宏 */",
        "#if defined(__cplusplus)",
        "#define QPD_CAL_STATIC_ASSERT(cond, msg) static_assert((cond), msg)",
        "#else",
        "#define QPD_CAL_STATIC_ASSERT(cond, msg) _Static_assert((cond), msg)",
        "#endif",
        "",
        "/** @brief ADC 采样基础参数 */",
        f"#define QPD_CAL_ADC_BITS        ({patch.adc_bits}u)",
        f"#define QPD_CAL_ADC_MAX_CODE    ({patch.adc_max_code}u)",
        f"#define QPD_CAL_VREF_V          ({patch.vref_v:.6f}f)",
        f"#define QPD_CAL_STAGE_COUNT     ({len(patch.stages)}u)",
        "",
        "/* 编译期合法性守护：确保 ADC 位宽与满量程码值一致 */",
        (
            'QPD_CAL_STATIC_ASSERT(QPD_CAL_ADC_BITS >= 8u && QPD_CAL_ADC_BITS <= 24u, '
            '"ADC 分辨率位数必须位于 8 至 24 位之间");'
        ),
        (
            'QPD_CAL_STATIC_ASSERT(QPD_CAL_ADC_MAX_CODE == ((1u << QPD_CAL_ADC_BITS) - 1u), '
            '"ADC 满量程码值与 ADC 分辨率位数不匹配");'
        ),
        "",
    ]

    for st in patch.stages:
        prefix = f"QPD_CAL_{st.stage_id}"
        fn_suffix = st.stage_id.lower()
        diffs_str = "；".join(
            f"{d.designator}({d.role}): {d.old_value} -> {d.new_value}" for d in st.eco_diffs
        )
        lsb_after_nv = max(1, round(st.lsb_scale_after_v * 1e9))
        gain_after_ppm = max(1, round(st.gain_after * 1e6))

        lines.extend(
            [
                "/**",
                f" * @brief {st.stage_label_zh}：{st.stage_id}",
                f" * @details 信号链路：{st.input_net or 'N/A'} -> {st.output_net or 'N/A'}"
                + (f"（运放：{st.opamp_designator}）" if st.opamp_designator else ""),
                f" *          硬件 ECO 差异：{diffs_str}",
                f" *          计算公式：{st.formula_zh}",
                (
                    f" *          变更前增益：{st.gain_before:.8f}，变更后增益：{st.gain_after:.8f}"
                    f"（变化 {st.gain_change_pct:+.4f}%）"
                ),
                (
                    f" *          变更前满量程：{st.full_scale_before_v:.6f} V，"
                    f"变更后满量程：{st.full_scale_after_v:.6f} V"
                ),
                " */",
                f"#define {prefix}_GAIN_BEFORE          ({st.gain_before:.8f}f)",
                f"#define {prefix}_GAIN_AFTER           ({st.gain_after:.8f}f)",
                f"#define {prefix}_GAIN_CHANGE_PCT      ({st.gain_change_pct:.6f}f)",
                f"#define {prefix}_SCALE_BEFORE         ({st.scale_before:.8f}f)",
                f"#define {prefix}_SCALE_AFTER          ({st.scale_after:.8f}f)",
                f"#define {prefix}_VFS_BEFORE_V         ({st.full_scale_before_v:.6f}f)",
                f"#define {prefix}_VFS_AFTER_V          ({st.full_scale_after_v:.6f}f)",
                f"#define {prefix}_LSB_SCALE_BEFORE     ({st.lsb_scale_before_v:.9f}f)",
                f"#define {prefix}_LSB_SCALE_AFTER      ({st.lsb_scale_after_v:.9f}f)",
                f"#define {prefix}_LSB_SCALE            ({prefix}_LSB_SCALE_AFTER)",
                f"#define {prefix}_GAIN_AFTER_PPM       ({gain_after_ppm}u)",
                f"#define {prefix}_LSB_SCALE_AFTER_NV   ({lsb_after_nv}u)",
                "",
                (
                    f"QPD_CAL_STATIC_ASSERT({prefix}_GAIN_AFTER_PPM > 0u, "
                    f'"标定级 {st.stage_id} 变更后增益必须大于 0");'
                ),
                (
                    f"QPD_CAL_STATIC_ASSERT({prefix}_LSB_SCALE_AFTER_NV > 0u, "
                    f'"标定级 {st.stage_id} 变更后每 LSB 换算系数必须大于 0");'
                ),
                "",
                "/**",
                f" * @brief 将 {st.stage_id} 对应的 ADC 原始采样码换算为输入端实际电压（单位：V）",
                " * @param adc_code ADC 原始采样码（0 ~ QPD_CAL_ADC_MAX_CODE）",
                " * @return 输入端标定电压（单位：V）",
                " */",
                f"static inline float qpd_cal_{fn_suffix}_code_to_v(uint32_t adc_code) {{",
                f"    return (float)adc_code * {prefix}_LSB_SCALE;",
                "}",
                "",
            ]
        )

    lines.extend(
        [
            "#ifdef __cplusplus",
            "}",
            "#endif",
            "",
            "#endif /* QPD_BOARD_CAL_PATCH_H */",
            "",
        ]
    )
    return "\n".join(lines)


def generate_firmware_cal_patch(
    schematic: SchematicModel,
    eco_updates: dict[str, str],
    *,
    adc_bits: int = 12,
    vref_v: float = 3.3,
    out_path: Path | None = None,
) -> FirmwareCalPatch:
    """根据真实原理图拓扑与硬件电阻 ECO 变更生成嵌入式固件标定补丁与 C/C++ 头文件。

    参数：
        schematic: 解析后的 ``SchematicModel`` 原理图模型。
        eco_updates: 电阻 ECO 变更映射，例如 ``{"R65": "16k"}``。
        adc_bits: ADC 分辨率位数（默认 12 位，支持 8~24 位）。
        vref_v: ADC 参考电压（单位：V，默认 3.3V）。
        out_path: 可选的头文件输出路径；提供时将自动创建父目录并写入 UTF-8 文件。
    """
    if not (8 <= adc_bits <= 24):
        raise ValueError(f"ADC 分辨率位数必须在 8~24 之间，当前为 {adc_bits}")
    if vref_v <= 0 or not math.isfinite(vref_v):
        raise ValueError(f"ADC 参考电压 vref_v 必须为正有限值，当前为 {vref_v}")

    adc_max_code = (1 << adc_bits) - 1

    # 建立大小写不敏感的器件查找表与电阻连接索引
    comp_by_upper: dict[str, SchematicComponent] = {}
    resistors_by_net: dict[str, list[SchematicComponent]] = {}
    for comp in schematic.components:
        comp_by_upper[comp.designator.strip().upper()] = comp
        if _is_resistor(comp):
            pair = _two_pin_nets(comp)
            if pair:
                resistors_by_net.setdefault(pair[0], []).append(comp)
                resistors_by_net.setdefault(pair[1], []).append(comp)

    # 规范化 eco_updates 并校验阻值
    eco_new_ohm: dict[str, float] = {}
    eco_new_str: dict[str, str] = {}
    canonical_eco: dict[str, str] = {}
    unmatched: list[str] = []
    notes: list[str] = []

    for raw_des, raw_val in eco_updates.items():
        des_key = raw_des.strip().upper()
        val_str = str(raw_val).strip()
        comp = comp_by_upper.get(des_key)
        if comp is None:
            unmatched.append(raw_des)
            notes.append(f"原理图中未找到位号 {raw_des}，已跳过固件标定计算。")
            continue
        canonical_eco[comp.designator] = val_str
        if not _is_resistor(comp):
            unmatched.append(comp.designator)
            notes.append(f"器件 {comp.designator} 不是两引脚电阻，不参与电阻分压/运放增益标定。")
            continue
        new_ohm = _safe_parse_resistor_ohm(val_str)
        old_ohm = _resistor_ohm(comp)
        if new_ohm is None or new_ohm <= 0:
            unmatched.append(comp.designator)
            notes.append(f"无法解析 {comp.designator} 的新阻值 '{val_str}'，已跳过。")
            continue
        if old_ohm is None or old_ohm <= 0:
            unmatched.append(comp.designator)
            notes.append(f"无法解析原理图中 {comp.designator} 的原阻值 '{comp.value}'，已跳过。")
            continue
        eco_new_ohm[des_key] = float(new_ohm)
        eco_new_str[des_key] = val_str

    def _after_ohm(comp: SchematicComponent) -> float | None:
        key = comp.designator.strip().upper()
        if key in eco_new_ohm:
            return eco_new_ohm[key]
        return _resistor_ohm(comp)

    stages: list[FirmwareCalStage] = []
    consumed_designators: set[str] = set()
    used_stage_ids: set[str] = set()

    def _unique_stage_id(base: str) -> str:
        ident = _sanitize_c_ident(base)
        if ident not in used_stage_ids:
            used_stage_ids.add(ident)
            return ident
        idx = 2
        while f"{ident}_{idx}" in used_stage_ids:
            idx += 1
        final = f"{ident}_{idx}"
        used_stage_ids.add(final)
        return final

    # 1) 优先识别运放同相 / 反相比例放大级（避免将 Rf/Rg 误判为普通分压器）
    for comp in schematic.components:
        if not _is_opamp(comp):
            continue
        channels = _extract_opamp_channels(schematic, comp)
        for ch_idx, (inp_net, inn_net, out_net) in enumerate(channels):
            if not inp_net or not inn_net or not out_net or inn_net == out_net:
                continue
            inn_resistors = resistors_by_net.get(inn_net, [])
            rf_comp: SchematicComponent | None = None
            rg_candidates: list[tuple[SchematicComponent, str]] = []
            for r in inn_resistors:
                pair = _two_pin_nets(r)
                if not pair:
                    continue
                other = pair[1] if pair[0] == inn_net else pair[0]
                if other == out_net:
                    rf_comp = r
                else:
                    rg_candidates.append((r, other))

            if rf_comp is None or not rg_candidates:
                continue

            # 若有多个 Rg 候选，优先选择在 eco_updates 中或接地的电阻
            rg_candidates.sort(
                key=lambda item: (
                    0 if item[0].designator.strip().upper() in eco_new_ohm else 1,
                    0 if _is_ground(schematic, item[1]) else 1,
                    item[0].designator,
                )
            )
            rg_comp, rg_other_net = rg_candidates[0]

            rf_key = rf_comp.designator.strip().upper()
            rg_key = rg_comp.designator.strip().upper()
            if rf_key not in eco_new_ohm and rg_key not in eco_new_ohm:
                continue

            rf_old = _resistor_ohm(rf_comp)
            rg_old = _resistor_ohm(rg_comp)
            rf_new = _after_ohm(rf_comp)
            rg_new = _after_ohm(rg_comp)
            if not (rf_old and rg_old and rf_new and rg_new):
                continue

            # 判断同相、反相或四电阻差分电流采样放大结构
            rg_to_gnd = _is_ground(schematic, rg_other_net)
            inp_to_gnd = _is_ground(schematic, inp_net)
            inp_resistors = resistors_by_net.get(inp_net, [])
            inp_has_ref_divider = len(inp_resistors) >= 2 or any(
                _REF_BIAS_NET_RE.search(other_n) or _is_ground(schematic, other_n)
                for r_p in inp_resistors
                for pair_p in (_two_pin_nets(r_p),)
                if pair_p
                for other_n in (pair_p[1] if pair_p[0] == inp_net else pair_p[0],)
            )
            if rg_to_gnd and not inp_to_gnd:
                stage_type: StageType = "opamp_noninverting"
                stage_label_zh = "运放同相放大级"
                gain_before = 1.0 + (rf_old / rg_old)
                gain_after = 1.0 + (rf_new / rg_new)
                in_net = inp_net
                formula_zh = f"G = 1 + Rf({rf_comp.designator}) / Rg({rg_comp.designator})"
            elif inp_to_gnd and not rg_to_gnd:
                stage_type = "opamp_inverting"
                stage_label_zh = "运放反相放大级"
                gain_before = rf_old / rg_old
                gain_after = rf_new / rg_new
                in_net = rg_other_net
                formula_zh = f"|G| = Rf({rf_comp.designator}) / Rg({rg_comp.designator})（反相）"
            elif (
                not rg_to_gnd
                and (
                    (_REF_BIAS_NET_RE.search(inp_net) and not _REF_BIAS_NET_RE.search(rg_other_net))
                    or inp_has_ref_divider
                )
            ):
                stage_type = "opamp_inverting"
                stage_label_zh = "运放反相/差分放大级"
                gain_before = rf_old / rg_old
                gain_after = rf_new / rg_new
                in_net = rg_other_net
                formula_zh = (
                    f"|G| = Rf({rf_comp.designator}) / Rg({rg_comp.designator})"
                    f"（以 {inp_net} 为参考/差分同相端）"
                )
            else:
                stage_type = "opamp_noninverting"
                stage_label_zh = "运放同相放大级"
                gain_before = 1.0 + (rf_old / rg_old)
                gain_after = 1.0 + (rf_new / rg_new)
                in_net = inp_net
                formula_zh = f"G = 1 + Rf({rf_comp.designator}) / Rg({rg_comp.designator})"

            eco_diffs: list[StageEcoDiff] = []
            if rf_key in eco_new_ohm:
                eco_diffs.append(
                    StageEcoDiff(
                        designator=rf_comp.designator,
                        role="Rf",
                        old_value=_format_old_resistor_label(rf_comp, rf_old),
                        new_value=eco_new_str[rf_key],
                        old_ohm=rf_old,
                        new_ohm=rf_new,
                    )
                )
            if rg_key in eco_new_ohm:
                eco_diffs.append(
                    StageEcoDiff(
                        designator=rg_comp.designator,
                        role="Rg",
                        old_value=_format_old_resistor_label(rg_comp, rg_old),
                        new_value=eco_new_str[rg_key],
                        old_ohm=rg_old,
                        new_ohm=rg_new,
                    )
                )

            ch_tag = f"_CH{ch_idx + 1}" if len(channels) > 1 else ""
            mode_tag = "NONINV" if stage_type == "opamp_noninverting" else "INV"
            stage_id = _unique_stage_id(f"{comp.designator}{ch_tag}_{mode_tag}")

            stages.append(
                _build_stage_metrics(
                    stage_id=stage_id,
                    stage_type=stage_type,
                    stage_label_zh=stage_label_zh,
                    opamp_designator=comp.designator,
                    input_net=in_net,
                    output_net=out_net,
                    primary_resistor=rf_comp.designator,
                    secondary_resistor=rg_comp.designator,
                    eco_diffs=eco_diffs,
                    gain_before=gain_before,
                    gain_after=gain_after,
                    adc_bits=adc_bits,
                    vref_v=vref_v,
                    formula_zh=formula_zh,
                )
            )
            consumed_designators.add(rf_key)
            consumed_designators.add(rg_key)

    # 2) 识别电阻分压采样网络（R_top / R_bot）
    seen_dividers: set[tuple[str, str, str]] = set()
    for des_key in eco_new_ohm:
        if des_key in consumed_designators:
            continue
        r_mod = comp_by_upper[des_key]
        pair = _two_pin_nets(r_mod)
        if not pair:
            continue
        n1, n2 = pair

        r_top: SchematicComponent | None = None
        r_bot: SchematicComponent | None = None
        in_net = ""
        mid_net = ""

        if _is_ground(schematic, n1) or _is_ground(schematic, n2):
            # r_mod 接地 -> 作为 R_bot，寻找同一中间节点上的 R_top
            mid_net = n2 if _is_ground(schematic, n1) else n1
            if not _is_power(schematic, mid_net):
                for peer in resistors_by_net.get(mid_net, []):
                    if peer.designator.strip().upper() == des_key:
                        continue
                    peer_pair = _two_pin_nets(peer)
                    if not peer_pair:
                        continue
                    other = peer_pair[1] if peer_pair[0] == mid_net else peer_pair[0]
                    if not _is_ground(schematic, other):
                        r_top = peer
                        r_bot = r_mod
                        in_net = other
                        break
        else:
            # r_mod 不接地 -> 作为 R_top，检查其两端哪一端接有下拉至地的 R_bot
            for cand_mid, cand_in in ((n2, n1), (n1, n2)):
                if _is_power(schematic, cand_mid):
                    continue
                for peer in resistors_by_net.get(cand_mid, []):
                    if peer.designator.strip().upper() == des_key:
                        continue
                    peer_pair = _two_pin_nets(peer)
                    if not peer_pair:
                        continue
                    other = peer_pair[1] if peer_pair[0] == cand_mid else peer_pair[0]
                    if _is_ground(schematic, other):
                        r_top = r_mod
                        r_bot = peer
                        in_net = cand_in
                        mid_net = cand_mid
                        break
                if r_top is not None:
                    break

        if r_top is None or r_bot is None:
            unmatched.append(r_mod.designator)
            notes.append(
                f"电阻 {r_mod.designator}（网络 {n1} / {n2}）未构成标准电阻分压器或运放增益级，"
                "无需生成 ADC 标定系数。"
            )
            continue

        div_sig = (r_top.designator.upper(), r_bot.designator.upper(), mid_net)
        if div_sig in seen_dividers:
            continue
        seen_dividers.add(div_sig)

        rt_old = _resistor_ohm(r_top)
        rb_old = _resistor_ohm(r_bot)
        rt_new = _after_ohm(r_top)
        rb_new = _after_ohm(r_bot)
        if not (rt_old and rb_old and rt_new and rb_new):
            continue

        gain_before = rb_old / (rt_old + rb_old)
        gain_after = rb_new / (rt_new + rb_new)

        eco_diffs = []
        rt_key = r_top.designator.strip().upper()
        rb_key = r_bot.designator.strip().upper()
        if rt_key in eco_new_ohm:
            eco_diffs.append(
                StageEcoDiff(
                    designator=r_top.designator,
                    role="R_top",
                    old_value=_format_old_resistor_label(r_top, rt_old),
                    new_value=eco_new_str[rt_key],
                    old_ohm=rt_old,
                    new_ohm=rt_new,
                )
            )
        if rb_key in eco_new_ohm:
            eco_diffs.append(
                StageEcoDiff(
                    designator=r_bot.designator,
                    role="R_bot",
                    old_value=_format_old_resistor_label(r_bot, rb_old),
                    new_value=eco_new_str[rb_key],
                    old_ohm=rb_old,
                    new_ohm=rb_new,
                )
            )

        stage_id = _unique_stage_id(f"{mid_net}_DIV")
        stages.append(
            _build_stage_metrics(
                stage_id=stage_id,
                stage_type="voltage_divider",
                stage_label_zh="电阻分压采样级",
                opamp_designator="",
                input_net=in_net,
                output_net=mid_net,
                primary_resistor=r_top.designator,
                secondary_resistor=r_bot.designator,
                eco_diffs=eco_diffs,
                gain_before=gain_before,
                gain_after=gain_after,
                adc_bits=adc_bits,
                vref_v=vref_v,
                formula_zh=(
                    f"G = R_bot({r_bot.designator}) / "
                    f"(R_top({r_top.designator}) + R_bot({r_bot.designator}))"
                ),
            )
        )
        consumed_designators.add(rt_key)
        consumed_designators.add(rb_key)

    if stages:
        notes.insert(
            0,
            f"共识别 {len(stages)} 个受硬件 ECO 影响的模拟前端级，已生成可直接编译的 C/C++ 固件标定头文件。",
        )
    else:
        notes.insert(
            0,
            "本次硬件 ECO 未命中电阻分压采样级或运放比例放大级，已生成基础占位头文件。",
        )

    patch = FirmwareCalPatch(
        project_name=schematic.project_name or "",
        adc_bits=adc_bits,
        vref_v=vref_v,
        adc_max_code=adc_max_code,
        eco_updates=canonical_eco or dict(eco_updates),
        stages=stages,
        unmatched_designators=unmatched,
        notes=notes,
    )
    patch.header_content = _render_cal_header(patch)

    if out_path is not None:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(patch.header_content, encoding="utf-8")
        patch.output_path = str(target)

    return patch
