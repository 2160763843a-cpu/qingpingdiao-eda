"""Regression tests for report visual polish: SVG layout geometry & friendly _snapshots/ path display."""
from __future__ import annotations

import http.client
import itertools
import json
import math
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from qingpingdiao.analysis.audit.html_report import render_board_audit_html
from qingpingdiao.analysis.audit.schemas import AuditRisk, BoardAuditReport
from qingpingdiao.analysis.multidomain.html_report import render_multidomain_html
from qingpingdiao.analysis.multidomain.pdn_svg import _render_multirail_pdn_svg
from qingpingdiao.analysis.multidomain.schemas import PdnImpedanceResult
from qingpingdiao.analysis.project_diff import ProjectDiffReport, render_project_diff_html
from qingpingdiao.analysis.stability import (
    LoopStabilityResult,
    StabilityStatus,
    render_bode_svg,
    render_stability_html,
)
from qingpingdiao.eda.ext_server import create_ext_server

_SVG_NS = "{http://www.w3.org/2000/svg}"


def _tag(name: str) -> str:
    return f"{_SVG_NS}{name}"


def _parse_viewbox(root: ET.Element) -> tuple[float, float, float, float]:
    vb = root.attrib["viewBox"].split()
    assert len(vb) == 4
    return (float(vb[0]), float(vb[1]), float(vb[2]), float(vb[3]))


def _make_pdn_result(rail_net: str, idx: int) -> PdnImpedanceResult:
    freqs = [10.0 ** (3.0 + 5.0 * i / 30.0) for i in range(31)]
    z_vals = [0.05 + 0.08 * (idx + 1) * (1.0 + 0.5 * math.sin(i * 0.4)) for i in range(31)]
    peak_i = max(range(len(z_vals)), key=lambda i: z_vals[i])
    min_i = min(range(len(z_vals)), key=lambda i: z_vals[i])
    return PdnImpedanceResult(
        rail_net=rail_net,
        cap_count=3,
        total_capacitance_uf=10.2,
        z_min_ohm=z_vals[min_i],
        f_min_hz=freqs[min_i],
        z_peak_ohm=z_vals[peak_i],
        f_peak_hz=freqs[peak_i],
        target_z_ohm=0.5,
        has_anti_resonance=idx % 2 == 0,
        status="FAIL" if z_vals[peak_i] > 0.5 else "PASS",
        frequencies_hz=freqs,
        impedance_ohm=z_vals,
    )


def _make_bode_result(
    *,
    dc_gain_db: float = 80.0,
    fc_hz: float = 250_000.0,
    pm_deg: float = 55.0,
    gm_db: float | None = None,
    f180_hz: float | None = None,
    phase_start_deg: float = 0.0,
    phase_end_deg: float = -160.0,
) -> LoopStabilityResult:
    freqs = [10.0 ** (0.0 + 7.0 * i / 70.0) for i in range(71)]
    # Smoothly descending magnitude crossing 0 dB near fc_hz
    log_fc = math.log10(fc_hz)
    slope = dc_gain_db / max(log_fc, 1.0)
    mags = [dc_gain_db - slope * math.log10(f) for f in freqs]
    phases = [
        phase_start_deg + (phase_end_deg - phase_start_deg) * (i / (len(freqs) - 1))
        for i in range(len(freqs))
    ]
    status: StabilityStatus = "PASS" if pm_deg >= 45.0 else ("WARN" if pm_deg >= 30.0 else "FAIL")
    return LoopStabilityResult(
        ok=True,
        status=status,
        target_ic="U1",
        target_ic_value="LM358",
        ic_kind="opamp",
        break_node="VFB",
        break_pin="IN-",
        break_mode="feedback_input",
        dc_loop_gain_db=dc_gain_db,
        crossover_hz=fc_hz,
        phase_margin_deg=pm_deg,
        gain_margin_db=gm_db,
        phase_crossover_hz=f180_hz,
        frequencies_hz=freqs,
        magnitude_db=mags,
        phase_deg=phases,
        summary_zh="测试总结",
        recommendation_zh="测试建议",
    )


def _rects_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)


