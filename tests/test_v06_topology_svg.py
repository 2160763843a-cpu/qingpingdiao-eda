"""Tests for v0.6 interactive inline SVG Root-Cause Topology Diagram and HTML report integration."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from qingpingdiao.analysis.report import generate_html_report, render_html_report
from qingpingdiao.analysis.schemas import (
    DiagnosticReportData,
    MetricEvaluation,
    SensitivityItem,
    SoaCheckItem,
    TopologyFinding,
)
from qingpingdiao.analysis.topology_svg import render_subcircuit_topology_svg
from qingpingdiao.eda.models import PinConnection, SchematicComponent, SchematicModel, SchematicNet


def _build_sample_schematic() -> SchematicModel:
    """Build a realistic multi-stage LDO/RC + Op-Amp subcircuit SchematicModel."""
    return SchematicModel(
        project_name="Demo_Buck_Filter",
        sheets=["Sheet1"],
        components=[
            SchematicComponent(
                id="c_u1",
                designator="U1",
                value="LM358",
                footprint="SOIC-8",
                supplier_part="C7950",
                pins=[
                    PinConnection(pin_number="3", pin_name="IN+", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", pin_name="IN-", net_name="FB_NODE", spice_node="FB_NODE", position=(0, 10)),
                    PinConnection(pin_number="1", pin_name="OUT", net_name="VOUT", spice_node="VOUT", position=(20, 5)),
                    PinConnection(pin_number="4", pin_name="GND", net_name="GND", spice_node="0", position=(10, 20)),
                ],
            ),
            SchematicComponent(
                id="c_r1",
                designator="R1",
                value="20k",
                footprint="R0603",
                supplier_part="C25804",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="FB_NODE", spice_node="FB_NODE", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c_r2",
                designator="R2",
                value="10k",
                footprint="R0603",
                supplier_part="C25804",
                pins=[
                    PinConnection(pin_number="1", net_name="FB_NODE", spice_node="FB_NODE", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c_c1",
                designator="C1",
                value="100nF",
                footprint="C0603",
                supplier_part="C14663",
                pins=[
                    PinConnection(pin_number="1", net_name="VOUT", spice_node="VOUT", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="GND", spice_node="0", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c_l1",
                designator="L1",
                value="10uH",
                footprint="IND_4020",
                pins=[
                    PinConnection(pin_number="1", net_name="VIN", spice_node="VIN", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="SW_MID", spice_node="SW_MID", position=(10, 0)),
                ],
            ),
            SchematicComponent(
                id="c_q1",
                designator="Q1",
                value="AO3400A",
                footprint="SOT-23",
                pins=[
                    PinConnection(pin_number="1", net_name="SW_MID", spice_node="SW_MID", position=(0, 0)),
                    PinConnection(pin_number="2", net_name="VOUT", spice_node="VOUT", position=(10, 0)),
                    PinConnection(pin_number="3", net_name="GND", spice_node="0", position=(10, 10)),
                ],
            ),
        ],
        nets={
            "VIN": SchematicNet(name="VIN", spice_node="VIN", is_power=True, members=["U1.3", "L1.1"]),
            "SW_MID": SchematicNet(name="SW_MID", spice_node="SW_MID", members=["L1.2", "Q1.1"]),
            "FB_NODE": SchematicNet(name="FB_NODE", spice_node="FB_NODE", members=["U1.2", "R1.2", "R2.1"]),
            "VOUT": SchematicNet(name="VOUT", spice_node="VOUT", members=["U1.1", "R1.1", "C1.1", "Q1.2"]),
            "GND": SchematicNet(name="GND", spice_node="0", is_ground=True, members=["U1.4", "R2.2", "C1.2", "Q1.3"]),
        },
    )


def test_render_topology_svg_basic_glyphs_and_zero_cdn() -> None:
    sch = _build_sample_schematic()
    out = render_subcircuit_topology_svg(sch, target_nodes=["VOUT"])

    assert "<svg " in out
    assert "qpd-topo-svg" in out
    assert "http://" not in out
    assert "https://" not in out
    assert "<script src=" not in out.lower()

    # Check inline schematic glyph primitives (resistor polyline, op-amp polygon, inductor arc, wires)
    assert "<polyline " in out
    assert "<polygon " in out
    assert "A 6,6 0 0 1" in out
    assert 'class="qpd-topo-wire' in out

    # Check interactive data attributes
    assert 'data-comp="R1"' in out
    assert 'data-comp="U1"' in out
    assert 'data-footprint="R0603"' in out
    assert 'data-lcsc="C25804"' in out
    assert 'data-net="VOUT"' in out
    assert 'data-net="FB_NODE"' in out
    assert 'class="qpd-topo-net is-target" data-net="VOUT"' in out
    assert 'data-nets="' in out


def test_render_topology_svg_root_cause_eco_and_soa_overlays() -> None:
    sch = _build_sample_schematic()
    root_cause_obj = SimpleNamespace(
        sensitivities=[
            SensitivityItem(
                designator="R1",
                nominal_value="20k",
                metric_name="vout_dc",
                sensitivity_pct=2.30,
                impact_delta=0.075,
                net_nodes=["VOUT", "FB_NODE"],
            ),
            SensitivityItem(
                designator="R2",
                nominal_value="10k",
                metric_name="vout_dc",
                sensitivity_pct=-1.85,
                impact_delta=-0.06,
                net_nodes=["FB_NODE", "GND"],
            ),
        ]
    )
    soa_items = [
        SoaCheckItem(
            designator="R1",
            footprint="R0603",
            category="resistor",
            measured_power_w=0.092,
            rated_power_w=0.1,
            derated_power_w=0.07,
            status="WARN",
            recommendation="Upgrade to 0805",
        ),
        SoaCheckItem(
            designator="Q1",
            footprint="SOT-23",
            category="mosfet",
            measured_power_w=1.25,
            rated_power_w=1.0,
            derated_power_w=0.7,
            status="FAIL",
            recommendation="Use DPAK MOSFET",
        ),
    ]

    out = render_subcircuit_topology_svg(
        sch,
        root_cause=root_cause_obj,
        eco_updates={"R1": "16k"},
        soa_items=soa_items,
        target_nodes=["VOUT"],
    )

    # Root-cause red border class + sensitivity % badges
    assert "is-root-cause" in out
    assert "+2.30%" in out
    assert "-1.85%" in out

    # ECO old -> new label
    assert "is-eco" in out
    assert "20k → 16k" in out
    assert 'data-eco="20k → 16k"' in out

    # SOA WARN and FAIL badges
    assert "is-soa-warn" in out
    assert "is-soa-fail" in out
    assert "SOA WARN 92.0mW" in out
    assert "SOA FAIL 1.25W" in out


def test_render_topology_svg_graceful_fallback_on_empty_or_none() -> None:
    empty_none = render_subcircuit_topology_svg(None)
    assert "qpd-topo-empty" in empty_none
    assert "<svg" not in empty_none

    empty_sch = SchematicModel(project_name="Empty")
    empty_res = render_subcircuit_topology_svg(empty_sch)
    assert "qpd-topo-empty" in empty_res
    assert "<svg" not in empty_res


def test_render_topology_svg_truncates_respecting_max_components() -> None:
    comps = []
    for i in range(1, 15):
        comps.append(
            SchematicComponent(
                id=f"r{i}",
                designator=f"R{i}",
                value="10k",
                pins=[
                    PinConnection(pin_number="1", net_name=f"N{i}", spice_node=f"N{i}", position=(0, 0)),
                    PinConnection(pin_number="2", net_name=f"N{i+1}", spice_node=f"N{i+1}", position=(10, 0)),
                ],
            )
        )
    sch = SchematicModel(project_name="BigChain", components=comps)
    out = render_subcircuit_topology_svg(
        sch,
        eco_updates={"R14": "4.7k"},
        max_components=6,
    )
    assert "已展示关键 6/14 器件" in out
    assert 'data-comp="R14"' in out
    assert "10k → 4.7k" in out


def test_render_topology_svg_escapes_xss_payloads() -> None:
    sch = SchematicModel(
        project_name="XSS",
        components=[
            SchematicComponent(
                id="r1",
                designator="R1",
                value='<script>alert("xss")</script>',
                footprint='0603" onclick="evil()',
                pins=[
                    PinConnection(pin_number="1", net_name='VOUT"><img src=x>', spice_node="VOUT", position=(0, 0)),
                ],
            )
        ],
    )
    out = render_subcircuit_topology_svg(sch)
    assert '<script>alert("xss")</script>' not in out
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in out
    assert 'onclick="evil()' not in out


def test_html_report_integration_with_and_without_schematic(tmp_path: Path) -> None:
    sch = _build_sample_schematic()
    data = DiagnosticReportData(
        project_name="Demo_Buck_Filter",
        goal_summary="Tune feedback divider R1 for 3.3V output",
        passed=True,
        before_metrics=[
            MetricEvaluation(name="vout_dc", measured=2.95, unit="V", passed=False, error_pct=-10.6),
        ],
        after_metrics=[
            MetricEvaluation(name="vout_dc", measured=3.31, unit="V", passed=True, error_pct=0.3),
        ],
        sensitivity=[
            SensitivityItem(
                designator="R1",
                nominal_value="20k",
                metric_name="vout_dc",
                sensitivity_pct=2.30,
                impact_delta=0.075,
                net_nodes=["VOUT", "FB_NODE"],
            )
        ],
        soa_checks=[
            SoaCheckItem(
                designator="R1",
                footprint="R0603",
                category="resistor",
                measured_power_w=0.085,
                rated_power_w=0.1,
                derated_power_w=0.07,
                status="WARN",
                recommendation="Upgrade to 0805",
            )
        ],
        topology_findings=[
            TopologyFinding(
                code="TOPO_FB_NOISE",
                severity="warning",
                title="Feedback node high impedance",
                affected_designators=["R1", "R2"],
                affected_nets=["FB_NODE"],
                root_cause="Divider impedance exceeds 10k",
                safe_to_auto_fix=True,
            )
        ],
        eco_changes=[
            {"designator": "R1", "old_value": "20k", "new_value": "16k", "reason": "E24 snap"},
        ],
    )

    # 1. Backward compatibility when schematic is omitted
    html_no_sch = render_html_report(data)
    assert 'id="section-topology-map"' not in html_no_sch
    h2_nums_no_sch = [int(m) for m in re.findall(r"<h2>(\d+)\.", html_no_sch)]
    assert h2_nums_no_sch == list(range(1, len(h2_nums_no_sch) + 1))

    # 2. Integrated SVG topology section when schematic is provided
    out_file = tmp_path / "diag_with_topo.html"
    generate_html_report(data, out_file, schematic=sch, target_nodes=["VOUT"])
    html_with_sch = out_file.read_text(encoding="utf-8")

    assert 'id="section-topology-map"' in html_with_sch
    assert "根因高亮子电路拓扑图 (Root-Cause Topology Map)" in html_with_sch
    assert "qpd-topo-svg" in html_with_sch
    assert "is-root-cause" in html_with_sch
    assert "+2.30%" in html_with_sch
    assert "20k → 16k" in html_with_sch
    assert "SOA WARN" in html_with_sch
    assert 'class="qpd-topo-net is-target" data-net="VOUT"' in html_with_sch
    assert 'class="qpd-topo-net is-target" data-net="FB_NODE"' in html_with_sch

    # Dynamic sequential numbering with zero gaps
    h2_nums_with_sch = [int(m) for m in re.findall(r"<h2>(\d+)\.", html_with_sch)]
    assert h2_nums_with_sch == list(range(1, len(h2_nums_with_sch) + 1))
    assert len(h2_nums_with_sch) == len(h2_nums_no_sch) + 1
