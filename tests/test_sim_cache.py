"""Tests for deterministic SPICE simulation cache and CN*/CON* connector prefix handling."""
from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from qingpingdiao.eda.models import (
    PinConnection,
    SchematicComponent,
    SchematicModel,
    SchematicNet,
)
from qingpingdiao.spice.cache import (
    CACHE_SCHEMA_VERSION,
    SimulationCache,
    build_cache_key,
    extract_include_file_hashes,
    is_sim_cache_disabled,
)
from qingpingdiao.spice.models import resolve_models
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import (
    ModelResolutionReport,
    SimulationRequest,
    SimulationResult,
    StimulusSpec,
)


def _make_divider_netlist(r2_val: str = "1k") -> str:
    return (
        "* Cached voltage divider\n"
        "V1 vin 0 DC 10\n"
        "R1 vin vmid 1k\n"
        f"R2 vmid 0 {r2_val}\n"
        ".end\n"
    )


def _make_tran_rc_netlist(r_val: str = "1k") -> str:
    return (
        "* Cached RC transient\n"
        "V1 vin 0 PULSE(0 5 0 1n 1n 1m 2m)\n"
        f"R1 vin vout {r_val}\n"
        "C1 vout 0 100n\n"
        ".end\n"
    )


def _make_connector_schematic() -> SchematicModel:
    return SchematicModel(
        project_name="XM_POWER_KIT",
        project_path="XM_POWER_KIT.eprj3",
        components=[
            SchematicComponent(
                id="cn1",
                designator="CN1",
                value="WAFER-XH254Z-2A",
                footprint="HDR-TH_2P-P2.54",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(0, 10)),
                ],
            ),
            SchematicComponent(
                id="cn2",
                designator="CN2",
                value="24.243.2",
                footprint="TERM-2P",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(20, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(20, 10)),
                ],
            ),
            SchematicComponent(
                id="con1",
                designator="CON1",
                value="USB-C-16P",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(30, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(30, 10)),
                ],
            ),
            SchematicComponent(
                id="conn1",
                designator="CONN1",
                value="JST-PH-2P",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(40, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(40, 10)),
                ],
            ),
            SchematicComponent(
                id="rl1",
                designator="RL1",
                value="SRD-05VDC-SL-C",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(50, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(50, 10)),
                ],
            ),
            SchematicComponent(
                id="ry1",
                designator="RY1",
                value="G5V-1-DC5",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(60, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(60, 10)),
                ],
            ),
            SchematicComponent(
                id="rt1",
                designator="RT1",
                value="MF52-NTC",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(70, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(70, 10)),
                ],
            ),
            SchematicComponent(
                id="rn1",
                designator="RN1",
                value="EXB-28V-ARRAY",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(80, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(80, 10)),
                ],
            ),
            SchematicComponent(
                id="ld1",
                designator="LD1",
                value="LASER-650NM",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(90, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(90, 10)),
                ],
            ),
            SchematicComponent(
                id="led1",
                designator="LED1",
                value="RED_0603",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(100, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(100, 10)),
                ],
            ),
            SchematicComponent(
                id="r1",
                designator="R1",
                value="1k",
                numeric_value=1000.0,
                spice_value="1k",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(110, 0)),
                    PinConnection(pin_number="2", net_name="VOUT", spice_node="VOUT", position=(120, 0)),
                ],
            ),
            SchematicComponent(
                id="r2",
                designator="R2",
                value="1k",
                numeric_value=1000.0,
                spice_value="1k",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(120, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(120, 10)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True, members=["CN1.1", "R1.1"]),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT", members=["CN2.1", "R1.2", "R2.1"]),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["CN1.2", "CN2.2", "R2.2"]),
        },
    )


# ---------------------------------------------------------------------------
# 1. Connector & non-passive multi-letter prefix exclusion tests
# ---------------------------------------------------------------------------


