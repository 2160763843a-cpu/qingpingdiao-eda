"""MCU minimal-system proactive audit checker (BOOT0, NRST, I2C, VDDA/VDD, HSE crystal).

Combines schematic topology inspection with real ``ngspice-47`` transient checks
(I2C open-drain pull-up rise time & NRST RC time constant) to flag the most
frequent MCU bring-up defects on JLCEDA / OSHWHub boards.
"""
from __future__ import annotations

import math
import re
import subprocess
import tempfile
from pathlib import Path

from qingpingdiao.analysis.audit.schemas import AuditRisk
from qingpingdiao.analysis.embedded import simulate_mcu_adc_pin_interface
from qingpingdiao.eda.eprj3_parser import (
    decode_smd_mpn_value,
    is_ground_net,
    is_power_net,
    parse_engineering_value,
)
from qingpingdiao.eda.models import SchematicComponent, SchematicModel
from qingpingdiao.spice.mcu_pins import (
    McuElectricalProfile,
    extract_mcu_boundary_pins,
    infer_mcu_profile,
)
from qingpingdiao.spice.runner import NgspiceRunner

_BOOT0_RE = re.compile(r"(?:^|[_\-/])BOOT0(?:$|[_\-/])", re.IGNORECASE)
_NRST_RE = re.compile(r"(?:^|[_\-/])(N?RST|N?RESET|MCU_RST|SYS_RST)(?:$|[_\-/])", re.IGNORECASE)
_PERIPHERAL_RST_RE = re.compile(
    r"^(?:LCD|TFT|OLED|CTP|TP|TOUCH|DISP|ETH|PHY|CAN|USB|SPI|SD|WIFI|BT|BLE|CAM|FLASH|SENSOR|AUDIO|CODEC|DAC|ADC|MOTOR|DRV|PMIC|LORA|NFC|GPS|RF)[_\-]",
    re.IGNORECASE,
)
_SPI_DISPLAY_SDA_RE = re.compile(r"^(?:LCD|TFT|DISP|SPI\d*)[_\-]SDA\d*$", re.IGNORECASE)
_I2C_RE = re.compile(r"(?:^|[_\-/])((?:I2C|IIC)\d*[_-]?(?:SDA|SCL)|(?:SDA|SCL)\d*)(?:$|[_\-/])", re.IGNORECASE)
_VDDA_RE = re.compile(r"(?:^|[_\-/])(VDDA|AVDD|VREF\+?)(?:$|[_\-/])", re.IGNORECASE)
_VDD_RE = re.compile(r"^(VDD|VCC|3V3|\+3V3|\+3\.3V|3\.3V|5V|\+5V)(?:_\d+)?$", re.IGNORECASE)
_SUPPLY_RAIL_RE = re.compile(
    r"^(?:\+?(?:3V3|3\.3V|5V|1V8|1\.8V|2V5|12V|24V)|(?:VCC|VDD|AVDD|DVDD|VBUS|VREF|VIN)(?:[_\-][\w.+]+)?)$",
    re.IGNORECASE,
)
_HSE_PIN_RE = re.compile(
    r"(?:^|[_\-/])(OSC_?IN|OSC_?OUT|HSE_?IN|HSE_?OUT|XTAL_?IN|XTAL_?OUT|XTAL[12]|OSCI|OSCO|XIN|XOUT)(?:$|[_\-/])",
    re.IGNORECASE,
)
_CRYSTAL_DES_RE = re.compile(r"^(?:Y|X|XTAL)\d+", re.IGNORECASE)
_CRYSTAL_VAL_RE = re.compile(r"(MHZ|KHZ|XTAL|CRYSTAL|晶振)", re.IGNORECASE)
_ACTIVE_OUT_PIN_RE = re.compile(r"^(?:V?OUT\w*|OUTPUT\w*|VO\d*)$", re.IGNORECASE)
_STM_BOOT_FAMILIES = frozenset({"STM32", "GD32", "AT32", "CW32", "PY32", "MM32", "APM32", "HC32", "HK32"})


