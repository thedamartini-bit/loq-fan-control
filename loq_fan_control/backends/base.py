"""Abstract hardware backend interface and capability flags."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..constants import DEFAULT_RPM_LADDER
from ..models import Telemetry


@dataclass
class BackendCapabilities:
    """Describes what fan/thermal controls the active backend can safely perform."""

    backend_name: str
    is_simulated: bool = False
    can_read_rpm: bool = False
    can_set_platform_profile: bool = False
    available_profiles: list[str] = field(default_factory=list)
    can_write_wmi_fan_table: bool = False  # 10-point WMAB level table (0..10)
    can_write_fan_target_rpm: bool = False  # Mainline lenovo_wmi_other fanX_target
    fan_target_has_one_way_latch_risk: bool = True
    can_toggle_full_speed: bool = False
    rpm_ladder: list[int] = field(default_factory=lambda: list(DEFAULT_RPM_LADDER))
    writable_permissions_ok: bool = True
    notes: list[str] = field(default_factory=list)


class FanBackend(ABC):
    """Abstract interface for Lenovo LOQ / Legion fan hardware control."""

    @property
    @abstractmethod
    def capabilities(self) -> BackendCapabilities:
        """Return detected capabilities for this backend."""

    @abstractmethod
    def read_telemetry(self) -> Telemetry:
        """Read current temperatures, power, fan speeds, AC status, and active profile."""

    @abstractmethod
    def set_platform_profile(self, profile: str) -> None:
        """Set hardware thermal profile (low-power | balanced | performance | custom)."""

    @abstractmethod
    def get_platform_profile(self) -> str:
        """Get current hardware thermal profile name."""

    def read_wmi_fan_table_levels(self) -> list[int] | None:
        """Read 10-point WMI3 fan speed levels (0..10), if supported."""
        return None

    def write_wmi_fan_table_levels(self, levels: list[int]) -> None:
        """Write 10-point WMI3 fan speed levels (strictly clamped 0..10). Must be in custom mode."""
        raise NotImplementedError("WMI3 10-point fan table is not supported by this backend")

    def set_fan_target_rpm(self, fan1_rpm: int, fan2_rpm: int) -> None:
        """Set target RPM via mainline lenovo_wmi_other fanX_target (0 = auto on paper)."""
        raise NotImplementedError("Direct fanX_target RPM control is not supported by this backend")

    def set_full_speed(self, enabled: bool) -> None:
        """Toggle full-speed fan override (strictly gated to custom mode)."""
        raise NotImplementedError("Full-speed fan override is not supported by this backend")