def test_connectors_and_non_passive_prefixes_not_treated_as_passives(tmp_path: Path) -> None:
    """CN1/CN2 and other non-passive prefixes must never be treated as R/C/L or skipped_unparsed."""
    schematic = _make_connector_schematic()
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 5.0})],
        include_parasitics=False,
    )
    runner = NgspiceRunner(cache=SimulationCache(cache_dir=tmp_path))

    # Case A: with resolve_models() (models.py previously classified CN1/CN2 as passive capacitors)
    resolved = resolve_models(schematic)
    netlist_resolved = runner.build_netlist(schematic, resolved, req)
    assert "* INTERFACE connector CN1 (WAFER-XH254Z-2A)" in netlist_resolved
    assert "* INTERFACE connector CN2 (24.243.2)" in netlist_resolved
    assert "* INTERFACE connector CON1" in netlist_resolved
    assert "* INTERFACE connector CONN1" in netlist_resolved
    assert "SKIPPED UNPARSED passive" not in netlist_resolved
    # Active LED1 diode macro from resolve_models must still be emitted
    assert "X_LED1" in netlist_resolved

    # Case B: with empty ModelResolutionReport (rm is None for every component)
    netlist_empty = runner.build_netlist(schematic, ModelResolutionReport(), req)
    assert "* INTERFACE connector CN1 (WAFER-XH254Z-2A)" in netlist_empty
    assert "* INTERFACE connector CN2 (24.243.2)" in netlist_empty
    assert "SKIPPED UNPARSED passive" not in netlist_empty
    # Ensure none of CN1/CN2/RL1/RY1/RT1/RN1/LD1/LED1 were emitted as SPICE passive cards
    for bad_inst in ("CN1 ", "CN2 ", "CON1 ", "CONN1 ", "RL1 ", "RY1 ", "RT1 ", "RN1 ", "LD1 ", "LED1 "):
        for line in netlist_empty.splitlines():
            assert not line.strip().startswith(bad_inst), f"Unexpected passive card: {line}"

    # Live ngspice run confirms skipped_unparsed is empty and valid resistors simulate properly
    res = runner.run_schematic(schematic, ModelResolutionReport(), req)
    assert res.ok is True, res.error
    assert res.skipped_unparsed == []
    assert res.op_voltages["vout"] == pytest.approx(2.5, abs=1e-4)


# ---------------------------------------------------------------------------
# 2. Cache hit/miss & exact result preservation
# ---------------------------------------------------------------------------


