"""Multi-stage convergence self-healing strategies for ngspice."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ConvergenceStrategy:
    """Single convergence escalation stage for ngspice simulation."""

    stage: int
    name: str
    options_line: str
    use_uic: bool = False
    description: str = ""


CONVERGENCE_STRATEGIES: tuple[ConvergenceStrategy, ...] = (
    ConvergenceStrategy(
        stage=0,
        name="default",
        options_line="",
        use_uic=False,
        description="Default ngspice solver options",
    ),
    ConvergenceStrategy(
        stage=1,
        name="relaxed_dc_stepping",
        options_line=".options gmin=1e-11 gminsteps=50 srcsteps=50 itl1=300 itl4=100",
        use_uic=False,
        description="Increase DC gmin/source stepping and iteration limits",
    ),
    ConvergenceStrategy(
        stage=2,
        name="gear_relaxed_tol",
        options_line=".options method=gear maxord=2 reltol=3e-3 abstol=1e-11 trtol=7 gmin=1e-10",
        use_uic=False,
        description="Switch to Gear integration with relaxed tolerances",
    ),
    ConvergenceStrategy(
        stage=3,
        name="rshunt_gear_uic",
        options_line=".options rshunt=1e12 method=gear reltol=5e-3 gmin=1e-9",
        use_uic=True,
        description="Add 1Tohm rshunt, Gear method, relaxed tolerances, and UIC for transient",
    ),
)

_FAILURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("timestep too small", re.compile(r"timestep\s+too\s+small", re.IGNORECASE)),
    ("singular matrix", re.compile(r"singular\s+matrix", re.IGNORECASE)),
    ("matrix nearly singular", re.compile(r"matrix\s+is\s+nearly\s+singular", re.IGNORECASE)),
    ("no convergence", re.compile(r"no\s+convergence", re.IGNORECASE)),
    ("gmin stepping failed", re.compile(r"gmin\s+stepping\s+failed", re.IGNORECASE)),
    ("source stepping failed", re.compile(r"source\s+stepping\s+failed", re.IGNORECASE)),
    ("dc operating point failed", re.compile(r"dc\s+operating\s+point\s+failed", re.IGNORECASE)),
    ("operating point failed", re.compile(r"operating\s+point\s+failed", re.IGNORECASE)),
    ("transient solution failed", re.compile(r"transient\s+solution\s+failed", re.IGNORECASE)),
    ("iteration limit reached", re.compile(r"iteration\s+limit\s+reached", re.IGNORECASE)),
    (
        "too many iterations without convergence",
        re.compile(r"too\s+many\s+iterations\s+without\s+convergence", re.IGNORECASE),
    ),
    (
        "simulation aborted",
        re.compile(r"(?:tran|ac|op|dc)\s+simulation\(s\)\s+aborted", re.IGNORECASE),
    ),
    ("check node (singular/floating)", re.compile(r"check\s+nodes?\s+\S+", re.IGNORECASE)),
)

_TRAN_LINE_RE = re.compile(r"^(\s*\.?tran\b)(.*)$", re.IGNORECASE)
_HAS_UIC_RE = re.compile(r"\buic\b", re.IGNORECASE)
_CONTROL_RE = re.compile(r"^\s*\.control\b", re.IGNORECASE)
_END_RE = re.compile(r"^\s*\.end\b", re.IGNORECASE)


def get_strategy(stage: int) -> ConvergenceStrategy:
    """Return the :class:`ConvergenceStrategy` for ``stage`` (0..3)."""
    if stage < 0 or stage >= len(CONVERGENCE_STRATEGIES):
        raise ValueError(
            f"Convergence stage must be between 0 and {len(CONVERGENCE_STRATEGIES) - 1}, got {stage}"
        )
    return CONVERGENCE_STRATEGIES[stage]


def detect_convergence_failure(stdout: str, stderr: str, returncode: int) -> str | None:
    """Inspect ngspice output and return a failure reason if convergence failed.

    Returns ``None`` when no convergence/matrix failure signature is detected.
    """
    combined = f"{stdout}\n{stderr}"
    for label, pattern in _FAILURE_PATTERNS:
        match = pattern.search(combined)
        if match:
            # Extract the matching line for better diagnostics
            for line in combined.splitlines():
                if pattern.search(line):
                    cleaned = line.strip()
                    return cleaned if cleaned else label
            return label

    # Fallback: non-zero exit with generic "doAnalyses:" failure
    if returncode != 0:
        for line in combined.splitlines():
            if "doanalyses:" in line.lower() and ("failed" in line.lower() or "abort" in line.lower()):
                return line.strip()

    return None


def _append_uic_to_tran_line(line: str) -> str:
    """Append ``uic`` to a ``.tran`` or control-block ``tran`` command if absent."""
    stripped = line.lstrip()
    if stripped.startswith("*"):
        return line
    match = _TRAN_LINE_RE.match(line)
    if not match:
        return line
    rest = match.group(2)
    # Strip trailing inline comment (if any) before checking/appending
    code_part, sep, comment_part = rest.partition("$")
    if _HAS_UIC_RE.search(code_part):
        return line
    code_trimmed = code_part.rstrip()
    if not code_trimmed:
        return line
    updated = f"{match.group(1)}{code_trimmed} uic"
    if sep:
        updated = f"{updated} {sep}{comment_part}"
    return updated


def inject_convergence_options(netlist: str, stage: int) -> str:
    """Inject stage-specific ``.options`` (and ``uic`` when stage >= 3) into a netlist.

    Stage 0 returns the netlist unchanged.
    ``.options`` is inserted immediately before ``.control`` if present, otherwise
    immediately before ``.end``, otherwise appended at the end of the netlist.
    """
    strategy = get_strategy(stage)
    if stage == 0:
        return netlist

    lines = netlist.splitlines()
    if strategy.use_uic:
        lines = [_append_uic_to_tran_line(line) for line in lines]

    if strategy.options_line:
        insert_idx: int | None = None
        for idx, line in enumerate(lines):
            if _CONTROL_RE.match(line):
                insert_idx = idx
                break
        if insert_idx is None:
            for idx, line in enumerate(lines):
                if _END_RE.match(line):
                    insert_idx = idx
                    break

        comment = f"* [QingPingDiao convergence stage {strategy.stage}: {strategy.name}]"
        injected = [comment, strategy.options_line]
        if insert_idx is not None:
            lines = lines[:insert_idx] + injected + lines[insert_idx:]
        else:
            lines.extend(injected)

    trailing_newline = "\n" if netlist.endswith("\n") else ""
    return "\n".join(lines) + trailing_newline
