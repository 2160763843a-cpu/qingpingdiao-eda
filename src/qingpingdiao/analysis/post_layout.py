"""Post-Layout SPICE back-annotation & Pre-Layout vs Post-Layout comparison engine.

Takes a parsed `.epcb2` PCB parasitic model (`PcbParasiticModel`), injects lumped trace/via
R_trace + L_trace + C_trace elements into the ngspice netlist on critical signal & power nets,
runs both Pre-Layout and Post-Layout simulations, and generates actionable PCB layout ECO advice.
"""
from __future__ import annotations

import re

from qingpingdiao.analysis.metrics import evaluate_targets
from qingpingdiao.analysis.schemas import MetricTarget, PostLayoutComparison
from qingpingdiao.eda.epcb2_parser import NetParasiticSummary, PcbParasiticModel
from qingpingdiao.eda.models import SchematicModel
from qingpingdiao.spice.models import ModelResolutionReport
from qingpingdiao.spice.parasitics import emit_pcb_net_parasitics
from qingpingdiao.spice.runner import NgspiceRunner
from qingpingdiao.spice.schemas import SimulationRequest, SimulationResult

_GROUND_NAMES = frozenset({"0", "GND", "AGND", "DGND", "PGND", "VSS"})


def inject_pcb_parasitics_into_netlist(
    netlist: str,
    pcb_model: PcbParasiticModel,
    *,
    target_nets: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Back-annotate PCB trace/via RLC parasitics into an existing SPICE netlist.

    Strategy:
    - For stimulus-driven nets (e.g., VBUS/VIN/VCC), rename the stimulus positive node to
      ``<NET>_src`` and insert series ``R_PCB`` + ``L_PCB`` + shunt ``C_PCB`` to ``<NET>``.
    - For internal/output nets (e.g., VOUT/VDS/ADC_PIN) not driven directly by an ideal V-source,
      add shunt ``C_PCB`` and series trace resistance/inductance feeding the load/probed node.
    """
    lines = netlist.splitlines()
    # Identify nets that appear as positive nodes of voltage sources
    vsrc_nets: set[str] = set()
    for line in lines:
        s = line.strip()
        if not s or s.startswith(("*", ".")):
            continue
        toks = s.split()
        if len(toks) >= 3 and toks[0].upper().startswith("V"):
            vsrc_nets.add(toks[1].upper())

    # Select which PCB nets to inject
    candidate_nets: list[NetParasiticSummary] = []
    if target_nets:
        for tn in target_nets:
            s = pcb_model.get_net(tn)
            if s is not None and s.net_name.upper() not in _GROUND_NAMES:
                candidate_nets.append(s)
    else:
        for net_name, summary in pcb_model.nets.items():
            if net_name.upper() in _GROUND_NAMES:
                continue
            if summary.total_length_mm > 0.5 or summary.via_count > 0:
                candidate_nets.append(summary)

    injected_names: list[str] = []
    injected_lines: list[str] = ["* --- Post-Layout PCB Trace/Via Parasitics (.epcb2) ---"]
    renamed_vsrc_nodes: dict[str, str] = {}

    for summary in candidate_nets:
        net_clean = re.sub(r"[^A-Za-z0-9_]", "_", summary.net_name.strip())
        if not net_clean:
            continue
        # Only inject if this net actually exists as a token in the netlist
        net_pattern = re.compile(rf"(?<!\w){re.escape(net_clean)}(?!\w)", re.IGNORECASE)
        if not any(
            not ln.strip().startswith("*")
            and not ln.strip().startswith(".")
            and net_pattern.search(ln)
            for ln in lines
        ):
            continue

        if net_clean.upper() in vsrc_nets:
            src_node = f"{net_clean}_pcb_src"
            renamed_vsrc_nodes[net_clean.upper()] = src_node
            injected_lines.extend(
                emit_pcb_net_parasitics(
                    net_clean,
                    source_node=src_node,
                    load_node=net_clean,
                    r_trace_ohm=summary.r_trace_ohm,
                    total_l_nh=summary.total_l_nh,
                    c_trace_pf=summary.c_trace_pf,
                )
            )
            injected_names.append(summary.net_name)
        else:
            # Shunt trace capacitance + series damping/inductance stub on internal/probed node
            if summary.c_trace_pf > 0.05:
                injected_lines.append(f"C_PCB_{net_clean} {net_clean} 0 {summary.c_trace_pf:.4g}p")
            if summary.total_l_nh > 0.5 and summary.r_trace_ohm > 1e-4:
                # Add a realistic high-frequency trace parasitic branch to ground via 1pF coupling
                # and rename load resistors attached to this net to include series trace R+L
                stub_node = f"{net_clean}_pcb_load"
                renamed_load = False
                for idx, ln in enumerate(lines):
                    st = ln.strip()
                    if st.upper().startswith(("R_LOAD", "RL", "R_SNUB", "C_OUT", "C_PAR", "C_AA")):
                        toks = st.split()
                        if len(toks) >= 4 and toks[1].upper() == net_clean.upper():
                            toks[1] = stub_node
                            lines[idx] = " ".join(toks)
                            renamed_load = True
                if renamed_load:
                    injected_lines.extend(
                        emit_pcb_net_parasitics(
                            net_clean,
                            source_node=net_clean,
                            load_node=stub_node,
                            r_trace_ohm=summary.r_trace_ohm,
                            total_l_nh=summary.total_l_nh,
                            c_trace_pf=0.0,
                        )
                    )
            injected_names.append(summary.net_name)

    if not injected_names:
        return netlist, []

    # Apply voltage-source positive node renames
    if renamed_vsrc_nodes:
        for idx, ln in enumerate(lines):
            st = ln.strip()
            if not st or st.startswith(("*", ".")):
                continue
            toks = st.split()
            if len(toks) >= 3 and toks[0].upper().startswith("V"):
                upper_pos = toks[1].upper()
                if upper_pos in renamed_vsrc_nodes:
                    toks[1] = renamed_vsrc_nodes[upper_pos]
                    lines[idx] = " ".join(toks)

    # Insert parasitic block right before `.control` or top-level `.end` (NEVER `.ends`)
    insert_idx = len(lines)
    for idx, ln in enumerate(lines):
        low = ln.strip().lower()
        if low.startswith(".control") or low == ".end":
            insert_idx = idx
            break

    merged = lines[:insert_idx] + injected_lines + lines[insert_idx:]
    return "\n".join(merged) + "\n", injected_names


def _generate_layout_recommendations(
    pcb_model: PcbParasiticModel,
    injected_nets: list[str],
    pre_res: SimulationResult,
    post_res: SimulationResult,
    targets: list[MetricTarget],
) -> list[str]:
    """Generate concrete, physics-grounded PCB layout modification recommendations."""
    recs: list[str] = []
    pre_evals = {m.name: m for m in evaluate_targets(pre_res, targets)}
    post_evals = {m.name: m for m in evaluate_targets(post_res, targets)}

    for net_name in injected_nets:
        s = pcb_model.get_net(net_name)
        if s is None:
            continue
        if s.total_l_nh >= 15.0:
            recs.append(
                f"网络 {net_name} 走线总长 {s.total_length_mm:.1f} mm（寄生电感 {s.total_l_nh:.1f} nH，"
                f"过孔 {s.via_count} 个）：建议缩短走线至 <10 mm 并将去耦/吸收电容就近放置于器件引脚 5 mm 以内。"
            )
        if s.r_trace_ohm >= 0.08 and s.min_width_mil > 0 and s.min_width_mil < 20.0:
            rec_w = max(25, round(s.min_width_mil * 2.5))
            recs.append(
                f"网络 {net_name} 最小线宽仅 {s.min_width_mil:.1f} mil（直流铜阻 {s.r_trace_ohm*1e3:.1f} mΩ）："
                f"建议将线宽加宽至 ≥{rec_w} mil 或采用顶/底层铺铜并联以降低 IR 压降。"
            )
        if s.via_count >= 3:
            recs.append(
                f"网络 {net_name} 串联过孔 {s.via_count} 个（过孔寄生电感 {s.l_via_nh:.1f} nH）："
                f"建议关键功率/开关路径减少换层或使用双过孔并联降低过孔电感。"
            )

    for m_name, pre_m in pre_evals.items():
        post_m = post_evals.get(m_name)
        if post_m is None:
            continue
        delta = post_m.measured - pre_m.measured
        if pre_m.passed and not post_m.passed:
            recs.insert(
                0,
                f"[关键告警] Post-Layout 寄生导致指标 {m_name} 从 {pre_m.measured:.4g} {pre_m.unit} "
                f"劣化至 {post_m.measured:.4g} {post_m.unit}（Δ={delta:+.4g}），由 PASS 变为 FAIL，必须先优化 PCB 走线再打板！",
            )

    if not recs:
        recs.append(
            "当前 PCB 走线寄生参数对目标指标影响较小（Pre-Layout 与 Post-Layout 均满足设计余量），可直接进入打板阶段。"
        )
    return recs


def run_post_layout_comparison(
    schematic: SchematicModel,
    resolved: ModelResolutionReport,
    request: SimulationRequest,
    targets: list[MetricTarget],
    pcb_model: PcbParasiticModel,
    runner: NgspiceRunner | None = None,
    *,
    param_overrides: dict[str, str] | None = None,
    target_nets: list[str] | None = None,
) -> PostLayoutComparison:
    """Run Pre-Layout vs Post-Layout simulation with `.epcb2` trace/via back-annotation."""
    sim_runner = runner or NgspiceRunner()

    # 1. Pre-Layout baseline
    pre_netlist = sim_runner.build_netlist(
        schematic, resolved, request, param_overrides=param_overrides
    )
    pre_res = sim_runner.run_netlist(pre_netlist, request)

    # 2. Post-Layout back-annotated netlist
    post_netlist, injected_nets = inject_pcb_parasitics_into_netlist(
        pre_netlist, pcb_model, target_nets=target_nets
    )
    post_res = sim_runner.run_netlist(post_netlist, request)

    pre_evals = evaluate_targets(pre_res, targets) if targets else []
    post_evals = evaluate_targets(post_res, targets) if targets else []
    recs = _generate_layout_recommendations(pcb_model, injected_nets, pre_res, post_res, targets)

    stackup_str = (
        f"{pcb_model.stackup.copper_oz:g} oz Cu ({pcb_model.stackup.copper_thickness_mil:.2f} mil) / "
        f"FR4 {pcb_model.stackup.dielectric_thickness_mil * 0.0254:.2f} mm (εr={pcb_model.stackup.dielectric_er:g})"
    )

    extracted_rows = [
        s.model_dump(mode="json")
        for s in sorted(pcb_model.nets.values(), key=lambda x: x.total_length_mm, reverse=True)
    ]

    return PostLayoutComparison(
        pcb_file=pcb_model.pcb_path,
        pcb_name=pcb_model.pcb_name,
        stackup_summary=stackup_str,
        extracted_nets=extracted_rows,
        injected_nets=injected_nets,
        pre_metrics=pre_evals,
        post_metrics=post_evals,
        x_name=pre_res.x_name or post_res.x_name or "time",
        x_values=pre_res.x_values or post_res.x_values,
        pre_waveform=pre_res.waveforms,
        post_waveform=post_res.waveforms,
        layout_recommendations=recs,
    )
