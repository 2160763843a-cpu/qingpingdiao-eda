"""Deterministic regression snapshots for bundled benchmarks (CI) & optional local boards."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from qingpingdiao.eda.constants import DNP_COMPONENT_VALUES
from qingpingdiao.eda.eprj3_parser import parse_eprj3_project

# Bundled MIT-licensed benchmark projects (always run on Linux & Windows CI).
# Tuple: (relative_path, expected_components, expected_nets, max_empty_rcl, expected_floating_pins)
BUNDLED_SNAPSHOTS: list[tuple[str, int, int, int, int]] = [
    ("benchmarks/case1_power_regulator/case1_power_regulator.eprj3", 8, 5, 0, 0),
    ("benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3", 6, 6, 0, 0),
    ("benchmarks/case3_mcu_pwm_adc/case3_mcu_pwm_adc.eprj3", 7, 7, 0, 0),
    ("benchmarks/case4_fault_tolerance/case4_fault_tolerance.eprj3", 2, 4, 0, 1),
    ("benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3", 20, 11, 0, 0),
    ("benchmarks/case6_buck_pdn_4layer/case6_buck_pdn_4layer.eprj3", 38, 12, 0, 0),
    ("benchmarks/case7_bridge_ina_adc/case7_bridge_ina_adc.eprj3", 35, 20, 0, 0),
    ("benchmarks/case8_hbridge_motor_drv/case8_hbridge_motor_drv.eprj3", 40, 18, 0, 0),
    ("benchmarks/case9_breath555_real_board/BREATH-555.eprj3", 28, 28, 0, 0),
]


def _count_empty_rcl(model) -> int:
    count = 0
    for comp in model.components:
        des = comp.designator.strip().upper()
        if len(des) >= 2 and des[0] in {"R", "C", "L"} and des[1].isdigit():
            val_up = (comp.value or "").strip().upper()
            if val_up in DNP_COMPONENT_VALUES:
                continue
            if comp.numeric_value is None:
                count += 1
    return count


@pytest.mark.parametrize(
    ("rel_path", "exp_comps", "exp_nets", "max_empty_rcl", "exp_fp"),
    BUNDLED_SNAPSHOTS,
)
def test_bundled_benchmark_parse_snapshot(
    rel_path: str,
    exp_comps: int,
    exp_nets: int,
    max_empty_rcl: int,
    exp_fp: int,
) -> None:
    """Guard against parser regressions in component/net count, MPN decoding, and NC/FLOATING_PIN."""
    target = Path(rel_path)
    assert target.is_file(), f"Missing bundled benchmark: {rel_path}"
    t0 = time.perf_counter()
    model = parse_eprj3_project(target)
    elapsed = time.perf_counter() - t0

    assert len(model.components) == exp_comps
    assert len(model.nets) == exp_nets
    assert _count_empty_rcl(model) <= max_empty_rcl
    assert sum(1 for i in model.issues if i.code == "FLOATING_PIN") == exp_fp
    assert not any(c.value.startswith("={") for c in model.components)
    assert elapsed < 3.0, f"Parsing {rel_path} regressed to {elapsed:.2f}s"


# Optional local-only third-party .epro2 snapshots (gitignored, never committed for license safety).
_LOCAL_EXTERNAL_DIR = Path("runs/external_audit/github")
LOCAL_EXTERNAL_SNAPSHOTS: list[tuple[str, int, int, int]] = [
    ("ZhaoXingPeng__TinyBot32__ProPrj_max_min_esp32_2026-08-15.epro2", 52, 130, 0),
    ("ScherbakovAl__PIANO_H7__ProPrj_piano_base_v1.0_H7.epro2", 70, 46, 1),
    (
        "tahaofan__AHU-digital-course-project-digital-clock__ProPrj_数电课设——数字时钟_2026-07-05.epro2",
        85,
        85,
        0,
    ),
    ("YUAXI__HomeAssistant-PWM-Fan-Controlx4__project.epro2", 64, 43, 0),
    ("sayhellotojungle__openups__openups_all.epro2", 172, 122, 1),
]


@pytest.mark.skipif(not _LOCAL_EXTERNAL_DIR.is_dir(), reason="Local external .epro2 corpus not present")
@pytest.mark.parametrize(
    ("filename", "exp_comps", "exp_nets", "max_empty_rcl"),
    LOCAL_EXTERNAL_SNAPSHOTS,
)
def test_local_external_epro2_snapshot(
    filename: str,
    exp_comps: int,
    exp_nets: int,
    max_empty_rcl: int,
) -> None:
    target = _LOCAL_EXTERNAL_DIR / filename
    if not target.is_file():
        pytest.skip(f"{filename} not downloaded locally")
    model = parse_eprj3_project(target)
    assert len(model.components) == exp_comps
    assert len(model.nets) == exp_nets
    assert _count_empty_rcl(model) <= max_empty_rcl
    assert not any(c.value.startswith("={") for c in model.components)