# ---------------------------------------------------------------------------
# 1. PDN Multi-Rail SVG Legend Geometry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rail_count", [1, 3, 5, 8])
def test_pdn_multirail_svg_legend_does_not_overlap_xaxis_and_fits_viewbox(rail_count: int) -> None:
    """Legend rows must sit strictly below the X-axis title by >= 16px and fit inside SVG viewBox."""
    rails = [f"+RAIL_{i + 1}" for i in range(rail_count)]
    results = [_make_pdn_result(name, i) for i, name in enumerate(rails)]
    svg = _render_multirail_pdn_svg(results, target_z_ohm=0.5)

    root = ET.fromstring(svg)
    _, _, _, vb_h = _parse_viewbox(root)
    assert float(root.attrib["height"]) == pytest.approx(vb_h)

    texts = list(root.findall(_tag("text")))
    x_label = next(t for t in texts if (t.text or "").strip() == "频率 (Hz，对数坐标)")
    x_label_y = float(x_label.attrib["y"])

    legend_texts = [t for t in texts if ": 峰值 " in (t.text or "")]
    assert len(legend_texts) == rail_count

    legend_ys = sorted({float(t.attrib["y"]) for t in legend_texts})
    assert len(legend_ys) == math.ceil(rail_count / 2)

    # First legend row strictly below X-axis label by at least 16px
    assert legend_ys[0] - x_label_y >= 16.0
    # Every legend row comfortably fits inside viewBox height
    assert all(ly <= vb_h - 12.0 for ly in legend_ys)
    # Consecutive legend rows have comfortable vertical separation
    for y_prev, y_next in itertools.pairwise(legend_ys):
        assert y_next - y_prev >= 20.0

    # All rail labels present
    rendered_legend_blob = " ".join(t.text or "" for t in legend_texts)
    for name in rails:
        assert name in rendered_legend_blob


# ---------------------------------------------------------------------------
# 2. Bode Stability SVG Subplot Title & Margin Badge Placement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_kwargs",
    [
        # High-PM stable op-amp (low-freq phase right near 0° / top of phase plot)
        {"dc_gain_db": 100.0, "fc_hz": 1_000_000.0, "pm_deg": 65.0, "gm_db": None, "f180_hz": None, "phase_start_deg": 0.0, "phase_end_deg": -150.0},
        # Unstable three-pole op-amp with both PM and finite GM
        {"dc_gain_db": 80.0, "fc_hz": 300_000.0, "pm_deg": 18.5, "gm_db": 6.4, "f180_hz": 750_000.0, "phase_start_deg": 0.0, "phase_end_deg": -240.0},
        # Right-edge crossover with large GM near bottom of magnitude panel
        {"dc_gain_db": 60.0, "fc_hz": 3_500_000.0, "pm_deg": 12.0, "gm_db": 18.0, "f180_hz": 5_000_000.0, "phase_start_deg": 10.0, "phase_end_deg": -225.0},
    ],
)
def test_bode_svg_subplot_titles_above_plot_boxes_and_badges_non_overlapping(
    case_kwargs: dict[str, object],
) -> None:
    """Bode subplot titles sit strictly above each plot box; badges stay inside bounds without overlap."""
    res = _make_bode_result(**case_kwargs)  # type: ignore[arg-type]
    svg = render_bode_svg(res)

    root = ET.fromstring(svg)
    _, _, _, vb_h = _parse_viewbox(root)

    # Identify the two subplot frames (fill="#111c33")
    panel_rects = [
        r for r in root.findall(_tag("rect")) if r.attrib.get("fill") == "#111c33"
    ]
    assert len(panel_rects) == 2
    panel_rects.sort(key=lambda r: float(r.attrib["y"]))
    mag_box = panel_rects[0]
    ph_box = panel_rects[1]

    pad_l = float(mag_box.attrib["x"])
    plot_w = float(mag_box.attrib["width"])
    mag_top = float(mag_box.attrib["y"])
    mag_bot = mag_top + float(mag_box.attrib["height"])
    ph_top = float(ph_box.attrib["y"])
    ph_bot = ph_top + float(ph_box.attrib["height"])

    texts = list(root.findall(_tag("text")))
    mag_title = next(t for t in texts if "幅频响应" in (t.text or ""))
    ph_title = next(t for t in texts if "相频响应" in (t.text or ""))
    x_label = next(t for t in texts if (t.text or "").strip() == "频率 (Hz，对数坐标)")

    mag_title_y = float(mag_title.attrib["y"])
    ph_title_y = float(ph_title.attrib["y"])
    x_label_y = float(x_label.attrib["y"])

    # Titles must sit strictly ABOVE their respective plot boxes (outside [y_top, y_bottom])
    assert mag_title_y <= mag_top - 8.0
    assert ph_title_y <= ph_top - 8.0
    assert ph_title_y >= mag_bot + 16.0
    assert x_label_y <= vb_h - 10.0

    # No vertical guide line should cut across the inter-panel title band [mag_bot, ph_top]
    for line in root.findall(_tag("line")):
        y1 = float(line.attrib["y1"])
        y2 = float(line.attrib["y2"])
        assert not (min(y1, y2) < mag_bot and max(y1, y2) > ph_top)

    # Verify callout badge rects sit strictly within their plot boxes and do not overlap each other
    badge_rects = [
        r for r in root.findall(_tag("rect")) if r.attrib.get("fill-opacity") == "0.90"
    ]
    assert len(badge_rects) >= 2  # at least fc and PM

    mag_badges: list[tuple[float, float, float, float]] = []
    ph_badges: list[tuple[float, float, float, float]] = []
    for br in badge_rects:
        bx = float(br.attrib["x"])
        by = float(br.attrib["y"])
        bw = float(br.attrib["width"])
        bh = float(br.attrib["height"])
        assert pad_l <= bx and bx + bw <= pad_l + plot_w
        if by < mag_bot:
            assert mag_top <= by and by + bh <= mag_bot
            mag_badges.append((bx, by, bw, bh))
        else:
            assert ph_top <= by and by + bh <= ph_bot
            ph_badges.append((bx, by, bw, bh))

    for i in range(len(mag_badges)):
        for j in range(i + 1, len(mag_badges)):
            assert not _rects_overlap(mag_badges[i], mag_badges[j])
    for i in range(len(ph_badges)):
        for j in range(i + 1, len(ph_badges)):
            assert not _rects_overlap(ph_badges[i], ph_badges[j])


