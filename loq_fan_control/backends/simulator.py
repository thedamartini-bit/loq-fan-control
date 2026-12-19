"""Realistic thermal & acoustic physics simulator for Lenovo LOQ 15AHP10 (Ryzen 7 250 + RTX 5060)."""

from __future__ import annotations

import math
import time

from ..constants import DEFAULT_RPM_LADDER, FAN_CURVE_POINT_COUNT, FAN_LEVEL_MAX, FAN_LEVEL_MIN
from ..models import Telemetry
from .base import BackendCapabilities, FanBackend


class SimulatedBackend(FanBackend):
    """Simulates a Lenovo LOQ 15AHP10 (83JG / R8CN) with realistic thermal inertia."""

    WORKLOADS = {
        "idle": (8.0, 0.0, False),           # Desktop idle, RTX 5060 suspended
        "browsing": (16.0, 0.0, False),      # Web browsing with occasional boost spikes
        "compile_tdp": (34.0, 0.0, False),   # Sustained CPU load exceeding 28W TDP
        "gaming": (38.0, 88.0, True),        # Sustained gaming: CPU 38W + RTX 5060 88W
        "stress": (48.0, 100.0, True),       # Full thermal stress test (48W CPU + 100W GPU)
    }

    def __init__(self, initial_workload: str = "idle") -> None:
        self._profile = "low-power"
        self._table = [0, 1, 1, 2, 3, 4, 6, 7, 9, 10]
        self._full_speed = False
        self._target_fan1_rpm: int | None = None
        self._target_fan2_rpm: int | None = None
        self._ac_online = True

        # Thermal & mechanical state
        self._ambient_c = 24.0
        self._cpu_temp = 44.0
        self._gpu_temp = 38.0
        self._fan1_rpm = 0.0
        self._fan2_rpm = 0.0
        self._workload = initial_workload if initial_workload in self.WORKLOADS else "idle"
        self._last_tick = time.monotonic()

        self._caps = BackendCapabilities(
            backend_name="LOQ 15AHP10 Hardware Simulator (--simulate)",
            is_simulated=True,
            can_read_rpm=True,
            can_set_platform_profile=True,
            available_profiles=["low-power", "balanced", "performance", "custom"],
            can_write_wmi_fan_table=True,
            can_write_fan_target_rpm=True,
            fan_target_has_one_way_latch_risk=True,
            can_toggle_full_speed=True,
            rpm_ladder=list(DEFAULT_RPM_LADDER),
            writable_permissions_ok=True,
            notes=[
                "Simulation mode active: modeling AMD Ryzen 7 250 (28W TDP / 100°C TjMax) + RTX 5060 (100W TGP)."
            ],
        )

    @property
    def capabilities(self) -> BackendCapabilities:
        return self._caps

    def set_workload(self, workload: str) -> None:
        if workload in self.WORKLOADS:
            self._workload = workload

    def set_ac_online(self, online: bool) -> None:
        self._ac_online = online

    def get_platform_profile(self) -> str:
        return self._profile

    def set_platform_profile(self, profile: str) -> None:
        if profile not in self._caps.available_profiles:
            raise ValueError(f"Unsupported simulated profile: {profile}")
        self._profile = profile
        if profile != "custom":
            self._full_speed = False
            self._target_fan1_rpm = None
            self._target_fan2_rpm = None

    def read_wmi_fan_table_levels(self) -> list[int]:
        return list(self._table)

    def write_wmi_fan_table_levels(self, levels: list[int]) -> None:
        if len(levels) != FAN_CURVE_POINT_COUNT:
            raise ValueError("Expected 10 fan table levels")
        if not self._ac_online:
            raise RuntimeError("Custom fan tables require AC power")
        if self._profile != "custom":
            self._profile = "custom"
        self._table = [max(FAN_LEVEL_MIN, min(FAN_LEVEL_MAX, int(x))) for x in levels]

    def set_fan_target_rpm(self, fan1_rpm: int, fan2_rpm: int) -> None:
        if self._profile != "custom":
            self._profile = "custom"
        self._target_fan1_rpm = max(0, min(4600, int(fan1_rpm)))
        self._target_fan2_rpm = max(0, min(4600, int(fan2_rpm)))

    def set_full_speed(self, enabled: bool) -> None:
        if enabled and self._profile != "custom":
            self._profile = "custom"
        self._full_speed = bool(enabled)

    def _step_physics(self) -> tuple[float, float | None, bool]:
        now = time.monotonic()
        dt = max(0.05, min(3.0, now - self._last_tick))
        self._last_tick = now

        base_cpu_w, base_gpu_w, gpu_awake = self.WORKLOADS[self._workload]
        # Add mild realistic oscillation / brief browsing spike
        osc = math.sin(now * 0.7) * 2.5
        if self._workload == "browsing" and int(now) % 13 in (0, 1):
            cpu_w = base_cpu_w + 14.0  # 2-second burst spike to test spike filter
        else:
            cpu_w = max(4.0, base_cpu_w + osc)
        gpu_w = max(0.0, base_gpu_w + osc * 1.2) if gpu_awake else 0.0

        # Determine desired RPM from current mode/table/target
        if self._full_speed:
            desired_f1, desired_f2 = 4600.0, 4600.0
        elif self._profile == "custom" and self._target_fan1_rpm is not None:
            desired_f1 = float(self._target_fan1_rpm)
            desired_f2 = float(self._target_fan2_rpm if self._target_fan2_rpm is not None else self._target_fan1_rpm)
        elif self._profile == "custom":
            # Map effective temp to 10 fixed EC breakpoints (45..90 °C)
            idx = max(0, min(9, int((max(self._cpu_temp, self._gpu_temp if gpu_awake else 0.0) - 45.0) / 5.0)))
            lvl = self._table[idx]
            desired_f1 = float(DEFAULT_RPM_LADDER[lvl])
            desired_f2 = float(DEFAULT_RPM_LADDER[lvl])
        elif self._profile == "low-power":
            desired_f1 = 0.0 if self._cpu_temp < 58.0 else min(3400.0, 1600.0 + (self._cpu_temp - 58.0) * 65.0)
            desired_f2 = desired_f1 * 0.9
        elif self._profile == "performance":
            desired_f1 = min(4600.0, max(2200.0, 1800.0 + (self._cpu_temp - 45.0) * 65.0))
            desired_f2 = desired_f1
        else:  # balanced
            desired_f1 = 0.0 if self._cpu_temp < 50.0 else min(4200.0, 1700.0 + (self._cpu_temp - 50.0) * 60.0)
            desired_f2 = desired_f1

        # Fan mechanical inertia
        tau_fan = 1.4
        alpha_f = 1.0 - math.exp(-dt / tau_fan)
        self._fan1_rpm += (desired_f1 - self._fan1_rpm) * alpha_f
        self._fan2_rpm += (desired_f2 - self._fan2_rpm) * alpha_f

        # First-order thermal model with cooling proportional to fan airflow
        cooling_cpu = 0.25 + (self._fan1_rpm / 4600.0) * 0.72
        eq_cpu = self._ambient_c + (cpu_w * 1.42) / cooling_cpu
        self._cpu_temp += (eq_cpu - self._cpu_temp) * (1.0 - math.exp(-dt / 4.5))
        self._cpu_temp = max(self._ambient_c, min(99.5, self._cpu_temp))

        if gpu_awake:
            cooling_gpu = 0.30 + (self._fan2_rpm / 4600.0) * 1.15
            eq_gpu = self._ambient_c + (gpu_w * 0.78) / cooling_gpu
            self._gpu_temp += (eq_gpu - self._gpu_temp) * (1.0 - math.exp(-dt / 5.0))
            self._gpu_temp = max(self._ambient_c, min(89.0, self._gpu_temp))
        else:
            self._gpu_temp += (self._ambient_c + 10.0 - self._gpu_temp) * (1.0 - math.exp(-dt / 8.0))

        return round(cpu_w, 1), (round(gpu_w, 1) if gpu_awake else None), gpu_awake

    def read_telemetry(self) -> Telemetry:
        cpu_w, gpu_w, gpu_awake = self._step_physics()
        return Telemetry(
            timestamp=time.monotonic(),
            cpu_temp_c=round(self._cpu_temp, 1),
            gpu_temp_c=round(self._gpu_temp, 1) if gpu_awake else None,
            gpu_awake=gpu_awake,
            cpu_power_w=cpu_w,
            gpu_power_w=gpu_w,
            fan1_rpm=int(round(self._fan1_rpm)),
            fan2_rpm=int(round(self._fan2_rpm)),
            fan1_max_rpm=4600,
            fan2_max_rpm=4600,
            ac_online=self._ac_online,
            hardware_profile=self._profile,
            full_speed_active=self._full_speed,
            cpu_sensor_source="sim-ryzen7-250",
            gpu_sensor_source="sim-rtx5060" if gpu_awake else "suspended",
        )
