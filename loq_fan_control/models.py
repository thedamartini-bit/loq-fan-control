"""Core data models for LOQ Fan Control."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class FanMode(str, Enum):
    """High-level user-selectable operating modes."""

    DYNAMIC_QUIET = "dynamic_quiet"  # Acoustic-first dynamic quiet engine
    QUIET = "quiet"                  # Hardware Quiet (low-power, Blue LED)
    BALANCED = "balanced"            # Hardware Balanced (White LED)
    PERFORMANCE = "performance"      # Hardware Performance (Red LED)
    CUSTOM = "custom"                # Hardware Custom curve (Purple LED, AC only)

    @property
    def label(self) -> str:
        return {
            FanMode.DYNAMIC_QUIET: "Dynamic Quiet",
            FanMode.QUIET: "Quiet (HW)",
            FanMode.BALANCED: "Balanced",
            FanMode.PERFORMANCE: "Performance",
            FanMode.CUSTOM: "Custom Curve",
        }[self]


class MainlineControlStrategy(str, Enum):
    """How Dynamic Quiet drives fans when only mainline kernel 7.0 lenovo-wmi is present."""

    SAFE_PROFILE_SCALING = "safe_profile_scaling"
    DIRECT_RPM_TARGET = "direct_rpm_target"  # Opt-in: warns about IT5508 one-way latch


@dataclass
class CurvePoint:
    """Single point on the 10-point temperature-to-fan-level curve."""

    temp_c: int
    level: int  # Discrete WMI3 level 0..10

    def clamped(self) -> CurvePoint:
        return CurvePoint(
            temp_c=max(30, min(100, int(self.temp_c))),
            level=max(0, min(10, int(self.level))),
        )

    def to_dict(self) -> dict[str, int]:
        return {"temp_c": int(self.temp_c), "level": int(self.level)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CurvePoint:
        return cls(temp_c=int(data["temp_c"]), level=int(data["level"])).clamped()


@dataclass
class AcousticSettings:
    """Tuning parameters for the acoustic-first Dynamic Quiet engine."""

    allow_zero_rpm_idle: bool = True
    zero_rpm_cutoff_c: float = 56.0        # Calibrated on R8CN26WW: silent 0 RPM through light browsing
    ema_alpha_normal: float = 0.18         # Rejects 1-2.5 s Ryzen 7 250 boost spikes cleanly
    ema_alpha_hot: float = 0.65            # Fast response when approaching thermal limits
    hysteresis_c: float = 5.0              # Temp must drop 5 °C below threshold to slow down
    min_dwell_down_sec: float = 5.0        # Smooth, hunt-free step-down (~20 s full cooldown)
    min_dwell_up_sec: float = 3.5          # Rejects short boost spikes before waking fans
    max_level_step_up: int = 1             # Smooth +1 level per update unless emergency
    max_level_step_down: int = 1           # Smooth -1 level per update
    tdp_anticipation_enabled: bool = True  # Anticipate thermal rise as CPU/GPU nears TDP
    cpu_tdp_start_ratio: float = 0.82      # Start bias above 82% of 28 W nominal TDP (~23 W)
    cpu_tdp_sustained_sec: float = 5.0     # Must sustain power for 5 s before biasing
    cpu_max_tdp_bias_c: float = 6.0        # Gentle thermal lead-in without RPM overshoot
    gpu_tgp_start_ratio: float = 0.45      # Start bias above 45% of 100 W TGP (~45 W)
    gpu_max_tgp_bias_c: float = 6.0        # Max equivalent thermal lead-in for GPU TGP
    cpu_emergency_c: float = 92.0          # Hard safety override (TjMax = 100 °C)
    gpu_emergency_c: float = 83.0          # Hard safety override (Throttle = 87 °C)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AcousticSettings:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


@dataclass
class FanPreset:
    """Named fan curve preset."""

    name: str
    description: str
    points: list[CurvePoint]
    builtin: bool = False

    def normalized_points(self) -> list[CurvePoint]:
        """Return exactly 10 points sorted monotonically by temperature and level."""
        pts = sorted((p.clamped() for p in self.points), key=lambda p: p.temp_c)
        if not pts:
            return [CurvePoint(temp_c=40 + i * 6, level=i) for i in range(10)]
        while len(pts) < 10:
            last = pts[-1]
            pts.append(CurvePoint(temp_c=min(100, last.temp_c + 2), level=last.level))
        pts = pts[:10]
        # Enforce non-decreasing fan levels as temperature rises (safety invariant)
        out: list[CurvePoint] = []
        max_lvl = 0
        for p in pts:
            lvl = max(max_lvl, p.level)
            max_lvl = lvl
            out.append(CurvePoint(temp_c=p.temp_c, level=lvl))
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "points": [p.to_dict() for p in self.normalized_points()],
            "builtin": self.builtin,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FanPreset:
        return cls(
            name=str(data["name"]),
            description=str(data.get("description", "")),
            points=[CurvePoint.from_dict(p) for p in data.get("points", [])],
            builtin=bool(data.get("builtin", False)),
        )


@dataclass
class Telemetry:
    """Instantaneous hardware thermal, power, and fan readings."""

    timestamp: float
    cpu_temp_c: float
    gpu_temp_c: float | None           # None when dGPU is runtime-suspended
    gpu_awake: bool
    cpu_power_w: float | None          # Live CPU package power (RAPL)
    gpu_power_w: float | None          # Live GPU power (only when awake)
    fan1_rpm: int                      # CPU fan RPM
    fan2_rpm: int                      # GPU fan RPM
    fan1_max_rpm: int
    fan2_max_rpm: int
    ac_online: bool
    hardware_profile: str              # low-power | balanced | performance | custom | unknown
    full_speed_active: bool = False
    cpu_sensor_source: str = "k10temp"
    gpu_sensor_source: str = "nvml"


@dataclass
class ControllerDecision:
    """Output of a single Dynamic Quiet Engine control tick."""

    target_level: int                  # 0..10
    target_rpm_fan1: int
    target_rpm_fan2: int
    effective_temp_c: float            # Smoothed temp + TDP anticipation bias
    smoothed_cpu_c: float
    smoothed_gpu_c: float
    tdp_bias_c: float                  # Feed-forward bias from approaching TDP/TGP
    recommended_hw_profile: str        # low-power | balanced | performance | custom
    emergency_override: bool
    reason: str
    acoustic_state: str                # "Silent" | "Whisper" | "Gentle Ramp" | "Active Cooling" | "Thermal Guard"


@dataclass
class AppConfig:
    """Persisted user configuration."""

    mode: FanMode = FanMode.DYNAMIC_QUIET
    active_preset: str = "Whisper Quiet (LOQ 15AHP10)"
    custom_points: list[CurvePoint] = field(default_factory=list)
    user_presets: list[FanPreset] = field(default_factory=list)
    acoustic: AcousticSettings = field(default_factory=AcousticSettings)
    mainline_strategy: MainlineControlStrategy = MainlineControlStrategy.SAFE_PROFILE_SCALING
    direct_rpm_latch_acknowledged: bool = False
    full_speed_requested: bool = False
    restore_on_boot: bool = True
    restore_on_resume: bool = True
    minimize_to_tray: bool = True
    poll_interval_sec: float = 1.5
    rpm_ladder: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "active_preset": self.active_preset,
            "custom_points": [p.to_dict() for p in self.custom_points],
            "user_presets": [p.to_dict() for p in self.user_presets],
            "acoustic": self.acoustic.to_dict(),
            "mainline_strategy": self.mainline_strategy.value,
            "direct_rpm_latch_acknowledged": self.direct_rpm_latch_acknowledged,
            "full_speed_requested": self.full_speed_requested,
            "restore_on_boot": self.restore_on_boot,
            "restore_on_resume": self.restore_on_resume,
            "minimize_to_tray": self.minimize_to_tray,
            "poll_interval_sec": self.poll_interval_sec,
            "rpm_ladder": list(self.rpm_ladder),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        mode_raw = data.get("mode", FanMode.DYNAMIC_QUIET.value)
        try:
            mode = FanMode(mode_raw)
        except ValueError:
            mode = FanMode.DYNAMIC_QUIET

        strat_raw = data.get("mainline_strategy", MainlineControlStrategy.SAFE_PROFILE_SCALING.value)
        try:
            strategy = MainlineControlStrategy(strat_raw)
        except ValueError:
            strategy = MainlineControlStrategy.SAFE_PROFILE_SCALING

        return cls(
            mode=mode,
            active_preset=str(data.get("active_preset", "Whisper Quiet (LOQ 15AHP10)")),
            custom_points=[CurvePoint.from_dict(p) for p in data.get("custom_points", [])],
            user_presets=[FanPreset.from_dict(p) for p in data.get("user_presets", [])],
            acoustic=AcousticSettings.from_dict(data.get("acoustic", {})),
            mainline_strategy=strategy,
            direct_rpm_latch_acknowledged=bool(data.get("direct_rpm_latch_acknowledged", False)),
            full_speed_requested=bool(data.get("full_speed_requested", False)),
            restore_on_boot=bool(data.get("restore_on_boot", True)),
            restore_on_resume=bool(data.get("restore_on_resume", True)),
            minimize_to_tray=bool(data.get("minimize_to_tray", True)),
            poll_interval_sec=max(0.5, min(10.0, float(data.get("poll_interval_sec", 1.5)))),
            rpm_ladder=[int(x) for x in data.get("rpm_ladder", [])],
        )
