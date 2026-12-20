"""Native Linux Mint Cinnamon system tray applet via AyatanaAppIndicator3."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

from ..models import FanMode  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator3
except (ValueError, ImportError):
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3  # type: ignore[no-redef]
    except (ValueError, ImportError):
        AppIndicator3 = None  # type: ignore[assignment]

ICON_DIR = Path(__file__).parent / "icons"
TRAY_ICON_NAME = "loq-fan-control-tray"


class SystemTrayController:
    """Manages the Linux Mint Cinnamon panel indicator and quick mode-switch menu."""

    def __init__(
        self,
        on_toggle_window: Callable[[], None],
        on_select_mode: Callable[[FanMode], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_toggle_window = on_toggle_window
        self._on_select_mode = on_select_mode
        self._on_quit = on_quit
        self._indicator = None
        self._status_item: Gtk.MenuItem | None = None
        self._cpu_item: Gtk.MenuItem | None = None
        self._gpu_item: Gtk.MenuItem | None = None
        self._mode_items: dict[FanMode, Gtk.RadioMenuItem] = {}
        self._updating = False

        if AppIndicator3 is None:
            return

        self._indicator = AppIndicator3.Indicator.new(
            "loq-fan-control",
            TRAY_ICON_NAME,
            AppIndicator3.IndicatorCategory.HARDWARE,
        )
        if ICON_DIR.exists():
            self._indicator.set_icon_theme_path(str(ICON_DIR))
        self._indicator.set_icon_full(TRAY_ICON_NAME, "LOQ Fan Control")
        self._indicator.set_title("LOQ Fan Control")
        self._indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
        self._indicator.set_label("LOQ Quiet", "99°C · 4600/4600 RPM")
        self._updating = True
        try:
            self._indicator.set_menu(self._build_menu())
        finally:
            self._updating = False

    @property
    def available(self) -> bool:
        return self._indicator is not None

    def _build_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()

        self._status_item = Gtk.MenuItem(label="LOQ 15AHP10  ·  Initializing…")
        self._status_item.set_sensitive(False)
        menu.append(self._status_item)

        self._cpu_item = Gtk.MenuItem(label="CPU --°C  ·  CPU Fan -- RPM")
        self._cpu_item.set_sensitive(False)
        menu.append(self._cpu_item)

        self._gpu_item = Gtk.MenuItem(label="GPU --°C  ·  GPU Fan -- RPM")
        self._gpu_item.set_sensitive(False)
        menu.append(self._gpu_item)

        menu.append(Gtk.SeparatorMenuItem())

        show_item = Gtk.MenuItem(label="Open LOQ Fan Control")
        show_item.connect("activate", lambda *_: self._on_toggle_window())
        menu.append(show_item)
        menu.append(Gtk.SeparatorMenuItem())

        group: list[Gtk.RadioMenuItem] = []
        for mode in FanMode:
            item = Gtk.RadioMenuItem.new_with_label(group, mode.label)
            group = item.get_group()
            item.connect("toggled", self._on_mode_toggled, mode)
            menu.append(item)
            self._mode_items[mode] = item

        menu.append(Gtk.SeparatorMenuItem())
        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda *_: self._on_quit())
        menu.append(quit_item)

        menu.show_all()
        return menu

    def _on_mode_toggled(self, item: Gtk.RadioMenuItem, mode: FanMode) -> None:
        if self._updating or not item.get_active():
            return
        self._on_select_mode(mode)

    def update(
        self,
        mode: FanMode,
        cpu_temp_c: float,
        fan1_rpm: int,
        acoustic_state: str,
        fan2_rpm: int = 0,
        gpu_temp_c: float | None = None,
        gpu_awake: bool = False,
    ) -> None:
        if self._indicator is None:
            return
        self._updating = True
        try:
            self._indicator.set_label(
                f" {cpu_temp_c:.0f}°C · {fan1_rpm}/{fan2_rpm} RPM",
                "99°C · 4600/4600 RPM",
            )
            if self._status_item is not None:
                self._status_item.set_label(f"{mode.label}  ·  {acoustic_state}")
            if self._cpu_item is not None:
                self._cpu_item.set_label(f"CPU {cpu_temp_c:.0f}°C  ·  CPU Fan {fan1_rpm} RPM")
            if self._gpu_item is not None:
                gpu_temp_str = f"{gpu_temp_c:.0f}°C" if (gpu_awake and gpu_temp_c is not None) else "Sleeping"
                self._gpu_item.set_label(f"GPU {gpu_temp_str}  ·  GPU Fan {fan2_rpm} RPM")
            if mode in self._mode_items:
                self._mode_items[mode].set_active(True)
        finally:
            self._updating = False
