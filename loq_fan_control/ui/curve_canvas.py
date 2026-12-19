"""Interactive Cairo 10-point fan curve editor canvas for GTK3."""

from __future__ import annotations

import math
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from ..constants import (  # noqa: E402
    CPU_EMERGENCY_OVERRIDE_C,
    DEFAULT_RPM_LADDER,
    GPU_EMERGENCY_OVERRIDE_C,
)
from ..models import CurvePoint  # noqa: E402


class FanCurveCanvas(Gtk.DrawingArea):
    """Draggable 10-point temperature -> WMI level (0..10) curve graph with live telemetry overlay."""

    TEMP_MIN = 30.0
    TEMP_MAX = 100.0
    LEVEL_MIN = 0.0
    LEVEL_MAX = 10.0

    PAD_LEFT = 76.0
    PAD_RIGHT = 26.0
    PAD_TOP = 24.0
    PAD_BOTTOM = 42.0

    def __init__(
        self,
        points: list[CurvePoint],
        rpm_ladder: list[int] | None = None,
        on_change: Callable[[list[CurvePoint]], None] | None = None,
    ) -> None:
        super().__init__()
        self._points: list[CurvePoint] = [p.clamped() for p in points]
        self._rpm_ladder: list[int] = (
            list(rpm_ladder) if rpm_ladder and len(rpm_ladder) == 11 else list(DEFAULT_RPM_LADDER)
        )
        self._on_change = on_change
        self._dragging_idx: int | None = None
        self._hover_idx: int | None = None

        # Live telemetry overlay
        self._live_effective_temp: float | None = None
        self._live_target_level: int | None = None
        self._live_tdp_bias: float = 0.0
        self._cpu_emergency_c: float = CPU_EMERGENCY_OVERRIDE_C
        self._gpu_emergency_c: float = GPU_EMERGENCY_OVERRIDE_C

        self.set_size_request(580, 290)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_button_press)
        self.connect("button-release-event", self._on_button_release)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("leave-notify-event", self._on_leave)

    def set_points(self, points: list[CurvePoint]) -> None:
        self._points = [p.clamped() for p in points]
        self.queue_draw()

    def get_points(self) -> list[CurvePoint]:
        return [CurvePoint(p.temp_c, p.level) for p in self._points]

    def set_rpm_ladder(self, ladder: list[int]) -> None:
        if len(ladder) == 11:
            self._rpm_ladder = list(ladder)
            self.queue_draw()

    def set_live_state(
        self,
        effective_temp_c: float | None,
        target_level: int | None,
        tdp_bias_c: float = 0.0,
        cpu_emergency_c: float = CPU_EMERGENCY_OVERRIDE_C,
        gpu_emergency_c: float = GPU_EMERGENCY_OVERRIDE_C,
    ) -> None:
        self._live_effective_temp = effective_temp_c
        self._live_target_level = target_level
        self._live_tdp_bias = tdp_bias_c
        self._cpu_emergency_c = cpu_emergency_c
        self._gpu_emergency_c = gpu_emergency_c
        self.queue_draw()

    def _plot_rect(self) -> tuple[float, float, float, float]:
        alloc = self.get_allocation()
        w = max(200.0, float(alloc.width))
        h = max(160.0, float(alloc.height))
        pw = max(100.0, w - self.PAD_LEFT - self.PAD_RIGHT)
        ph = max(80.0, h - self.PAD_TOP - self.PAD_BOTTOM)
        return self.PAD_LEFT, self.PAD_TOP, pw, ph

    def _data_to_px(self, temp_c: float, level: float) -> tuple[float, float]:
        x0, y0, pw, ph = self._plot_rect()
        nx = (temp_c - self.TEMP_MIN) / (self.TEMP_MAX - self.TEMP_MIN)
        ny = (level - self.LEVEL_MIN) / (self.LEVEL_MAX - self.LEVEL_MIN)
        return x0 + nx * pw, y0 + (1.0 - ny) * ph

    def _px_to_data(self, px: float, py: float) -> tuple[int, int]:
        x0, y0, pw, ph = self._plot_rect()
        nx = max(0.0, min(1.0, (px - x0) / pw))
        ny = max(0.0, min(1.0, 1.0 - (py - y0) / ph))
        temp_c = int(round(self.TEMP_MIN + nx * (self.TEMP_MAX - self.TEMP_MIN)))
        level = int(round(self.LEVEL_MIN + ny * (self.LEVEL_MAX - self.LEVEL_MIN)))
        return temp_c, level

    def _hit_test(self, px: float, py: float, radius: float = 13.0) -> int | None:
        best_idx: int | None = None
        best_dist = radius
        for idx, pt in enumerate(self._points):
            cx, cy = self._data_to_px(pt.temp_c, pt.level)
            d = math.hypot(px - cx, py - cy)
            if d <= best_dist:
                best_dist = d
                best_idx = idx
        return best_idx

    def _on_button_press(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button != 1:
            return False
        hit = self._hit_test(event.x, event.y)
        if hit is not None:
            self._dragging_idx = hit
            self.queue_draw()
            return True
        return False

    def _on_button_release(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1 and self._dragging_idx is not None:
            self._dragging_idx = None
            self.queue_draw()
            if self._on_change:
                self._on_change(self.get_points())
            return True
        return False

    def _on_leave(self, _widget: Gtk.Widget, _event: Gdk.EventCrossing) -> bool:
        self._hover_idx = None
        self.queue_draw()
        return False

    def _on_motion(self, _widget: Gtk.Widget, event: Gdk.EventMotion) -> bool:
        if self._dragging_idx is not None:
            idx = self._dragging_idx
            temp_c, level = self._px_to_data(event.x, event.y)

            # Enforce strict monotonic temperature spacing & non-decreasing safety curve
            min_t = 32 if idx == 0 else self._points[idx - 1].temp_c + 2
            max_t = 98 if idx == len(self._points) - 1 else self._points[idx + 1].temp_c - 2
            temp_c = max(min_t, min(max_t, temp_c))

            min_l = 0 if idx == 0 else self._points[idx - 1].level
            max_l = 10 if idx == len(self._points) - 1 else self._points[idx + 1].level
            level = max(min_l, min(max_l, level))

            self._points[idx] = CurvePoint(temp_c=temp_c, level=level)
            self.queue_draw()
            if self._on_change:
                self._on_change(self.get_points())
            return True

        hit = self._hit_test(event.x, event.y)
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.queue_draw()
        return False

    def _on_draw(self, _widget: Gtk.Widget, cr: object) -> bool:
        alloc = self.get_allocation()
        w, h = float(alloc.width), float(alloc.height)
        x0, y0, pw, ph = self._plot_rect()

        # Dark technical canvas background
        cr.set_source_rgb(0.086, 0.106, 0.133)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Subtle acoustic zones along X-axis
        # Whisper zone (30..65 °C)
        wx1, _ = self._data_to_px(30, 0)
        wx2, _ = self._data_to_px(65, 0)
        cr.set_source_rgba(0.18, 0.76, 0.49, 0.06)
        cr.rectangle(wx1, y0, wx2 - wx1, ph)
        cr.fill()

        # Emergency thermal guard zone (cpu_emergency_c..100 °C)
        ex1, _ = self._data_to_px(self._cpu_emergency_c, 0)
        ex2, _ = self._data_to_px(100, 0)
        cr.set_source_rgba(0.88, 0.11, 0.14, 0.14)
        cr.rectangle(ex1, y0, ex2 - ex1, ph)
        cr.fill()

        # Grid lines & axis labels
        cr.select_font_face("Sans", 0, 0)
        cr.set_font_size(10.5)

        for lvl in range(0, 11, 2):
            _, gy = self._data_to_px(self.TEMP_MIN, lvl)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.08 if lvl > 0 else 0.18)
            cr.set_line_width(1.0)
            cr.move_to(x0, gy)
            cr.line_to(x0 + pw, gy)
            cr.stroke()

            rpm = self._rpm_ladder[lvl] if lvl < len(self._rpm_ladder) else 0
            label = f"L{lvl} · {rpm}" if rpm > 0 else "L0 · 0 RPM"
            cr.set_source_rgba(0.82, 0.86, 0.91, 0.80)
            cr.move_to(8.0, gy + 3.5)
            cr.show_text(label)

        for temp in range(30, 105, 10):
            gx, _ = self._data_to_px(temp, 0)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.08 if temp > 30 else 0.18)
            cr.set_line_width(1.0)
            cr.move_to(gx, y0)
            cr.line_to(gx, y0 + ph)
            cr.stroke()

            cr.set_source_rgba(0.82, 0.86, 0.91, 0.80)
            cr.move_to(gx - 12.0, y0 + ph + 18.0)
            cr.show_text(f"{temp}°C")

        # Emergency threshold vertical marker
        cr.save()
        cr.set_dash([4.0, 4.0])
        cr.set_source_rgba(0.95, 0.30, 0.32, 0.75)
        cr.set_line_width(1.2)
        cr.move_to(ex1, y0)
        cr.line_to(ex1, y0 + ph)
        cr.stroke()
        cr.restore()

        cr.set_source_rgba(0.98, 0.45, 0.45, 0.92)
        cr.set_font_size(9.5)
        cr.move_to(ex1 - 68.0, y0 + 13.0)
        cr.show_text(f"Guard {self._cpu_emergency_c:.0f}°C")

        # Plot area gradient fill under the fan curve
        if self._points:
            px_pts = [self._data_to_px(p.temp_c, p.level) for p in self._points]
            first_x, first_y = px_pts[0]
            last_x, last_y = px_pts[-1]
            left_edge, bottom_edge = self._data_to_px(self.TEMP_MIN, 0)
            right_edge, _ = self._data_to_px(self.TEMP_MAX, 0)

            cr.move_to(left_edge, bottom_edge)
            cr.line_to(left_edge, first_y)
            cr.line_to(first_x, first_y)
            for cx, cy in px_pts[1:]:
                cr.line_to(cx, cy)
            cr.line_to(right_edge, last_y)
            cr.line_to(right_edge, bottom_edge)
            cr.close_path()
            cr.set_source_rgba(0.18, 0.76, 0.49, 0.16)
            cr.fill()

            # Curve line
            cr.set_source_rgb(0.24, 0.85, 0.58)
            cr.set_line_width(2.5)
            cr.move_to(left_edge, first_y)
            cr.line_to(first_x, first_y)
            for cx, cy in px_pts[1:]:
                cr.line_to(cx, cy)
            cr.line_to(right_edge, last_y)
            cr.stroke()

            # Control point handles
            for idx, (pt, (cx, cy)) in enumerate(zip(self._points, px_pts)):
                active = idx in (self._dragging_idx, self._hover_idx)
                radius = 7.5 if active else 5.5
                cr.arc(cx, cy, radius, 0, 2 * math.pi)
                cr.set_source_rgb(0.95, 0.98, 1.0) if active else cr.set_source_rgb(0.24, 0.85, 0.58)
                cr.fill_preserve()
                cr.set_source_rgb(0.086, 0.106, 0.133)
                cr.set_line_width(1.8)
                cr.stroke()

                if active:
                    rpm = self._rpm_ladder[pt.level]
                    tip = f"P{idx + 1}: {pt.temp_c}°C → L{pt.level} (~{rpm} RPM)"
                    tx = min(x0 + pw - 175.0, max(x0 + 6.0, cx - 70.0))
                    ty = max(y0 + 18.0, cy - 16.0)
                    cr.set_source_rgba(0.05, 0.07, 0.10, 0.92)
                    cr.rectangle(tx - 6.0, ty - 13.0, 178.0, 20.0)
                    cr.fill()
                    cr.set_source_rgb(0.96, 0.98, 1.0)
                    cr.set_font_size(10.5)
                    cr.move_to(tx, ty)
                    cr.show_text(tip)

        # Live operating point crosshair
        if self._live_effective_temp is not None and self._live_target_level is not None:
            clamped_t = max(self.TEMP_MIN, min(self.TEMP_MAX, self._live_effective_temp))
            lx, ly = self._data_to_px(clamped_t, self._live_target_level)
            cr.save()
            cr.set_dash([3.0, 3.0])
            cr.set_source_rgba(0.35, 0.68, 1.0, 0.78)
            cr.set_line_width(1.4)
            cr.move_to(lx, y0)
            cr.line_to(lx, y0 + ph)
            cr.stroke()
            cr.restore()

            # Glowing live dot
            cr.arc(lx, ly, 9.0, 0, 2 * math.pi)
            cr.set_source_rgba(0.35, 0.68, 1.0, 0.28)
            cr.fill()
            cr.arc(lx, ly, 4.5, 0, 2 * math.pi)
            cr.set_source_rgb(0.42, 0.76, 1.0)
            cr.fill()

            tag = f"Live {self._live_effective_temp:.1f}°C"
            if self._live_tdp_bias >= 0.5:
                tag += f" (+{self._live_tdp_bias:.1f}° TDP)"
            cr.set_source_rgb(0.62, 0.85, 1.0)
            cr.set_font_size(10.0)
            cr.move_to(min(x0 + pw - 130.0, max(x0 + 4.0, lx + 6.0)), y0 + 26.0)
            cr.show_text(tag)

        # Bottom axis caption
        cr.set_source_rgba(0.70, 0.76, 0.84, 0.75)
        cr.set_font_size(10.0)
        cr.move_to(x0 + pw * 0.34, h - 7.0)
        cr.show_text("Effective Temperature (°C) — Drag any of the 10 points to adjust")
        return False
