"""The companion cursor.

Clicky's presence on screen is a small ghost arrow that trails your real mouse
pointer wherever it goes, tinted by whatever Clicky is doing right now (idle,
listening, thinking, speaking, agent, error). It is a borderless, click-through,
always-on-top window covering every monitor -- the same trick the drawing
overlay in overlay.py uses -- so it never steals a click from whatever is
underneath the real cursor.
"""

from __future__ import annotations

import math
import time

import cairo

from .. import gtkcompat  # noqa: F401
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from ..screen import full_screen_geometry

STATE_COLOURS = {
    "idle": (0.49, 0.36, 1.00),
    "listening": (0.20, 0.80, 0.55),
    "thinking": (1.00, 0.72, 0.22),
    "speaking": (0.36, 0.70, 1.00),
    "agent": (1.00, 0.42, 0.62),
    "error": (1.00, 0.35, 0.35),
}

FRAME_MS = 33          # ~30fps: smooth enough to trail the cursor, cheap enough to run always
FOLLOW_SPEED = 0.4      # how quickly the ghost catches up to the real pointer each frame

# A classic arrow-cursor silhouette, tip at the origin, scaled and tinted per state.
ARROW_POINTS = [
    (0.0, 0.0), (0.0, 15.5), (3.7, 12.1), (6.2, 17.9),
    (8.4, 17.0), (6.0, 11.2), (10.9, 11.2),
]


class Buddy(Gtk.Window):
    def __init__(self, cfg, on_click=None, on_menu=None):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.cfg = cfg
        self.state = "idle"
        self._level = 0.0                              # microphone level, 0..1
        self._t0 = time.monotonic()
        self._pos: tuple[float, float] | None = None    # smoothed ghost position, screen coords
        self._origin = (0, 0)
        self._tick_id: int | None = None

        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.stick()

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self._composited = visual is not None and screen.is_composited()

        self.connect("draw", self._on_draw)
        self.connect("realize", self._on_realize)
        self.connect("show", lambda *_a: self._start_ticking())
        self.connect("hide", lambda *_a: self._stop_ticking())

        self._reposition()

    # ----------------------------------------------------------------- public

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self._t0 = time.monotonic()
        self.queue_draw()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    # ------------------------------------------------------------- lifecycle

    def _reposition(self) -> None:
        x, y, width, height = full_screen_geometry()
        self._origin = (x, y)
        self.set_default_size(width, height)
        self.move(x, y)
        self.resize(width, height)

    def _on_realize(self, *_args) -> None:
        self.get_window().set_override_redirect(True)
        try:
            self.input_shape_combine_region(cairo.Region())  # click-through: draws only
        except Exception:
            pass

    def _start_ticking(self) -> None:
        if self._tick_id is None:
            self._tick_id = GLib.timeout_add(FRAME_MS, self._tick)

    def _stop_ticking(self) -> None:
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None

    def _pointer(self) -> tuple[float, float] | None:
        seat = self.get_display().get_default_seat()
        pointer = seat.get_pointer() if seat else None
        if pointer is None:
            return None
        _screen, x, y = pointer.get_position()
        return float(x), float(y)

    def _tick(self) -> bool:
        target = self._pointer()
        if target is not None:
            if self._pos is None:
                self._pos = target
            else:
                px, py = self._pos
                tx, ty = target
                self._pos = (px + (tx - px) * FOLLOW_SPEED, py + (ty - py) * FOLLOW_SPEED)
        # An override-redirect window is never restacked by the window manager,
        # so anything mapped after it (a new terminal, a focused app) would
        # otherwise bury it. Keep it pinned to the very top of the stack.
        window = self.get_window()
        if window is not None:
            window.raise_()
        self.queue_draw()
        return True

    # ---------------------------------------------------------------- drawing

    def _on_draw(self, _widget, ctx: cairo.Context) -> bool:
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)
        if self._pos is None:
            return False

        ox, oy = self._origin
        offset_x, offset_y = self.cfg.get("ui.companion_offset") or [16, 20]
        x = self._pos[0] - ox + offset_x
        y = self._pos[1] - oy + offset_y
        scale = float(self.cfg.get("ui.companion_size", 30)) / 17.0
        elapsed = time.monotonic() - self._t0
        red, green, blue = STATE_COLOURS.get(self.state, STATE_COLOURS["idle"])

        breathe = 1.0
        if self.state == "listening":
            breathe = 1.0 + 0.10 * (0.5 + 0.5 * math.sin(elapsed * 7)) + self._level * 0.12
        elif self.state == "speaking":
            breathe = 1.0 + 0.05 * (0.5 + 0.5 * math.sin(elapsed * 5))

        # The user's video showed a glowing red dot instead of an arrow or triangle.
        
        ctx.save()
        ctx.translate(x, y)
        ctx.scale(scale * breathe, scale * breathe)

        if self.state in ("thinking", "agent"):
            self._draw_spinner(ctx, elapsed)

        # Glowing red dot cursor
        red, green, blue = 1.0, 0.2, 0.3
        
        # Outer glow
        ctx.save()
        for i in range(3):
            ctx.new_path()
            ctx.arc(0, 0, 10 + i * 4, 0, math.tau)
            ctx.set_source_rgba(red, green, blue, 0.15 - i * 0.04)
            ctx.fill()
        ctx.restore()

        # Dot body
        ctx.new_path()
        ctx.arc(0, 0, 6, 0, math.tau)
        ctx.set_source_rgba(red, green, blue, 0.95)
        ctx.fill_preserve()
        
        # White center highlight
        ctx.set_source_rgba(1, 1, 1, 0.8)
        ctx.set_line_width(2.0)
        ctx.stroke()
        
        ctx.restore()
        
        # Voice bar in top right if speaking
        if self.state == "speaking":
            self._draw_voice_bar(ctx, elapsed)
            
        return False

    def _draw_spinner(self, ctx, elapsed: float) -> None:
        ctx.set_source_rgba(1, 1, 1, 0.85)
        ctx.set_line_width(1.6)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        start = (elapsed * 3.4) % math.tau
        ctx.arc(4, 22, 7, start, start + 1.9)
        ctx.stroke()

    def _draw_voice_bar(self, ctx, elapsed: float) -> None:
        alloc = self.get_allocation()
        # Top right positioning
        bx = alloc.width - 250
        by = 80
        
        ctx.save()
        
        # Audio bars resembling a halftone/dotted waveform
        # We will draw a series of vertical columns of dots. 
        # The number of dots vertically represents the amplitude.
        
        dot_radius = 2.5
        spacing = 7.0
        num_columns = 25
        
        # We'll use a mix of sine waves to create a natural looking fluctuating waveform
        for col in range(num_columns):
            # Calculate a pseudo-random amplitude for this column based on time
            # Combine multiple frequencies for a more organic look
            phase1 = col * 0.4 - elapsed * 5.0
            phase2 = col * 0.7 + elapsed * 3.0
            phase3 = col * 0.2 - elapsed * 8.0
            
            # Base wave + voice level modulation
            wave = (math.sin(phase1) + math.sin(phase2) * 0.5 + math.cos(phase3) * 0.3) / 1.8
            amplitude = abs(wave)
            
            # Scale amplitude by microphone level if speaking
            active_level = 0.4 + 0.6 * self._level
            
            # Determine how many dots to draw above and below the center line (max ~5)
            max_dots = 6
            dots = max(1, int(amplitude * active_level * max_dots))
            
            x_pos = bx + col * spacing
            
            for row in range(-dots, dots + 1):
                y_pos = by + row * spacing
                
                # Outer glow for the dot
                ctx.set_source_rgba(0.2, 0.6, 1.0, 0.4)
                ctx.arc(x_pos, y_pos, dot_radius * 1.5, 0, math.tau)
                ctx.fill()
                
                # Solid white/blue center
                ctx.set_source_rgba(0.9, 0.95, 1.0, 0.9)
                ctx.arc(x_pos, y_pos, dot_radius, 0, math.tau)
                ctx.fill()
            
        ctx.restore()


