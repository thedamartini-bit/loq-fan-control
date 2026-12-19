"""Wake-safe hardware sensor readers and system probe for Lenovo LOQ 15AHP10."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .constants import WMI_GUIDS


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


@dataclass
class SystemProbe:
    """Snapshot of detected DMI, BIOS, kernel, WMI GUIDs, and driver interfaces."""

    product_name: str
    product_version: str
    bios_version: str
    kernel_release: str
    os_pretty_name: str
    wmi_guids_present: dict[str, bool]
    platform_profile_path: str | None
    platform_profile_choices: list[str]
    lenovo_wmi_other_hwmon: str | None
    legion_hwmon: str | None
    legion_platform_dir: str | None
    k10temp_hwmon: str | None
    nvidia_pci_bdf: str | None
    writable_paths: dict[str, bool]


class PowerMeter:
    """Non-blocking RAPL / hwmon CPU package power reader (Watts)."""

    def __init__(self, sysfs_root: Path = Path("/sys")) -> None:
        self._sysfs_root = sysfs_root
        self._last_energy_uj: int | None = None
        self._last_time: float | None = None
        self._energy_path = self._find_rapl_energy_path()

    def _find_rapl_energy_path(self) -> Path | None:
        candidates = [
            self._sysfs_root / "class/powercap/intel-rapl:0/energy_uj",
            self._sysfs_root / "class/powercap/intel-rapl-mmio:0/energy_uj",
        ]
        for path in candidates:
            if path.exists() and os.access(path, os.R_OK):
                return path
        return None

    def read_cpu_power_w(self) -> float | None:
        # 1. Prefer RAPL energy counter delta when readable
        if self._energy_path is not None:
            now = time.monotonic()
            energy_uj = _read_int(self._energy_path)
            if energy_uj is not None:
                if self._last_energy_uj is not None and self._last_time is not None:
                    dt = now - self._last_time
                    if dt >= 0.2:
                        delta_uj = energy_uj - self._last_energy_uj
                        if delta_uj < 0:
                            # Counter wrapped
                            max_range = _read_int(self._energy_path.parent / "max_energy_range_uj") or 0
                            if max_range > 0:
                                delta_uj += max_range
                        self._last_energy_uj = energy_uj
                        self._last_time = now
                        if delta_uj >= 0:
                            watts = (delta_uj / 1_000_000.0) / dt
                            if 0.0 <= watts <= 150.0:
                                return round(watts, 1)
                else:
                    self._last_energy_uj = energy_uj
                    self._last_time = now

        # 2. Fallback: hwmon power1_average / power1_input on amdgpu or k10temp/amd_energy
        hwmon_root = self._sysfs_root / "class/hwmon"
        if hwmon_root.exists():
            for hw in sorted(hwmon_root.glob("hwmon*")):
                name = _read_text(hw / "name")
                if name in {"k10temp", "amd_energy", "amdgpu"}:
                    for attr in ("power1_average", "power1_input"):
                        val = _read_int(hw / attr)
                        if val is not None and val > 0:
                            return round(val / 1_000_000.0, 1)
        return None


class SensorReader:
    """Reads CPU/GPU temperature, power, and AC state safely without waking a sleeping dGPU."""

    def __init__(self, sysfs_root: Path = Path("/sys")) -> None:
        self._sysfs_root = sysfs_root
        self._power_meter = PowerMeter(sysfs_root=sysfs_root)
        self._nvidia_bdf = self._find_nvidia_pci_bdf()
        self._nvidia_smi = shutil.which("nvidia-smi")

    def find_hwmon_by_name(self, target_names: set[str]) -> Path | None:
        hwmon_root = self._sysfs_root / "class/hwmon"
        if not hwmon_root.exists():
            return None
        for hw in sorted(hwmon_root.glob("hwmon*")):
            name = _read_text(hw / "name")
            if name in target_names:
                return hw
        return None

    def read_cpu_temp(self) -> tuple[float, str]:
        # Prefer AMD k10temp Tctl / Tdie (accurate on Ryzen 7 250 Hawk Point)
        hw = self.find_hwmon_by_name({"k10temp", "zenpower"})
        if hw is not None:
            for idx in range(1, 5):
                label = (_read_text(hw / f"temp{idx}_label") or "").lower()
                if "tctl" in label or "tdie" in label:
                    val = _read_int(hw / f"temp{idx}_input")
                    if val is not None and val > 0:
                        return round(val / 1000.0, 1), f"k10temp ({label})"
            val = _read_int(hw / "temp1_input")
            if val is not None and val > 0:
                return round(val / 1000.0, 1), "k10temp"

        # Fallback: legion_hwmon WMI3 CPU temp
        legion_hw = self.find_hwmon_by_name({"legion_hwmon"})
        if legion_hw is not None:
            val = _read_int(legion_hw / "temp1_input")
            if val is not None and val > 0:
                return round(val / 1000.0, 1), "legion_hwmon"

        # Fallback: ACPI thermal_zone
        tz_root = self._sysfs_root / "class/thermal"
        if tz_root.exists():
            for tz in sorted(tz_root.glob("thermal_zone*")):
                val = _read_int(tz / "temp")
                if val is not None and 10_000 < val < 120_000:
                    tz_type = _read_text(tz / "type") or tz.name
                    return round(val / 1000.0, 1), tz_type

        return 45.0, "unavailable"

    def _find_nvidia_pci_bdf(self) -> Path | None:
        pci_root = self._sysfs_root / "bus/pci/devices"
        if not pci_root.exists():
            return None
        for dev in sorted(pci_root.iterdir()):
            vendor = (_read_text(dev / "vendor") or "").lower()
            dev_class = (_read_text(dev / "class") or "").lower()
            # 0x10de = NVIDIA, 0x0300/0x0302 = VGA / 3D Controller
            if vendor == "0x10de" and (dev_class.startswith("0x0300") or dev_class.startswith("0x0302")):
                return dev
        return None

    def is_dgpu_awake(self) -> bool:
        if self._nvidia_bdf is None:
            return False
        status = _read_text(self._nvidia_bdf / "power/runtime_status")
        if status is None:
            return True
        return status == "active"

    def read_gpu_metrics(self) -> tuple[float | None, float | None, bool, str]:
        """Return (gpu_temp_c, gpu_power_w, gpu_awake, source). Never wakes a suspended dGPU."""
        awake = self.is_dgpu_awake()
        if not awake:
            return None, None, False, "suspended"

        # Query nvidia-smi only when PCI device is confirmed active
        if self._nvidia_smi:
            try:
                proc = subprocess.run(
                    [
                        self._nvidia_smi,
                        "--query-gpu=temperature.gpu,power.draw",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
                    temp_c = float(parts[0]) if parts[0] not in {"", "[N/A]", "N/A"} else None
                    power_w = (
                        float(parts[1])
                        if len(parts) > 1 and parts[1] not in {"", "[N/A]", "N/A"}
                        else None
                    )
                    return temp_c, power_w, True, "nvidia-smi"
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

        # Fallback to legion_hwmon WMI3 GPU temp (temp2_input)
        legion_hw = self.find_hwmon_by_name({"legion_hwmon"})
        if legion_hw is not None:
            val = _read_int(legion_hw / "temp2_input")
            if val is not None and val > 0:
                return round(val / 1000.0, 1), None, True, "legion_hwmon"

        return None, None, True, "unavailable"

    def read_cpu_power_w(self) -> float | None:
        return self._power_meter.read_cpu_power_w()

    def is_ac_online(self) -> bool:
        ps_root = self._sysfs_root / "class/power_supply"
        if not ps_root.exists():
            return True
        for ps in sorted(ps_root.iterdir()):
            ps_type = _read_text(ps / "type")
            if ps_type == "Mains":
                online = _read_int(ps / "online")
                if online is not None:
                    return online == 1
        return True


def probe_system(sysfs_root: Path = Path("/sys")) -> SystemProbe:
    """Inspect DMI, BIOS, WMI GUIDs, and sysfs fan interfaces on the host."""
    dmi_root = sysfs_root / "class/dmi/id"
    product_name = _read_text(dmi_root / "product_name") or "Unknown"
    product_version = _read_text(dmi_root / "product_version") or "Unknown"
    bios_version = _read_text(dmi_root / "bios_version") or "Unknown"

    os_pretty = platform.platform()
    os_release = Path("/etc/os-release")
    if os_release.exists():
        for line in (_read_text(os_release) or "").splitlines():
            if line.startswith("PRETTY_NAME="):
                os_pretty = line.split("=", 1)[1].strip().strip('"')
                break

    wmi_root = sysfs_root / "bus/wmi/devices"
    existing_wmi = {p.name.upper() for p in wmi_root.iterdir()} if wmi_root.exists() else set()
    wmi_present: dict[str, bool] = {}
    for label, guid in WMI_GUIDS.items():
        guid_u = guid.upper()
        wmi_present[label] = any(entry.startswith(guid_u) for entry in existing_wmi)

    # Platform profile discovery (new class API on kernel 6.14+/7.0 + legacy ACPI path)
    pp_path: Path | None = None
    pp_choices: list[str] = []
    pp_class_root = sysfs_root / "class/platform-profile"
    if pp_class_root.exists():
        for candidate in sorted(pp_class_root.glob("platform-profile-*")):
            name = (_read_text(candidate / "name") or "").lower()
            if "lenovo" in name or "legion" in name or pp_path is None:
                if (candidate / "profile").exists():
                    pp_path = candidate / "profile"
                    pp_choices = (_read_text(candidate / "choices") or "").split()
                    if "lenovo" in name or "legion" in name:
                        break
    if pp_path is None:
        legacy_pp = sysfs_root / "firmware/acpi/platform_profile"
        if legacy_pp.exists():
            pp_path = legacy_pp
            pp_choices = (_read_text(sysfs_root / "firmware/acpi/platform_profile_choices") or "").split()

    reader = SensorReader(sysfs_root=sysfs_root)
    other_hw = reader.find_hwmon_by_name({"lenovo_wmi_other"})
    legion_hw = reader.find_hwmon_by_name({"legion_hwmon"})
    k10_hw = reader.find_hwmon_by_name({"k10temp", "zenpower"})
    legion_plat = sysfs_root / "bus/platform/devices/legion"
    legion_plat_str = str(legion_plat) if legion_plat.exists() else None

    writable: dict[str, bool] = {}
    if pp_path is not None:
        writable[str(pp_path)] = os.access(pp_path, os.W_OK)
    if other_hw is not None:
        for attr in ("fan1_target", "fan2_target"):
            p = other_hw / attr
            if p.exists():
                writable[str(p)] = os.access(p, os.W_OK)
    if legion_hw is not None:
        p = legion_hw / "pwm1_auto_point1_pwm"
        if p.exists():
            writable[str(p)] = os.access(p, os.W_OK)
    if legion_plat.exists():
        for attr in ("powermode", "fan_fullspeed"):
            p = legion_plat / attr
            if p.exists():
                writable[str(p)] = os.access(p, os.W_OK)

    return SystemProbe(
        product_name=product_name,
        product_version=product_version,
        bios_version=bios_version,
        kernel_release=platform.release(),
        os_pretty_name=os_pretty,
        wmi_guids_present=wmi_present,
        platform_profile_path=str(pp_path) if pp_path else None,
        platform_profile_choices=pp_choices,
        lenovo_wmi_other_hwmon=str(other_hw) if other_hw else None,
        legion_hwmon=str(legion_hw) if legion_hw else None,
        legion_platform_dir=legion_plat_str,
        k10temp_hwmon=str(k10_hw) if k10_hw else None,
        nvidia_pci_bdf=reader._nvidia_bdf.name if reader._nvidia_bdf else None,
        writable_paths=writable,
    )


def probe_to_dict(probe: SystemProbe) -> dict[str, Any]:
    return {
        "product_name": probe.product_name,
        "product_version": probe.product_version,
        "bios_version": probe.bios_version,
        "kernel_release": probe.kernel_release,
        "os_pretty_name": probe.os_pretty_name,
        "wmi_guids_present": probe.wmi_guids_present,
        "platform_profile_path": probe.platform_profile_path,
        "platform_profile_choices": probe.platform_profile_choices,
        "lenovo_wmi_other_hwmon": probe.lenovo_wmi_other_hwmon,
        "legion_hwmon": probe.legion_hwmon,
        "legion_platform_dir": probe.legion_platform_dir,
        "k10temp_hwmon": probe.k10temp_hwmon,
        "nvidia_pci_bdf": probe.nvidia_pci_bdf,
        "writable_paths": probe.writable_paths,
    }