def test_cache_miss_then_hit_preserves_op_tran_and_stresses(tmp_path: Path) -> None:
    """First run misses (cache_hit=False); repeat run hits cache without invoking ngspice."""
    cache = SimulationCache(cache_dir=tmp_path)
    runner = NgspiceRunner(cache=cache)
    assert runner.ready

    # OP test with spy on subprocess.run
    op_netlist = _make_divider_netlist("1k")
    op_req = SimulationRequest(sim_type="op")

    real_run = subprocess.run
    call_count = 0

    def _counting_run(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_run(*args, **kwargs)

    with patch("qingpingdiao.spice.runner.subprocess.run", side_effect=_counting_run):
        res1 = runner.run_netlist(op_netlist, op_req)
        res2 = runner.run_netlist(op_netlist, op_req)

    assert call_count == 1
    assert res1.ok is True and res1.cache_hit is False
    assert res2.ok is True and res2.cache_hit is True
    assert res2.op_voltages == res1.op_voltages
    assert res2.branch_stresses == res1.branch_stresses
    assert res2.netlist == res1.netlist
    assert res2.convergence_attempts == res1.convergence_attempts

    # Transient waveform test
    tran_netlist = _make_tran_rc_netlist("1k")
    tran_req = SimulationRequest(
        sim_type="tran",
        probe_nodes=["vin", "vout"],
        tran_step="20u",
        tran_stop="1m",
    )
    with patch("qingpingdiao.spice.runner.subprocess.run", side_effect=_counting_run):
        t1 = runner.run_netlist(tran_netlist, tran_req)
        t2 = runner.run_netlist(tran_netlist, tran_req)

    assert call_count == 2
    assert t1.ok is True and t1.cache_hit is False
    assert t2.ok is True and t2.cache_hit is True
    assert t2.x_values == t1.x_values
    assert t2.waveforms == t1.waveforms
    assert t2.branch_stresses == t1.branch_stresses


# ---------------------------------------------------------------------------
# 3. Cache invalidation triggers
# ---------------------------------------------------------------------------


def test_cache_invalidated_by_resistor_temp_version_and_external_lib(tmp_path: Path) -> None:
    """Changing resistor value, temperature, ngspice_version, or .lib content invalidates cache."""
    cache = SimulationCache(cache_dir=tmp_path / "cache")
    runner = NgspiceRunner(cache=cache)
    assert runner.ready

    req_base = SimulationRequest(sim_type="op", temperatures=[25.0])
    net_1k = _make_divider_netlist("1k")
    net_3k = _make_divider_netlist("3k")

    # Warm baseline
    r_base = runner.run_netlist(net_1k, req_base)
    assert r_base.ok and r_base.cache_hit is False
    assert r_base.op_voltages["vmid"] == pytest.approx(5.0, abs=1e-4)

    # 1. Resistor change invalidates cache
    r_3k = runner.run_netlist(net_3k, req_base)
    assert r_3k.ok and r_3k.cache_hit is False
    assert r_3k.op_voltages["vmid"] == pytest.approx(7.5, abs=1e-4)

    # 2. Temperature change invalidates cache
    req_hot = SimulationRequest(sim_type="op", temperatures=[85.0])
    r_hot = runner.run_netlist(net_1k, req_hot)
    assert r_hot.ok and r_hot.cache_hit is False

    # 3. ngspice_version change invalidates cache
    orig_info = runner._info
    try:
        runner._info = orig_info.model_copy(update={"version": "ngspice-999-test"})
        r_ver = runner.run_netlist(net_1k, req_base)
        assert r_ver.ok and r_ver.cache_hit is False
    finally:
        runner._info = orig_info

    # 4. External .lib / .include file content change invalidates cache
    lib_file = tmp_path / "ext_res.lib"
    lib_file.write_text(".subckt EXT_R a b\nRint a b 1k\n.ends EXT_R\n", encoding="utf-8")
    lib_posix = lib_file.as_posix()
    net_with_inc = (
        "* External include test\n"
        f'.include "{lib_posix}"\n'
        "V1 vin 0 DC 10\n"
        "R1 vin vmid 1k\n"
        "X1 vmid 0 EXT_R\n"
        ".end\n"
    )

    h1 = extract_include_file_hashes(net_with_inc)
    assert len(h1) == 1
    k1 = build_cache_key(net_with_inc, req_base, runner.ngspice_version, h1)

    res_inc1 = runner.run_netlist(net_with_inc, req_base)
    assert res_inc1.ok and res_inc1.cache_hit is False
    assert res_inc1.op_voltages["vmid"] == pytest.approx(5.0, abs=1e-4)

    res_inc1_repeat = runner.run_netlist(net_with_inc, req_base)
    assert res_inc1_repeat.ok and res_inc1_repeat.cache_hit is True

    # Modify external .lib file content (1k -> 3k) without changing netlist text!
    lib_file.write_text(".subckt EXT_R a b\nRint a b 3k\n.ends EXT_R\n", encoding="utf-8")
    h2 = extract_include_file_hashes(net_with_inc)
    k2 = build_cache_key(net_with_inc, req_base, runner.ngspice_version, h2)
    assert k2 != k1

    res_inc2 = runner.run_netlist(net_with_inc, req_base)
    assert res_inc2.ok and res_inc2.cache_hit is False
    assert res_inc2.op_voltages["vmid"] == pytest.approx(7.5, abs=1e-4)

    # Also verify .lib directive with section name extracts and invalidates on file change
    sec_lib = tmp_path / "models.lib"
    sec_lib.write_text(".lib TT\n.param RVAL=1k\n.endl TT\n", encoding="utf-8")
    net_with_lib = f'* Lib test\n.lib "{sec_lib.as_posix()}" TT\nV1 a 0 5\nR1 a 0 1k\n.end\n'
    kl1 = build_cache_key(net_with_lib, req_base, runner.ngspice_version)
    sec_lib.write_text(".lib TT\n.param RVAL=2k\n.endl TT\n", encoding="utf-8")
    kl2 = build_cache_key(net_with_lib, req_base, runner.ngspice_version)
    assert kl2 != kl1


def test_build_cache_key_includes_all_required_dimensions() -> None:
    """Verify schema version, probe_nodes, parasitics, timeout_s all affect the SHA-256 key."""
    net = _make_divider_netlist("1k")
    req1 = SimulationRequest(
        sim_type="op",
        probe_nodes=["vmid"],
        temperatures=[25.0],
        include_parasitics=True,
        timeout_s=30,
    )
    base_key = build_cache_key(net, req1, "ngspice-47", {})
    assert len(base_key) == 64
    assert CACHE_SCHEMA_VERSION == "qpd-sim-cache-v1"

    assert base_key != build_cache_key(net, req1.model_copy(update={"probe_nodes": ["vin"]}), "ngspice-47", {})
    assert base_key != build_cache_key(net, req1.model_copy(update={"include_parasitics": False}), "ngspice-47", {})
    assert base_key != build_cache_key(net, req1.model_copy(update={"timeout_s": 60}), "ngspice-47", {})
    assert base_key != build_cache_key(net, req1.model_copy(update={"sim_type": "dc"}), "ngspice-47", {})
    assert base_key != build_cache_key(net, req1, "ngspice-46", {})


# ---------------------------------------------------------------------------
# 4. Failures & monte_carlo are NEVER cached
# ---------------------------------------------------------------------------


def test_failed_simulation_and_monte_carlo_never_cached(tmp_path: Path) -> None:
    """Failed runs (ok=False) and monte_carlo runs must never be written to or served from cache."""
    cache = SimulationCache(cache_dir=tmp_path)
    runner = NgspiceRunner(cache=cache)
    assert runner.ready

    # Broken netlist -> ok=False
    bad_netlist = "* Broken syntax\nX_MISSING n1 n2 NONEXISTENT_SUBCKT\n.end\n"
    req_op = SimulationRequest(sim_type="op")
    fail1 = runner.run_netlist(bad_netlist, req_op)
    assert fail1.ok is False
    assert fail1.cache_hit is False
    assert list(tmp_path.glob("*.json.gz")) == []

    fail2 = runner.run_netlist(bad_netlist, req_op)
    assert fail2.ok is False
    assert fail2.cache_hit is False

    # Direct cache.put guard rejects ok=False and monte_carlo
    assert cache.put("deadbeef", SimulationResult(ok=False, sim_type="op", error="boom")) is False
    assert cache.put("deadbeef2", SimulationResult(ok=True, sim_type="monte_carlo")) is False

    # Monte Carlo via run_netlist and run_schematic never caches
    mc_req = SimulationRequest(sim_type="monte_carlo", mc_runs=2, mc_seed=7)
    mc_net = _make_divider_netlist("1k")
    mc1 = runner.run_netlist(mc_net, mc_req)
    mc2 = runner.run_netlist(mc_net, mc_req)
    assert mc1.ok is True and mc1.cache_hit is False
    assert mc2.ok is True and mc2.cache_hit is False
    assert list(tmp_path.glob("*.json.gz")) == []


# ---------------------------------------------------------------------------
# 5. Bypass controls: QPD_SIM_CACHE=0, QPD_SIM_CACHE_DIR, use_cache=False
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("env_val", ["0", "false", "FALSE", "no", "off"])
def test_env_disable_bypasses_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_val: str,
) -> None:
    cache = SimulationCache(cache_dir=tmp_path)
    runner = NgspiceRunner(cache=cache)
    net = _make_divider_netlist("1k")
    req = SimulationRequest(sim_type="op")

    # Warm entry first while enabled
    warm = runner.run_netlist(net, req)
    assert warm.ok and warm.cache_hit is False

    monkeypatch.setenv("QPD_SIM_CACHE", env_val)
    assert is_sim_cache_disabled() is True
    assert cache.enabled is False

    bypassed = runner.run_netlist(net, req)
    assert bypassed.ok is True
    assert bypassed.cache_hit is False