def build_popup(items: list[tuple[str, object]]) -> Gtk.Window:
    """A small action list, positioned near the pointer, for a hotkey to open.

    A real Gtk.Menu needs a genuine trigger event (a real button-press) to grab
    the pointer/keyboard reliably. A global hotkey can never supply one, so the
    menu is left ungrabbed and gets dismissed by the very next stray input
    event before it can ever be seen or clicked. A plain, focusable top-level
    window sidesteps that entirely: it just shows and accepts clicks like any
    other window, the same way the chat panel already does.
    """
    window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    window.set_decorated(False)
    window.set_skip_taskbar_hint(True)
    window.set_skip_pager_hint(True)
    window.set_keep_above(True)
    window.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
    window.set_resizable(False)

    screen = window.get_screen()
    visual = screen.get_rgba_visual()
    if visual:
        window.set_visual(visual)
    window.set_app_paintable(True)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.get_style_context().add_class("clicky-panel")
    box.set_border_width(8)
    for label, callback in items:
        if callback is None:
            box.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 4)
            continue
        button = Gtk.Button(label=label)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.get_child().set_halign(Gtk.Align.START)
        button.get_style_context().add_class("clicky-btn")

        def on_clicked(_button, cb=callback) -> None:
            window.hide()
            cb()

        button.connect("clicked", on_clicked)
        box.pack_start(button, False, False, 0)
    window.add(box)

    window.connect("focus-out-event", lambda *_a: (window.hide(), False)[1])

    def on_key(_widget, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            window.hide()
            return True
        return False

    window.connect("key-press-event", on_key)
    return window
