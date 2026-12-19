"""LenovoLegionLinux (legion-laptop DKMS, model_r8cn) WMI3 fan curve backend."""

from __future__ import annotations

import os
import time
from pathlib import Path

from ..constants import (
    DEFAULT_RPM_LADDER,
    FAN_CURVE_POINT_COUNT,
    FAN_LEVEL_MAX,
    FAN_LEVEL_MIN,
    PLATFORM_PROFILE_TO_POWERMODE,
    POWERMODE_TO_PLATFORM_PROFILE,
)
from ..models import Telemetry
from ..sensors import SensorReader, _read_int, _read_text
from .base import BackendCapabilities, FanBackend


def _write_text(path: Path, value: str) -> None:
    try:
        path.write_text(value + "\n", encoding="utf-8")
    except PermissionError as exc:
        raise PermissionError(
            f"Permission denied writing to {path}. Install the udev rule (packaging/70-loq-fan-control.rules)."
        ) from exc


class LegionLaptopBackend(FanBackend):
    """Interfaces with johnfanv2/LenovoLegionLinux (v0.1.8+ / commit 8b7e94f model_r8cn)."""

    def __init__(self, sysfs_root: Path = Path("/sys")) -> None:
        self._sysfs_root = sysfs_root
        self._sensors = SensorReader(sysfs_root=sysfs_root)
        self._hwmon_dir = self._sensors.find_hwmon_by_name({"legion_hwmon"})
        self._platform_dir = sysfs_root / "bus/platform/devices/legion"
        self._powermode_path = self._platform_dir / "powermode"
        self._fullspeed_path = self._platform_dir / "fan_fullspeed"
        self._zero_rpm_is_fw_level_one = False
        self._rpm_ladder = self._read_rpm_ladder()
        self._fan1_max = self._read_max_rpm("fan1_max", self._rpm_ladder[-1])
        self._fan2_max = self._read_max_rpm("fan2_max", self._rpm_ladder[-1])
        self._caps = self._build_capabilities()

    @classmethod
    def is_available(cls, sysfs_root: Path = Path("/sys")) -> bool:
        reader = SensorReader(sysfs_root=sysfs_root)
        return (
            reader.find_hwmon_by_name({"legion_hwmon"}) is not None
            or (sysfs_root / "bus/platform/devices/legion").exists()
        )

    def _read_rpm_ladder(self) -> list[int]:
        """Parse WQA7/WQA3 per-level RPM ladder from platform device or hwmon (model_r8cn)."""
        search_dirs = [d for d in (self._platform_dir, self._hwmon_dir) if d is not None]
        for base in search_dirs:
            for name in ("fan1_level_rpm_table", "fan2_level_rpm_table"):
                raw = _read_text(base / name)
                if not raw:
                    continue
                vals: list[int] = []
                for tok in raw.replace(",", " ").split():
                    try:
                        vals.append(int(tok))
                    except ValueError:
                        continue
                if len(vals) == 10:
                    if vals[0] == 0:
                        # Firmware WMI3 level 1 itself maps to 0 RPM (e.g., LOQ 15AHP10 R8CN26WW):
                        # app levels 0..9 map directly to firmware levels 1..10, and 10 caps at level 10.
                        self._zero_rpm_is_fw_level_one = True
                        return [*vals, vals[-1]]
                    self._zero_rpm_is_fw_level_one = False
                    return [0, *vals]
                if len(vals) == 11:
                    self._zero_rpm_is_fw_level_one = False
                    return vals
        return list(DEFAULT_RPM_LADDER)

    def _read_max_rpm(self, attr: str, default: int) -> int:
        if self._hwmon_dir is None:
            return default
        val = _read_int(self._hwmon_dir / attr)
        # Filter out unvalidated 10000 RPM placeholders from older forks
        if val is not None and 2000 <= val <= 8000:
            return val
        return default

    def _has_wmi_fan_table(self) -> bool:
        if self._hwmon_dir is None:
            return False
        return all(
            (self._hwmon_dir / f"pwm1_auto_point{i}_pwm").exists()
            for i in range(1, FAN_CURVE_POINT_COUNT + 1)
        )

    def _build_capabilities(self) -> BackendCapabilities:
        has_table = self._has_wmi_fan_table()
        has_fullspeed = self._fullspeed_path.exists()
        has_powermode = self._powermode_path.exists()
        writable = True
        notes: list[str] = []

        if has_table and self._hwmon_dir is not None:
            if not os.access(self._hwmon_dir / "pwm1_auto_point1_pwm", os.W_OK):
                writable = False
                notes.append("legion_hwmon fan curve attributes are not writable (install udev rule).")
        if has_table:
            notes.append(
                "Using DSDT-validated WMI3 10-point speed-level table (0..10 via hwmon PWM 0..255) — no EC 0x5508 raw RAM access."
            )

        return BackendCapabilities(
            backend_name="LenovoLegionLinux (legion-laptop model_r8cn WMI3)",
            is_simulated=False,
            can_read_rpm=bool(self._hwmon_dir and (self._hwmon_dir / "fan1_input").exists()),
            can_set_platform_profile=has_powermode,
            available_profiles=["low-power", "balanced", "performance", "custom"] if has_powermode else [],
            can_write_wmi_fan_table=has_table,
            can_write_fan_target_rpm=False,
            fan_target_has_one_way_latch_risk=False,
            can_toggle_full_speed=has_fullspeed,
            rpm_ladder=list(self._rpm_ladder),
            writable_permissions_ok=writable,
            notes=notes,
        )

    @property
    def capabilities(self) -> BackendCapabilities:
        return self._caps

    def get_platform_profile(self) -> str:
        if self._powermode_path.exists():
            pm = _read_int(self._powermode_path)
            if pm is not None and pm in POWERMODE_TO_PLATFORM_PROFILE:
                return POWERMODE_TO_PLATFORM_PROFILE[pm]
        return "unknown"

    def set_platform_profile(self, profile: str) -> None:
        if not self._powermode_path.exists():
            raise RuntimeError("legion powermode sysfs node not found")
        if profile not in PLATFORM_PROFILE_TO_POWERMODE:
            raise ValueError(f"Unsupported profile '{profile}'")
        code = PLATFORM_PROFILE_TO_POWERMODE[profile]
        if _read_int(self._powermode_path) != code:
            _write_text(self._powermode_path, str(code))

    @staticmethod
    def _level_to_pwm(level: int) -> int:
        """Convert discrete firmware level (0..10) to standard Linux hwmon PWM (0..255)."""
        clamped = max(FAN_LEVEL_MIN, min(FAN_LEVEL_MAX, int(level)))
        return int(round(clamped * 255.0 / 10.0))

    @staticmethod
    def _pwm_to_level(pwm: int) -> int:
        """Convert hwmon PWM (0..255) back to discrete firmware level (0..10)."""
        if pwm <= 0:
            return 0
        # Handle legacy/mock drivers that store 1..10 directly vs standard 25..255
        if pwm <= 10:
            return pwm
        return max(FAN_LEVEL_MIN, min(FAN_LEVEL_MAX, int(round(pwm * 10.0 / 255.0))))

    def read_wmi_fan_table_levels(self) -> list[int] | None:
        if self._hwmon_dir is None or not self._caps.can_write_wmi_fan_table:
            return None
        levels: list[int] = []
        for idx in range(1, FAN_CURVE_POINT_COUNT + 1):
            val = _read_int(self._hwmon_dir / f"pwm1_auto_point{idx}_pwm")
            if val is None:
                return None
            fw_lvl = self._pwm_to_level(val)
            if self._zero_rpm_is_fw_level_one:
                levels.append(max(FAN_LEVEL_MIN, fw_lvl - 1))
            else:
                levels.append(fw_lvl)
        return levels

    def write_wmi_fan_table_levels(self, levels: list[int]) -> None:
        """Write 10 discrete WMI3 speed levels (0..10 -> hwmon PWM 0..255). Enforces Custom Mode & AC safety gates."""
        if self._hwmon_dir is None or not self._caps.can_write_wmi_fan_table:
            raise RuntimeError("legion_hwmon WMI3 fan curve interface is not available")
        if len(levels) != FAN_CURVE_POINT_COUNT:
            raise ValueError(f"Expected {FAN_CURVE_POINT_COUNT} fan curve levels, got {len(levels)}")
        if not self._sensors.is_ac_online():
            raise RuntimeError("Firmware requires AC power to apply Custom Mode fan tables on LOQ 15AHP10.")

        # Safety: Ensure Custom Mode (0xFF) is active before writing WMAB table
        if self._powermode_path.exists() and self.get_platform_profile() != "custom":
            self.set_platform_profile("custom")

        # Per-point hardware minimums enforced by Legion Zone v3 / LenovoLegionLinux
        # (fancurve_level_min = {1..1, 3, 5}; firmware level 0 is never valid for FAN_SPEED_UNIT_LEVEL).
        if self._zero_rpm_is_fw_level_one:
            point_min_fw_levels = [1, 1, 1, 1, 1, 1, 1, 1, 3, 5]
            for idx, raw_lvl in enumerate(levels, start=1):
                app_lvl = max(FAN_LEVEL_MIN, min(FAN_LEVEL_MAX, int(raw_lvl)))
                fw_lvl = max(point_min_fw_levels[idx - 1], min(FAN_LEVEL_MAX, app_lvl + 1))
                pwm = self._level_to_pwm(fw_lvl)
                _write_text(self._hwmon_dir / f"pwm1_auto_point{idx}_pwm", str(pwm))
            return

        point_min_levels = [0, 0, 0, 0, 0, 0, 0, 0, 3, 5]
        for idx, raw_lvl in enumerate(levels, start=1):
            lvl = max(point_min_levels[idx - 1], min(FAN_LEVEL_MAX, int(raw_lvl)))
            pwm = self._level_to_pwm(lvl)
            target_path = self._hwmon_dir / f"pwm1_auto_point{idx}_pwm"
            try:
                _write_text(target_path, str(pwm))
            except OSError:
                # Some WMI3 firmwares reject level 0 (EINVAL/EOPNOTSUPP) and require minimum level 1 (pwm 26)
                if lvl == 0:
                    _write_text(target_path, str(self._level_to_pwm(1)))
                else:
                    raise

    def set_full_speed(self, enabled: bool) -> None:
        """Toggle fan_fullspeed ONLY while in Custom mode (prevents Gen 10 EC wedge bug)."""
        if not self._fullspeed_path.exists():
            raise RuntimeError("fan_fullspeed sysfs attribute is not available")
        if enabled:
            if not self._sensors.is_ac_online():
                raise RuntimeError("Full-speed fan override requires AC power.")
            if self._powermode_path.exists() and self.get_platform_profile() != "custom":
                self.set_platform_profile("custom")
        _write_text(self._fullspeed_path, "1" if enabled else "0")

    def read_telemetry(self) -> Telemetry:
        cpu_temp, cpu_src = self._sensors.read_cpu_temp()
        gpu_temp, gpu_power, gpu_awake, gpu_src = self._sensors.read_gpu_metrics()
        cpu_power = self._sensors.read_cpu_power_w()

        fan1_rpm = 0
        fan2_rpm = 0
        if self._hwmon_dir is not None:
            fan1_rpm = _read_int(self._hwmon_dir / "fan1_input") or 0
            fan2_rpm = _read_int(self._hwmon_dir / "fan2_input") or 0

        full_speed = (_read_int(self._fullspeed_path) == 1) if self._fullspeed_path.exists() else False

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
            full_speed_active=full_speed,
            cpu_sensor_source=cpu_src,
            gpu_sensor_source=gpu_src,
        )