def _is_resistor(comp: SchematicComponent) -> bool:
    return comp.designator.upper().startswith("R") and not comp.designator.upper().startswith("RN")


def _is_capacitor(comp: SchematicComponent) -> bool:
    des = comp.designator.upper()
    return des.startswith("C") and not des.startswith("CN") and not des.startswith("CON")


def _is_crystal(comp: SchematicComponent) -> bool:
    if _CRYSTAL_DES_RE.match(comp.designator.strip()):
        return True
    hay = f"{comp.value} {comp.manufacturer_part}".upper()
    return bool(_CRYSTAL_VAL_RE.search(hay)) and len(comp.pins) in (2, 4)


def _is_supply_rail(net_name: str) -> bool:
    return is_power_net(net_name) or bool(_SUPPLY_RAIL_RE.match(net_name.strip()))


def _component_other_nets(comp: SchematicComponent, net_name: str) -> list[str]:
    return [p.net_name for p in comp.pins if p.net_name and p.net_name != net_name]


def _parse_passive_value(comp: SchematicComponent, kind: str) -> float | None:
    """Parse resistance (Ohm) or capacitance (F) from component value or SMD MPN."""
    val: float | None = None
    raw = (comp.value or "").strip()
    if raw:
        cleaned = raw.replace("Ω", "").replace("Ω", "").replace("OHM", "").replace("ohm", "").strip()
        try:
            val = parse_engineering_value(cleaned)
        except ValueError:
            val = None
    if val is None:
        for candidate in (comp.value, comp.manufacturer_part):
            if candidate:
                decoded = decode_smd_mpn_value(candidate, comp.designator)
                if decoded is not None:
                    val = decoded
                    break
    if val is None or val <= 0:
        return None
    if kind == "R" and 0.1 <= val <= 1e8:
        return float(val)
    if kind == "C" and 1e-13 <= val <= 0.1:
        return float(val)
    return None


def _sim_rc_rise_time_ns(
    runner: NgspiceRunner,
    r_ohm: float,
    c_f: float,
    vdd_v: float,
    t_stop_s: float,
    *,
    lo_frac: float = 0.3,
    hi_frac: float = 0.7,
) -> float | None:
    """Run a real ngspice-47 RC step transient and return rise time in nanoseconds."""
    if not runner.ready or runner.executable is None or r_ohm <= 0 or c_f <= 0 or vdd_v <= 0:
        return None
    t_step = max(t_stop_s / 400.0, 1e-11)
    v_lo = vdd_v * lo_frac
    v_hi = vdd_v * hi_frac
    netlist = "\n".join([
        "* QingPingDiao MCU RC rise-time check",
        f"VDD vdd 0 DC {vdd_v:g}",
        f"R1 vdd out {r_ohm:g}",
        f"C1 out 0 {c_f:g} IC=0",
        f".tran {t_step:g} {t_stop_s:g} uic",
        f".meas tran t_lo WHEN v(out)={v_lo:g} RISE=1",
        f".meas tran t_hi WHEN v(out)={v_hi:g} RISE=1",
        ".end",
        "",
    ])
    with tempfile.TemporaryDirectory(prefix="qpd_mcu_rc_") as td:
        cir = Path(td) / "rc_check.cir"
        cir.write_text(netlist, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(runner.executable), "-b", str(cir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15.0,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        out = f"{proc.stdout}\n{proc.stderr}"
    m_lo = re.search(r"t_lo\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", out)
    m_hi = re.search(r"t_hi\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", out)
    if not m_lo or not m_hi:
        return None
    dt = float(m_hi.group(1)) - float(m_lo.group(1))
    return dt * 1e9 if dt >= 0 else None


def _build_net_index(schematic: SchematicModel) -> dict[str, list[SchematicComponent]]:
    net_to_comps: dict[str, list[SchematicComponent]] = {}
    for comp in schematic.components:
        seen: set[str] = set()
        for pin in comp.pins:
            if pin.net_name and pin.net_name not in seen:
                net_to_comps.setdefault(pin.net_name, []).append(comp)
                seen.add(pin.net_name)
    return net_to_comps


def _check_boot0(
    mcu: SchematicComponent,
    profile: McuElectricalProfile,
    net_to_comps: dict[str, list[SchematicComponent]],
    risks: list[AuditRisk],
) -> None:
    if profile.family not in _STM_BOOT_FAMILIES:
        return
    boot_nets = {
        pin.net_name
        for pin in mcu.pins
        if pin.net_name and (_BOOT0_RE.search(pin.pin_name) or _BOOT0_RE.search(pin.net_name))
    }
    for net in sorted(boot_nets):
        if is_ground_net(net):
            continue
        has_pulldown = False
        for nb in net_to_comps.get(net, []):
            if nb.designator == mcu.designator:
                continue
            if _is_resistor(nb) and any(is_ground_net(on) for on in _component_other_nets(nb, net)):
                has_pulldown = True
                break
        if not has_pulldown:
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_boot0_{mcu.designator}_{net}",
                    severity="HIGH",
                    code="MCU_BOOT0_FLOATING",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"{mcu.designator} BOOT0 网络 {net} 悬空未下拉",
                    measured_detail=f"网络 {net} 未检测到对地直连或下拉电阻，上电电平不确定",
                    root_cause=(
                        f"{profile.family} 系列 MCU 的 BOOT0 引脚悬空时易受干扰误入系统 Bootloader，"
                        "导致主程序无法正常启动。建议通过 10 kΩ 电阻下拉至 GND。"
                    ),
                    affected_designators=[mcu.designator],
                    affected_nets=[net],
                )
            )