def test_use_cache_false_and_env_cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_dir = tmp_path / "env_cache"
    monkeypatch.setenv("QPD_SIM_CACHE_DIR", str(env_dir))
    monkeypatch.delenv("QPD_SIM_CACHE", raising=False)

    runner = NgspiceRunner()
    assert runner.cache.cache_dir == env_dir

    net = _make_divider_netlist("2k")
    res_miss = runner.run_netlist(net, SimulationRequest(sim_type="op", use_cache=True))
    assert res_miss.ok and res_miss.cache_hit is False
    assert len(list(env_dir.glob("*.json.gz"))) == 1

    res_hit = runner.run_netlist(net, SimulationRequest(sim_type="op", use_cache=True))
    assert res_hit.ok and res_hit.cache_hit is True

    res_bypass = runner.run_netlist(net, SimulationRequest(sim_type="op", use_cache=False))
    assert res_bypass.ok and res_bypass.cache_hit is False


# ---------------------------------------------------------------------------
# 6. Corruption handling & LRU pruning
# ---------------------------------------------------------------------------


def test_corrupted_cache_file_deleted_and_treated_as_miss(tmp_path: Path) -> None:
    cache = SimulationCache(cache_dir=tmp_path)
    runner = NgspiceRunner(cache=cache)
    net = _make_divider_netlist("1k")
    req = SimulationRequest(sim_type="op")

    r1 = runner.run_netlist(net, req)
    assert r1.ok and r1.cache_hit is False

    cache_files = list(tmp_path.glob("*.json.gz"))
    assert len(cache_files) == 1
    corrupt_target = cache_files[0]
    corrupt_target.write_bytes(b"corrupted-not-gzip-json-bytes!!!")

    # Direct cache get deletes corrupted file and returns None
    key = corrupt_target.name[: -len(".json.gz")]
    assert cache.get(key) is None
    assert not corrupt_target.exists()

    # Re-running succeeds cleanly and repopulates a healthy entry
    r2 = runner.run_netlist(net, req)
    assert r2.ok and r2.cache_hit is False
    r3 = runner.run_netlist(net, req)
    assert r3.ok and r3.cache_hit is True


