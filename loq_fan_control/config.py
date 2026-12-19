"""Configuration persistence and curated presets for Lenovo LOQ 15AHP10 (Ryzen 7 250 + RTX 5060)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .constants import DEFAULT_RPM_LADDER
from .models import AppConfig, CurvePoint, FanPreset

DEFAULT_CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "loq-fan-control"
DEFAULT_CONFIG_FILE = DEFAULT_CONFIG_DIR / "config.json"

# Curated 10-point curves tuned specifically for Ryzen 7 250 (28W TDP, 100°C TjMax)
# and RTX 5060 Laptop (100W TGP, 87°C throttle) on Hyperchamber Cooling.
BUILTIN_PRESETS: list[FanPreset] = [
    FanPreset(
        name="Whisper Quiet (LOQ 15AHP10)",
        description=(
            "Hardware-calibrated on LOQ 15AHP10 (R8CN26WW): dead-silent 0 RPM under 56 °C, "
            "1100–1700 RPM whisper through 75 °C, holds full 40 W CPU PPT quietly at 2100–2400 RPM "
            "(~75–78 °C), escalating smoothly above 85 °C with hard 92 °C CPU / 83 °C GPU protection."
        ),
        builtin=True,
        points=[
            CurvePoint(44, 0),
            CurvePoint(56, 0),
            CurvePoint(60, 1),
            CurvePoint(68, 2),
            CurvePoint(76, 3),
            CurvePoint(81, 4),
            CurvePoint(85, 5),
            CurvePoint(88, 6),
            CurvePoint(91, 8),
            CurvePoint(93, 10),
        ],
    ),
    FanPreset(
        name="Steady Hum (No Start/Stop)",
        description=(
            "Keeps fans at minimum whisper speed (Level 1) at idle to avoid "
            "fan start/stop acoustic transitions, with gentle gradual ramp under load."
        ),
        builtin=True,
        points=[
            CurvePoint(40, 1),
            CurvePoint(50, 1),
            CurvePoint(60, 1),
            CurvePoint(68, 2),
            CurvePoint(74, 3),
            CurvePoint(79, 5),
            CurvePoint(83, 6),
            CurvePoint(87, 8),
            CurvePoint(90, 9),
            CurvePoint(93, 10),
        ],
    ),
    FanPreset(
        name="Balanced Daily",
        description="Balanced acoustics and temperatures for mixed productivity and light gaming.",
        builtin=True,
        points=[
            CurvePoint(40, 0),
            CurvePoint(48, 1),
            CurvePoint(56, 2),
            CurvePoint(64, 3),
            CurvePoint(70, 4),
            CurvePoint(76, 5),
            CurvePoint(81, 7),
            CurvePoint(85, 8),
            CurvePoint(89, 9),
            CurvePoint(92, 10),
        ],
    ),
    FanPreset(
        name="Cool Gaming (100W RTX 5060)",
        description="Proactive cooling for sustained 100 W GPU + 43 W CPU gaming workloads.",
        builtin=True,
        points=[
            CurvePoint(40, 1),
            CurvePoint(48, 2),
            CurvePoint(55, 3),
            CurvePoint(62, 5),
            CurvePoint(68, 6),
            CurvePoint(74, 7),
            CurvePoint(79, 8),
            CurvePoint(83, 9),
            CurvePoint(87, 10),
            CurvePoint(90, 10),
        ],
    ),
]


def get_builtin_preset(name: str) -> FanPreset | None:
    for preset in BUILTIN_PRESETS:
        if preset.name == name:
            return preset
    return None


def get_all_presets(config: AppConfig) -> list[FanPreset]:
    return [*BUILTIN_PRESETS, *config.user_presets]


def get_active_curve_points(config: AppConfig) -> list[CurvePoint]:
    if config.custom_points:
        return FanPreset(name="active", description="", points=config.custom_points).normalized_points()
    for preset in get_all_presets(config):
        if preset.name == config.active_preset:
            return preset.normalized_points()
    return BUILTIN_PRESETS[0].normalized_points()


def load_config(path: Path | None = None) -> AppConfig:
    cfg_path = path or DEFAULT_CONFIG_FILE
    if not cfg_path.exists():
        cfg = AppConfig(
            custom_points=BUILTIN_PRESETS[0].normalized_points(),
            rpm_ladder=list(DEFAULT_RPM_LADDER),
        )
        return cfg
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg = AppConfig.from_dict(data)
        if not cfg.custom_points:
            cfg.custom_points = BUILTIN_PRESETS[0].normalized_points()
        if len(cfg.rpm_ladder) != 11:
            cfg.rpm_ladder = list(DEFAULT_RPM_LADDER)
        return cfg
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return AppConfig(
            custom_points=BUILTIN_PRESETS[0].normalized_points(),
            rpm_ladder=list(DEFAULT_RPM_LADDER),
        )


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    cfg_path = path or DEFAULT_CONFIG_FILE
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(config.to_dict(), indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(cfg_path)
    return cfg_path