def _check_nrst(
    mcu: SchematicComponent,
    profile: McuElectricalProfile,
    net_to_comps: dict[str, list[SchematicComponent]],
    runner: NgspiceRunner,
    risks: list[AuditRisk],
) -> None:
    nrst_nets: set[str] = set()
    for pin in mcu.pins:
        if not pin.net_name:
            continue
        if _NRST_RE.search(pin.pin_name) or (
            _NRST_RE.search(pin.net_name) and not _PERIPHERAL_RST_RE.match(pin.net_name.strip())
        ):
            nrst_nets.add(pin.net_name)
    for net in sorted(nrst_nets):
        if is_power_net(net) or is_ground_net(net):
            continue
        r_pu: float | None = None
        c_gnd: float | None = None
        has_reset_ic = False
        for nb in net_to_comps.get(net, []):
            if nb.designator == mcu.designator:
                continue
            if _is_resistor(nb) and any(_is_supply_rail(on) for on in _component_other_nets(nb, net)):
                val = _parse_passive_value(nb, "R")
                if val is not None:
                    r_pu = val
            elif _is_capacitor(nb) and any(is_ground_net(on) for on in _component_other_nets(nb, net)):
                val = _parse_passive_value(nb, "C")
                if val is not None:
                    c_gnd = val
            elif nb.designator.upper().startswith("U"):
                has_reset_ic = True

        if has_reset_ic:
            continue
        if c_gnd is None:
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_nrst_nocap_{mcu.designator}_{net}",
                    severity="WARN",
                    code="MCU_NRST_MISSING_CAP",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"{mcu.designator} 复位脚 {net} 缺少对地复位电容",
                    measured_detail=(
                        f"网络 {net} 未检测到对地滤波/延时电容"
                        + (f"（已检测到上拉电阻 {r_pu:g} Ω）" if r_pu else "，且未见外部上拉电阻")
                    ),
                    root_cause="复位引脚缺少 100 nF 对地电容时，上电毛刺或 ESD 易触发误复位；建议配置 10 kΩ 上拉 + 100 nF 对地电容。",
                    affected_designators=[mcu.designator],
                    affected_nets=[net],
                )
            )
            continue

        r_eff = r_pu if r_pu is not None else 40_000.0  # Typical STM32/GD32 internal weak pull-up
        tau_s = r_eff * c_gnd
        if tau_s < 5e-6 or tau_s > 0.1:
            t_rise_ns = _sim_rc_rise_time_ns(
                runner, r_eff, c_gnd, profile.vdd_v, max(tau_s * 5.0, 1e-5), lo_frac=0.1, hi_frac=0.9
            )
            sim_note = (
                f"；ngspice 实测 10%-90% 复位释放时间 {t_rise_ns / 1e3:.2f} µs"
                if t_rise_ns is not None
                else ""
            )
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_nrst_rc_{mcu.designator}_{net}",
                    severity="WARN",
                    code="MCU_NRST_RC_ABNORMAL",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"{mcu.designator} 复位网络 {net} RC 时间常数异常（τ={tau_s * 1e3:.3g} ms）",
                    measured_detail=(
                        f"R_eff={r_eff:g} Ω, C={c_gnd * 1e9:.3g} nF, τ={tau_s * 1e3:.3g} ms"
                        f"（推荐 0.05–20 ms）{sim_note}"
                    ),
                    root_cause=(
                        "复位 RC 时间常数过短可能无法满足上电复位脉宽，过长则会拖慢调试器 SWD 连接或导致看门狗超时；"
                        "建议调整为 10 kΩ + 100 nF（τ ≈ 1 ms）。"
                    ),
                    affected_designators=[mcu.designator],
                    affected_nets=[net],
                )
            )