def test_lru_pruning_evicts_oldest_20_percent(tmp_path: Path) -> None:
    cache = SimulationCache(cache_dir=tmp_path, max_entries=10)
    base_res = SimulationResult(ok=True, sim_type="op", op_voltages={"vout": 2.5})

    # Write 10 entries with monotonically increasing mtimes
    for idx in range(10):
        key = f"k_{idx:02d}"
        assert cache.put(key, base_res) is True
        p = cache.entry_path(key)
        ts = 1_700_000_000 + idx * 100
        os.utime(p, (ts, ts))

    # Access k_00 to refresh its mtime (should survive pruning!)
    hit = cache.get("k_00")
    assert hit is not None and hit.cache_hit is True

    # 11th write exceeds max_entries=10 -> prunes oldest 20% (ceil(11*0.20) = 3 oldest)
    assert cache.put("k_10", base_res) is True
    remaining = sorted(p.name[: -len(".json.gz")] for p in tmp_path.glob("*.json.gz"))
    assert len(remaining) == 8
    # k_01, k_02, k_03 were the 3 oldest and must be evicted; k_00 (recently touched) and k_10 survive
    assert "k_00" in remaining
    assert "k_10" in remaining
    for evicted in ("k_01", "k_02", "k_03"):
        assert evicted not in remaining


# ---------------------------------------------------------------------------
# 7. Concurrent multi-thread reads & writes
# ---------------------------------------------------------------------------


def test_concurrent_multithread_cache_reads_and_writes(tmp_path: Path) -> None:
    """Concurrent ThreadPoolExecutor runs (like rank_sensitivity) succeed cleanly without races."""
    cache = SimulationCache(cache_dir=tmp_path)
    runner = NgspiceRunner(cache=cache)
    assert runner.ready

    req = SimulationRequest(sim_type="op")
    # 4 distinct resistor values x 4 duplicate tasks = 16 concurrent runs across 8 threads
    r_values = ["1k", "2k", "4k", "10k"] * 4

    def _worker(r_val: str) -> tuple[str, SimulationResult]:
        res = runner.run_netlist(_make_divider_netlist(r_val), req)
        return r_val, res

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, r_values))

    assert len(results) == 16
    expected_v = {"1k": 5.0, "2k": 10.0 * 2.0 / 3.0, "4k": 8.0, "10k": 10.0 * 10.0 / 11.0}
    for r_val, res in results:
        assert res.ok is True, res.error
        assert res.op_voltages["vmid"] == pytest.approx(expected_v[r_val], abs=1e-3)

    # No orphaned temp files remain and exactly 4 unique cache entries exist
    assert list(tmp_path.glob("*.tmp")) == []
    assert len(list(tmp_path.glob("*.json.gz"))) == 4

    # Subsequent concurrent wave should be 100% cache hits
    with ThreadPoolExecutor(max_workers=8) as pool:
        wave2 = list(pool.map(_worker, r_values))
    assert all(res.ok and res.cache_hit for _, res in wave2)


# ---------------------------------------------------------------------------
# 8. 0-ohm SMD jumper resistors & Phase 1.5 MCP/ext_server wiring
# ---------------------------------------------------------------------------


