"""Mainline Linux Kernel 7.0+ backend (lenovo-wmi-gamezone + lenovo-wmi-other)."""

from __future__ import annotations

import os
import time
from pathlib import Path

from ..constants import DEFAULT_RPM_LADDER
from ..models import Telemetry
from ..sensors import SensorReader, _read_int, _read_text
from .base import BackendCapabilities, FanBackend


def _write_text(path: Path, value: str) -> None:
    try:
        path.write_text(value + "\n", encoding="utf-8")
    except PermissionError as exc:
        raise PermissionError(
            f"Permission denied writing to {path}. Install the udev rule (packaging/70-loq-fan-control.rules) "
            "or run the privileged daemon."
        ) from exc


def _build_rpm_ladder(min_rpm: int, max_rpm: int) -> list[int]:
    """Interpolate a clean 11-entry (level 0..10) RPM ladder from firmware min/max bounds."""
    if max_rpm <= 0:
        return list(DEFAULT_RPM_LADDER)
    low = max(1000, min_rpm if min_rpm > 0 else 1100)
    high = max(low + 1000, max_rpm)
    ladder = [0]
    for lvl in range(1, 11):
        frac = (lvl - 1) / 9.0
        rpm = int(round((low + (high - low) * (frac ** 1.15)) / 100.0) * 100)
        ladder.append(rpm)
    return ladder