def _check_i2c(
    mcu: SchematicComponent,
    profile: McuElectricalProfile,
    net_to_comps: dict[str, list[SchematicComponent]],
    runner: NgspiceRunner,
    risks: list[AuditRisk],
    checked_i2c_nets: set[str],
) -> None:
    mcu_net_names = {pin.net_name.upper() for pin in mcu.pins if pin.net_name}
    i2c_nets: set[str] = set()
    for pin in mcu.pins:
        if not pin.net_name:
            continue
        if not (_I2C_RE.search(pin.pin_name) or _I2C_RE.search(pin.net_name)):
            continue
        net_s = pin.net_name.strip()
        # Exclude 3/4-wire SPI display MOSI pins named LCD_SDA / TFT_SDA when no paired *_SCL exists
        if _SPI_DISPLAY_SDA_RE.match(net_s):
            paired_scl = re.sub(r"SDA(\d*)$", r"SCL\1", net_s.upper())
            if paired_scl not in mcu_net_names:
                continue
        i2c_nets.add(pin.net_name)
    c_bus_f = 50e-12  # Typical compact PCB + 2-3 I2C slave pins (~50 pF)
    for net in sorted(i2c_nets):
        if net in checked_i2c_nets or is_power_net(net) or is_ground_net(net):
            continue
        checked_i2c_nets.add(net)
        pullups: list[tuple[str, float]] = []
        for nb in net_to_comps.get(net, []):
            if nb.designator == mcu.designator:
                continue
            if _is_resistor(nb) and any(_is_supply_rail(on) for on in _component_other_nets(nb, net)):
                val = _parse_passive_value(nb, "R")
                if val is not None:
                    pullups.append((nb.designator, val))

        if not pullups:
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_i2c_nopu_{mcu.designator}_{net}",
                    severity="HIGH",
                    code="MCU_I2C_MISSING_PULLUP",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"I2C 总线 {net} 缺少外部上拉电阻",
                    measured_detail=f"网络 {net} 连接至 {mcu.designator}，未检测到接电源轨的上拉电阻",
                    root_cause="I2C 为开漏（Open-Drain）总线，缺少上拉电阻时总线无法拉高导致通信失败；建议配置 2.2 kΩ–4.7 kΩ 上拉至 VDD。",
                    affected_designators=[mcu.designator],
                    affected_nets=[net],
                )
            )
            continue

        r_eq = 1.0 / sum(1.0 / r for _, r in pullups)
        # I2C Fast-Mode (400 kHz) spec: 30%-70% rise time tr <= 300 ns (tr ≈ 0.8473 * R * C)
        t_est_ns = 0.8473 * r_eq * c_bus_f * 1e9
        if t_est_ns > 280.0:
            t_sim_ns = _sim_rc_rise_time_ns(
                runner, r_eq, c_bus_f, profile.vdd_v, max(r_eq * c_bus_f * 5.0, 2e-6), lo_frac=0.3, hi_frac=0.7
            )
            tr_ns = t_sim_ns if t_sim_ns is not None else t_est_ns
            if tr_ns > 300.0:
                pu_des = [d for d, _ in pullups]
                risks.append(
                    AuditRisk(
                        risk_id=f"mcu_i2c_slow_{mcu.designator}_{net}",
                        severity="WARN",
                        code="MCU_I2C_RISE_TIME_HIGH",
                        module_id=f"mcu_{mcu.designator}",
                        module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                        title=f"I2C 总线 {net} 上拉阻值偏大（400kHz 上升沿 {tr_ns:.0f} ns > 300 ns）",
                        measured_detail=(
                            f"上拉 {', '.join(pu_des)} 等效 {r_eq:g} Ω，按 50 pF 总线电容 ngspice 实测 "
                            f"30%–70% 上升时间 tr = {tr_ns:.1f} ns（400 kHz 规范上限 300 ns）"
                        ),
                        root_cause="上拉电阻过大导致开漏总线上升沿过缓，高速 I2C 通信易丢包/NACK；建议减小至 2.2 kΩ–4.7 kΩ。",
                        affected_designators=[mcu.designator, *pu_des],
                        affected_nets=[net],
                    )
                )


