"""Built-in ngspice plugin, 3-tier model resolution, and convergence self-healing."""
from __future__ import annotations

from qingpingdiao.spice.builtin_models import (
    BUILTIN_MODELS,
    BuiltinModelEntry,
    list_builtin_models,
    lookup_builtin_model,
)
from qingpingdiao.spice.convergence import (
    CONVERGENCE_STRATEGIES,
    ConvergenceStrategy,
    detect_convergence_failure,
    inject_convergence_options,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.parasitics import (
    ParasiticConfig,
    emit_passive_with_parasitics,
    estimate_cap_esr,
    estimate_ind_dcr,
)
from qingpingdiao.spice.provisioner import (
    NgspiceInfo,
    find_ltspice,
    find_ngspice,
    provision_ngspice,
)
from qingpingdiao.spice.runner import (
    NgspiceRunner,
    export_subcircuit_cir,
    normalize_netlist_ac_units,
)
from qingpingdiao.spice.schemas import (
    BranchStress,
    ConvergenceAttempt,
    ModelConfidence,
    ModelResolutionReport,
    ResolvedModel,
    SimulationRequest,
    SimulationResult,
    SimulationType,
    StimulusKind,
    StimulusSpec,
)

get_builtin_model = lookup_builtin_model

__all__ = [
    "BUILTIN_MODELS",
    "CONVERGENCE_STRATEGIES",
    "BranchStress",
    "BuiltinModelEntry",
    "ConvergenceAttempt",
    "ConvergenceStrategy",
    "ModelConfidence",
    "ModelResolutionReport",
    "NgspiceInfo",
    "NgspiceRunner",
    "ParasiticConfig",
    "ResolvedModel",
    "SimulationRequest",
    "SimulationResult",
    "SimulationType",
    "StimulusKind",
    "StimulusSpec",
    "detect_convergence_failure",
    "emit_passive_with_parasitics",
    "estimate_cap_esr",
    "estimate_ind_dcr",
    "export_subcircuit_cir",
    "find_ltspice",
    "find_ngspice",
    "get_builtin_model",
    "inject_convergence_options",
    "list_builtin_models",
    "lookup_builtin_model",
    "normalize_netlist_ac_units",
    "provision_ngspice",
    "resolve_models",
]
