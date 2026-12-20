"""Fetch third-party popular open-source .epro2 PCB boards for Layer 2 real-board tests.

This repository does NOT redistribute third-party copyrighted .epro2 archives.
Running this script downloads the 7 public open-source .epro2 projects from their
original GitHub repositories into the exact local ``runs/`` paths expected by
``tests/test_popular_opensource_pcbs.py``.

Usage:
    uv run python scripts/fetch_popular_pcbs.py
    uv run python scripts/fetch_popular_pcbs.py --check
    uv run python scripts/fetch_popular_pcbs.py --proxy http://127.0.0.1:7893
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class OpenSourceBoardSpec:
    name: str
    repo_url: str
    repo_rel_glob: str
    dest_rel: str


BOARD_SPECS: tuple[OpenSourceBoardSpec, ...] = (
    OpenSourceBoardSpec(
        name="MindPaw (ESP8266 Robot Dog)",
        repo_url="https://github.com/ace-trump-tech/MindPaw.git",
        repo_rel_glob="**/MindPaw_SCH&PCB.epro2",
        dest_rel="runs/popular_pcb_bench/MindPaw/SCH&PCB/MindPaw_SCH&PCB.epro2",
    ),
    OpenSourceBoardSpec(
        name="NERVA_Ring v2 (Schematic-Only)",
        repo_url="https://github.com/NRG24/NERVA_Ring.git",
        repo_rel_glob="**/NERVA_Ring_v2_schematic.epro2",
        dest_rel="runs/popular_pcb_bench/NERVA_Ring/hardware/pcb/NERVA_Ring_v2_schematic.epro2",
    ),
    OpenSourceBoardSpec(
        name="NERVA_Ring v2 (PCB)",
        repo_url="https://github.com/NRG24/NERVA_Ring.git",
        repo_rel_glob="**/NERVA_Ring_v2_pcb.epro2",
        dest_rel="runs/popular_pcb_bench/NERVA_Ring/hardware/pcb/NERVA_Ring_v2_pcb.epro2",
    ),
    OpenSourceBoardSpec(
        name="OpenUPS (ESP32-S3 BMS/UPS 172p)",
        repo_url="https://github.com/sayhellotojungle/openups.git",
        repo_rel_glob="**/openups_all.epro2",
        dest_rel="runs/external_audit/github/sayhellotojungle__openups__openups_all.epro2",
    ),
    OpenSourceBoardSpec(
        name="TinyBot32 (ESP32-S3 Robot)",
        repo_url="https://github.com/ZhaoXingPeng/TinyBot32.git",
        repo_rel_glob="**/*.epro2",
        dest_rel="runs/external_audit/github/ZhaoXingPeng__TinyBot32__ProPrj_max_min_esp32_2026-08-15.epro2",
    ),
    OpenSourceBoardSpec(
        name="PIANO_H7 (STM32H7 Audio)",
        repo_url="https://github.com/ScherbakovAl/PIANO_H7.git",
        repo_rel_glob="**/*.epro2",
        dest_rel="runs/external_audit/github/ScherbakovAl__PIANO_H7__ProPrj_piano_base_v1.0_H7.epro2",
    ),
    OpenSourceBoardSpec(
        name="HA_PWM_Fan_Controlx4",
        repo_url="https://github.com/YUAXI/HomeAssistant-PWM-Fan-Controlx4.git",
        repo_rel_glob="**/*.epro2",
        dest_rel="runs/external_audit/github/YUAXI__HomeAssistant-PWM-Fan-Controlx4__project.epro2",
    ),
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch 7 popular open-source .epro2 PCB boards for local testing.")
    parser.add_argument("--check", action="store_true", help="Only verify whether target .epro2 files exist locally.")
    parser.add_argument("--proxy", default="", help="Optional HTTP proxy for git clone (e.g. http://127.0.0.1:7893).")
    args = parser.parse_args()

    missing: list[OpenSourceBoardSpec] = []
    for spec in BOARD_SPECS:
        dst = ROOT / spec.dest_rel
        if dst.is_file():
            print(f"[OK]   {spec.name}: {spec.dest_rel} ({dst.stat().st_size:,} bytes)")
        else:
            print(f"[MISS] {spec.name}: {spec.dest_rel}")
            missing.append(spec)

    if args.check or not missing:
        return 0 if not missing else 1

    # Group missing specs by repo URL so each repo is shallow-cloned at most once
    by_repo: dict[str, list[OpenSourceBoardSpec]] = {}
    for spec in missing:
        by_repo.setdefault(spec.repo_url, []).append(spec)

    failed = 0
    with tempfile.TemporaryDirectory(prefix="qpd_fetch_pcbs_") as tmp:
        tmp_path = Path(tmp)
        for idx, (repo_url, specs) in enumerate(by_repo.items(), start=1):
            clone_dir = tmp_path / f"repo_{idx}"
            cmd = ["git"]
            if args.proxy:
                cmd.extend(["-c", f"http.proxy={args.proxy}"])
            cmd.extend(["clone", "--depth", "1", repo_url, str(clone_dir)])
            print(f"\nCloning {repo_url} ...")
            proc = subprocess.run(cmd, check=False)
            if proc.returncode != 0:
                print(f"[FAIL] git clone failed for {repo_url}")
                failed += len(specs)
                continue
            for spec in specs:
                matches = sorted(clone_dir.glob(spec.repo_rel_glob))
                if not matches:
                    print(f"[FAIL] Could not find {spec.repo_rel_glob} in {repo_url}")
                    failed += 1
                    continue
                dst = ROOT / spec.dest_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(matches[0], dst)
                print(f"[SAVED] {spec.name} -> {spec.dest_rel} ({dst.stat().st_size:,} bytes)")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