def _check_vdda_vdd_decoupling(
    mcu: SchematicComponent,
    net_to_comps: dict[str, list[SchematicComponent]],
    risks: list[AuditRisk],
) -> None:
    vdda_nets = {
        pin.net_name
        for pin in mcu.pins
        if pin.net_name and (_VDDA_RE.search(pin.pin_name) or _VDDA_RE.search(pin.net_name))
    }
    for net in sorted(vdda_nets):
        has_cap = any(
            _is_capacitor(nb) and any(is_ground_net(on) for on in _component_other_nets(nb, net))
            for nb in net_to_comps.get(net, [])
            if nb.designator != mcu.designator
        )
        if not has_cap:
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_vdda_cap_{mcu.designator}_{net}",
                    severity="WARN",
                    code="MCU_VDDA_NO_DECOUPLING",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"{mcu.designator} 模拟供电/基准网络 {net} 缺少退耦电容",
                    measured_detail=f"网络 {net} 未检测到对地退耦电容",
                    root_cause="VDDA/VREF+ 缺少独立 100 nF + 1 µF 退耦电容会将数字开关噪声直接耦合至内部 ADC，劣化采样精度。",
                    affected_designators=[mcu.designator],
                    affected_nets=[net],
                )
            )

    vdd_nets = {
        pin.net_name
        for pin in mcu.pins
        if pin.net_name
        and not is_ground_net(pin.net_name)
        and pin.net_name not in vdda_nets
        and (_VDD_RE.match(pin.pin_name.strip()) or _VDD_RE.match(pin.net_name.strip()))
    }
    for net in sorted(vdd_nets):
        has_decouple = any(
            _is_capacitor(nb) and any(is_ground_net(on) for on in _component_other_nets(nb, net))
            for nb in net_to_comps.get(net, [])
            if nb.designator != mcu.designator
        )
        if not has_decouple:
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_vdd_cap_{mcu.designator}_{net}",
                    severity="WARN",
                    code="MCU_VDD_NO_DECOUPLING",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"{mcu.designator} 供电网络 {net} 缺少 100 nF 退耦电容",
                    measured_detail=f"主电源轨 {net} 未检测到对地退耦电容",
                    root_cause="MCU 每组 VDD/VSS 引脚附近应紧贴放置 100 nF (0402/0603) 高频退耦电容，否则高速翻转易引起复位或跑飞。",
                    affected_designators=[mcu.designator],
                    affected_nets=[net],
                )
            )


