"""Acoustic-first Dynamic Quiet fan control engine for Lenovo LOQ 15AHP10 (Ryzen 7 250 + RTX 5060)."""

from __future__ import annotations

from .constants import (
    CPU_LONG_PPT_W,
    CPU_NOMINAL_TDP_W,
    DEFAULT_RPM_LADDER,
    FAN_LEVEL_MAX,
    FAN_LEVEL_MIN,
    GPU_MAX_TGP_W,
)
from .models import AcousticSettings, ControllerDecision, CurvePoint, Telemetry


class AcousticFanEngine:
    """Computes smooth, whisper-quiet, thermally safe fan targets.

    Key acoustic & safety properties:
    1. Dual-rate EMA temperature smoothing suppresses 1-2 s Ryzen boost spikes.
    2. Sustained TDP/TGP power-headroom feed-forward anticipates heat buildup early,
       gently raising fans at low pitch instead of waiting for thermal saturation.
    3. Asymmetric hysteresis + minimum dwell times prevent audible fan hunting.
    4. Slew-rate limiting ensures smooth +/-1 level transitions during normal use.
    5. Hard thermal safety envelope (CPU >= 92 °C or GPU >= 83 °C) overrides all
       acoustic damping immediately to keep silicon safely within spec.
    """

    GPU_TEMP_EQUIV_OFFSET_C = 8.0  # Aligns 83 °C GPU safety margin with ~91 °C CPU

    def __init__(
        self,
        settings: AcousticSettings | None = None,
        rpm_ladder: list[int] | None = None,
    ) -> None:
        self.settings = settings or AcousticSettings()
        self.rpm_ladder = list(rpm_ladder) if rpm_ladder and len(rpm_ladder) == 11 else list(DEFAULT_RPM_LADDER)
        self.reset()

    def reset(self) -> None:
        self._ema_cpu: float | None = None
        self._ema_gpu: float | None = None
        self._current_level: int = 0
        self._last_change_ts: float | None = None
        self._last_ts: float | None = None
        self._high_power_duration_sec: float = 0.0
        self._tdp_bias_c: float = 0.0
        self._emergency_latched: bool = False
        self._hw_profile_state: str = "low-power"
        self._last_profile_change_ts: float | None = None

    def update_settings(self, settings: AcousticSettings, rpm_ladder: list[int] | None = None) -> None:
        self.settings = settings
        if rpm_ladder and len(rpm_ladder) == 11:
            self.rpm_ladder = list(rpm_ladder)

    def _smooth_temp(self, prev: float | None, raw: float, hot_threshold: float) -> float:
        if prev is None:
            return raw
        alpha = self.settings.ema_alpha_hot if raw >= hot_threshold else self.settings.ema_alpha_normal
        return prev + alpha * (raw - prev)

    def _compute_tdp_bias(self, telemetry: Telemetry, dt: float) -> float:
        if not self.settings.tdp_anticipation_enabled:
            self._high_power_duration_sec = 0.0
            self._tdp_bias_c = 0.0
            return 0.0

        cpu_start_w = CPU_NOMINAL_TDP_W * self.settings.cpu_tdp_start_ratio
        gpu_start_w = GPU_MAX_TGP_W * self.settings.gpu_tgp_start_ratio

        cpu_w = telemetry.cpu_power_w or 0.0
        gpu_w = (telemetry.gpu_power_w or 0.0) if telemetry.gpu_awake else 0.0

        cpu_ratio = 0.0
        if cpu_w > cpu_start_w:
            span = max(5.0, CPU_LONG_PPT_W - cpu_start_w)
            cpu_ratio = min(1.0, (cpu_w - cpu_start_w) / span)

        gpu_ratio = 0.0
        if gpu_w > gpu_start_w:
            span = max(10.0, GPU_MAX_TGP_W - gpu_start_w)
            gpu_ratio = min(1.0, (gpu_w - gpu_start_w) / span)

        approaching_tdp = cpu_ratio > 0.0 or gpu_ratio > 0.0
        if approaching_tdp:
            self._high_power_duration_sec += dt
        else:
            # Decay sustained counter smoothly when load drops
            self._high_power_duration_sec = max(0.0, self._high_power_duration_sec - dt * 1.5)

        if self._high_power_duration_sec < self.settings.cpu_tdp_sustained_sec:
            # Smoothly decay any previous bias rather than dropping abruptly
            self._tdp_bias_c = max(0.0, self._tdp_bias_c - dt * 0.8)
            return round(self._tdp_bias_c, 2)

        desired_bias = max(
            cpu_ratio * self.settings.cpu_max_tdp_bias_c,
            gpu_ratio * self.settings.gpu_max_tgp_bias_c,
        )
        # First-order smoothing on bias for gentle acoustic progression
        self._tdp_bias_c += (desired_bias - self._tdp_bias_c) * min(1.0, dt * 0.35)
        return round(self._tdp_bias_c, 2)

    @staticmethod
    def evaluate_curve_level(effective_temp_c: float, curve_points: list[CurvePoint]) -> int:
        """Map an effective temperature onto a discrete 0..10 fan level via piecewise linear curve."""
        pts = sorted((p.clamped() for p in curve_points), key=lambda p: p.temp_c)
        if not pts:
            return 0
        if effective_temp_c <= pts[0].temp_c:
            return pts[0].level
        if effective_temp_c >= pts[-1].temp_c:
            return pts[-1].level
        for left, right in zip(pts, pts[1:]):
            if left.temp_c <= effective_temp_c <= right.temp_c:
                span = right.temp_c - left.temp_c
                if span <= 0:
                    return max(left.level, right.level)
                frac = (effective_temp_c - left.temp_c) / span
                val = left.level + frac * (right.level - left.level)
                return max(FAN_LEVEL_MIN, min(FAN_LEVEL_MAX, int(round(val))))
        return pts[-1].level

    @staticmethod
    def threshold_temp_for_level(level: int, curve_points: list[CurvePoint]) -> float:
        """Find the lowest temperature where evaluate_curve_level() reaches `level`."""
        pts = sorted((p.clamped() for p in curve_points), key=lambda p: p.temp_c)
        if not pts:
            return 50.0
        if level <= pts[0].level:
            return float(pts[0].temp_c)
        target = level - 0.5
        for left, right in zip(pts, pts[1:]):
            if right.level >= level:
                if left.level >= level or right.level <= left.level:
                    return float(left.temp_c)
                frac = max(0.0, min(1.0, (target - left.level) / (right.level - left.level)))
                return float(left.temp_c + frac * (right.temp_c - left.temp_c))
        return float(pts[-1].temp_c)

    def _select_safe_hw_profile(self, effective_temp_c: float, emergency: bool, now: float) -> str:
        """Select hardware platform_profile (low-power -> balanced -> performance) with hysteresis."""
        if emergency:
            self._hw_profile_state = "performance"
            self._last_profile_change_ts = now
            return "performance"

        hyst = self.settings.hysteresis_c
        elapsed = (now - self._last_profile_change_ts) if self._last_profile_change_ts is not None else 999.0

        desired = self._hw_profile_state
        if self._hw_profile_state == "low-power":
            if effective_temp_c >= 86.0:
                desired = "performance"
            elif effective_temp_c >= 76.0:
                desired = "balanced"
        elif self._hw_profile_state == "balanced":
            if effective_temp_c >= 86.0:
                desired = "performance"
            elif effective_temp_c <= (76.0 - hyst) and elapsed >= self.settings.min_dwell_down_sec:
                desired = "low-power"
        elif self._hw_profile_state == "performance":
            if effective_temp_c <= (86.0 - hyst) and elapsed >= self.settings.min_dwell_down_sec:
                desired = "balanced"

        if desired != self._hw_profile_state:
            self._hw_profile_state = desired
            self._last_profile_change_ts = now
        return self._hw_profile_state

    def _level_to_rpm(self, level: int, max_rpm: int) -> int:
        clamped_lvl = max(FAN_LEVEL_MIN, min(FAN_LEVEL_MAX, int(level)))
        base_rpm = self.rpm_ladder[clamped_lvl]
        if clamped_lvl == 0:
            return 0
        if max_rpm > 0 and self.rpm_ladder[-1] > 0:
            scale = max_rpm / float(self.rpm_ladder[-1])
            return int(round((base_rpm * scale) / 100.0) * 100)
        return base_rpm

    @staticmethod
    def _classify_acoustic_state(level: int, emergency: bool) -> str:
        if emergency:
            return "Thermal Guard"
        if level == 0:
            return "Silent (0 RPM)"
        if level <= 2:
            return "Whisper"
        if level <= 5:
            return "Gentle Ramp"
        if level <= 8:
            return "Active Cooling"
        return "High Cooling"

    @classmethod
    def _gpu_effective_temp(cls, ema_gpu: float | None) -> float:
        """Align warm RTX 5060 temps (83 °C limit) with CPU scale without penalizing cool idle."""
        if not ema_gpu or ema_gpu <= 0.0:
            return 0.0
        if ema_gpu <= 56.0:
            return ema_gpu
        ramp = min(1.0, (ema_gpu - 56.0) / 18.0)
        return ema_gpu + ramp * cls.GPU_TEMP_EQUIV_OFFSET_C

    def step(self, telemetry: Telemetry, curve_points: list[CurvePoint]) -> ControllerDecision:
        """Compute the next acoustic-safe fan target from fresh telemetry."""
        now = telemetry.timestamp
        dt = max(0.1, min(10.0, now - self._last_ts)) if self._last_ts is not None else 1.5
        self._last_ts = now

        # 1. Dual-rate EMA smoothing (rejects short Ryzen boost bursts)
        self._ema_cpu = self._smooth_temp(self._ema_cpu, telemetry.cpu_temp_c, hot_threshold=82.0)
        raw_gpu = telemetry.gpu_temp_c if (telemetry.gpu_awake and telemetry.gpu_temp_c is not None) else 0.0
        if telemetry.gpu_awake and telemetry.gpu_temp_c is not None:
            self._ema_gpu = self._smooth_temp(self._ema_gpu, telemetry.gpu_temp_c, hot_threshold=74.0)
        else:
            self._ema_gpu = 0.0

        # 2. Check RAW temperatures against hard thermal safety limits
        cpu_emergency = telemetry.cpu_temp_c >= self.settings.cpu_emergency_c
        gpu_emergency = (
            telemetry.gpu_awake
            and telemetry.gpu_temp_c is not None
            and telemetry.gpu_temp_c >= self.settings.gpu_emergency_c
        )
        if cpu_emergency or gpu_emergency:
            self._emergency_latched = True
        elif self._emergency_latched:
            cpu_safe = telemetry.cpu_temp_c <= (self.settings.cpu_emergency_c - self.settings.hysteresis_c)
            gpu_safe = (not telemetry.gpu_awake) or (
                raw_gpu <= (self.settings.gpu_emergency_c - self.settings.hysteresis_c)
            )
            if cpu_safe and gpu_safe:
                self._emergency_latched = False

        # 3. Compute sustained TDP/TGP anticipation bias
        tdp_bias = self._compute_tdp_bias(telemetry, dt)

        # 4. Unified effective temperature (CPU vs progressive GPU alignment + TDP anticipation)
        gpu_equiv = self._gpu_effective_temp(self._ema_gpu)
        base_effective = max(self._ema_cpu, gpu_equiv)
        effective_temp = round(base_effective + tdp_bias, 1)

        # 5. Evaluate desired level from curve
        if self._emergency_latched:
            desired_level = FAN_LEVEL_MAX
            reason = (
                f"Thermal Guard active (CPU {telemetry.cpu_temp_c:.0f}°C"
                + (f", GPU {raw_gpu:.0f}°C" if telemetry.gpu_awake else "")
                + ") — overriding acoustic damping"
            )
            self._current_level = desired_level
            self._last_change_ts = now
        else:
            desired_level = self.evaluate_curve_level(effective_temp, curve_points)

            # Apply zero-RPM preference (respecting presets that intentionally keep a whisper floor)
            curve_allows_zero = any(p.level == 0 for p in curve_points)
            if not self.settings.allow_zero_rpm_idle:
                desired_level = max(1, desired_level)
            elif curve_allows_zero and effective_temp < self.settings.zero_rpm_cutoff_c and desired_level <= 1:
                desired_level = 0

            elapsed = (now - self._last_change_ts) if self._last_change_ts is not None else 999.0

            if self._last_change_ts is None:
                # First tick initializes cleanly
                self._current_level = desired_level
                self._last_change_ts = now
                reason = "Initialized acoustic fan controller"
            elif desired_level > self._current_level:
                if elapsed >= self.settings.min_dwell_up_sec:
                    step_up = min(self.settings.max_level_step_up, desired_level - self._current_level)
                    self._current_level += step_up
                    self._last_change_ts = now
                    reason = (
                        f"Gradual ramp up to Level {self._current_level}"
                        + (f" (+{tdp_bias:.1f}°C TDP lead)" if tdp_bias >= 0.5 else "")
                    )
                else:
                    reason = f"Holding Level {self._current_level} (smooth ramp-up pacing)"
            elif desired_level < self._current_level:
                thresh_c = self.threshold_temp_for_level(self._current_level, curve_points)
                cooled_enough = effective_temp <= (thresh_c - self.settings.hysteresis_c)
                if cooled_enough and elapsed >= self.settings.min_dwell_down_sec:
                    step_down = min(self.settings.max_level_step_down, self._current_level - desired_level)
                    self._current_level = max(FAN_LEVEL_MIN, self._current_level - step_down)
                    self._last_change_ts = now
                    reason = f"Cooled past {self.settings.hysteresis_c:.0f}°C hysteresis; stepping down to Level {self._current_level}"
                else:
                    reason = f"Holding Level {self._current_level} (anti-hunt hysteresis/dwell)"
            else:
                reason = (
                    f"Steady at Level {self._current_level}"
                    + (f" (TDP lead +{tdp_bias:.1f}°C)" if tdp_bias >= 0.5 else "")
                )

        hw_profile = self._select_safe_hw_profile(effective_temp, self._emergency_latched, now)
        target_rpm_1 = self._level_to_rpm(self._current_level, telemetry.fan1_max_rpm)
        # Keep GPU fan at whisper/zero if RTX 5060 is sleeping unless CPU needs shared airflow
        if not telemetry.gpu_awake and self._current_level <= 2 and not self._emergency_latched:
            gpu_lvl = max(0, self._current_level - 1) if self.settings.allow_zero_rpm_idle else max(1, self._current_level)
        else:
            gpu_lvl = self._current_level
        target_rpm_2 = self._level_to_rpm(gpu_lvl, telemetry.fan2_max_rpm)

        return ControllerDecision(
            target_level=self._current_level,
            target_rpm_fan1=target_rpm_1,
            target_rpm_fan2=target_rpm_2,
            effective_temp_c=effective_temp,
            smoothed_cpu_c=round(self._ema_cpu, 1),
            smoothed_gpu_c=round(self._ema_gpu or 0.0, 1),
            tdp_bias_c=tdp_bias,
            recommended_hw_profile=hw_profile,
            emergency_override=self._emergency_latched,
            reason=reason,
            acoustic_state=self._classify_acoustic_state(self._current_level, self._emergency_latched),
        )
