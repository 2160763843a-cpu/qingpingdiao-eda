"""Pytest session isolation fixtures to avoid mutating user-home state."""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def _isolate_ext_report_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Redirect default extension report/ECO persistence to a temp directory during pytest.

    Prevents CLI/MCP tests (e.g. ``qpd tune``) from overwriting the user's real
    ``~/.qingpingdiao/ext_reports/latest_eco.json``.
    """
    isolated_dir = tmp_path_factory.mktemp("qpd_ext_reports")
    prev = os.environ.get("QPD_EXT_REPORT_DIR")
    os.environ["QPD_EXT_REPORT_DIR"] = str(isolated_dir)
    try:
        yield isolated_dir
    finally:
        if prev is None:
            os.environ.pop("QPD_EXT_REPORT_DIR", None)
        else:
            os.environ["QPD_EXT_REPORT_DIR"] = prev