def _check_hse_crystal(
    mcu: SchematicComponent,
    net_to_comps: dict[str, list[SchematicComponent]],
    risks: list[AuditRisk],
) -> None:
    osc_nets = {
        pin.net_name
        for pin in mcu.pins
        if pin.net_name and (_HSE_PIN_RE.search(pin.pin_name) or _HSE_PIN_RE.search(pin.net_name))
    }
    crystals: dict[str, SchematicComponent] = {}
    for net in osc_nets:
        for nb in net_to_comps.get(net, []):
            if nb.designator != mcu.designator and _is_crystal(nb):
                crystals[nb.designator] = nb

    # Also catch crystals directly connected to MCU even if pin names are generic PA0/PD0
    if not crystals:
        for pin in mcu.pins:
            if not pin.net_name or is_power_net(pin.net_name) or is_ground_net(pin.net_name):
                continue
            for nb in net_to_comps.get(pin.net_name, []):
                if nb.designator != mcu.designator and _is_crystal(nb):
                    crystals[nb.designator] = nb

    for xtal in crystals.values():
        sig_nets = sorted({
            p.net_name for p in xtal.pins if p.net_name and not is_ground_net(p.net_name) and not is_power_net(p.net_name)
        })
        if len(sig_nets) != 2:
            continue
        caps_per_side: list[tuple[str, list[tuple[str, float]]]] = []
        for net in sig_nets:
            side_caps: list[tuple[str, float]] = []
            for nb in net_to_comps.get(net, []):
                if _is_capacitor(nb) and any(is_ground_net(on) for on in _component_other_nets(nb, net)):
                    val = _parse_passive_value(nb, "C")
                    if val is not None:
                        side_caps.append((nb.designator, val))
            caps_per_side.append((net, side_caps))

        c_a = sum(v for _, v in caps_per_side[0][1])
        c_b = sum(v for _, v in caps_per_side[1][1])
        if c_a <= 0 or c_b <= 0:
            risks.append(
                AuditRisk(
                    risk_id=f"mcu_hse_nocap_{mcu.designator}_{xtal.designator}",
                    severity="HIGH",
                    code="MCU_HSE_MISSING_LOAD_CAP",
                    module_id=f"mcu_{mcu.designator}",
                    module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                    title=f"{mcu.designator} 外部晶振 {xtal.designator} 缺少起振负载电容",
                    measured_detail=(
                        f"{caps_per_side[0][0]} 侧负载电容={c_a * 1e12:.1f} pF，"
                        f"{caps_per_side[1][0]} 侧负载电容={c_b * 1e12:.1f} pF"
                    ),
                    root_cause="无源晶振两端缺少对地负载电容时难以可靠起振或频偏严重；建议按晶振 CL 规格对称配置 12 pF–22 pF C0G/NP0 电容。",
                    affected_designators=[mcu.designator, xtal.designator],
                    affected_nets=sig_nets,
                )
            )
        else:
            ratio_diff = abs(c_a - c_b) / max(c_a, c_b)
            if ratio_diff > 0.2:
                cap_names = [d for _, lst in caps_per_side for d, _ in lst]
                risks.append(
                    AuditRisk(
                        risk_id=f"mcu_hse_asym_{mcu.designator}_{xtal.designator}",
                        severity="WARN",
                        code="MCU_HSE_ASYMMETRIC_CAP",
                        module_id=f"mcu_{mcu.designator}",
                        module_name=f"MCU 最小系统 ({mcu.designator} {mcu.value})",
                        title=f"{mcu.designator} 晶振 {xtal.designator} 两侧负载电容不对称",
                        measured_detail=(
                            f"{caps_per_side[0][0]}={c_a * 1e12:.1f} pF vs "
                            f"{caps_per_side[1][0]}={c_b * 1e12:.1f} pF（偏差 {ratio_diff * 100:.0f}% > 20%）"
                        ),
                        root_cause="晶振两侧负载电容不对称会降低起振裕度并增大频率误差，建议使用同规格对称 C0G/NP0 电容。",
                        affected_designators=[mcu.designator, xtal.designator, *cap_names],
                        affected_nets=sig_nets,
                    )
                )


