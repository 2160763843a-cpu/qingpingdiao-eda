"""Unit and live integration tests for JLCEDA Pro / EasyEDA Pro CLI integration."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from qingpingdiao import mcp_server
from qingpingdiao.cli import app as cli_app
from qingpingdiao.eda.cli_client import EdaCliClient, EdaCliError
from qingpingdiao.eda.detector import (
    EdaInstallation,
    detect_eda_cli,
    parse_help_output,
    parse_version_tuple,
    probe_eda_executable,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ESCH2 = REPO_ROOT / "samples" / "rc_filter_demo" / "sch" / "Schematic1" / "P1.esch2"


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["lceda-pro.exe"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# ---------------------------------------------------------------------------
# detector.py unit tests
# ---------------------------------------------------------------------------


def test_parse_version_tuple() -> None:
    assert parse_version_tuple("4.1.126.e878aa07") == (4, 1, 126)
    assert parse_version_tuple("v4.1.83") == (4, 1, 83)
    assert parse_version_tuple("unknown") is None


def test_parse_help_output_jlceda_and_easyeda() -> None:
    edition, version = parse_help_output(
        "\nJLCEDA Pro 4.1.126.e878aa07\n\nUsage:\n  lceda-pro <command>\n",
        Path("D:/lceda-pro/lceda-pro.exe"),
    )
    assert edition == "JLCEDA Pro"
    assert version == "4.1.126.e878aa07"

    edition2, version2 = parse_help_output(
        "EasyEDA Pro v4.1.100\nUsage: easyeda-pro",
        Path("C:/Program Files/easyeda-pro/easyeda-pro.exe"),
    )
    assert edition2 == "EasyEDA Pro"
    assert version2 == "4.1.100"


@pytest.mark.parametrize(
    ("help_stdout", "expected_source", "expected_wait"),
    [
        ("JLCEDA Pro 4.1.126.e878aa07\n", True, True),
        ("JLCEDA Pro 4.1.118\n", True, True),
        ("EasyEDA Pro 4.1.106\n", True, False),
        ("JLCEDA Pro 4.1.83\n", True, False),
        ("JLCEDA Pro 4.1.82\n", False, False),
        ("No version info here\n", False, False),
    ],
)
def test_probe_eda_executable_capability_flags(
    tmp_path: Path,
    help_stdout: str,
    expected_source: bool,
    expected_wait: bool,
) -> None:
    exe = tmp_path / "lceda-pro"
    with patch("qingpingdiao.eda.detector.subprocess.run", return_value=_completed(help_stdout)) as mock_run:
        info = probe_eda_executable(exe)

    assert isinstance(info, EdaInstallation)
    assert info.executable == exe
    assert info.source_api_supported is expected_source
    assert info.wait_barriers_supported is expected_wait
    mock_run.assert_called_once()
    _, kwargs = mock_run.call_args
    assert kwargs["check"] is False
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "replace"


def test_detect_eda_cli_prefers_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_exe = tmp_path / "lceda-pro.exe"
    fake_exe.write_text("stub", encoding="utf-8")
    monkeypatch.setenv("LCEDA_CLI_PATH", str(fake_exe))

    with patch(
        "qingpingdiao.eda.detector.subprocess.run",
        return_value=_completed("JLCEDA Pro 4.1.126.e878aa07\n"),
    ):
        info = detect_eda_cli()

    assert info is not None
    assert info.executable == fake_exe
    assert info.edition == "JLCEDA Pro"
    assert info.version == "4.1.126.e878aa07"
    assert info.source_api_supported is True
    assert info.wait_barriers_supported is True


def test_detect_eda_cli_falls_back_to_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_exe = tmp_path / "easyeda-pro.exe"
    fake_exe.write_text("stub", encoding="utf-8")
    monkeypatch.delenv("LCEDA_CLI_PATH", raising=False)

    with (
        patch("qingpingdiao.eda.detector.shutil.which", side_effect=lambda c: str(fake_exe) if c == "easyeda-pro" else None),
        patch("qingpingdiao.eda.detector._iter_registry_candidates", return_value=[]),
        patch("qingpingdiao.eda.detector._iter_common_dir_candidates", return_value=[]),
        patch(
            "qingpingdiao.eda.detector.subprocess.run",
            return_value=_completed("EasyEDA Pro 4.1.90\n"),
        ),
    ):
        info = detect_eda_cli()

    assert info is not None
    assert info.executable == fake_exe
    assert info.edition == "EasyEDA Pro"
    assert info.source_api_supported is True
    assert info.wait_barriers_supported is False


def test_detect_eda_cli_uses_registry_and_common_dirs_when_needed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg_exe = tmp_path / "reg" / "lceda-pro.exe"
    reg_exe.parent.mkdir(parents=True)
    reg_exe.write_text("stub", encoding="utf-8")
    monkeypatch.delenv("LCEDA_CLI_PATH", raising=False)

    with (
        patch("qingpingdiao.eda.detector.shutil.which", return_value=None),
        patch("qingpingdiao.eda.detector._iter_registry_candidates", return_value=[reg_exe]),
        patch("qingpingdiao.eda.detector._iter_common_dir_candidates", return_value=[]),
        patch(
            "qingpingdiao.eda.detector.subprocess.run",
            return_value=_completed("JLCEDA Pro 4.1.120\n"),
        ),
    ):
        info = detect_eda_cli()

    assert info is not None
    assert info.executable == reg_exe
    assert info.wait_barriers_supported is True


def test_detect_eda_cli_returns_none_when_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LCEDA_CLI_PATH", raising=False)
    with (
        patch("qingpingdiao.eda.detector.shutil.which", return_value=None),
        patch("qingpingdiao.eda.detector._iter_registry_candidates", return_value=[]),
        patch("qingpingdiao.eda.detector._iter_common_dir_candidates", return_value=[]),
    ):
        assert detect_eda_cli() is None


def test_iter_common_dir_candidates_skips_non_win32(monkeypatch: pytest.MonkeyPatch) -> None:
    from qingpingdiao.eda.detector import _iter_common_dir_candidates

    monkeypatch.setattr("qingpingdiao.eda.detector.sys.platform", "linux")
    assert list(_iter_common_dir_candidates()) == []


# ---------------------------------------------------------------------------
# cli_client.py unit tests
# ---------------------------------------------------------------------------


def test_client_init_raises_when_not_detected() -> None:
    with (
        patch("qingpingdiao.eda.cli_client.detect_eda_cli", return_value=None),
        pytest.raises(EdaCliError) as exc_info,
    ):
        EdaCliClient()
    assert exc_info.value.code == "CLI_NOT_FOUND"


def test_doctor_and_mode_query(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    responses = [
        _completed(json.dumps({"ok": True, "value": {"connected": True, "bridgeVersion": "4.1.126"}})),
        _completed(json.dumps({"ok": True, "value": {"mode": "HALF_OFFLINE"}})),
    ]
    with patch("qingpingdiao.eda.cli_client.subprocess.run", side_effect=responses) as mock_run:
        doc = client.doctor()
        mode = client.mode_query()

    assert doc["connected"] is True
    assert mode["mode"] == "HALF_OFFLINE"
    assert mock_run.call_args_list[0].args[0][1:] == ["doctor"]
    assert mock_run.call_args_list[1].args[0][1:] == ["mode", "query"]


def test_open_close_and_session_context_always_destroys(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[1] == "open":
            return _completed(json.dumps({"ok": True, "value": {"sessionId": "sess-42"}}))
        return _completed(json.dumps({"ok": True, "value": {"closed": True}}))

    with (
        patch("qingpingdiao.eda.cli_client.subprocess.run", side_effect=fake_run),
        pytest.raises(ValueError, match="boom"),
        client.session_context(project_path=r"D:\proj\demo.eprj3", headless=True) as sid,
    ):
        assert sid == "sess-42"
        raise ValueError("boom")

    assert calls[0][1:] == ["open", "--headless", "true", "--path", "D:/proj/demo.eprj3"]
    assert calls[1][1:] == ["session", "close", "--session", "sess-42", "--destroy"]


def test_invoke_js_uses_temp_code_file_and_cleans_up(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    captured: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        code_file_idx = cmd.index("--code-file") + 1
        code_file_arg = cmd[code_file_idx]
        captured["cmd"] = cmd
        captured["code_file_arg"] = code_file_arg
        captured["code_content"] = Path(code_file_arg).read_text(encoding="utf-8")
        return _completed(json.dumps({"ok": True, "value": {"answer": 123}}))

    with patch("qingpingdiao.eda.cli_client.subprocess.run", side_effect=fake_run):
        result = client.invoke_js("sess-1", "return __CLI__.args.x + 1;", args={"x": 122}, timeout_ms=45000)

    assert result == {"answer": 123}
    assert "\\" not in captured["code_file_arg"]
    assert captured["code_content"] == "return __CLI__.args.x + 1;"
    assert "--timeout" in captured["cmd"]
    assert "45000" in captured["cmd"]
    assert "--args" in captured["cmd"]
    assert not Path(captured["code_file_arg"]).exists()


def test_high_level_js_helpers(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    invoked: list[tuple[str, str, Any]] = []

    def fake_invoke(session_id: str, code: str, args: Any = None, timeout_ms: int = 60000) -> Any:
        invoked.append((session_id, code, args))
        return {"ok": True}

    with patch.object(client, "invoke_js", side_effect=fake_invoke):
        client.export_ngspice_netlist("s1", filename="rc_net")
        client.search_sim_models("s1", "LM358")
        client.update_component_attribute("s1", "proj1", "Schematic1", "P1", "comp1", "Value", "10k")
        client.run_sch_drc("s1")

    assert len(invoked) == 4
    assert "getSimulationNetlistFile" in invoked[0][1]
    assert invoked[0][2]["filename"] == "rc_net"
    assert invoked[0][2]["netlistType"] == "Ngspice"
    assert invoked[0][2]["openFirstSchematic"] is False

    assert "lib_SimulationModel.search" in invoked[1][1]
    assert invoked[1][2] == {"keyword": "LM358"}

    assert "sch_SourcePrimitiveComponent.updateAttribute" in invoked[2][1]
    assert "waitForPersistReady" in invoked[2][1]
    assert "waitForAllDocsConsistent" in invoked[2][1]
    assert invoked[2][2]["componentId"] == "comp1"
    assert invoked[2][2]["value"] == "10k"

    assert "eda.sch_Drc.check()" in invoked[3][1]


def test_format_validate_normalizes_path(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    payload = {"ok": True, "value": {"ok": True, "docs": [{"docType": "SCHEMATIC"}]}}
    with patch("qingpingdiao.eda.cli_client.subprocess.run", return_value=_completed(json.dumps(payload))) as mock_run:
        res = client.format_validate(r"D:\EDA agent\samples\rc_filter_demo\sch\Schematic1\P1.esch2")

    assert res["ok"] is True
    assert mock_run.call_args.args[0][1:] == [
        "format",
        "validate",
        "--file",
        "D:/EDA agent/samples/rc_filter_demo/sch/Schematic1/P1.esch2",
    ]


def test_non_ok_envelope_raises_typed_error(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")
    err_json = json.dumps(
        {
            "ok": False,
            "error": {"code": "FORMAT_VALIDATE_FAILED", "message": "ENOENT: file not found"},
        }
    )
    with (
        patch(
            "qingpingdiao.eda.cli_client.subprocess.run",
            return_value=_completed(err_json, returncode=1),
        ),
        pytest.raises(EdaCliError) as exc_info,
    ):
        client.format_validate("D:/missing.esch2")

    assert exc_info.value.code == "FORMAT_VALIDATE_FAILED"
    assert "ENOENT" in exc_info.value.message
    assert exc_info.value.returncode == 1


def test_invalid_json_and_timeout_raise_eda_cli_error(tmp_path: Path) -> None:
    client = EdaCliClient(executable=tmp_path / "lceda-pro")

    with (
        patch(
            "qingpingdiao.eda.cli_client.subprocess.run",
            return_value=_completed("not-json", returncode=1),
        ),
        pytest.raises(EdaCliError) as exc_info,
    ):
        client.doctor()
    assert exc_info.value.code == "INVALID_RESPONSE"

    with patch(
        "qingpingdiao.eda.cli_client.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["lceda-pro.exe", "doctor"], timeout=30),
    ), pytest.raises(EdaCliError) as exc_info2:
        client.doctor()
    assert exc_info2.value.code == "REQUEST_TIMEOUT"


# ---------------------------------------------------------------------------
# Live integration test (auto-skipped if local lceda-pro is not installed)
# ---------------------------------------------------------------------------


def test_live_eda_cli_detect_mode_and_format_validate() -> None:
    installation = detect_eda_cli()
    if installation is None:
        pytest.skip("Local JLCEDA Pro / EasyEDA Pro CLI not found")

    assert installation.executable.is_file()
    assert installation.version != "unknown"

    client = EdaCliClient(executable=installation.executable)
    mode_info = client.mode_query()
    assert isinstance(mode_info, dict)
    assert "mode" in mode_info

    assert SAMPLE_ESCH2.is_file(), f"Sample file missing: {SAMPLE_ESCH2}"
    validation = client.format_validate(SAMPLE_ESCH2)
    assert isinstance(validation, dict)
    assert "input" in validation
    assert "docs" in validation


# ---------------------------------------------------------------------------
# Online DRC wiring tests (MCP inspect_eprj3 & CLI `qpd inspect --online`)
# ---------------------------------------------------------------------------


def test_mcp_inspect_eprj3_online_drc_and_offline_degradation(tmp_path: Path) -> None:
    sample_project = REPO_ROOT / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"
    fake_install = EdaInstallation(
        executable=tmp_path / "lceda-pro",
        edition="JLCEDA Pro",
        version="4.1.126",
        source_api_supported=True,
        wait_barriers_supported=True,
    )

    mock_client = MagicMock()
    mock_client.doctor.return_value = {"connected": True}
    mock_client.session_context.return_value.__enter__.return_value = "sess-drc-1"
    mock_client.session_context.return_value.__exit__.return_value = None
    mock_client.run_sch_drc.return_value = {"passed": True, "errors": 0, "warnings": 0}

    with (
        patch("qingpingdiao.mcp_server.detect_eda_cli", return_value=fake_install),
        patch("qingpingdiao.mcp_server.EdaCliClient", return_value=mock_client),
    ):
        res = mcp_server.inspect_eprj3(str(sample_project), run_online_drc=True)

    assert res["online_drc"]["ok"] is True
    assert res["online_drc"]["available"] is True
    assert res["online_drc"]["result"]["errors"] == 0
    mock_client.run_sch_drc.assert_called_once_with("sess-drc-1")

    # Graceful offline degradation when CLI is unavailable
    with patch("qingpingdiao.mcp_server.detect_eda_cli", return_value=None):
        degraded = mcp_server.inspect_eprj3(str(sample_project), run_online_drc=True)
    assert degraded["online_drc"]["ok"] is False
    assert degraded["online_drc"]["available"] is False
    assert len(degraded["components"]) >= 2


def test_cli_inspect_online_flag_with_mocked_drc(tmp_path: Path) -> None:
    sample_project = REPO_ROOT / "samples" / "rc_filter_demo" / "rc_filter_demo.eprj3"
    runner = CliRunner()
    fake_install = EdaInstallation(
        executable=tmp_path / "lceda-pro",
        edition="JLCEDA Pro",
        version="4.1.126",
        source_api_supported=True,
        wait_barriers_supported=True,
    )

    mock_client = MagicMock()
    mock_client.session_context.return_value.__enter__.return_value = "sess-cli-drc"
    mock_client.session_context.return_value.__exit__.return_value = None
    mock_client.run_sch_drc.return_value = {"passed": True, "errors": 0}

    with (
        patch("qingpingdiao.cli.detect_eda_cli", return_value=fake_install),
        patch("qingpingdiao.cli.EdaCliClient", return_value=mock_client),
    ):
        res = runner.invoke(cli_app, ["inspect", str(sample_project), "--online"])

    assert res.exit_code == 0, res.stdout
    assert "DRC" in res.stdout
    assert "passed" in res.stdout
    mock_client.run_sch_drc.assert_called_once_with("sess-cli-drc")

    # Graceful degradation when CLI not installed
    with patch("qingpingdiao.cli.detect_eda_cli", return_value=None):
        res_off = runner.invoke(cli_app, ["inspect", str(sample_project), "--online"])
    assert res_off.exit_code == 0, res_off.stdout
    assert "在线 DRC 不可用" in res_off.stdout