# ---------------------------------------------------------------------------
# 3. Friendly _snapshots/ Path Display Across All 4 HTML Reports
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "snap_path",
    [
        r"C:\Users\21607\.qingpingdiao\ext_reports\_snapshots\case2_opamp_filter_20261218_162119.epro2",
        "C:/Users/21607/.qingpingdiao/ext_reports/_snapshots/case2_opamp_filter_20261218_162119.epro2",
        "/home/dev/.qingpingdiao/ext_reports/_snapshots/case2_opamp_filter.epro2",
    ],
)
def test_audit_html_hides_snapshot_paths_and_preserves_dataclass(snap_path: str) -> None:
    """Audit HTML renders friendly Chinese labels & clean CLI filenames without mutating report fields."""
    raw_cmd = f'qpd tune "{snap_path}" --seed U1 --node VOUT --tunable R1'
    raw_generic_cmd = (
        r'qpd inspect "C:\Users\21607\.qingpingdiao\ext_reports\_snapshots\current_project.epro2"'
    )
    report = BoardAuditReport(
        project_name="case2_opamp_filter_20261218_162119",
        project_path=snap_path,
        total_components=12,
        total_nets=8,
        risks=[
            AuditRisk(
                risk_id="R001",
                severity="HIGH",
                code="OPAMP_CLIP",
                module_id="mod_1",
                module_name="运放滤波级",
                title="运放输出饱和",
                measured_detail="VOUT = 4.95 V",
                root_cause="增益过高",
                action_command=raw_cmd,
            ),
            AuditRisk(
                risk_id="R002",
                severity="WARN",
                code="ERC_FLOATING",
                module_id="board",
                module_name="整板",
                title="疑似悬空引脚",
                measured_detail="U1.5 未连接",
                root_cause="原理图漏连",
                action_command=raw_generic_cmd,
            ),
        ],
    )

    html_doc = render_board_audit_html(report)
    assert '<html lang="zh-CN">' in html_doc
    assert "https://" not in html_doc
    assert "_snapshots" not in html_doc
    assert "ext_reports" not in html_doc
    assert "20261218_162119" not in html_doc
    assert "嘉立创EDA当前打开工程（实时快照：case2_opamp_filter）" in html_doc
    assert 'qpd tune &quot;case2_opamp_filter.epro2&quot; --seed U1 --node VOUT --tunable R1' in html_doc
    assert "qpd inspect &quot;&lt;当前工程.epro2&gt;&quot;" in html_doc

    # Underlying dataclass fields MUST remain exact original paths
    assert report.project_path == snap_path
    assert report.risks[0].action_command == raw_cmd
    assert report.risks[1].action_command == raw_generic_cmd