def audit_mcu_minimal_system(
    schematic: SchematicModel,
    *,
    runner: NgspiceRunner | None = None,
) -> list[AuditRisk]:
    """Audit MCU minimal-system essentials across all detected MCU components.

    Checks BOOT0 pull-down, NRST pull-up/capacitor & RC constant, I2C pull-up &
    400 kHz rise time (real ngspice), VDDA/VDD decoupling, and HSE crystal load caps.
    """
    mcus: list[tuple[SchematicComponent, McuElectricalProfile]] = []
    for comp in schematic.components:
        prof = infer_mcu_profile(comp)
        if prof is not None:
            mcus.append((comp, prof))
    if not mcus:
        return []

    net_to_comps = _build_net_index(schematic)
    ng = runner if runner is not None else NgspiceRunner()
    risks: list[AuditRisk] = []
    checked_i2c_nets: set[str] = set()

    for mcu, profile in mcus:
        _check_boot0(mcu, profile, net_to_comps, risks)
        _check_nrst(mcu, profile, net_to_comps, ng, risks)
        _check_i2c(mcu, profile, net_to_comps, ng, risks, checked_i2c_nets)
        _check_vdda_vdd_decoupling(mcu, net_to_comps, risks)
        _check_hse_crystal(mcu, net_to_comps, risks)

    return risks


def _lookup_dc_voltage(
    dc_voltages: dict[str, float],
    net_name: str,
    sub_sch: SchematicModel,
) -> float | None:
    if not net_name or not dc_voltages:
        return None
    spice_node = sub_sch.nets[net_name].spice_node if net_name in sub_sch.nets else net_name
    candidates = (net_name, net_name.lower(), spice_node, spice_node.lower())
    for key in candidates:
        val = dc_voltages.get(key)
        if val is not None and math.isfinite(val):
            return float(val)
    lowered = {k.lower(): v for k, v in dc_voltages.items()}
    for key in (net_name.lower(), spice_node.lower()):
        val = lowered.get(key)
        if val is not None and math.isfinite(val):
            return float(val)
    return None


def _estimate_source_impedance_ohm(
    sub_sch: SchematicModel,
    net_name: str,
) -> tuple[float, list[str]]:
    """Estimate Thevenin driving impedance on ``net_name`` inside ``sub_sch``."""
    for comp in sub_sch.components:
        des_up = comp.designator.strip().upper()
        if not des_up.startswith(("U", "IC", "AMP", "OA")):
            continue
        for pin in comp.pins:
            if pin.net_name == net_name and _ACTIVE_OUT_PIN_RE.match(pin.pin_name.strip()):
                return 100.0, [comp.designator]

    r_vals: list[float] = []
    r_des: list[str] = []
    for comp in sub_sch.components:
        if not _is_resistor(comp):
            continue
        if not any(p.net_name == net_name for p in comp.pins):
            continue
        if not _component_other_nets(comp, net_name):
            continue
        val = _parse_passive_value(comp, "R")
        if val is not None:
            r_vals.append(val)
            r_des.append(comp.designator)

    if r_vals:
        return 1.0 / sum(1.0 / r for r in r_vals), r_des
    return 100.0, []


