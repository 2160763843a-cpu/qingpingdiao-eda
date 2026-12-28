"""Circuit analysis, root-cause diagnosis, E-series/SOA optimization, topology, embedded, and reporting."""
from __future__ import annotations

from qingpingdiao.analysis.embedded import (
    STANDARD_ADC_SAMPLE_CYCLES,
    McuAdcPinSimResult,
    McuBackPowerSimResult,
    McuGpioDriveSimResult,
    McuPinStatus,
    build_load_step_stimulus,
    build_mcu_gpio_stimulus,
    build_pwm_stimulus,
    derive_firmware_recommendations,
    simulate_mcu_adc_pin_interface,
    simulate_mcu_back_powering,
    simulate_mcu_gpio_drive,
)
from qingpingdiao.analysis.mcu_control import (
    ControlMode,
    ControlStatus,
    McuClosedLoopResult,
    simulate_mcu_closed_loop_control,
)
from qingpingdiao.analysis.metrics import (
    evaluate_targets,
    extract_ac_cutoff_hz,
    extract_ac_peaking_db,
    extract_ac_phase_margin_deg,
    extract_tran_droop_and_overshoot,
    extract_tran_ringing,
    extract_tran_ripple_vpp,
    extract_tran_settling_time,
)
from qingpingdiao.analysis.optimizer import (
    check_soa_derating,
    optimize_parameters,
    snap_standard_value,
)
from qingpingdiao.analysis.report import (
    render_html_report,
    write_html_report,
)
from qingpingdiao.analysis.root_cause import (
    hunt_worst_corners,
    rank_sensitivity,
)
from qingpingdiao.analysis.schemas import (
    CornerResult,
    DiagnosticReportData,
    EmbeddedRecommendation,
    FindingSeverity,
    MetricEvaluation,
    MetricTarget,
    OptimizationResult,
    SensitivityItem,
    SoaCheckItem,
    SoaStatus,
    TopologyFinding,
)
from qingpingdiao.analysis.topology import (
    apply_topology_patch_to_netlist,
    diagnose_topology,
)

__all__ = [
    "STANDARD_ADC_SAMPLE_CYCLES",
    "ControlMode",
    "ControlStatus",
    "CornerResult",
    "DiagnosticReportData",
    "EmbeddedRecommendation",
    "FindingSeverity",
    "McuAdcPinSimResult",
    "McuBackPowerSimResult",
    "McuClosedLoopResult",
    "McuGpioDriveSimResult",
    "McuPinStatus",
    "MetricEvaluation",
    "MetricTarget",
    "OptimizationResult",
    "SensitivityItem",
    "SoaCheckItem",
    "SoaStatus",
    "TopologyFinding",
    "apply_topology_patch_to_netlist",
    "build_load_step_stimulus",
    "build_mcu_gpio_stimulus",
    "build_pwm_stimulus",
    "check_soa_derating",
    "derive_firmware_recommendations",
    "diagnose_topology",
    "evaluate_targets",
    "extract_ac_cutoff_hz",
    "extract_ac_peaking_db",
    "extract_ac_phase_margin_deg",
    "extract_tran_droop_and_overshoot",
    "extract_tran_ringing",
    "extract_tran_ripple_vpp",
    "extract_tran_settling_time",
    "hunt_worst_corners",
    "optimize_parameters",
    "rank_sensitivity",
    "render_html_report",
    "simulate_mcu_adc_pin_interface",
    "simulate_mcu_back_powering",
    "simulate_mcu_closed_loop_control",
    "simulate_mcu_gpio_drive",
    "snap_standard_value",
    "write_html_report",
]
