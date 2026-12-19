"""Backend auto-detection and composite driver coordination for Linux Kernel 7.0+."""

from __future__ import annotations

from pathlib import Path

from ..models import Telemetry
from .base import BackendCapabilities, FanBackend
from .legion_laptop import LegionLaptopBackend
from .mainline_wmi import MainlineWmiBackend
from .simulator import SimulatedBackend


class CompositeLenovoBackend(FanBackend):
    """Coordinates mainline lenovo-wmi (Kernel 7.0+) alongside legion-laptop (model_r8cn).

    On Kernel 7.0+, modern LenovoLegionLinux auto-yields GameZone platform_profile to
    mainline `lenovo-wmi-gamezone` while still exposing the DSDT-validated WMI3 10-point
    fan curve table (`WMAB`) and `fan_fullspeed`. This composite backend uses the best
    interface from each loaded driver cleanly without conflicts.
    """

    def __init__(self, mainline: MainlineWmiBackend, legion: LegionLaptopBackend) -> None:
        self._mainline = mainline
        self._legion = legion
        mc = mainline.capabilities
        lc = legion.capabilities
        self._caps = BackendCapabilities(
            backend_name="Composite: Mainline Kernel 7.0 WMI + legion-laptop (model_r8cn)",
            is_simulated=False,
            can_read_rpm=lc.can_read_rpm or mc.can_read_rpm,
            can_set_platform_profile=mc.can_set_platform_profile or lc.can_set_platform_profile,
            available_profiles=mc.available_profiles or lc.available_profiles,
            can_write_wmi_fan_table=lc.can_write_wmi_fan_table,
            can_write_fan_target_rpm=mc.can_write_fan_target_rpm,
            fan_target_has_one_way_latch_risk=mc.fan_target_has_one_way_latch_risk,
            can_toggle_full_speed=lc.can_toggle_full_speed,
            rpm_ladder=lc.rpm_ladder if lc.can_write_wmi_fan_table else mc.rpm_ladder,
            writable_permissions_ok=mc.writable_permissions_ok and lc.writable_permissions_ok,
            notes=[*lc.notes, *mc.notes],
        )

    @property
    def capabilities(self) -> BackendCapabilities:
        return self._caps

    def get_platform_profile(self) -> str:
        if self._mainline.capabilities.can_set_platform_profile:
            return self._mainline.get_platform_profile()
        return self._legion.get_platform_profile()

    def set_platform_profile(self, profile: str) -> None:
        if self._mainline.capabilities.can_set_platform_profile:
            self._mainline.set_platform_profile(profile)
        else:
            self._legion.set_platform_profile(profile)

    def read_wmi_fan_table_levels(self) -> list[int] | None:
        return self._legion.read_wmi_fan_table_levels()

    def write_wmi_fan_table_levels(self, levels: list[int]) -> None:
        # Ensure Custom mode via whichever driver owns GameZone platform_profile
        if self.get_platform_profile() != "custom":
            self.set_platform_profile("custom")
        self._legion.write_wmi_fan_table_levels(levels)

    def set_fan_target_rpm(self, fan1_rpm: int, fan2_rpm: int) -> None:
        self._mainline.set_fan_target_rpm(fan1_rpm, fan2_rpm)

    def set_full_speed(self, enabled: bool) -> None:
        if enabled and self.get_platform_profile() != "custom":
            self.set_platform_profile("custom")
        self._legion.set_full_speed(enabled)

    def read_telemetry(self) -> Telemetry:
        # Prefer mainline hwmon if it reports RPM, otherwise legion_hwmon
        t_main = self._mainline.read_telemetry()
        t_leg = self._legion.read_telemetry()
        fan1 = t_main.fan1_rpm if self._mainline.capabilities.can_read_rpm else t_leg.fan1_rpm
        fan2 = t_main.fan2_rpm if self._mainline.capabilities.can_read_rpm else t_leg.fan2_rpm
        return Telemetry(
            timestamp=t_main.timestamp,
            cpu_temp_c=t_main.cpu_temp_c,
            gpu_temp_c=t_main.gpu_temp_c if t_main.gpu_temp_c is not None else t_leg.gpu_temp_c,
            gpu_awake=t_main.gpu_awake,
            cpu_power_w=t_main.cpu_power_w,
            gpu_power_w=t_main.gpu_power_w,
            fan1_rpm=fan1,
            fan2_rpm=fan2,
            fan1_max_rpm=max(t_main.fan1_max_rpm, t_leg.fan1_max_rpm),
            fan2_max_rpm=max(t_main.fan2_max_rpm, t_leg.fan2_max_rpm),
            ac_online=t_main.ac_online,
            hardware_profile=self.get_platform_profile(),
            full_speed_active=t_leg.full_speed_active,
            cpu_sensor_source=t_main.cpu_sensor_source,
            gpu_sensor_source=t_main.gpu_sensor_source,
        )


def detect_backend(simulate: bool = False, sysfs_root: Path = Path("/sys")) -> FanBackend:
    """Auto-detect the best available backend on this system."""
    if simulate:
        return SimulatedBackend()

    has_mainline = MainlineWmiBackend.is_available(sysfs_root=sysfs_root)
    has_legion = LegionLaptopBackend.is_available(sysfs_root=sysfs_root)

    if has_mainline and has_legion:
        return CompositeLenovoBackend(
            MainlineWmiBackend(sysfs_root=sysfs_root),
            LegionLaptopBackend(sysfs_root=sysfs_root),
        )
    if has_legion:
        return LegionLaptopBackend(sysfs_root=sysfs_root)
    if has_mainline:
        return MainlineWmiBackend(sysfs_root=sysfs_root)

    # Graceful fallback for non-Lenovo machines (read-only sensor view / simulation notice)
    return MainlineWmiBackend(sysfs_root=sysfs_root)


__all__ = [
    "BackendCapabilities",
    "CompositeLenovoBackend",
    "FanBackend",
    "LegionLaptopBackend",
    "MainlineWmiBackend",
    "SimulatedBackend",
    "detect_backend",
]
