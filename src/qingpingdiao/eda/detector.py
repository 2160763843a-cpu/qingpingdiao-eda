"""JLCEDA Pro / EasyEDA Pro CLI installation detector."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel, Field

SOURCE_API_MIN_VERSION = (4, 1, 83)
WAIT_BARRIERS_MIN_VERSION = (4, 1, 118)

_VERSION_WITH_EDITION_RE = re.compile(
    r"(?P<edition>(?:JLCEDA|EasyEDA)\s+Pro)\s+v?(?P<version>\d+\.\d+\.\d+(?:\.[0-9A-Za-z_-]+)?)",
    re.IGNORECASE,
)
_BARE_VERSION_RE = re.compile(r"\bv?(?P<version>\d+\.\d+\.\d+(?:\.[0-9A-Za-z_-]+)?)\b")

_EXECUTABLE_NAMES = ("lceda-pro.exe", "easyeda-pro.exe", "lceda-pro", "easyeda-pro")
_REGISTRY_UNINSTALL_PATHS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
)


class EdaInstallation(BaseModel):
    """Metadata describing a detected JLCEDA Pro / EasyEDA Pro CLI installation."""

    executable: Path = Field(description="Absolute path to the lceda-pro / easyeda-pro binary.")
    edition: str = Field(default="Unknown", description="Detected edition (e.g. JLCEDA Pro).")
    version: str = Field(default="unknown", description="Reported CLI version string.")
    source_api_supported: bool = Field(
        default=False,
        description="True when CLI version >= 4.1.83 (Source APIs supported).",
    )
    wait_barriers_supported: bool = Field(
        default=False,
        description="True when CLI version >= 4.1.118 (waitForPersistReady & waitForAllDocsConsistent).",
    )


def parse_version_tuple(version: str) -> tuple[int, int, int] | None:
    """Extract numeric (major, minor, patch) tuple from a version string."""
    match = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", version)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def parse_help_output(help_text: str, executable: Path) -> tuple[str, str]:
    """Parse (edition, version) from `lceda-pro --help` output."""
    match = _VERSION_WITH_EDITION_RE.search(help_text)
    if match:
        raw_edition = match.group("edition").strip()
        edition = "EasyEDA Pro" if raw_edition.lower().startswith("easyeda") else "JLCEDA Pro"
        return edition, match.group("version").strip()

    exe_lower = executable.name.lower()
    if "easyeda" in exe_lower:
        edition = "EasyEDA Pro"
    elif "lceda" in exe_lower:
        edition = "JLCEDA Pro"
    else:
        edition = "Unknown"

    bare = _BARE_VERSION_RE.search(help_text)
    version = bare.group("version").strip() if bare else "unknown"
    return edition, version


def probe_eda_executable(executable: Path, timeout_s: float = 15.0) -> EdaInstallation:
    """Run `<executable> --help` to determine edition, version, and capability flags."""
    exe_path = Path(executable)
    help_text = ""
    try:
        completed = subprocess.run(
            [str(exe_path), "--help"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        help_text = (completed.stdout or "") + "\n" + (completed.stderr or "")
    except (OSError, subprocess.SubprocessError):
        help_text = ""

    edition, version = parse_help_output(help_text, exe_path)
    ver_tuple = parse_version_tuple(version)
    source_api_supported = ver_tuple is not None and ver_tuple >= SOURCE_API_MIN_VERSION
    wait_barriers_supported = ver_tuple is not None and ver_tuple >= WAIT_BARRIERS_MIN_VERSION

    return EdaInstallation(
        executable=exe_path,
        edition=edition,
        version=version,
        source_api_supported=source_api_supported,
        wait_barriers_supported=wait_barriers_supported,
    )


def _iter_registry_candidates() -> Iterable[Path]:
    """Yield candidate executable paths from Windows Uninstall registry keys."""
    if sys.platform != "win32":
        return

    try:
        import winreg
    except ImportError:
        return

    hives = (
        getattr(winreg, "HKEY_LOCAL_MACHINE", None),
        getattr(winreg, "HKEY_CURRENT_USER", None),
    )

    for hive in hives:
        if hive is None:
            continue
        for subkey_path in _REGISTRY_UNINSTALL_PATHS:
            try:
                root_key = winreg.OpenKey(hive, subkey_path)
            except OSError:
                continue

            with root_key:
                try:
                    subkey_count = winreg.QueryInfoKey(root_key)[0]
                except OSError:
                    continue

                for idx in range(subkey_count):
                    try:
                        sub_name = winreg.EnumKey(root_key, idx)
                        sub_key = winreg.OpenKey(root_key, sub_name)
                    except OSError:
                        continue

                    with sub_key:
                        display_name = _reg_query_str(winreg, sub_key, "DisplayName")
                        if not display_name:
                            continue
                        low_name = display_name.lower()
                        if not any(
                            token in low_name for token in ("lceda", "easyeda", "嘉立创eda")
                        ):
                            continue

                        install_loc = _reg_query_str(winreg, sub_key, "InstallLocation")
                        if install_loc:
                            loc_path = Path(install_loc.strip().strip('"'))
                            for exe_name in ("lceda-pro.exe", "easyeda-pro.exe"):
                                yield loc_path / exe_name

                        display_icon = _reg_query_str(winreg, sub_key, "DisplayIcon")
                        if display_icon:
                            icon_raw = display_icon.split(",", 1)[0].strip().strip('"')
                            if icon_raw:
                                icon_path = Path(icon_raw)
                                if icon_path.name.lower() in ("lceda-pro.exe", "easyeda-pro.exe"):
                                    yield icon_path
                                else:
                                    for exe_name in ("lceda-pro.exe", "easyeda-pro.exe"):
                                        yield icon_path.parent / exe_name


def _reg_query_str(winreg_mod: object, key: object, value_name: str) -> str | None:
    """Safely read a string value from a Windows registry key."""
    try:
        val, _ = winreg_mod.QueryValueEx(key, value_name)  # type: ignore[attr-defined]
    except OSError:
        return None
    return val if isinstance(val, str) else None


def _iter_common_dir_candidates() -> Iterable[Path]:
    """Yield candidate executable paths from common Windows installation directories on C:/D:/E:."""
    if sys.platform != "win32":
        return

    dir_patterns = (
        "lceda-pro",
        "easyeda-pro",
        "JLCEDA-Pro",
        "EasyEDA-Pro",
        "Program Files/lceda-pro",
        "Program Files/easyeda-pro",
        "Program Files (x86)/lceda-pro",
        "Program Files (x86)/easyeda-pro",
    )
    for drive in ("C:", "D:", "E:"):
        for rel in dir_patterns:
            base = Path(f"{drive}/{rel}")
            for exe_name in ("lceda-pro.exe", "easyeda-pro.exe"):
                yield base / exe_name


def _iter_candidate_executables() -> Iterable[Path]:
    """Yield candidate executables in priority order: env -> PATH -> registry -> common dirs."""
    env_val = os.environ.get("LCEDA_CLI_PATH")
    if env_val:
        env_path = Path(env_val.strip().strip('"'))
        if env_path.is_dir():
            for exe_name in _EXECUTABLE_NAMES:
                yield env_path / exe_name
        else:
            yield env_path

    for cmd in ("lceda-pro", "easyeda-pro", "lceda-pro.exe", "easyeda-pro.exe"):
        found = shutil.which(cmd)
        if found:
            yield Path(found)

    yield from _iter_registry_candidates()
    yield from _iter_common_dir_candidates()


def detect_eda_cli() -> EdaInstallation | None:
    """Detect a local JLCEDA Pro / EasyEDA Pro CLI installation and probe its capabilities.

    Search order:
    1. ``LCEDA_CLI_PATH`` environment variable
    2. ``PATH`` lookup via ``shutil.which``
    3. Windows Registry uninstall keys (on win32)
    4. Common installation directories on ``C:/``, ``D:/``, ``E:/``
    """
    seen: set[str] = set()
    for candidate in _iter_candidate_executables():
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                return probe_eda_executable(candidate)
        except OSError:
            continue
    return None
