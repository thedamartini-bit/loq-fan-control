"""Headless GTK3 smoke test verifying window construction, Cairo curve rendering, and simulator ticks."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def test_gtk3_window_instantiates_and_renders(tmp_path: Path) -> None:
    if not os.environ.get("DISPLAY"):
        pytest.skip("DISPLAY not set (run under xvfb-run to execute GTK3 GUI smoke test)")

    from loq_fan_control.ui.app_window import main as gui_main

    shot = tmp_path / "loq_fan_control_preview.png"
    cfg = tmp_path / "cfg.json"
    rc = gui_main(["--simulate", "--config", str(cfg), "--screenshot", str(shot)])
    assert rc == 0
    assert shot.exists()
    assert shot.stat().st_size > 5_000