def test_zero_ohm_jumper_resistor_emits_1m_and_converges(tmp_path: Path) -> None:
    """0-ohm jumpers (e.g. 0603WAF0000T5E / 0R) emit 1m with comment instead of singular 0."""
    schematic = SchematicModel(
        project_name="jumper_test",
        project_path="jumper_test.eprj3",
        components=[
            SchematicComponent(
                id="r32",
                designator="R32",
                value="0603WAF0000T5E",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="VMID", spice_node="VMID", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="r33",
                designator="R33",
                value="0R",
                numeric_value=0.0,
                spice_value="0",
                pins=[
                    PinConnection(pin_number="1", net_name="VMID", spice_node="VMID", position=(20, 0)),
                    PinConnection(pin_number="2", net_name="VOUT", spice_node="VOUT", position=(30, 0)),
                ],
            ),
            SchematicComponent(
                id="rload",
                designator="R1",
                value="1k",
                numeric_value=1000.0,
                spice_value="1k",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(40, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(40, 10)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True, members=["R32.1"]),
            "VMID": SchematicNet(name="VMID", spice_node="VMID", members=["R32.2", "R33.1"]),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT", members=["R33.2", "R1.1"]),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["R1.2"]),
        },
    )
    resolved = resolve_models(schematic)
    req = SimulationRequest(
        sim_type="op",
        stimuli=[StimulusSpec(name="V1", node_pos="VIN", node_neg="0", kind="dc", params={"dc": 5.0})],
        include_parasitics=False,
    )
    runner = NgspiceRunner(cache=SimulationCache(cache_dir=tmp_path))
    netlist = runner.build_netlist(schematic, resolved, req)

    assert "* 0R jumper (1m ohm)" in netlist
    assert "R32 VIN VMID 1m" in netlist
    assert "R33 VMID VOUT 1m" in netlist
    assert "R32 VIN VMID 0\n" not in netlist
    assert "R33 VMID VOUT 0\n" not in netlist

    res = runner.run_netlist(netlist, req)
    assert res.ok is True, res.error
    assert res.op_voltages["vout"] == pytest.approx(5.0, abs=1e-4)


def test_mcp_and_ext_server_bom_enrichment_wiring(tmp_path: Path) -> None:
    """inspect_eprj3 / analyze_multidomain and ext_server validate and apply optional bom_csv_path."""
    import json
    import urllib.error
    import urllib.request

    from qingpingdiao.eda.ext_server import create_ext_server
    from qingpingdiao.mcp_server import analyze_multidomain, inspect_eprj3

    rc_demo = Path(__file__).resolve().parents[1] / "samples" / "rc_filter_demo"
    bom_csv = tmp_path / "rc_bom.csv"
    bom_csv.write_text(
        "Designator,Value,LCSC Part #\nR1,1.6k,C22775\nC1,100nF,C14663\n",
        encoding="utf-8-sig",
    )

    insp = inspect_eprj3(str(rc_demo), bom_csv_path=str(bom_csv))
    assert insp["bom_enrichment"]["matched_designators"] == 2
    assert insp["bom_enrichment"]["enriched_lcsc_parts"] >= 2

    md = analyze_multidomain(str(rc_demo), bom_csv_path=str(bom_csv))
    assert md["ok"] is True
    assert md["bom_enrichment"]["matched_designators"] == 2
    assert "partitioned" in md["thermal"]

    # ext_server /api/multidomain rejects unsupported BOM suffix (400) and accepts valid CSV (200)
    bad_bom = tmp_path / "not_a_bom.txt"
    bad_bom.write_text("Designator,Value\nR1,1k\n", encoding="utf-8")

    server = create_ext_server(host="127.0.0.1", port=0, report_dir=tmp_path / "reports")
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"

        bad_req = urllib.request.Request(
            f"{base_url}/api/multidomain",
            data=json.dumps({"project_path": str(rc_demo), "bom_csv_path": str(bad_bom)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=15)
        assert exc_info.value.code == 400

        ok_req = urllib.request.Request(
            f"{base_url}/api/multidomain",
            data=json.dumps({"project_path": str(rc_demo), "bom_csv_path": str(bom_csv)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(ok_req, timeout=30) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["bom_enrichment"]["matched_designators"] == 2
        assert "partitioned" in data["thermal"]
    finally:
        server.shutdown()
        server.server_close()