class MainlineWmiBackend(FanBackend):
    """Uses upstream Linux 7.0+ lenovo-wmi-gamezone and lenovo-wmi-other sysfs interfaces."""

    def __init__(self, sysfs_root: Path = Path("/sys")) -> None:
        self._sysfs_root = sysfs_root
        self._sensors = SensorReader(sysfs_root=sysfs_root)
        self._profile_path, self._profile_choices = self._discover_platform_profile()
        self._hwmon_dir = self._sensors.find_hwmon_by_name({"lenovo_wmi_other"})
        self._fan1_max = self._read_fan_bound("fan1_max", 4600)
        self._fan2_max = self._read_fan_bound("fan2_max", 4600)
        self._fan1_min = self._read_fan_bound("fan1_min", 1100)
        self._fan1_div = self._read_fan_bound("fan1_div", 100)
        self._caps = self._build_capabilities()

    @classmethod
    def is_available(cls, sysfs_root: Path = Path("/sys")) -> bool:
        reader = SensorReader(sysfs_root=sysfs_root)
        if reader.find_hwmon_by_name({"lenovo_wmi_other"}) is not None:
            return True
        pp_class = sysfs_root / "class/platform-profile"
        if pp_class.exists():
            for cand in pp_class.glob("platform-profile-*"):
                name = (_read_text(cand / "name") or "").lower()
                if "lenovo" in name and (cand / "profile").exists():
                    return True
        return (sysfs_root / "firmware/acpi/platform_profile").exists()

    def _discover_platform_profile(self) -> tuple[Path | None, list[str]]:
        pp_class = self._sysfs_root / "class/platform-profile"
        fallback: tuple[Path | None, list[str]] = (None, [])
        if pp_class.exists():
            for cand in sorted(pp_class.glob("platform-profile-*")):
                prof = cand / "profile"
                if not prof.exists():
                    continue
                name = (_read_text(cand / "name") or "").lower()
                choices = (_read_text(cand / "choices") or "").split()
                if "lenovo" in name or "gamezone" in name:
                    return prof, choices
                if fallback[0] is None:
                    fallback = (prof, choices)
        if fallback[0] is not None:
            return fallback
        legacy = self._sysfs_root / "firmware/acpi/platform_profile"
        if legacy.exists():
            choices = (_read_text(self._sysfs_root / "firmware/acpi/platform_profile_choices") or "").split()
            return legacy, choices
        return None, []

    def _read_fan_bound(self, attr: str, default: int) -> int:
        if self._hwmon_dir is None:
            return default
        val = _read_int(self._hwmon_dir / attr)
        return val if val is not None and val > 0 else default

    def _build_capabilities(self) -> BackendCapabilities:
        can_read_rpm = bool(
            self._hwmon_dir is not None and (self._hwmon_dir / "fan1_input").exists()
        )
        can_target = bool(
            self._hwmon_dir is not None and (self._hwmon_dir / "fan1_target").exists()
        )
        writable = True
        notes: list[str] = []
        if self._profile_path is not None and not os.access(self._profile_path, os.W_OK):
            writable = False
            notes.append(f"{self._profile_path} is read-only (install udev rule for non-root control).")
        if self._hwmon_dir is None:
            notes.append("lenovo_wmi_other hwmon not detected; live fan RPM telemetry unavailable.")
        if can_target:
            notes.append(
                "Mainline fanX_target available (opt-in): on IT5508 (0x5508), writing manual RPM "
                "targets may latch EC out of auto-curve until a 30s unplugged cold EC reset."
            )

        return BackendCapabilities(
            backend_name="Mainline Linux 7.0 WMI (lenovo-wmi-gamezone + lenovo-wmi-other)",
            is_simulated=False,
            can_read_rpm=can_read_rpm,
            can_set_platform_profile=self._profile_path is not None,
            available_profiles=list(self._profile_choices),
            can_write_wmi_fan_table=False,
            can_write_fan_target_rpm=can_target,
            fan_target_has_one_way_latch_risk=True,
            can_toggle_full_speed=False,
            rpm_ladder=_build_rpm_ladder(self._fan1_min, max(self._fan1_max, self._fan2_max)),
            writable_permissions_ok=writable,
            notes=notes,
        )

    @property
    def capabilities(self) -> BackendCapabilities:
        return self._caps

    def get_platform_profile(self) -> str:
        if self._profile_path is None:
            return "unknown"
        return _read_text(self._profile_path) or "unknown"

    def set_platform_profile(self, profile: str) -> None:
        if self._profile_path is None:
            raise RuntimeError("No platform_profile sysfs node found")
        if self._profile_choices and profile not in self._profile_choices:
            raise ValueError(
                f"Profile '{profile}' is not supported by firmware (available: {', '.join(self._profile_choices)})"
            )
        current = self.get_platform_profile()
        if current != profile:
            _write_text(self._profile_path, profile)

    def _quantize_rpm(self, rpm: int, max_rpm: int) -> int:
        if rpm <= 0:
            return 0
        clamped = max(0, min(max_rpm, int(rpm)))
        div = max(1, self._fan1_div)
        return (clamped // div) * div

    def set_fan_target_rpm(self, fan1_rpm: int, fan2_rpm: int) -> None:
        if self._hwmon_dir is None or not self._caps.can_write_fan_target_rpm:
            raise RuntimeError("lenovo_wmi_other fanX_target interface is not available")
        # Firmware requires Custom profile for fan target tuning
        if self.get_platform_profile() != "custom":
            if "custom" in self._profile_choices:
                self.set_platform_profile("custom")
            else:
                raise RuntimeError("Custom thermal profile is unavailable; refusing to write fanX_target")

        f1_path = self._hwmon_dir / "fan1_target"
        f2_path = self._hwmon_dir / "fan2_target"
        if f1_path.exists():
            _write_text(f1_path, str(self._quantize_rpm(fan1_rpm, self._fan1_max)))
        if f2_path.exists():
            _write_text(f2_path, str(self._quantize_rpm(fan2_rpm, self._fan2_max)))

    def read_telemetry(self) -> Telemetry:
        cpu_temp, cpu_src = self._sensors.read_cpu_temp()
        gpu_temp, gpu_power, gpu_awake, gpu_src = self._sensors.read_gpu_metrics()
        cpu_power = self._sensors.read_cpu_power_w()

        fan1_rpm = 0
        fan2_rpm = 0
        if self._hwmon_dir is not None:
            fan1_rpm = _read_int(self._hwmon_dir / "fan1_input") or 0
            fan2_rpm = _read_int(self._hwmon_dir / "fan2_input") or 0

        return Telemetry(
            timestamp=time.monotonic(),
            cpu_temp_c=cpu_temp,
            gpu_temp_c=gpu_temp,
            gpu_awake=gpu_awake,
            cpu_power_w=cpu_power,
            gpu_power_w=gpu_power,
            fan1_rpm=fan1_rpm,
            fan2_rpm=fan2_rpm,
            fan1_max_rpm=self._fan1_max,
            fan2_max_rpm=self._fan2_max,
            ac_online=self._sensors.is_ac_online(),
            hardware_profile=self.get_platform_profile(),
            full_speed_active=False,
            cpu_sensor_source=cpu_src,
            gpu_sensor_source=gpu_src,
        )
