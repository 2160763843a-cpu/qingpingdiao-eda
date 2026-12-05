"""Global configuration and environment path resolution for QingPingDiao."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


class AppConfig(BaseModel):
    lceda_cli_path: Optional[Path] = Field(default=None)
    ngspice_path: Optional[Path] = Field(default=None)
    default_sim_timeout_s: int = Field(default=30, ge=5, le=600)
    default_cli_timeout_ms: int = Field(default=60000, ge=5000, le=600000)
    resistor_series: str = Field(default="E24")
    power_derating_factor: float = Field(default=0.6, gt=0.0, le=1.0)
    voltage_derating_factor: float = Field(default=0.7, gt=0.0, le=1.0)


def resolve_ngspice_path() -> Optional[Path]:
    env_val = os.environ.get("NGSPICE_PATH")
    if env_val and Path(env_val).is_file():
        return Path(env_val)

    local_candidates = [
        project_root() / ".tools" / "ngspice" / "Spice64" / "bin" / "ngspice_con.exe",
        project_root() / ".tools" / "ngspice" / "Spice64" / "bin" / "ngspice.exe",
        project_root() / ".tools" / "ngspice" / "bin" / "ngspice",
    ]
    for cand in local_candidates:
        if cand.is_file():
            return cand

    for cmd in ("ngspice_con", "ngspice"):
        found = shutil.which(cmd)
        if found:
            return Path(found)
    return None


def resolve_lceda_cli_path() -> Optional[Path]:
    env_val = os.environ.get("LCEDA_CLI_PATH")
    if env_val and Path(env_val).is_file():
        return Path(env_val)

    for cmd in ("lceda-pro", "easyeda-pro"):
        found = shutil.which(cmd)
        if found:
            return Path(found)

    common_dirs = [
        Path(r"D:\lceda-pro"),
        Path(r"C:\Program Files\lceda-pro"),
        Path(r"C:\Program Files\easyeda-pro"),
        Path(r"C:\Program Files (x86)\lceda-pro"),
        Path(r"D:\easyeda-pro"),
    ]
    for d in common_dirs:
        for exe in ("lceda-pro.exe", "easyeda-pro.exe"):
            cand = d / exe
            if cand.is_file():
                return cand
    return None


def load_config() -> AppConfig:
    return AppConfig(
        lceda_cli_path=resolve_lceda_cli_path(),
        ngspice_path=resolve_ngspice_path(),
    )
