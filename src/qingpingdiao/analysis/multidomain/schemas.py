"""多物理场联合分析 Pydantic 数据模型（热-电结温 / PDN 阻抗 / EMI FFT）。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DomainStatus = Literal["PASS", "WARN", "FAIL", "N/A"]
ThermalCategory = Literal["ldo", "mosfet", "diode", "resistor"]

class ThermalComponentResult(BaseModel):
    """单个发热器件的真实功耗与结温评估结果。"""

    designator: str
    category: ThermalCategory
    part_name: str = ""
    package: str = "未知封装"
    package_known: bool = True
    r_theta_ja_c_per_w: float
    voltage_drop_v: float
    current_a: float
    power_w: float
    ambient_temp_c: float
    junction_temp_c: float
    margin_to_125c: float
    status: DomainStatus
    recommendation: str = ""


class ThermalPartitionSummary(BaseModel):
    """单个电源域分区直流工作点收敛与热评估摘要。"""

    rail_name: str
    excitation_v: float
    component_count: int
    converged: bool
    degraded_passive_only: bool = False
    evaluated_components: int = 0
    note: str = ""


class ThermalAuditResult(BaseModel):
    """全板/子电路热-电结温审计汇总结果。"""

    ambient_temp_c: float = 85.0
    max_junction_temp_c: float | None = None
    hottest_designator: str | None = None
    total_power_w: float = 0.0
    status: DomainStatus = "N/A"
    fail_count: int = 0
    warn_count: int = 0
    pass_count: int = 0
    components: list[ThermalComponentResult] = Field(default_factory=list)
    skipped_unparsed: list[str] = Field(default_factory=list)
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)
    partitioned: bool = False
    partitions: list[ThermalPartitionSummary] = Field(default_factory=list)
    degradation_notes: list[str] = Field(default_factory=list)


class DecouplingCapInfo(BaseModel):
    """电源轨上单颗去耦电容的寄生 RLC 与自谐振参数。"""

    designator: str
    value_str: str
    capacitance_f: float
    package: str
    esr_ohm: float
    esl_nh: float
    srf_hz: float


class PdnImpedanceResult(BaseModel):
    """电源分配网络 (PDN) 频域阻抗 Z(f) 分析结果。"""

    rail_net: str
    target_z_ohm: float = 0.5
    f_start_hz: float = 1e3
    f_stop_hz: float = 1e8
    cap_count: int = 0
    total_capacitance_uf: float = 0.0
    capacitors: list[DecouplingCapInfo] = Field(default_factory=list)
    pcb_r_ohm: float = 0.0
    pcb_l_nh: float = 0.0
    pcb_c_pf: float = 0.0
    frequencies_hz: list[float] = Field(default_factory=list)
    impedance_ohm: list[float] = Field(default_factory=list)
    z_min_ohm: float = 0.0
    f_min_hz: float = 0.0
    z_peak_ohm: float = 0.0
    f_peak_hz: float = 0.0
    has_anti_resonance: bool = False
    status: DomainStatus = "PASS"
    svg_chart: str = ""
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


class MultiRailPdnResult(BaseModel):
    """多电源轨 PDN 阻抗联合扫描与对比汇总结果。"""

    rails_scanned: list[str] = Field(default_factory=list)
    target_z_ohm: float = 0.5
    results: list[PdnImpedanceResult] = Field(default_factory=list)
    worst_rail: str | None = None
    worst_z_peak_ohm: float = 0.0
    worst_f_peak_hz: float = 0.0
    fail_count: int = 0
    warn_count: int = 0
    pass_count: int = 0
    status: DomainStatus = "PASS"
    svg_overlay_chart: str = ""
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)


class EmiPeak(BaseModel):
    """EMI FFT 频谱中检测到的单个谐波或高频振铃峰值。"""

    frequency_hz: float
    amplitude_dbuv: float
    amplitude_v: float
    classification: str
    is_hf_ringing: bool = False


class EmiSpectrumResult(BaseModel):
    """开关节点瞬态波形的真实 NumPy FFT 传导/辐射 EMI 频谱分析结果。"""

    node_name: str
    fundamental_hz: float | None = None
    sample_count: int = 0
    sample_rate_hz: float = 0.0
    frequencies_hz: list[float] = Field(default_factory=list)
    spectrum_dbuv: list[float] = Field(default_factory=list)
    peaks: list[EmiPeak] = Field(default_factory=list)
    has_hf_ringing: bool = False
    worst_hf_freq_hz: float | None = None
    worst_hf_dbuv: float | None = None
    status: DomainStatus = "PASS"
    svg_chart: str = ""
    summary: str = ""
    recommendations: list[str] = Field(default_factory=list)
