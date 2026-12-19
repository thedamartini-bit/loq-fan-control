"""Tests for configuration persistence, presets, CLI commands, and daemon one-shot mode."""

from __future__ import annotations

import json
from pathlib import Path

from loq_fan_control.cli import main as cli_main
from loq_fan_control.config import BUILTIN_PRESETS, load_config, save_config
from loq_fan_control.daemon import main as daemon_main
from loq_fan_control.models import CurvePoint, FanMode, FanPreset


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = load_config(cfg_file)
    assert cfg.mode == FanMode.DYNAMIC_QUIET
    assert len(cfg.custom_points) == 10

    cfg.mode = FanMode.CUSTOM
    cfg.acoustic.hysteresis_c = 6.5
    cfg.user_presets.append(
        FanPreset(
            name="Night Study",
            description="Ultra quiet",
            points=[CurvePoint(40 + i * 5, min(10, i)) for i in range(10)],
        )
    )
    save_config(cfg, cfg_file)

    reloaded = load_config(cfg_file)
    assert reloaded.mode == FanMode.CUSTOM
    assert reloaded.acoustic.hysteresis_c == 6.5
    assert any(p.name == "Night Study" for p in reloaded.user_presets)


def test_preset_normalization_enforces_monotonic_safety() -> None:
    preset = FanPreset(
        name="OutOfOrder",
        description="",
        points=[CurvePoint(80, 3), CurvePoint(50, 5), CurvePoint(95, 10)],
    )
    pts = preset.normalized_points()
    assert len(pts) == 10
    for left, right in zip(pts, pts[1:]):
        assert left.temp_c <= right.temp_c
        assert left.level <= right.level


def test_cli_status_mode_and_daemon_oneshot(tmp_path: Path, capsys: object) -> None:
    cfg_file = tmp_path / "cfg.json"
    rc = cli_main(["--simulate", "--config", str(cfg_file), "status", "--json"])
    assert rc == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    payload = json.loads(out)
    assert payload["mode"] == "dynamic_quiet"
    assert "cpu_temp_c" in payload

    rc2 = cli_main(["--simulate", "--config", str(cfg_file), "mode", "quiet"])
    assert rc2 == 0
    assert load_config(cfg_file).mode == FanMode.QUIET

    rc3 = daemon_main(["--simulate", "--once", "--config", str(cfg_file)])
    assert rc3 == 0
    assert len(BUILTIN_PRESETS) >= 4
