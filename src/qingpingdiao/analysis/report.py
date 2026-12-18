"""Single-file offline interactive HTML diagnostic report generator.

Backward-compatibility facade over :mod:`qingpingdiao.analysis.reporting`.
"""
from __future__ import annotations

from qingpingdiao.analysis.reporting.charts import (
    _number_section_headings,
    _render_mc_histogram_svg,
    _render_op_bar_chart_svg,
    _render_topology_svg_section,
    _render_waveform_or_op_section,
)
from qingpingdiao.analysis.reporting.primitives import (
    _CSS,
    _confidence_badge,
    _esc,
    _fmt_num,
    _fmt_pct,
    _safe_json_for_script,
    _severity_pill,
    _soa_pill,
    _status_pill,
)
from qingpingdiao.analysis.reporting.renderer import (
    generate_html_report,
    render_html_report,
    write_html_report,
)
from qingpingdiao.analysis.reporting.scripts import _JS
from qingpingdiao.analysis.reporting.sections_core import (
    _render_corners_table,
    _render_eco_table,
    _render_embedded_section,
    _render_metrics_table,
    _render_sensitivity_section,
    _render_soa_table,
    _render_topology_findings,
)
from qingpingdiao.analysis.reporting.sections_extended import (
    _render_adc_cosim_section,
    _render_bom_eco_section,
    _render_monte_carlo_section,
    _render_plain_summary,
    _render_post_layout_section,
)

__all__ = [
    "_CSS",
    "_JS",
    "_confidence_badge",
    "_esc",
    "_fmt_num",
    "_fmt_pct",
    "_number_section_headings",
    "_render_adc_cosim_section",
    "_render_bom_eco_section",
    "_render_corners_table",
    "_render_eco_table",
    "_render_embedded_section",
    "_render_mc_histogram_svg",
    "_render_metrics_table",
    "_render_monte_carlo_section",
    "_render_op_bar_chart_svg",
    "_render_plain_summary",
    "_render_post_layout_section",
    "_render_sensitivity_section",
    "_render_soa_table",
    "_render_topology_findings",
    "_render_topology_svg_section",
    "_render_waveform_or_op_section",
    "_safe_json_for_script",
    "_severity_pill",
    "_soa_pill",
    "_status_pill",
    "generate_html_report",
    "render_html_report",
    "write_html_report",
]