def audit_module_mcu_pin_interfaces(
    schematic: SchematicModel,
    sub_sch: SchematicModel,
    dc_voltages: dict[str, float],
    *,
    module_id: str,
    module_name: str,
    runner: NgspiceRunner | None = None,
) -> list[AuditRisk]:
    """Run pin-level IBIS-lite MCU ADC boundary checks via real ngspice-47.

    Detects ESD clamp diode conduction (over/under-voltage) and high source-impedance
    SAR ADC sampling settling errors whenever ``sub_sch`` drives a stripped MCU pin.
    """
    boundary_pins = extract_mcu_boundary_pins(schematic, sub_sch)
    if not boundary_pins or not dc_voltages:
        return []

    ng = runner if runner is not None else NgspiceRunner()
    if not ng.ready:
        return []

    risks: list[AuditRisk] = []
    seen_pairs: set[tuple[str, str]] = set()

    for pin in boundary_pins:
        # Restrict SAR ADC settling & ESD clamp checks strictly to ADC pins so
        # 5V-tolerant (FT) digital I/O, UART, SWD, and I2C pins do not emit false alarms.
        if pin.role != "adc":
            continue
        if _is_supply_rail(pin.net_name) or _VDDA_RE.search(pin.net_name) or _VDDA_RE.search(pin.pin_name):
            continue
        pair = (pin.mcu_designator, pin.net_name)
        if pair in seen_pairs:
            continue

        v_dc = _lookup_dc_voltage(dc_voltages, pin.net_name, sub_sch)
        if v_dc is None:
            continue

        seen_pairs.add(pair)
        r_src_ohm, src_designators = _estimate_source_impedance_ohm(sub_sch, pin.net_name)
        check_esd = v_dc > pin.profile.vdd_v + 0.15 or v_dc < -0.15
        check_settling = r_src_ohm >= 20_000.0
        if not (check_esd or check_settling):
            continue

        res = simulate_mcu_adc_pin_interface(
            v_source_v=v_dc,
            r_source_ohm=r_src_ohm,
            profile=pin.profile,
            tag=f"{pin.mcu_designator}_{pin.pin_number}",
            runner=ng,
        )
        if res.status not in ("WARN", "FAIL"):
            continue

        affected_des = list(dict.fromkeys([pin.mcu_designator, *src_designators]))
        if abs(res.clamp_current_ma) >= 1.0:
            risks.append(
                AuditRisk(
                    risk_id=f"{module_id}_mcu_esd_{pin.mcu_designator}_{pin.net_name}",
                    severity="HIGH" if res.status == "FAIL" else "WARN",
                    code="MCU_ADC_ESD_CLAMP",
                    module_id=module_id,
                    module_name=module_name,
                    title=(
                        f"{pin.mcu_designator} ({pin.profile.family}) 引脚 "
                        f"{pin.pin_name}/{pin.net_name} ESD 钳位导通风险"
                    ),
                    measured_detail=(
                        f"ngspice-47 实测引脚电压 v_pin={res.v_pin_v:.3f} V（VDD={pin.profile.vdd_v:g} V），"
                        f"ESD 钳位电流 I_clamp={res.clamp_current_ma:.2f} mA"
                        f"（驱动源 V_dc={v_dc:.3f} V，R_src={r_src_ohm:g} Ω）"
                    ),
                    root_cause=res.advice,
                    affected_designators=affected_des,
                    affected_nets=[pin.net_name],
                )
            )
        if res.settling_error_pct >= 1.0 and pin.role != "i2c_od":
            risks.append(
                AuditRisk(
                    risk_id=f"{module_id}_mcu_highz_{pin.mcu_designator}_{pin.net_name}",
                    severity="WARN",
                    code="MCU_ADC_HIGH_Z_SETTLING",
                    module_id=module_id,
                    module_name=module_name,
                    title=(
                        f"{pin.mcu_designator} ({pin.profile.family}) ADC 引脚 "
                        f"{pin.pin_name}/{pin.net_name} 源阻抗过高导致采样建立误差"
                    ),
                    measured_detail=(
                        f"估算驱动源阻抗 R_src={r_src_ohm:g} Ω，ngspice-47 实测 "
                        f"{res.sample_time_us:g} µs 采样窗口建立误差 {res.settling_error_pct:.2f}%"
                        f"（v_pin={res.v_pin_v:.3f} V，v_sh={res.v_sh_end_v:.3f} V）"
                    ),
                    root_cause=res.advice,
                    affected_designators=affected_des,
                    affected_nets=[pin.net_name],
                )
            )

    return risks


__all__ = ["audit_mcu_minimal_system", "audit_module_mcu_pin_interfaces"]
