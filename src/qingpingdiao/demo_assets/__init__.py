"""Bundled self-contained demo projects shipped inside the QingPingDiao wheel."""
from __future__ import annotations

from importlib import resources
from pathlib import Path

DEMO_EPRO2_FILENAME = "sallen_key_demo.epro2"


def get_demo_epro2_bytes() -> bytes:
    """Return raw bytes of the bundled Sallen-Key active filter `.epro2` demo."""
    return resources.files(__package__).joinpath(DEMO_EPRO2_FILENAME).read_bytes()


def materialize_demo_epro2(target_dir: Path, filename: str = DEMO_EPRO2_FILENAME) -> Path:
    """Write the bundled `.epro2` demo archive into ``target_dir`` and return its path."""
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / filename
    dest.write_bytes(get_demo_epro2_bytes())
    return dest


__all__ = [
    "DEMO_EPRO2_FILENAME",
    "get_demo_epro2_bytes",
    "materialize_demo_epro2",
]
