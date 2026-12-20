"""Native Linux Mint GTK3 desktop application window for Lenovo LOQ 15AHP10 Fan Control."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .. import __app_name__, __version__  # noqa: E402
from ..backends import SimulatedBackend, detect_backend  # noqa: E402
from ..config import (  # noqa: E402
    DEFAULT_CONFIG_FILE,
    get_active_curve_points,
    get_all_presets,
    load_config,
    save_config,
)
from ..constants import CPU_NOMINAL_TDP_W, GPU_MAX_TGP_W, MODE_LED_COLORS  # noqa: E402
from ..controller import FanController  # noqa: E402
from ..models import CurvePoint, FanMode, FanPreset, MainlineControlStrategy  # noqa: E402
from ..sensors import probe_system  # noqa: E402
from .curve_canvas import FanCurveCanvas  # noqa: E402
from .tray import SystemTrayController  # noqa: E402


def _notify_daemon_reload() -> None:
    """Signal a running loq-fan-daemon (if any) via SIGUSR1 to pick up saved config."""
    try:
        subprocess.run(
            ["pkill", "-USR1", "-f", "loq-fan-daemon"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        pass


class LoqFanAppWindow(Gtk.Window):
    """Main GTK3 window tailored for Linux Mint Cinnamon & Lenovo LOQ 15AHP10."""

    def __init__(
        self,
        simulate: bool = False,
        start_hidden: bool = False,
        config_path: Path | None = None,
    ) -> None:
        super().__init__(title=__app_name__)
        self._simulate = simulate
        self._config_path = config_path or DEFAULT_CONFIG_FILE
        self._backend = detect_backend(simulate=simulate)
        self._config = load_config(self._config_path)
        self._controller = FanController(backend=self._backend, config=self._config)
        self._updating_ui = False
        self._timer_id: int | None = None

        self.set_default_size(860, 700)
        self.set_border_width(0)
        self.set_position(Gtk.WindowPosition.CENTER)

        app_icon = Path(__file__).parent / "icons/loq-fan-control.svg"
        if app_icon.exists():
            try:
                self.set_icon_from_file(str(app_icon))
            except Exception:  # noqa: BLE001
                self.set_icon_name("loq-fan-control")
        else:
            self.set_icon_name("loq-fan-control")

        self._load_css()
        self._build_header()
        self._build_body()

        self._tray = SystemTrayController(
            on_toggle_window=self._toggle_window_visibility,
            on_select_mode=self._select_mode_from_ui,
            on_quit=self._quit_app,
        )

        self.connect("delete-event", self._on_delete_event)
        self._sync_controls_from_config()
        self._controller.apply_immediate()
        self._poll_tick()

        interval_ms = int(self._config.poll_interval_sec * 1000)
        self._timer_id = GLib.timeout_add(interval_ms, self._poll_tick)

        if not start_hidden:
            self.show_all()
            self._update_visibility_states()

    def _load_css(self) -> None:
        css_path = Path(__file__).parent / "style.css"
        if css_path.exists():
            provider = Gtk.CssProvider()
            provider.load_from_path(str(css_path))
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(),
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def _build_header(self) -> None:
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_title(__app_name__)
        subtitle = "Lenovo LOQ 15AHP10 · Simulator Mode" if self._simulate else "Lenovo LOQ 15AHP10 (83JG) · Dynamic Fan Control"
        header.set_subtitle(subtitle)

        self._power_badge = Gtk.Label(label="AC Power")
        self._power_badge.set_valign(Gtk.Align.CENTER)
        self._power_badge.get_style_context().add_class("badge-pill")
        self._power_badge.get_style_context().add_class("badge-ac")
        header.pack_end(self._power_badge)

        if self._simulate:
            sim_badge = Gtk.Label(label="SIM")
            sim_badge.set_valign(Gtk.Align.CENTER)
            sim_badge.get_style_context().add_class("badge-pill")
            sim_badge.get_style_context().add_class("badge-sim")
            header.pack_end(sim_badge)

        self.set_titlebar(header)

    def _build_metric_card(self, title: str) -> tuple[Gtk.Box, Gtk.Label, Gtk.Label, Gtk.ProgressBar]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.get_style_context().add_class("metric-card")
        box.set_hexpand(True)

        lbl_title = Gtk.Label(label=title)
        lbl_title.set_xalign(0.0)
        lbl_title.get_style_context().add_class("metric-title")

        lbl_val = Gtk.Label(label="--")
        lbl_val.set_xalign(0.0)
        lbl_val.get_style_context().add_class("metric-value")

        lbl_sub = Gtk.Label(label="Waiting…")
        lbl_sub.set_xalign(0.0)
        lbl_sub.get_style_context().add_class("metric-sub")

        bar = Gtk.ProgressBar()
        bar.set_fraction(0.0)

        box.pack_start(lbl_title, False, False, 0)
        box.pack_start(lbl_val, False, False, 0)
        box.pack_start(lbl_sub, False, False, 0)
        box.pack_start(bar, False, False, 2)
        return box, lbl_val, lbl_sub, bar

    def _build_body(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_top(14)
        root.set_margin_bottom(14)
        root.set_margin_start(16)
        root.set_margin_end(16)
        self.add(root)

        # 1. Live Telemetry Cards Row
        metrics_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        metrics_row.set_homogeneous(True)
        cpu_card, self._lbl_cpu_val, self._lbl_cpu_sub, self._bar_cpu = self._build_metric_card(
            "CPU · RYZEN 7 250"
        )
        gpu_card, self._lbl_gpu_val, self._lbl_gpu_sub, self._bar_gpu = self._build_metric_card(
            "GPU · RTX 5060 (100W)"
        )
        f1_card, self._lbl_f1_val, self._lbl_f1_sub, self._bar_f1 = self._build_metric_card(
            "CPU FAN (FAN 1)"
        )
        f2_card, self._lbl_f2_val, self._lbl_f2_sub, self._bar_f2 = self._build_metric_card(
            "GPU FAN (FAN 2)"
        )
        for card in (cpu_card, gpu_card, f1_card, f2_card):
            metrics_row.pack_start(card, True, True, 0)
        root.pack_start(metrics_row, False, False, 0)

        # 2. Mode Selector Row
        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._mode_buttons: dict[FanMode, Gtk.RadioButton] = {}
        first_btn: Gtk.RadioButton | None = None
        for mode in FanMode:
            btn = Gtk.RadioButton.new_with_label_from_widget(first_btn, mode.label)
            btn.set_mode(False)  # Draw as sleek toggle button
            btn.get_style_context().add_class("mode-btn")
            dot_color = MODE_LED_COLORS.get(mode.value, "#cccccc")
            btn.set_tooltip_text(f"Switch to {mode.label} (LED: {dot_color})")
            if first_btn is None:
                first_btn = btn
            btn.connect("toggled", self._on_mode_btn_toggled, mode)
            mode_row.pack_start(btn, True, True, 0)
            self._mode_buttons[mode] = btn

        self._btn_fullspeed = Gtk.ToggleButton(label="Max Cooling")
        self._btn_fullspeed.get_style_context().add_class("mode-btn")
        self._btn_fullspeed.set_tooltip_text("Full-speed fan override (Custom mode on AC, requires legion-laptop)")
        self._btn_fullspeed.connect("toggled", self._on_fullspeed_toggled)
        mode_row.pack_start(self._btn_fullspeed, False, False, 0)
        root.pack_start(mode_row, False, False, 0)

        # 3. Acoustic Status Banner
        self._banner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._banner_box.get_style_context().add_class("status-banner")
        self._lbl_banner = Gtk.Label(label="Dynamic Quiet Engine initializing…")
        self._lbl_banner.set_xalign(0.0)
        self._lbl_banner.set_line_wrap(True)
        self._banner_box.pack_start(self._lbl_banner, True, True, 0)
        root.pack_start(self._banner_box, False, False, 0)

        # 4. Main Stack & Switcher
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(150)

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self._stack)
        switcher.set_halign(Gtk.Align.CENTER)
        root.pack_start(switcher, False, False, 0)

        self._stack.add_titled(self._build_curve_tab(), "curve", "Fan Curve & Presets")
        self._stack.add_titled(self._build_quiet_tab(), "quiet", "Quiet Mode Tuning")
        self._stack.add_titled(self._build_diagnostics_tab(), "diag", "System & Safety")
        root.pack_start(self._stack, True, True, 0)

    def _build_curve_tab(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_margin_top(6)

        # Preset toolbar
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.pack_start(Gtk.Label(label="Preset:"), False, False, 0)

        self._preset_combo = Gtk.ComboBoxText()
        self._preset_combo.set_hexpand(True)
        self._preset_combo.connect("changed", self._on_preset_changed)
        toolbar.pack_start(self._preset_combo, True, True, 0)

        btn_save_preset = Gtk.Button(label="Save As…")
        btn_save_preset.connect("clicked", self._on_save_preset_clicked)
        toolbar.pack_start(btn_save_preset, False, False, 0)

        btn_reset = Gtk.Button(label="Reset")
        btn_reset.connect("clicked", self._on_reset_preset_clicked)
        toolbar.pack_start(btn_reset, False, False, 0)

        btn_apply = Gtk.Button(label="Apply Now")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self._on_apply_curve_clicked)
        toolbar.pack_start(btn_apply, False, False, 0)
        page.pack_start(toolbar, False, False, 0)

        self._lbl_preset_desc = Gtk.Label(label="")
        self._lbl_preset_desc.set_xalign(0.0)
        self._lbl_preset_desc.set_line_wrap(True)
        self._lbl_preset_desc.get_style_context().add_class("metric-sub")
        page.pack_start(self._lbl_preset_desc, False, False, 0)

        # Interactive Cairo Curve Canvas inside a sleek frame
        frame = Gtk.Frame()
        frame.set_shadow_type(Gtk.ShadowType.NONE)
        frame.get_style_context().add_class("curve-frame")
        self._curve_canvas = FanCurveCanvas(
            points=get_active_curve_points(self._config),
            rpm_ladder=self._config.rpm_ladder,
            on_change=self._on_curve_edited,
        )
        frame.add(self._curve_canvas)
        page.pack_start(frame, True, True, 0)

        # Optional Simulator Workload Bar when running with --simulate
        if self._simulate and isinstance(self._backend, SimulatedBackend):
            sim_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            sim_bar.pack_start(Gtk.Label(label="Simulate Workload:"), False, False, 0)
            for key, label in [
                ("idle", "Idle"),
                ("browsing", "Web + Spikes"),
                ("compile_tdp", "CPU >28W TDP"),
                ("gaming", "Gaming 100W GPU"),
                ("stress", "Thermal Stress"),
            ]:
                b = Gtk.Button(label=label)
                b.connect("clicked", self._on_sim_workload_clicked, key)
                sim_bar.pack_start(b, True, True, 0)
            page.pack_start(sim_bar, False, False, 0)

        return page

    def _build_quiet_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_margin_top(8)
        page.set_margin_bottom(8)
        page.set_margin_start(4)
        page.set_margin_end(8)
        scroll.add(page)

        # Section 1: Acoustic Quiet Tuning
        sec1_title = Gtk.Label(label="Acoustic-First Dynamic Quiet Engine (Ryzen 7 250 + RTX 5060)")
        sec1_title.set_xalign(0.0)
        sec1_title.get_style_context().add_class("section-heading")
        page.pack_start(sec1_title, False, False, 0)

        grid = Gtk.Grid(column_spacing=16, row_spacing=10)
        page.pack_start(grid, False, False, 0)

        # Zero RPM toggle
        self._sw_zero_rpm = Gtk.Switch()
        self._sw_zero_rpm.set_halign(Gtk.Align.END)
        self._sw_zero_rpm.connect("notify::active", self._on_acoustic_setting_changed)
        lbl_z = Gtk.Label(label="Allow 0 RPM fan-stop when cool (turn off for steady whisper floor)")
        lbl_z.set_xalign(0.0)
        lbl_z.set_hexpand(True)
        grid.attach(lbl_z, 0, 0, 1, 1)
        grid.attach(self._sw_zero_rpm, 1, 0, 1, 1)

        # TDP anticipation toggle
        self._sw_tdp_lead = Gtk.Switch()
        self._sw_tdp_lead.set_halign(Gtk.Align.END)
        self._sw_tdp_lead.connect("notify::active", self._on_acoustic_setting_changed)
        lbl_t = Gtk.Label(
            label="TDP / TGP Anticipation (gradually pre-ramp fans as sustained load approaches 28 W CPU / 100 W GPU)"
        )
        lbl_t.set_xalign(0.0)
        lbl_t.set_line_wrap(True)
        grid.attach(lbl_t, 0, 1, 1, 1)
        grid.attach(self._sw_tdp_lead, 1, 1, 1, 1)

        # Hysteresis slider
        lbl_h = Gtk.Label(label="Cool-Down Hysteresis (°C drop before stepping fan down)")
        lbl_h.set_xalign(0.0)
        self._scale_hyst = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 2.0, 10.0, 0.5)
        self._scale_hyst.set_size_request(210, -1)
        self._scale_hyst.connect("value-changed", self._on_acoustic_setting_changed)
        grid.attach(lbl_h, 0, 2, 1, 1)
        grid.attach(self._scale_hyst, 1, 2, 1, 1)

        # Dwell slider
        lbl_d = Gtk.Label(label="Minimum Cool-Down Dwell (seconds held steady to eliminate hunting)")
        lbl_d.set_xalign(0.0)
        self._scale_dwell = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 3.0, 20.0, 1.0)
        self._scale_dwell.set_size_request(210, -1)
        self._scale_dwell.connect("value-changed", self._on_acoustic_setting_changed)
        grid.attach(lbl_d, 0, 3, 1, 1)
        grid.attach(self._scale_dwell, 1, 3, 1, 1)

        # CPU emergency threshold
        lbl_ce = Gtk.Label(label="CPU Thermal Safety Guard (°C — TjMax is 100 °C)")
        lbl_ce.set_xalign(0.0)
        self._scale_cpu_guard = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 86.0, 95.0, 1.0)
        self._scale_cpu_guard.set_size_request(210, -1)
        self._scale_cpu_guard.connect("value-changed", self._on_acoustic_setting_changed)
        grid.attach(lbl_ce, 0, 4, 1, 1)
        grid.attach(self._scale_cpu_guard, 1, 4, 1, 1)

        # GPU emergency threshold
        lbl_ge = Gtk.Label(label="GPU Thermal Safety Guard (°C — RTX 5060 throttles at 87 °C)")
        lbl_ge.set_xalign(0.0)
        self._scale_gpu_guard = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 76.0, 85.0, 1.0)
        self._scale_gpu_guard.set_size_request(210, -1)
        self._scale_gpu_guard.connect("value-changed", self._on_acoustic_setting_changed)
        grid.attach(lbl_ge, 0, 5, 1, 1)
        grid.attach(self._scale_gpu_guard, 1, 5, 1, 1)

        page.pack_start(Gtk.Separator(), False, False, 4)

        # Section 2: Kernel 7.0 Mainline Control Strategy & IT5508 Safety
        sec2_title = Gtk.Label(label="Linux Kernel 7.0 Hardware Control Strategy (IT5508 Safety)")
        sec2_title.set_xalign(0.0)
        sec2_title.get_style_context().add_class("section-heading")
        page.pack_start(sec2_title, False, False, 0)

        self._rb_safe_scaling = Gtk.RadioButton.new_with_label_from_widget(
            None,
            "Safe Profile Auto-Scaling (Recommended on Mainline Kernel 7.0 — zero EC latch risk)",
        )
        self._rb_direct_rpm = Gtk.RadioButton.new_with_label_from_widget(
            self._rb_safe_scaling,
            "Precision Direct-RPM Control (Mainline fanX_target — continuous RPM curve, opt-in)",
        )
        self._rb_safe_scaling.connect("toggled", self._on_strategy_changed)
        self._rb_direct_rpm.connect("toggled", self._on_strategy_changed)
        page.pack_start(self._rb_safe_scaling, False, False, 0)
        page.pack_start(self._rb_direct_rpm, False, False, 0)

        self._latch_warn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._latch_warn_box.get_style_context().add_class("warning-box")
        lbl_warn = Gtk.Label(
            label=(
                "IT5508 (0x5508) Hardware Notice: On Gen 10 Lenovo firmware, writing manual RPMs to "
                "mainline fanX_target can keep the EC out of automatic curve mode until a cold EC reset "
                "(shut down, unplug AC, hold power button 30 seconds). Keep the background daemon running "
                "as a thermal watchdog, or install LenovoLegionLinux (model_r8cn) for reversible WMI3 level tables."
            )
        )
        lbl_warn.set_xalign(0.0)
        lbl_warn.set_line_wrap(True)
        self._chk_ack_latch = Gtk.CheckButton(label="I understand the IT5508 fanX_target behavior and want Precision RPM enabled")
        self._chk_ack_latch.connect("toggled", self._on_strategy_changed)
        self._latch_warn_box.pack_start(lbl_warn, False, False, 0)
        self._latch_warn_box.pack_start(self._chk_ack_latch, False, False, 0)
        page.pack_start(self._latch_warn_box, False, False, 0)

        page.pack_start(Gtk.Separator(), False, False, 4)

        # Section 3: Persistence & Tray
        sec3_title = Gtk.Label(label="Startup, Suspend/Resume & Linux Mint Integration")
        sec3_title.set_xalign(0.0)
        sec3_title.get_style_context().add_class("section-heading")
        page.pack_start(sec3_title, False, False, 0)

        self._chk_boot = Gtk.CheckButton(label="Restore saved fan mode & curve automatically at boot/login")
        self._chk_resume = Gtk.CheckButton(label="Re-apply fan profile automatically after sleep/resume")
        self._chk_tray = Gtk.CheckButton(label="Minimize to Cinnamon system tray when closing window")
        for chk in (self._chk_boot, self._chk_resume, self._chk_tray):
            chk.connect("toggled", self._on_misc_setting_changed)
            page.pack_start(chk, False, False, 0)

        return scroll

    def _build_diagnostics_tab(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_margin_top(8)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Detected Hardware, Kernel 7.0 WMI Interfaces & Permissions")
        lbl.set_xalign(0.0)
        lbl.get_style_context().add_class("section-heading")
        btn_refresh = Gtk.Button(label="Refresh Probe")
        btn_refresh.connect("clicked", lambda *_: self._refresh_diagnostics())
        top.pack_start(lbl, True, True, 0)
        top.pack_end(btn_refresh, False, False, 0)
        page.pack_start(top, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        self._diag_view = Gtk.TextView()
        self._diag_view.set_editable(False)
        self._diag_view.set_monospace(True)
        self._diag_view.set_left_margin(10)
        self._diag_view.set_top_margin(8)
        scroll.add(self._diag_view)
        page.pack_start(scroll, True, True, 0)

        self._refresh_diagnostics()
        return page

    def _refresh_diagnostics(self) -> None:
        caps = self._backend.capabilities
        probe = probe_system()
        lines = [
            f"Active Backend:     {caps.backend_name}",
            f"RPM Readout:        {'Yes' if caps.can_read_rpm else 'No'}",
            f"Platform Profiles:  {', '.join(caps.available_profiles) or 'None'}",
            f"WMI3 10-Pt Table:   {'Yes (model_r8cn)' if caps.can_write_wmi_fan_table else 'No (install LenovoLegionLinux v0.1.8+)'}",
            f"Mainline fanX_tgt:  {'Yes (opt-in)' if caps.can_write_fan_target_rpm else 'No'}",
            f"Full-Speed Toggle:  {'Yes' if caps.can_toggle_full_speed else 'No'}",
            f"Write Permissions:  {'OK' if caps.writable_permissions_ok else 'NEEDS UDEV RULE'}",
            f"RPM Ladder (0..10): {caps.rpm_ladder}",
            "",
            "--- Host System Probe ---",
            f"OS:                 {probe.os_pretty_name}",
            f"Kernel:             {probe.kernel_release}",
            f"DMI Product:        {probe.product_name} ({probe.product_version})",
            f"BIOS Version:       {probe.bios_version}",
            f"Platform Profile:   {probe.platform_profile_path or 'Not found'}",
            f"Mainline HWMON:     {probe.lenovo_wmi_other_hwmon or 'Not found'}",
            f"Legion HWMON:       {probe.legion_hwmon or 'Not found'}",
            f"k10temp HWMON:      {probe.k10temp_hwmon or 'Not found'}",
            f"NVIDIA PCI BDF:     {probe.nvidia_pci_bdf or 'Not found'}",
            "",
            "--- WMI GUIDs ---",
        ]
        for guid_name, present in probe.wmi_guids_present.items():
            lines.append(f"  [{'OK' if present else '--'}] {guid_name}")
        if caps.notes:
            lines.append("")
            lines.append("--- Notes ---")
            for note in caps.notes:
                lines.append(f"  * {note}")
        self._diag_view.get_buffer().set_text("\n".join(lines))

    def _rebuild_preset_combo(self) -> None:
        self._preset_combo.remove_all()
        presets = get_all_presets(self._config)
        active_idx = 0
        for idx, preset in enumerate(presets):
            self._preset_combo.append_text(preset.name)
            if preset.name == self._config.active_preset:
                active_idx = idx
        self._preset_combo.set_active(active_idx)
        if presets:
            self._lbl_preset_desc.set_text(presets[active_idx].description)

    def _sync_controls_from_config(self) -> None:
        self._updating_ui = True
        try:
            self._mode_buttons[self._config.mode].set_active(True)
            self._btn_fullspeed.set_active(self._config.full_speed_requested)
            self._btn_fullspeed.set_sensitive(self._backend.capabilities.can_toggle_full_speed)

            self._rebuild_preset_combo()
            self._curve_canvas.set_points(get_active_curve_points(self._config))
            self._curve_canvas.set_rpm_ladder(self._config.rpm_ladder)

            ac = self._config.acoustic
            self._sw_zero_rpm.set_active(ac.allow_zero_rpm_idle)
            self._sw_tdp_lead.set_active(ac.tdp_anticipation_enabled)
            self._scale_hyst.set_value(ac.hysteresis_c)
            self._scale_dwell.set_value(ac.min_dwell_down_sec)
            self._scale_cpu_guard.set_value(ac.cpu_emergency_c)
            self._scale_gpu_guard.set_value(ac.gpu_emergency_c)

            if self._config.mainline_strategy == MainlineControlStrategy.DIRECT_RPM_TARGET:
                self._rb_direct_rpm.set_active(True)
            else:
                self._rb_safe_scaling.set_active(True)
            self._chk_ack_latch.set_active(self._config.direct_rpm_latch_acknowledged)

            self._chk_boot.set_active(self._config.restore_on_boot)
            self._chk_resume.set_active(self._config.restore_on_resume)
            self._chk_tray.set_active(self._config.minimize_to_tray)
        finally:
            self._updating_ui = False

    def _update_visibility_states(self) -> None:
        show_warn = self._rb_direct_rpm.get_active()
        self._latch_warn_box.set_visible(show_warn)

    def _persist_and_signal(self) -> None:
        save_config(self._config, self._config_path)
        _notify_daemon_reload()

    def _select_mode_from_ui(self, mode: FanMode) -> None:
        self._updating_ui = True
        try:
            self._mode_buttons[mode].set_active(True)
        finally:
            self._updating_ui = False
        self._controller.set_mode(mode, persist=False)
        self._persist_and_signal()
        self._poll_tick()

    def _on_mode_btn_toggled(self, btn: Gtk.RadioButton, mode: FanMode) -> None:
        if self._updating_ui or not btn.get_active():
            return
        self._controller.set_mode(mode, persist=False)
        self._btn_fullspeed.set_active(self._config.full_speed_requested)
        self._persist_and_signal()
        self._poll_tick()

    def _on_fullspeed_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._updating_ui:
            return
        try:
            self._controller.set_full_speed(btn.get_active(), persist=False)
            self._persist_and_signal()
            self._sync_controls_from_config()
            self._poll_tick()
        except Exception as exc:  # noqa: BLE001
            self._updating_ui = True
            btn.set_active(False)
            self._updating_ui = False
            self._lbl_banner.set_text(f"Full-speed toggle unavailable: {exc}")

    def _on_preset_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._updating_ui:
            return
        name = combo.get_active_text()
        if not name:
            return
        for preset in get_all_presets(self._config):
            if preset.name == name:
                self._config.active_preset = preset.name
                pts = preset.normalized_points()
                self._config.custom_points = pts
                self._curve_canvas.set_points(pts)
                self._lbl_preset_desc.set_text(preset.description)
                self._controller.set_curve_points(pts, persist=False)
                self._persist_and_signal()
                break

    def _on_curve_edited(self, points: list[CurvePoint]) -> None:
        self._config.custom_points = points
        self._controller.set_curve_points(points, persist=False)

    def _on_apply_curve_clicked(self, _btn: Gtk.Button) -> None:
        pts = self._curve_canvas.get_points()
        self._controller.set_curve_points(pts, persist=False)
        self._persist_and_signal()
        self._controller.apply_immediate()
        self._poll_tick()

    def _on_reset_preset_clicked(self, _btn: Gtk.Button) -> None:
        for preset in get_all_presets(self._config):
            if preset.name == self._config.active_preset:
                pts = preset.normalized_points()
                self._curve_canvas.set_points(pts)
                self._controller.set_curve_points(pts, persist=False)
                self._persist_and_signal()
                break

    def _on_save_preset_clicked(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.Dialog(title="Save Fan Curve Preset", transient_for=self, flags=0)
        dialog.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_SAVE, Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        entry = Gtk.Entry()
        entry.set_placeholder_text("Preset name (e.g. Night Reading)")
        box.add(Gtk.Label(label="Enter a name for this 10-point fan curve:"))
        box.add(entry)
        dialog.show_all()
        resp = dialog.run()
        name = entry.get_text().strip()
        dialog.destroy()
        if resp == Gtk.ResponseType.OK and name:
            pts = self._curve_canvas.get_points()
            self._config.user_presets = [p for p in self._config.user_presets if p.name != name]
            self._config.user_presets.append(
                FanPreset(name=name, description="User custom fan curve preset.", points=pts, builtin=False)
            )
            self._config.active_preset = name
            self._config.custom_points = pts
            self._persist_and_signal()
            self._updating_ui = True
            try:
                self._rebuild_preset_combo()
            finally:
                self._updating_ui = False

    def _on_acoustic_setting_changed(self, *_args: object) -> None:
        if self._updating_ui:
            return
        ac = self._config.acoustic
        ac.allow_zero_rpm_idle = self._sw_zero_rpm.get_active()
        ac.tdp_anticipation_enabled = self._sw_tdp_lead.get_active()
        ac.hysteresis_c = round(self._scale_hyst.get_value(), 1)
        ac.min_dwell_down_sec = round(self._scale_dwell.get_value(), 1)
        ac.cpu_emergency_c = round(self._scale_cpu_guard.get_value(), 1)
        ac.gpu_emergency_c = round(self._scale_gpu_guard.get_value(), 1)
        self._controller.engine.update_settings(ac, self._config.rpm_ladder)
        self._persist_and_signal()

    def _on_strategy_changed(self, *_args: object) -> None:
        if self._updating_ui:
            return
        self._update_visibility_states()
        if self._rb_direct_rpm.get_active():
            self._config.mainline_strategy = MainlineControlStrategy.DIRECT_RPM_TARGET
        else:
            self._config.mainline_strategy = MainlineControlStrategy.SAFE_PROFILE_SCALING
        self._config.direct_rpm_latch_acknowledged = self._chk_ack_latch.get_active()
        self._persist_and_signal()
        self._controller.apply_immediate()

    def _on_misc_setting_changed(self, *_args: object) -> None:
        if self._updating_ui:
            return
        self._config.restore_on_boot = self._chk_boot.get_active()
        self._config.restore_on_resume = self._chk_resume.get_active()
        self._config.minimize_to_tray = self._chk_tray.get_active()
        self._persist_and_signal()

    def _on_sim_workload_clicked(self, _btn: Gtk.Button, key: str) -> None:
        if isinstance(self._backend, SimulatedBackend):
            self._backend.set_workload(key)

    def _poll_tick(self) -> bool:
        status = self._controller.tick()
        t = status.telemetry
        d = status.decision

        # Update AC/Battery badge
        ctx = self._power_badge.get_style_context()
        if t.ac_online:
            self._power_badge.set_text("AC Power")
            ctx.remove_class("badge-bat")
            ctx.add_class("badge-ac")
        else:
            self._power_badge.set_text("Battery")
            ctx.remove_class("badge-ac")
            ctx.add_class("badge-bat")

        # Update CPU metric card
        self._lbl_cpu_val.set_text(f"{t.cpu_temp_c:.1f} °C")
        if t.cpu_power_w is not None:
            tdp_pct = int(round((t.cpu_power_w / CPU_NOMINAL_TDP_W) * 100.0))
            self._lbl_cpu_sub.set_text(f"{t.cpu_power_w:.1f} W ({tdp_pct}% of 28W TDP)")
        else:
            self._lbl_cpu_sub.set_text(f"Sensor: {t.cpu_sensor_source}")
        self._bar_cpu.set_fraction(max(0.0, min(1.0, (t.cpu_temp_c - 30.0) / 70.0)))

        # Update GPU metric card (wake-safe!)
        if t.gpu_awake and t.gpu_temp_c is not None:
            self._lbl_gpu_val.set_text(f"{t.gpu_temp_c:.1f} °C")
            if t.gpu_power_w is not None:
                tgp_pct = int(round((t.gpu_power_w / GPU_MAX_TGP_W) * 100.0))
                self._lbl_gpu_sub.set_text(f"{t.gpu_power_w:.1f} W ({tgp_pct}% of 100W TGP)")
            else:
                self._lbl_gpu_sub.set_text(f"Active ({t.gpu_sensor_source})")
            self._bar_gpu.set_fraction(max(0.0, min(1.0, (t.gpu_temp_c - 30.0) / 60.0)))
        else:
            self._lbl_gpu_val.set_text("Sleeping")
            self._lbl_gpu_sub.set_text("Wake-safe (RTX 5060 idle)")
            self._bar_gpu.set_fraction(0.0)

        # Update Fan 1 & Fan 2 cards
        f1_pct = int(round((t.fan1_rpm / max(1, t.fan1_max_rpm)) * 100.0))
        f2_pct = int(round((t.fan2_rpm / max(1, t.fan2_max_rpm)) * 100.0))
        self._lbl_f1_val.set_text(f"{t.fan1_rpm} RPM")
        self._lbl_f1_sub.set_text(f"{f1_pct}% of {t.fan1_max_rpm} max")
        self._bar_f1.set_fraction(max(0.0, min(1.0, f1_pct / 100.0)))

        self._lbl_f2_val.set_text(f"{t.fan2_rpm} RPM")
        self._lbl_f2_sub.set_text(f"{f2_pct}% of {t.fan2_max_rpm} max")
        self._bar_f2.set_fraction(max(0.0, min(1.0, f2_pct / 100.0)))

        # Update Acoustic Status Banner & Curve Crosshair
        bctx = self._banner_box.get_style_context()
        if d is not None:
            if d.emergency_override:
                bctx.remove_class("status-banner")
                bctx.add_class("status-banner-emergency")
            else:
                bctx.remove_class("status-banner-emergency")
                bctx.add_class("status-banner")

            msg = f"{status.applied_strategy}  ·  {d.acoustic_state} (L{d.target_level})  ·  {d.reason}"
            if status.last_error:
                msg += f"  [Note: {status.last_error}]"
            self._lbl_banner.set_text(msg)

            self._curve_canvas.set_live_state(
                effective_temp_c=d.effective_temp_c,
                target_level=d.target_level,
                tdp_bias_c=d.tdp_bias_c,
                cpu_emergency_c=self._config.acoustic.cpu_emergency_c,
                gpu_emergency_c=self._config.acoustic.gpu_emergency_c,
            )
            self._tray.update(
                status.active_mode,
                t.cpu_temp_c,
                t.fan1_rpm,
                d.acoustic_state,
                fan2_rpm=t.fan2_rpm,
                gpu_temp_c=t.gpu_temp_c,
                gpu_awake=t.gpu_awake,
            )

        return True

    def _toggle_window_visibility(self) -> None:
        if self.is_visible():
            self.hide()
        else:
            self.show_all()
            self._update_visibility_states()
            self.present()

    def _on_delete_event(self, _widget: Gtk.Widget, _event: Gdk.Event) -> bool:
        if self._config.minimize_to_tray and self._tray.available:
            self.hide()
            return True
        self._quit_app()
        return False

    def _quit_app(self) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        Gtk.main_quit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LOQ 15AHP10 Native Linux Mint Fan Control GUI")
    parser.add_argument("--simulate", action="store_true", help="Run with built-in LOQ 15AHP10 thermal simulator")
    parser.add_argument("--hidden", action="store_true", help="Start minimized to Cinnamon system tray")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    parser.add_argument("--screenshot", type=Path, default=None, help="Render window to PNG and exit (for QA)")
    args = parser.parse_args(argv)

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    win = LoqFanAppWindow(simulate=args.simulate, start_hidden=args.hidden, config_path=args.config)

    if args.screenshot:
        def _capture_and_quit() -> bool:
            gdk_win = win.get_window()
            if gdk_win is not None:
                w = win.get_allocated_width()
                h = win.get_allocated_height()
                pixbuf = Gdk.pixbuf_get_from_window(gdk_win, 0, 0, w, h)
                if pixbuf is not None:
                    args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                    pixbuf.savev(str(args.screenshot), "png", [], [])
            Gtk.main_quit()
            return False

        GLib.timeout_add(450, _capture_and_quit)

    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
