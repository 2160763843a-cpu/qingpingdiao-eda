"""Focused cross-platform unit tests for qingpingdiao.eda.detector."""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest

from qingpingdiao.eda import detector


def test_parse_version_tuple_and_help_output() -> None:
    assert detector.parse_version_tuple("4.1.126.e878aa07") == (4, 1, 126)
    assert detector.parse_version_tuple(" v4.1.83 ") == (4, 1, 83)
    assert detector.parse_version_tuple("unknown") is None

    assert detector.parse_help_output("JLCEDA Pro v4.1.126", Path("foo.exe")) == (
        "JLCEDA Pro",
        "4.1.126",
    )
    assert detector.parse_help_output("EasyEDA Pro 4.1.90", Path("foo.exe")) == (
        "EasyEDA Pro",
        "4.1.90",
    )
    assert detector.parse_help_output("version 4.1.85", Path("easyeda-pro.exe")) == (
        "EasyEDA Pro",
        "4.1.85",
    )
    assert detector.parse_help_output("version 4.1.85", Path("lceda-pro")) == (
        "JLCEDA Pro",
        "4.1.85",
    )
    assert detector.parse_help_output("no version here", Path("other-bin")) == (
        "Unknown",
        "unknown",
    )


def test_probe_eda_executable_success_and_failures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "lceda-pro.exe"
    exe.write_text("", encoding="utf-8")

    def _ok_run(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(stdout="JLCEDA Pro 4.1.126.e878aa07\n", stderr="")

    monkeypatch.setattr(detector.subprocess, "run", _ok_run)
    inst = detector.probe_eda_executable(exe)
    assert inst.edition == "JLCEDA Pro"
    assert inst.version == "4.1.126.e878aa07"
    assert inst.source_api_supported is True
    assert inst.wait_barriers_supported is True

    def _old_run(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(stdout="EasyEDA Pro 4.0.10\n", stderr="")

    monkeypatch.setattr(detector.subprocess, "run", _old_run)
    old_inst = detector.probe_eda_executable(exe)
    assert old_inst.edition == "EasyEDA Pro"
    assert old_inst.source_api_supported is False
    assert old_inst.wait_barriers_supported is False

    def _timeout_run(*_args: object, **_kwargs: object) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(cmd=str(exe), timeout=1.0)

    monkeypatch.setattr(detector.subprocess, "run", _timeout_run)
    to_inst = detector.probe_eda_executable(exe)
    assert to_inst.version == "unknown"
    assert to_inst.source_api_supported is False

    def _oserr_run(*_args: object, **_kwargs: object) -> SimpleNamespace:
        raise OSError("cannot execute")

    monkeypatch.setattr(detector.subprocess, "run", _oserr_run)
    err_inst = detector.probe_eda_executable(exe)
    assert err_inst.version == "unknown"


def test_iter_registry_candidates_fake_winreg(monkeypatch: pytest.MonkeyPatch) -> None:
    # Non-win32 yields nothing
    monkeypatch.setattr(detector.sys, "platform", "linux")
    assert list(detector._iter_registry_candidates()) == []
    assert list(detector._iter_common_dir_candidates()) == []

    # Fake winreg module on win32
    class _FakeKey:
        def __init__(self, name: str) -> None:
            self.name = name

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    fake_winreg = types.ModuleType("winreg")
    fake_winreg.HKEY_LOCAL_MACHINE = "HKLM"  # type: ignore[attr-defined]
    fake_winreg.HKEY_CURRENT_USER = "HKCU"  # type: ignore[attr-defined]

    subkeys_data: dict[str, dict[str, object]] = {
        "app_jlc": {
            "DisplayName": "嘉立创EDA专业版",
            "InstallLocation": '"D:/Apps/JLCEDA"',
            "DisplayIcon": '"D:/Apps/JLCEDA/lceda-pro.exe",0',
        },
        "app_easy": {
            "DisplayName": "EasyEDA Pro",
            "DisplayIcon": "C:/EasyEDA/icon.ico,0",
        },
        "app_other": {
            "DisplayName": "Some Other App",
            "InstallLocation": "C:/Other",
        },
        "app_no_name": {
            "DisplayName": 12345,  # non-str value
        },
    }

    def _open_key(hive: object, subkey: str) -> _FakeKey:
        if hive == "HKCU":
            raise OSError("no HKCU uninstall")
        if subkey == detector._REGISTRY_UNINSTALL_PATHS[1]:
            raise OSError("no WOW6432Node")
        if subkey == "app_bad":
            raise OSError("cannot open subkey")
        return _FakeKey(subkey)

    def _query_info(key: _FakeKey) -> tuple[int, int, int]:
        if key.name == detector._REGISTRY_UNINSTALL_PATHS[0]:
            return (5, 0, 0)
        raise OSError("bad root")

    names_order = ["app_jlc", "app_easy", "app_other", "app_no_name", "app_bad"]

    def _enum_key(_key: _FakeKey, idx: int) -> str:
        return names_order[idx]

    def _query_value(key: _FakeKey, val_name: str) -> tuple[object, int]:
        entry = subkeys_data.get(key.name, {})
        if val_name not in entry:
            raise OSError("missing value")
        return entry[val_name], 1

    fake_winreg.OpenKey = _open_key  # type: ignore[attr-defined]
    fake_winreg.QueryInfoKey = _query_info  # type: ignore[attr-defined]
    fake_winreg.EnumKey = _enum_key  # type: ignore[attr-defined]
    fake_winreg.QueryValueEx = _query_value  # type: ignore[attr-defined]

    monkeypatch.setattr(detector.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    candidates = list(detector._iter_registry_candidates())
    cand_strs = [p.as_posix() for p in candidates]
    assert "D:/Apps/JLCEDA/lceda-pro.exe" in cand_strs
    assert "D:/Apps/JLCEDA/easyeda-pro.exe" in cand_strs
    assert "C:/EasyEDA/lceda-pro.exe" in cand_strs
    assert not any("Other" in s for s in cand_strs)

    # Common dir candidates on win32
    common = list(detector._iter_common_dir_candidates())
    assert len(common) >= 16
    assert any(p.as_posix().endswith("D:/lceda-pro/lceda-pro.exe") for p in common)


def test_detect_eda_cli_env_path_and_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1) LCEDA_CLI_PATH pointing to a directory containing lceda-pro.exe
    bin_dir = tmp_path / "eda_bin"
    bin_dir.mkdir()
    fake_exe = bin_dir / "lceda-pro.exe"
    fake_exe.write_text("", encoding="utf-8")

    monkeypatch.setenv("LCEDA_CLI_PATH", str(bin_dir))
    monkeypatch.setattr(detector.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(detector, "_iter_registry_candidates", list)
    monkeypatch.setattr(detector, "_iter_common_dir_candidates", list)
    monkeypatch.setattr(
        detector.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(stdout="JLCEDA Pro 4.1.126", stderr=""),
    )

    inst = detector.detect_eda_cli()
    assert inst is not None
    assert inst.executable == fake_exe
    assert inst.wait_barriers_supported is True

    # 2) LCEDA_CLI_PATH pointing directly to a file + shutil.which duplicate
    monkeypatch.setenv("LCEDA_CLI_PATH", str(fake_exe))
    monkeypatch.setattr(detector.shutil, "which", lambda cmd: str(fake_exe) if cmd == "lceda-pro" else None)
    inst2 = detector.detect_eda_cli()
    assert inst2 is not None
    assert inst2.executable == fake_exe

    # 3) Nothing found -> returns None
    monkeypatch.delenv("LCEDA_CLI_PATH", raising=False)
    monkeypatch.setattr(detector.shutil, "which", lambda _cmd: None)
    assert detector.detect_eda_cli() is None
