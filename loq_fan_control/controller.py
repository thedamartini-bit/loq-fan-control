"""Unified fan controller coordinating user modes, presets, Fn+Q sync, and hardware backends."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .acoustic_engine import AcousticFanEngine
from .backends.base import FanBackend
from .config import get_active_curve_points, load_config, save_config
from .models import (
    AppConfig,
    ControllerDecision,
    CurvePoint,
    FanMode,
    MainlineControlStrategy,
    Telemetry,
)

LOG = logging.getLogger(__name__)


@dataclass
class ControllerStatus:
    """Combined status snapshot exposed to the GUI, tray, and CLI."""

    telemetry: Telemetry
    decision: ControllerDecision | None
    active_mode: FanMode
    backend_name: str
    last_error: str | None = None
    applied_strategy: str = ""


class FanController:
    """High-level coordinator bridging AppConfig, AcousticFanEngine, and FanBackend."""

    def __init__(self, backend: FanBackend, config: AppConfig | None = None) -> None:
        self.backend = backend
        self.config = config or load_config()
        caps = backend.capabilities
        if len(caps.rpm_ladder) == 11:
            self.config.rpm_ladder = list(caps.rpm_ladder)
        self.engine = AcousticFanEngine(settings=self.config.acoustic, rpm_ladder=self.config.rpm_ladder)
        self._last_decision: ControllerDecision | None = None
        self._last_error: str | None = None
        self._last_applied_table: list[int] | None = None
        self._last_applied_rpm: tuple[int, int] | None = None
        self._last_known_hw_profile: str = backend.get_platform_profile()
        self._applied_strategy: str = "idle"

    def set_mode(self, mode: FanMode, persist: bool = True) -> None:
        self.config.mode = mode
        if mode != FanMode.CUSTOM:
            self.config.full_speed_requested = False
        self.engine.reset()
        self._last_applied_table = None
        self._last_applied_rpm = None
        if persist:
            save_config(self.config)
        self.apply_immediate()

    def set_curve_points(self, points: list[CurvePoint], persist: bool = True) -> None:
        self.config.custom_points = [p.clamped() for p in points]
        self._last_applied_table = None
        if persist:
            save_config(self.config)
        if self.config.mode == FanMode.CUSTOM:
            self.apply_immediate()

    def set_full_speed(self, enabled: bool, persist: bool = True) -> None:
        caps = self.backend.capabilities
        if enabled and not caps.can_toggle_full_speed:
            raise RuntimeError("Full-speed hardware toggle requires the legion-laptop (model_r8cn) driver.")
        self.config.full_speed_requested = bool(enabled)
        if enabled:
            self.config.mode = FanMode.CUSTOM
        if persist:
            save_config(self.config)
        if caps.can_toggle_full_speed:
            self.backend.set_full_speed(bool(enabled))

    def _apply_wmi_level_uniform(self, level: int) -> None:
        """Apply a uniform dynamic level across the 10-point WMI3 table (safe, reversible)."""
        # Keep the top two slots high as an EC-level backup safety net even if userspace freezes
        lvl = max(0, min(10, int(level)))
        table = [lvl] * 8 + [max(lvl, 9), 10]
        if table != self._last_applied_table:
            self.backend.write_wmi_fan_table_levels(table)
            self._last_applied_table = table

    def _apply_static_custom_curve(self) -> None:
        points = get_active_curve_points(self.config)
        levels = [p.level for p in points]
        if levels != self._last_applied_table:
            self.backend.write_wmi_fan_table_levels(levels)
            self._last_applied_table = levels

    def apply_immediate(self) -> None:
        """Apply the configured mode to hardware right now (used on mode switch, boot, and resume)."""
        self._last_error = None
        caps = self.backend.capabilities
        mode = self.config.mode

        try:
            if mode == FanMode.QUIET:
                self._applied_strategy = "Hardware Quiet (low-power)"
                if caps.can_toggle_full_speed:
                    self.backend.set_full_speed(False)
                if caps.can_set_platform_profile:
                    self.backend.set_platform_profile("low-power")
            elif mode == FanMode.BALANCED:
                self._applied_strategy = "Hardware Balanced"
                if caps.can_toggle_full_speed:
                    self.backend.set_full_speed(False)
                if caps.can_set_platform_profile:
                    self.backend.set_platform_profile("balanced")
            elif mode == FanMode.PERFORMANCE:
                self._applied_strategy = "Hardware Performance"
                if caps.can_toggle_full_speed:
                    self.backend.set_full_speed(False)
                if caps.can_set_platform_profile:
                    self.backend.set_platform_profile("performance")
            elif mode == FanMode.CUSTOM:
                if caps.can_toggle_full_speed and self.config.full_speed_requested:
                    self._applied_strategy = "Custom Full Speed (Max Cooling)"
                    self.backend.set_full_speed(True)
                elif caps.can_write_wmi_fan_table:
                    self._applied_strategy = "Hardware 10-Point WMI3 Curve"
                    if caps.can_toggle_full_speed:
                        self.backend.set_full_speed(False)
                    self._apply_static_custom_curve()
                elif (
                    caps.can_write_fan_target_rpm
                    and self.config.mainline_strategy == MainlineControlStrategy.DIRECT_RPM_TARGET
                    and self.config.direct_rpm_latch_acknowledged
                ):
                    self._applied_strategy = "Dynamic Software Curve (Mainline fanX_target)"
                    if caps.can_set_platform_profile and "custom" in caps.available_profiles:
                        self.backend.set_platform_profile("custom")
                else:
                    self._applied_strategy = "Custom Profile (Safe Fallback — install legion-laptop for HW table)"
                    if caps.can_set_platform_profile and "custom" in caps.available_profiles:
                        self.backend.set_platform_profile("custom")
            elif mode == FanMode.DYNAMIC_QUIET:
                # Dynamic Quiet executes continuously in tick(); ensure safe starting state
                if caps.can_toggle_full_speed:
                    self.backend.set_full_speed(False)
                if not caps.can_write_wmi_fan_table and (
                    self.config.mainline_strategy == MainlineControlStrategy.SAFE_PROFILE_SCALING
                ):
                    self._applied_strategy = "Dynamic Quiet (Safe Profile Auto-Scaling)"
                    if caps.can_set_platform_profile and "low-power" in caps.available_profiles:
                        self.backend.set_platform_profile("low-power")
                elif caps.can_write_wmi_fan_table:
                    self._applied_strategy = "Dynamic Quiet (WMI3 Level Modulation)"
                else:
                    self._applied_strategy = "Dynamic Quiet (Mainline Direct RPM Watchdog)"

            self._last_known_hw_profile = self.backend.get_platform_profile()
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            LOG.warning("Failed to apply mode %s: %s", mode.value, exc)

    def sync_external_fn_q(self, telemetry: Telemetry) -> bool:
        """Detect hardware Fn+Q profile switches made outside the app."""
        hw = telemetry.hardware_profile
        if hw in {"unknown", ""} or hw == self._last_known_hw_profile:
            return False

        # In Dynamic Quiet safe-profile-scaling mode, our own controller switches profiles,
        # so only treat unexpected switches when we are in a static hardware mode.
        self._last_known_hw_profile = hw
        if self.config.mode in {FanMode.QUIET, FanMode.BALANCED, FanMode.PERFORMANCE}:
            mapping = {
                "low-power": FanMode.QUIET,
                "balanced": FanMode.BALANCED,
                "performance": FanMode.PERFORMANCE,
                "custom": FanMode.CUSTOM,
            }
            if hw in mapping and mapping[hw] != self.config.mode:
                LOG.info("Detected external Fn+Q switch -> %s", hw)
                self.config.mode = mapping[hw]
                return True
        return False

    def tick(self) -> ControllerStatus:
        """Run one telemetry + control iteration."""
        telemetry = self.backend.read_telemetry()
        self.sync_external_fn_q(telemetry)

        self.engine.update_settings(self.config.acoustic, self.config.rpm_ladder)
        curve = get_active_curve_points(self.config)
        decision = self.engine.step(telemetry, curve)
        self._last_decision = decision

        caps = self.backend.capabilities
        self._last_error = None

        try:
            if self.config.mode == FanMode.DYNAMIC_QUIET:
                # Priority 1: WMI3 10-point level table via legion-laptop (AC power, zero latch risk)
                if caps.can_write_wmi_fan_table and telemetry.ac_online:
                    self._applied_strategy = "Dynamic Quiet (WMI3 Level Control)"
                    self._apply_wmi_level_uniform(decision.target_level)
                    self._last_known_hw_profile = "custom"
                # Priority 2: Opt-in mainline Kernel 7.0 fanX_target precision RPM
                elif (
                    caps.can_write_fan_target_rpm
                    and self.config.mainline_strategy == MainlineControlStrategy.DIRECT_RPM_TARGET
                    and self.config.direct_rpm_latch_acknowledged
                    and telemetry.ac_online
                ):
                    self._applied_strategy = "Dynamic Quiet (Mainline 7.0 Precision RPM)"
                    pair = (decision.target_rpm_fan1, decision.target_rpm_fan2)
                    if pair != self._last_applied_rpm:
                        self.backend.set_fan_target_rpm(pair[0], pair[1])
                        self._last_applied_rpm = pair
                        self._last_known_hw_profile = "custom"
                # Priority 3 (Safe Default on Mainline 7.0 & on Battery): Profile Auto-Scaling
                elif caps.can_set_platform_profile:
                    self._applied_strategy = (
                        "Dynamic Quiet (Battery Safe Profile Auto-Scaling)"
                        if not telemetry.ac_online
                        else "Dynamic Quiet (Mainline Safe Profile Auto-Scaling)"
                    )
                    target_prof = decision.recommended_hw_profile
                    if target_prof in caps.available_profiles and telemetry.hardware_profile != target_prof:
                        self.backend.set_platform_profile(target_prof)
                        self._last_known_hw_profile = target_prof

            elif self.config.mode == FanMode.QUIET:
                self._applied_strategy = "Hardware Quiet (low-power)"
            elif self.config.mode == FanMode.BALANCED:
                self._applied_strategy = "Hardware Balanced"
            elif self.config.mode == FanMode.PERFORMANCE:
                self._applied_strategy = "Hardware Performance"
            elif self.config.mode == FanMode.CUSTOM:
                if (
                    not self.config.full_speed_requested
                    and not caps.can_write_wmi_fan_table
                    and caps.can_write_fan_target_rpm
                    and self.config.mainline_strategy == MainlineControlStrategy.DIRECT_RPM_TARGET
                    and self.config.direct_rpm_latch_acknowledged
                    and telemetry.ac_online
                ):
                    # Drive custom curve continuously in software on mainline 7.0
                    self._applied_strategy = "Custom Curve (Mainline 7.0 Software Engine)"
                    pair = (decision.target_rpm_fan1, decision.target_rpm_fan2)
                    if pair != self._last_applied_rpm:
                        self.backend.set_fan_target_rpm(pair[0], pair[1])
                        self._last_applied_rpm = pair
                        self._last_known_hw_profile = "custom"
                elif self._applied_strategy == "idle":
                    self._applied_strategy = (
                        "Hardware 10-Point WMI3 Curve"
                        if caps.can_write_wmi_fan_table
                        else "Hardware Custom Profile"
                    )
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            LOG.warning("Control tick error: %s", exc)

        return ControllerStatus(
            telemetry=telemetry,
            decision=decision,
            active_mode=self.config.mode,
            backend_name=caps.backend_name,
            last_error=self._last_error,
            applied_strategy=self._applied_strategy,
        )
