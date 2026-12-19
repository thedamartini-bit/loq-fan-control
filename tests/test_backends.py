"""Tests for Mainline Kernel 7.0 WMI, legion-laptop model_r8cn, Composite backend, and safety invariants."""

from __future__ import annotations

from pathlib import Path

import pytest

from loq_fan_control.backends import (
    CompositeLenovoBackend,
    LegionLaptopBackend,
    MainlineWmiBackend,
    detect_backend,
)
from loq_fan_control.sensors import SensorReader


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")


def _build_mock_sysfs(tmp_path: Path, include_mainline: bool = True, include_legion: bool = True, ac_online: bool = True) -> Path:
    sysfs = tmp_path / "sys"

    # AC power supply
    _write(sysfs / "class/power_supply/ADP0/type", "Mains")
    _write(sysfs / "class/power_supply/ADP0/online", "1" if ac_online else "0")

    # AMD Ryzen 7 250 k10temp sensor
    _write(sysfs / "class/hwmon/hwmon0/name", "k10temp")
    _write(sysfs / "class/hwmon/hwmon0/temp1_label", "Tctl")
    _write(sysfs / "class/hwmon/hwmon0/temp1_input", "54500")

    # Suspended NVIDIA RTX 5060 PCI device (must NOT be woken!)
    _write(sysfs / "bus/pci/devices/0000:01:00.0/vendor", "0x10de")
    _write(sysfs / "bus/pci/devices/0000:01:00.0/class", "0x030000")
    _write(sysfs / "bus/pci/devices/0000:01:00.0/power/runtime_status", "suspended")

    if include_mainline:
        _write(sysfs / "class/platform-profile/platform-profile-0/name", "lenovo-wmi-gamezone")
        _write(sysfs / "class/platform-profile/platform-profile-0/choices", "low-power balanced performance custom")
        _write(sysfs / "class/platform-profile/platform-profile-0/profile", "low-power")

        _write(sysfs / "class/hwmon/hwmon1/name", "lenovo_wmi_other")
        _write(sysfs / "class/hwmon/hwmon1/fan1_input", "1700")
        _write(sysfs / "class/hwmon/hwmon1/fan2_input", "1600")
        _write(sysfs / "class/hwmon/hwmon1/fan1_min", "1600")
        _write(sysfs / "class/hwmon/hwmon1/fan1_max", "4600")
        _write(sysfs / "class/hwmon/hwmon1/fan2_max", "4600")
        _write(sysfs / "class/hwmon/hwmon1/fan1_div", "100")
        _write(sysfs / "class/hwmon/hwmon1/fan1_target", "0")
        _write(sysfs / "class/hwmon/hwmon1/fan2_target", "0")

    if include_legion:
        _write(sysfs / "class/hwmon/hwmon2/name", "legion_hwmon")
        _write(sysfs / "class/hwmon/hwmon2/fan1_input", "1700")
        _write(sysfs / "class/hwmon/hwmon2/fan2_input", "1600")
        _write(sysfs / "class/hwmon/hwmon2/fan1_max", "4600")
        _write(sysfs / "class/hwmon/hwmon2/fan2_max", "4600")
        _write(
            sysfs / "class/hwmon/hwmon2/fan1_level_rpm_table",
            "1600 1900 2200 2500 2800 3200 3600 4000 4300 4600",
        )
        for i in range(1, 11):
            _write(sysfs / "class/hwmon/hwmon2" / f"pwm1_auto_point{i}_pwm", str(i))

        _write(sysfs / "bus/platform/devices/legion/powermode", "1")
        _write(sysfs / "bus/platform/devices/legion/fan_fullspeed", "0")

    return sysfs


def test_mainline_kernel7_backend_reads_and_switches_profile(tmp_path: Path) -> None:
    sysfs = _build_mock_sysfs(tmp_path, include_mainline=True, include_legion=False)
    backend = detect_backend(simulate=False, sysfs_root=sysfs)
    assert isinstance(backend, MainlineWmiBackend)
    assert backend.capabilities.can_read_rpm is True
    assert backend.capabilities.can_write_fan_target_rpm is True

    tel = backend.read_telemetry()
    assert tel.cpu_temp_c == 54.5
    assert tel.gpu_awake is False
    assert tel.gpu_temp_c is None
    assert tel.fan1_rpm == 1700
    assert tel.hardware_profile == "low-power"

    backend.set_platform_profile("balanced")
    assert backend.get_platform_profile() == "balanced"

    # Writing fan target auto-switches to custom and quantizes to fan1_div=100
    backend.set_fan_target_rpm(2350, 2180)
    assert backend.get_platform_profile() == "custom"
    assert (sysfs / "class/hwmon/hwmon1/fan1_target").read_text().strip() == "2300"
    assert (sysfs / "class/hwmon/hwmon1/fan2_target").read_text().strip() == "2100"