def test_audit_html_keeps_normal_project_paths_untouched() -> None:
    """Non-snapshot local project paths and CLI commands render verbatim in audit HTML."""
    normal_path = "D:/projects/case2_opamp_filter/case2_opamp_filter.eprj3"
    normal_cmd = f'qpd tune "{normal_path}" --seed U1 --node VOUT --tunable R1'
    report = BoardAuditReport(
        project_name="case2_opamp_filter",
        project_path=normal_path,
        risks=[
            AuditRisk(
                risk_id="R001",
                severity="MEDIUM",
                code="AC_PEAK",
                module_id="mod_1",
                module_name="运放滤波级",
                title="通带尖峰",
                measured_detail="peaking = 4.2 dB",
                root_cause="阻尼偏低",
                action_command=normal_cmd,
            )
        ],
    )

    html_doc = render_board_audit_html(report)
    assert normal_path in html_doc
    assert f"qpd tune &quot;{normal_path}&quot;" in html_doc
    assert "实时快照" not in html_doc


def test_multidomain_html_snapshot_and_normal_display() -> None:
    """Multidomain HTML formats _snapshots/ paths cleanly while keeping normal names/paths intact."""
    snap_path = (
        r"C:\Users\21607\.qingpingdiao\ext_reports\_snapshots\case2_opamp_filter_20261218_162119.epro2"
    )
    html_from_name = render_multidomain_html(snap_path)
    assert '<html lang="zh-CN">' in html_from_name
    assert "https://" not in html_from_name
    assert "_snapshots" not in html_from_name
    assert "嘉立创EDA当前打开工程（实时快照：case2_opamp_filter）" in html_from_name

    html_from_path = render_multidomain_html(
        "case2_opamp_filter_20261218_162119", project_path=snap_path
    )
    assert "_snapshots" not in html_from_path
    assert "20261218_162119" not in html_from_path
    assert "嘉立创EDA当前打开工程（实时快照：case2_opamp_filter）" in html_from_path

    html_normal = render_multidomain_html(
        "FOC 电机驱动板", project_path="D:/boards/foc_driver.epro2"
    )
    assert "FOC 电机驱动板" in html_normal
    assert "D:/boards/foc_driver.epro2" in html_normal
    assert "实时快照" not in html_normal


def test_stability_html_snapshot_and_normal_display() -> None:
    """Stability HTML formats _snapshots/ paths cleanly while keeping normal names/paths intact."""
    res = _make_bode_result()
    snap_path = (
        "C:/Users/21607/.qingpingdiao/ext_reports/_snapshots/case2_opamp_filter_20261218_162119.epro2"
    )

    html_from_name = render_stability_html(snap_path, res)
    assert '<html lang="zh-CN">' in html_from_name
    assert "https://" not in html_from_name
    assert "_snapshots" not in html_from_name
    assert "嘉立创EDA当前打开工程（实时快照：case2_opamp_filter）" in html_from_name

    html_from_path = render_stability_html("case2_opamp_filter", res, project_path=snap_path)
    assert "_snapshots" not in html_from_path
    assert "嘉立创EDA当前打开工程（实时快照：case2_opamp_filter）" in html_from_path

    html_normal = render_stability_html(
        "case2_opamp_filter", res, project_path="D:/boards/case2_opamp_filter.eprj3"
    )
    assert "D:/boards/case2_opamp_filter.eprj3" in html_normal
    assert "实时快照" not in html_normal


def test_project_diff_html_snapshot_mixed_and_normal_display() -> None:
    """Diff HTML formats _snapshots/ before/after paths cleanly and preserves dataclass fields."""
    before_snap = (
        r"C:\Users\21607\.qingpingdiao\ext_reports\_snapshots\case2_opamp_filter_before.epro2"
    )
    after_snap = (
        "C:/Users/21607/.qingpingdiao/ext_reports/_snapshots/case2_opamp_filter_after.epro2"
    )
    report = ProjectDiffReport(
        before_project_name="case2_opamp_filter_before",
        after_project_name="case2_opamp_filter_after",
        before_path=before_snap,
        after_path=after_snap,
        summary_zh="器件变更：修改 1 个。",
    )

    html_snap = render_project_diff_html(report)
    assert '<html lang="zh-CN">' in html_snap
    assert "https://" not in html_snap
    assert "_snapshots" not in html_snap
    assert "ext_reports" not in html_snap
    assert "改参前快照（case2_opamp_filter）" in html_snap
    assert "改参后快照（case2_opamp_filter）" in html_snap
    # Dataclass JSON fields remain exact
    assert report.before_path == before_snap
    assert report.after_path == after_snap

    # Mixed: local baseline before_path + live snapshot after_path
    local_before = "D:/boards/case2_v1/case2_opamp_filter.eprj3"
    mixed_report = ProjectDiffReport(
        before_project_name="case2_v1",
        after_project_name="case2_opamp_filter_20261218_162119",
        before_path=local_before,
        after_path=r"C:\Users\21607\.qingpingdiao\ext_reports\_snapshots\case2_opamp_filter_20261218_162119.epro2",
        summary_zh="对比测试。",
    )
    html_mixed = render_project_diff_html(mixed_report)
    assert local_before in html_mixed
    assert "改参后快照（case2_opamp_filter）" in html_mixed
    assert "_snapshots" not in html_mixed

    # Normal: both local paths rendered untouched
    local_after = "D:/boards/case2_v2/case2_opamp_filter.eprj3"
    normal_report = ProjectDiffReport(
        before_project_name="case2_v1",
        after_project_name="case2_v2",
        before_path=local_before,
        after_path=local_after,
        summary_zh="正常路径对比。",
    )
    html_normal = render_project_diff_html(normal_report)
    assert local_before in html_normal
    assert local_after in html_normal
    assert "改参前快照" not in html_normal
    assert "改参后快照" not in html_normal


