"""ngspice / LTspice discovery and automated provisioning utilities."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from qingpingdiao.config import default_ngspice_install_dir, resolve_ngspice_path

_VERSION_RE = re.compile(r"ngspice[- ]+([0-9]+(?:\.[0-9]+)*)", re.IGNORECASE)
# Fallback version for automated Windows SourceForge provisioning when no local ngspice
# (e.g. system ngspice-47 on Linux/macOS or pre-installed .tools/ngspice) is detected.
_DEFAULT_NGSPICE_VERSION = "47"


class NgspiceInfo(BaseModel):
    """Discovery and readiness metadata for a SPICE simulator binary."""

    executable: Path | None = Field(default=None)
    version: str = Field(default="")
    backend: Literal["ngspice", "ltspice"] = Field(default="ngspice")
    ready: bool = Field(default=False)


def _probe_ngspice_version(executable: Path, timeout_s: float = 10.0) -> tuple[bool, str]:
    """Run ``<executable> --version`` and extract the ngspice version string."""
    if not executable.is_file():
        return False, ""
    try:
        proc = subprocess.run(
            [str(executable), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, ""

    combined = f"{proc.stdout}\n{proc.stderr}"
    match = _VERSION_RE.search(combined)
    if match:
        return True, f"ngspice-{match.group(1)}"
    if proc.returncode == 0:
        first_line = next((ln.strip() for ln in combined.splitlines() if ln.strip()), "")
        return True, first_line or "ngspice"
    return False, ""


def find_ngspice(explicit_path: Path | None = None) -> NgspiceInfo:
    """Locate an installed ``ngspice`` binary and probe its version.

    Search order:
    1. ``explicit_path`` (if provided)
    2. ``NGSPICE_PATH`` environment variable
    3. Project-local ``.tools/ngspice/...`` directory
    4. User-level ``~/.qingpingdiao/tools/ngspice/...`` directory (PyPI / ``uvx``)
    5. System ``PATH`` (``ngspice_con``, ``ngspice``)
    """
    candidate: Path | None = None
    if explicit_path is not None:
        if explicit_path.is_file():
            candidate = explicit_path
    else:
        candidate = resolve_ngspice_path()

    if candidate is None:
        return NgspiceInfo(executable=None, version="", backend="ngspice", ready=False)

    ready, version = _probe_ngspice_version(candidate)
    return NgspiceInfo(
        executable=candidate,
        version=version,
        backend="ngspice",
        ready=ready,
    )


def find_ltspice() -> NgspiceInfo:
    """Optional detector for standard LTspice installations on Windows."""
    candidates: list[Path] = []

    env_val = os.environ.get("LTSPICE_PATH")
    if env_val:
        candidates.append(Path(env_val))

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "ADI" / "LTspice" / "LTspice.exe")
    candidates.extend(
        [
            Path(program_files) / "ADI" / "LTspice" / "LTspice.exe",
            Path(program_files) / "LTC" / "LTspiceXVII" / "XVIIx64.exe",
            Path(program_files_x86) / "LTC" / "LTspiceIV" / "scad3.exe",
        ]
    )

    for cmd in ("LTspice", "XVIIx64"):
        found = shutil.which(cmd)
        if found:
            candidates.append(Path(found))

    for cand in candidates:
        if cand.is_file():
            return NgspiceInfo(
                executable=cand,
                version="detected",
                backend="ltspice",
                ready=True,
            )

    return NgspiceInfo(executable=None, version="", backend="ltspice", ready=False)


def _locate_extracted_ngspice(root: Path) -> Path | None:
    """Search an extracted ngspice directory for the console executable."""
    preferred_names = ("ngspice_con.exe", "ngspice.exe", "ngspice")
    for name in preferred_names:
        for path in root.rglob(name):
            if path.is_file():
                return path
    return None


def provision_ngspice(
    target_dir: Path | None = None,
    *,
    version: str = _DEFAULT_NGSPICE_VERSION,
    download_url: str | None = None,
    force: bool = False,
    timeout_s: float = 300.0,
) -> NgspiceInfo:
    """Download and extract official Windows ``ngspice`` into ``target_dir``.

    On Windows 10/11, uses built-in ``curl -L -A Wget/1.21.4`` and ``tar -xf`` to fetch
    the official 64-bit ``.7z`` release (default ``47``; any already-installed version
    is supported and preferred when available). When ``target_dir`` is omitted, installs
    into ``<repo>/.tools/ngspice`` for source checkouts or ``~/.qingpingdiao/tools/ngspice``
    for PyPI / ``uvx`` installations.

    On Linux/macOS, automated Windows ``.7z`` provisioning is not applicable—install the
    system ``ngspice`` package (e.g. ``sudo apt install ngspice`` or ``brew install ngspice``)
    or point ``NGSPICE_PATH`` to your binary, and :func:`find_ngspice` will use it directly.

    If a working binary already exists in ``target_dir`` (or on ``PATH`` for non-Windows)
    and ``force`` is False, returns it without re-downloading.
    """
    install_dir = target_dir if target_dir is not None else default_ngspice_install_dir()

    if not force and install_dir.exists():
        existing = _locate_extracted_ngspice(install_dir)
        if existing is not None:
            info = find_ngspice(existing)
            if info.ready:
                return info

    if not force and download_url is None:
        sys_info = find_ngspice()
        if sys_info.ready:
            return sys_info

    if sys.platform != "win32" and download_url is None:
        raise RuntimeError(
            "Automated ngspice .7z provisioning is Windows-only. On Linux/macOS, install "
            "system ngspice (e.g. `sudo apt install ngspice` or `brew install ngspice`) "
            "or set the NGSPICE_PATH environment variable."
        )

    curl_bin = shutil.which("curl")
    tar_bin = shutil.which("tar")
    if not curl_bin:
        raise RuntimeError("Cannot provision ngspice: 'curl' executable not found on PATH.")
    if not tar_bin:
        raise RuntimeError("Cannot provision ngspice: 'tar' executable not found on PATH.")

    url = download_url or (
        f"https://sourceforge.net/projects/ngspice/files/ng-spice-rework/"
        f"{version}/ngspice-{version}_64.7z/download"
    )

    install_dir.mkdir(parents=True, exist_ok=True)
    archive_name = f"ngspice-{version}_64.7z"

    with tempfile.TemporaryDirectory(prefix="qpd_ngspice_dl_") as tmp_dir:
        archive_path = Path(tmp_dir) / archive_name
        dl_cmd = [
            curl_bin,
            "-fSL",
            "-A",
            "Wget/1.21.4",
            "-o",
            str(archive_path),
            url,
        ]
        try:
            dl_proc = subprocess.run(
                dl_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Failed to download ngspice from {url}: {exc}") from exc

        if dl_proc.returncode != 0 or not archive_path.is_file() or archive_path.stat().st_size < 1024:
            err_detail = (dl_proc.stderr or dl_proc.stdout).strip()
            raise RuntimeError(
                f"Failed to download ngspice archive from {url} "
                f"(exit={dl_proc.returncode}): {err_detail}"
            )

        extract_cmd = [tar_bin, "-xf", str(archive_path), "-C", str(install_dir)]
        try:
            ext_proc = subprocess.run(
                extract_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Failed to extract ngspice archive {archive_path}: {exc}") from exc

        extract_error: str | None = None
        if ext_proc.returncode != 0:
            err_detail = (ext_proc.stderr or ext_proc.stdout).strip()
            extract_error = (
                f"Failed to extract ngspice archive (exit={ext_proc.returncode}): {err_detail}"
            )

    binary = _locate_extracted_ngspice(install_dir)
    if binary is None:
        if extract_error is not None:
            raise RuntimeError(extract_error)
        raise RuntimeError(
            f"ngspice archive extracted to {install_dir}, but no ngspice binary was found."
        )

    # On non-UTF-8 Windows locales (e.g. Chinese GBK cp936), built-in bsdtar may exit
    # with code 1 after skipping non-ASCII doc/example filenames inside ngspice .7z
    # even though Spice64/bin/ngspice_con.exe was extracted intact. Verify the binary
    # directly and only fail if it is not actually runnable.
    info = find_ngspice(binary)
    if not info.ready:
        if extract_error is not None:
            raise RuntimeError(extract_error)
        raise RuntimeError(f"Provisioned ngspice binary at {binary} failed version probe.")
    return info