def test_legion_laptop_clamps_levels_0_to_10_and_gates_custom_mode(tmp_path: Path) -> None:
    """Safety invariant: NEVER write raw RPM (>10) to WMI3 Fan_Set_Table; enforce custom mode & AC."""
    sysfs = _build_mock_sysfs(tmp_path, include_mainline=False, include_legion=True, ac_online=True)
    backend = LegionLaptopBackend(sysfs_root=sysfs)
    assert backend.capabilities.can_write_wmi_fan_table is True
    assert backend.capabilities.rpm_ladder == [0, 1600, 1900, 2200, 2500, 2800, 3200, 3600, 4000, 4300, 4600]

    # Even if caller passes dangerous raw RPM or negative values, backend strictly clamps to 0..10
    # and converts to standard hwmon PWM (0..255) for LenovoLegionLinux FAN_SPEED_UNIT_LEVEL
    backend.write_wmi_fan_table_levels([-5, 0, 1, 2, 3, 4, 5, 8, 99, 4500])
    assert backend.get_platform_profile() == "custom"
    # Verify actual sysfs PWM values are 0..255 (never raw RPM like 4500!)
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point1_pwm").read_text().strip() == "0"
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point3_pwm").read_text().strip() == "26"
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point10_pwm").read_text().strip() == "255"
    written = backend.read_wmi_fan_table_levels()
    assert written == [0, 0, 1, 2, 3, 4, 5, 8, 10, 10]

    # Full-speed toggle works and stays gated to custom mode
    backend.set_full_speed(True)
    assert (sysfs / "bus/platform/devices/legion/fan_fullspeed").read_text().strip() == "1"


def test_legion_laptop_rejects_custom_table_on_battery(tmp_path: Path) -> None:
    sysfs = _build_mock_sysfs(tmp_path, include_mainline=False, include_legion=True, ac_online=False)
    backend = LegionLaptopBackend(sysfs_root=sysfs)
    with pytest.raises(RuntimeError, match="AC power"):
        backend.write_wmi_fan_table_levels([1] * 10)


def test_composite_backend_combines_mainline_and_legion(tmp_path: Path) -> None:
    sysfs = _build_mock_sysfs(tmp_path, include_mainline=True, include_legion=True)
    backend = detect_backend(simulate=False, sysfs_root=sysfs)
    assert isinstance(backend, CompositeLenovoBackend)
    assert backend.capabilities.can_set_platform_profile is True
    assert backend.capabilities.can_write_wmi_fan_table is True
    assert backend.capabilities.can_toggle_full_speed is True

    backend.write_wmi_fan_table_levels([0, 1, 1, 2, 3, 4, 6, 7, 9, 10])
    # Mainline GameZone profile should have been switched to custom cleanly
    assert (sysfs / "class/platform-profile/platform-profile-0/profile").read_text().strip() == "custom"
    assert backend.read_wmi_fan_table_levels() == [0, 1, 1, 2, 3, 4, 6, 7, 9, 10]


def test_wake_safe_sensor_never_polls_suspended_rtx5060(tmp_path: Path) -> None:
    sysfs = _build_mock_sysfs(tmp_path, include_mainline=True, include_legion=False)
    reader = SensorReader(sysfs_root=sysfs)
    temp, power, awake, src = reader.read_gpu_metrics()
    assert awake is False
    assert temp is None
    assert power is None
    assert src == "suspended"


def test_legion_laptop_r8cn26ww_zero_rpm_level_one_mapping(tmp_path: Path) -> None:
    """Verify exact R8CN26WW WQA7 mapping where firmware level 1 (pwm 26) == 0 RPM."""
    sysfs = _build_mock_sysfs(tmp_path, include_mainline=False, include_legion=True, ac_online=True)
    # Match live R8CN26WW platform fan1_level_rpm_table (level 1..10 starting at 0 RPM)
    _write(
        sysfs / "bus/platform/devices/legion/fan1_level_rpm_table",
        "0 1100 1700 2100 2400 3000 3600 4100 4100 4500",
    )
    backend = LegionLaptopBackend(sysfs_root=sysfs)
    assert backend.capabilities.rpm_ladder == [
        0, 1100, 1700, 2100, 2400, 3000, 3600, 4100, 4100, 4500, 4500
    ]

    # App level 0 (0 RPM) -> fw level 1 (pwm 26); app level 1 (1100 RPM) -> fw level 2 (pwm 51)
    backend.write_wmi_fan_table_levels([0, 1, 2, 3, 4, 5, 6, 7, 9, 10])
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point1_pwm").read_text().strip() == "26"
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point2_pwm").read_text().strip() == "51"
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point3_pwm").read_text().strip() == "76"
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point9_pwm").read_text().strip() == "255"
    assert (sysfs / "class/hwmon/hwmon2/pwm1_auto_point10_pwm").read_text().strip() == "255"

    # Simulate kernel floor(level * 255 / 10) readback -> decodes back to app levels cleanly
    assert backend.read_wmi_fan_table_levels() == [0, 1, 2, 3, 4, 5, 6, 7, 9, 9]