def test_ext_server_multidomain_and_stability_wire_snapshot_project_path(tmp_path: Path) -> None:
    """Live ext_server /api/multidomain and /api/stability render friendly _snapshots/ labels in HTML."""
    repo_root = Path(__file__).resolve().parents[1]
    case2_esch2 = repo_root / "benchmarks" / "case2_opamp_filter" / "sch" / "Schematic1" / "P1.esch2"
    raw_bytes = case2_esch2.read_bytes()

    report_dir = tmp_path / "ext_reports"
    server = create_ext_server(host="127.0.0.1", port=0, report_dir=report_dir)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # 1. Upload snapshot into _snapshots/ via real /api/upload-project endpoint
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            conn.request(
                "POST",
                "/api/upload-project?filename=case2_opamp_filter_20261218_162119.esch2",
                body=raw_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )
            resp = conn.getresponse()
            up_data = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            snap_path = str(up_data["project_path"])
            assert "_snapshots" in snap_path
        finally:
            conn.close()

        # 2. Call /api/multidomain & /api/stability against the uploaded snapshot
        for endpoint in ("/api/multidomain", "/api/stability"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
            try:
                body = json.dumps({"project_path": snap_path}).encode("utf-8")
                conn.request(
                    "POST",
                    endpoint,
                    body=body,
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                data = json.loads(resp.read().decode("utf-8"))
                assert resp.status == 200, data
                html_path = Path(data["html_path"])
                assert html_path.is_file()
                html_doc = html_path.read_text(encoding="utf-8")
                assert '<html lang="zh-CN">' in html_doc
                assert "_snapshots" not in html_doc
                assert "嘉立创EDA当前打开工程（实时快照：" in html_doc
            finally:
                conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_pdn_svg_y_axis_left_margin_and_audit_kpi_cmd_polish() -> None:
    """PDN SVGs reserve >= 96px left margin to avoid Y-axis title/tick overlap; audit KPI & cmd wrap cleanly."""
    from qingpingdiao.analysis.multidomain.pdn_svg import _render_pdn_svg

    single_svg = _render_pdn_svg(
        rail_net="VCC",
        freqs_hz=[1e3, 1e5, 1e8],
        z_ohm=[0.05, 0.25, 125.664],
        target_z_ohm=0.5,
        f_peak_hz=1e8,
        z_peak_ohm=125.664,
        has_anti_resonance=False,
    )
    multi_svg = _render_multirail_pdn_svg([_make_pdn_result("VCC", 0)], 0.5)

    for svg_text in (single_svg, multi_svg):
        root = ET.fromstring(svg_text)
        rects = [el for el in root if el.tag.endswith("rect") and el.attrib.get("fill") == "#0f172a"]
        assert rects
        pad_l = float(rects[0].attrib["x"])
        assert pad_l >= 96.0

    report = BoardAuditReport(
        project_name="case2_opamp_filter",
        project_path="D:/boards/case2_opamp_filter.eprj3",
        total_components=6,
        total_nets=6,
        risks=[
            AuditRisk(
                risk_id="R1",
                severity="HIGH",
                code="AC_PEAKING_INSTABILITY",
                module_id="M1",
                module_name="运放放大/滤波级 (U1 LM358)",
                title="高频 AC 增益尖峰超标",
                measured_detail="4.41 dB",
                root_cause="Q 值过高",
                action_command='qpd tune "case2_opamp_filter.epro2" --seed U1 --node VOUT --tunable R1 --tunable R2',
            )
        ],
    )
    html_doc = render_board_audit_html(report)
    assert "word-break:normal" in html_doc
    assert "word-break:break-all" not in html_doc
    assert "功能模块（仿真成功 / 识别）" in html_doc


