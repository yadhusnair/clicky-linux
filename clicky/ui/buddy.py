"""The buddy bubble.

GNOME has no system tray any more, so Clicky's home is a small always-on-top
circle that floats above the desktop. It shows state at a glance -- idle,
listening, thinking, speaking -- is draggable, opens the chat panel on click and
the menu on right-click.
"""

from __future__ import annotations

import math
import time

import cairo

from .. import gtkcompat  # noqa: F401
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .shape import circle_region

STATE_COLOURS = {
    "idle": (0.49, 0.36, 1.00),
    "listening": (0.20, 0.80, 0.55),
    "thinking": (1.00, 0.72, 0.22),
    "speaking": (0.36, 0.70, 1.00),
    "agent": (1.00, 0.42, 0.62),
    "error": (1.00, 0.35, 0.35),
}


class Buddy(Gtk.Window):
    def __init__(self, cfg, on_click, on_menu):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.cfg = cfg
        self._on_click = on_click
        self._on_menu = on_menu
        self.state = "idle"
        self._level = 0.0          # microphone level, 0..1, drives the listening ring
        self._t0 = time.monotonic()
        self._drag_origin = None

        size = int(cfg.get("ui.buddy_size", 76))
        self.set_default_size(size, size)
        self.set_size_request(size, size)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.stick()
        self.set_app_paintable(True)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.set_visual(visual)
        self._composited = bool(visual) and screen.is_composited()
        self.connect("realize", self._on_realize)

        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                        | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK
                        | Gdk.EventMask.ENTER_NOTIFY_MASK
                        | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_button_press)
        self.connect("button-release-event", self._on_button_release)
        self.connect("motion-notify-event", self._on_motion)

        position = cfg.get("ui.buddy_position") or [40, 120]
        self.move(int(position[0]), int(position[1]))
        GLib.timeout_add(40, self._tick)

    def _on_realize(self, *_args) -> None:
        if self._composited:
            return
        # No compositor: clip the window to the bubble so the corners of its
        # square do not paint black over the desktop.
        size = int(self.cfg.get("ui.buddy_size", 76))
        self.shape_combine_region(circle_region(size, size, margin=4))

    # ----------------------------------------------------------------- public

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self._t0 = time.monotonic()
        self.queue_draw()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def remember_position(self) -> None:
        x, y = self.get_position()
        self.cfg.set("ui.buddy_position", [x, y])

    # ---------------------------------------------------------------- events

    def _on_button_press(self, _widget, event) -> bool:
        if event.button == 3:
            self._on_menu(event)
            return True
        if event.button == 1:
            self._drag_origin = (event.x_root, event.y_root, time.monotonic())
        return True

    def _on_motion(self, _widget, event) -> bool:
        if not self._drag_origin:
            return False
        start_x, start_y, _when = self._drag_origin
        if abs(event.x_root - start_x) + abs(event.y_root - start_y) > 6:
            self.begin_move_drag(1, int(event.x_root), int(event.y_root), event.time)
            self._drag_origin = None
        return True

    def _on_button_release(self, _widget, event) -> bool:
        origin, self._drag_origin = self._drag_origin, None
        if event.button != 1 or not origin:
            return True
        start_x, start_y, when = origin
        moved = abs(event.x_root - start_x) + abs(event.y_root - start_y)
        if moved < 6 and time.monotonic() - when < 0.8:
            self._on_click()
        else:
            self.remember_position()
        return True

    # --------------------------------------------------------------- drawing

    def _tick(self) -> bool:
        if self.state != "idle" or self._level > 0.01:
            self.queue_draw()
        return True

    def _on_draw(self, widget, ctx: cairo.Context) -> bool:
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        cx, cy = width / 2.0, height / 2.0
        radius = min(cx, cy) - 6
        elapsed = time.monotonic() - self._t0
        red, green, blue = STATE_COLOURS.get(self.state, STATE_COLOURS["idle"])

        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)

        if self.state == "listening":
            ring = radius + 4 + self._level * 10 + 2 * math.sin(elapsed * 7)
            ctx.set_source_rgba(red, green, blue, 0.28)
            ctx.arc(cx, cy, ring, 0, math.tau)
            ctx.fill()

        # Body.
        gradient = cairo.LinearGradient(0, 0, 0, height)
        gradient.add_color_stop_rgba(0, red * 1.15, green * 1.15, blue * 1.15, 0.97)
        gradient.add_color_stop_rgba(1, red * 0.68, green * 0.68, blue * 0.78, 0.97)
        ctx.set_source(gradient)
        ctx.arc(cx, cy, radius, 0, math.tau)
        ctx.fill()

        ctx.set_source_rgba(1, 1, 1, 0.20)
        ctx.set_line_width(1.6)
        ctx.arc(cx, cy, radius, 0, math.tau)
        ctx.stroke()

        if self.state == "thinking" or self.state == "agent":
            self._draw_spinner(ctx, cx, cy, radius, elapsed)
        else:
            self._draw_face(ctx, cx, cy, radius, elapsed)
        return False

    def _draw_face(self, ctx, cx, cy, radius, elapsed) -> None:
        # A slow blink keeps the buddy feeling alive without being noisy.
        blink = (elapsed % 5.4) > 5.2
        eye_dx = radius * 0.30
        eye_dy = radius * 0.12
        eye_r = radius * 0.115
        ctx.set_source_rgba(0.08, 0.08, 0.12, 0.92)
        for sign in (-1, 1):
            if blink:
                ctx.set_line_width(radius * 0.10)
                ctx.move_to(cx + sign * eye_dx - eye_r, cy - eye_dy)
                ctx.line_to(cx + sign * eye_dx + eye_r, cy - eye_dy)
                ctx.stroke()
            else:
                ctx.arc(cx + sign * eye_dx, cy - eye_dy, eye_r, 0, math.tau)
                ctx.fill()

        mouth_w = radius * 0.46
        if self.state == "speaking":
            open_h = radius * (0.14 + 0.16 * abs(math.sin(elapsed * 9)))
            ctx.arc(cx, cy + radius * 0.30, open_h, 0, math.tau)
            ctx.fill()
        else:
            ctx.set_line_width(radius * 0.10)
            ctx.set_line_cap(cairo.LINE_CAP_ROUND)
            ctx.arc(cx, cy + radius * 0.10, mouth_w, 0.35 * math.pi, 0.65 * math.pi)
            ctx.stroke()

    def _draw_spinner(self, ctx, cx, cy, radius, elapsed) -> None:
        ctx.set_source_rgba(1, 1, 1, 0.92)
        ctx.set_line_width(radius * 0.13)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        start = (elapsed * 3.2) % math.tau
        ctx.arc(cx, cy, radius * 0.48, start, start + 1.9)
        ctx.stroke()


def build_menu(items: list[tuple[str, object]]) -> Gtk.Menu:
    """items is a list of (label, callback); a None callback draws a separator."""
    menu = Gtk.Menu()
    for label, callback in items:
        if callback is None:
            menu.append(Gtk.SeparatorMenuItem())
            continue
        entry = Gtk.MenuItem(label=label)
        entry.connect("activate", lambda _w, cb=callback: cb())
        menu.append(entry)
    menu.show_all()
    return menu
