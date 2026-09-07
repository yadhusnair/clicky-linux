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
import gi
gi.require_version('Pango', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo  # noqa: E402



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
    def __init__(self, cfg):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.cfg = cfg
        self.state = "idle"
        self._target_speech = ""
        self._display_speech = ""
        self._typewriter_float = 0.0
        self._level = 0.0                              # microphone level, 0..1
        self._t0 = time.monotonic()
        self._pos: tuple[float, float] | None = None    # smoothed ghost position, screen coords
        self._origin = (0, 0)
        self._tick_id: int | None = None
        self._following = True           # False while travelling to / parked at a target
        self._travel_from: tuple[float, float] | None = None
        self._travel_to: tuple[float, float] | None = None
        self._travel_start = 0.0
        self._travel_duration = 0.6
        self._bank = 0.0                 # degrees, subtle lean while travelling
        self._obstacles = lambda: []     # callable -> [(x, y, w, h)] in absolute screen px to avoid

        self._current_angle = -3.0 * 3.14159 / 4.0
        self._jump_scale = 1.0

        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.stick()

        # Bubble drag state
        self._bubble_drag_offset = [0.0, 0.0]
        self._is_dragging_bubble = False
        self._drag_start_ptr = (0.0, 0.0)
        self._drag_start_offset = [0.0, 0.0]
        self._bubble_rect = None # (x, y, w, h)
        
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.connect("button-press-event", self._on_button_press)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("button-release-event", self._on_button_release)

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


    def _on_button_press(self, widget, event):
        if self._bubble_rect and event.button == 1:
            bx, by, bw, bh = self._bubble_rect
            if bx <= event.x <= bx + bw and by <= event.y <= by + bh:
                self._is_dragging_bubble = True
                self._drag_start_ptr = (event.x, event.y)
                self._drag_start_offset = list(self._bubble_drag_offset)
                return True
        return False

    def _on_motion(self, widget, event):
        if self._is_dragging_bubble:
            dx = event.x - self._drag_start_ptr[0]
            dy = event.y - self._drag_start_ptr[1]
            self._bubble_drag_offset[0] = self._drag_start_offset[0] + dx
            self._bubble_drag_offset[1] = self._drag_start_offset[1] + dy
            return True
        return False

    def _on_button_release(self, widget, event):
        if event.button == 1 and self._is_dragging_bubble:
            self._is_dragging_bubble = False
            return True
        return False

    # ----------------------------------------------------------------- public


    def set_speech(self, text: str) -> None:
        if not text:
            self._target_speech = ""
            self._display_speech = ""
            self._typewriter_float = 0.0
            return
        if self._target_speech:
            self._target_speech += " " + text
        else:
            self._target_speech = text

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self._t0 = time.monotonic()
        self.queue_draw()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def move_to(self, x: float, y: float, duration: float | None = None) -> None:
        """Detach from following the mouse and travel to an absolute screen point."""
        self._following = False
        if not hasattr(self, '_travel_queue'):
            self._travel_queue = []
            

        if not self._is_dragging_bubble:
            self._bubble_drag_offset[0] += (0.0 - self._bubble_drag_offset[0]) * 0.15
            self._bubble_drag_offset[1] += (0.0 - self._bubble_drag_offset[1]) * 0.15
            
        if self._travel_to is not None:

            self._travel_queue.append((float(x), float(y), duration))
            return
            
        self._travel_from = self._pos or (float(x), float(y))
        self._travel_to = (float(x), float(y))
        self._travel_start = time.monotonic()
        default_ms = self.cfg.get("ui.companion_travel_ms", 600)
        self._travel_duration = max(0.05, float(duration if duration is not None else default_ms) / 1000.0)

    def set_obstacle_source(self, fn) -> None:
        """fn() must return [(x, y, w, h)] rects, in absolute screen pixels,
        that the speech bubble should not be drawn on top of."""
        self._obstacles = fn

    def bubble_rect(self) -> tuple[float, float, float, float] | None:
        """The current speech-bubble's (x, y, w, h) in absolute screen
        pixels, or None while no bubble is showing -- lets the drawing
        overlay nudge a persistent label sideways instead of overlapping it."""
        if not self._display_speech or not self._bubble_rect:
            return None
        ox, oy = self._origin
        bx, by, bw, bh = self._bubble_rect
        return (bx + ox, by + oy, bw, bh)

    def resume_following(self) -> None:
        self._following = True
        self._travel_to = None
        self._bank = 0.0
        if hasattr(self, '_travel_queue'):
            self._travel_queue.clear()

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

        if not self._is_dragging_bubble:
            self._bubble_drag_offset[0] += (0.0 - self._bubble_drag_offset[0]) * 0.15
            self._bubble_drag_offset[1] += (0.0 - self._bubble_drag_offset[1]) * 0.15
            
        if self._travel_to is not None:

            elapsed = time.monotonic() - self._travel_start
            t = max(0.0, min(1.0, elapsed / self._travel_duration))
            eased = t * t * (3.0 - 2.0 * t)  # smoothstep: 0 velocity at both ends, peak at t=0.5
            fx, fy = self._travel_from
            tx, ty = self._travel_to
            self._pos = (fx + (tx - fx) * eased, fy + (ty - fy) * eased)

            # Subtle bank into the turn: leans a few degrees toward the travel
            # direction, peaking mid-flight, settling flat by the time it lands.
            dx = tx - fx
            bank_peak = math.sin(math.pi * t) * 14.0
            self._bank = bank_peak * (1.0 if dx >= 0 else -1.0)

            # Wait 1.2 seconds at the destination before moving to the next queued item
            if elapsed >= self._travel_duration + 1.2:
                if getattr(self, '_travel_queue', []):
                    next_x, next_y, next_dur = self._travel_queue.pop(0)
                    self._travel_from = self._pos
                    self._travel_to = (next_x, next_y)
                    self._travel_start = time.monotonic()
                    default_ms = self.cfg.get("ui.companion_travel_ms", 600)
                    self._travel_duration = max(0.05, float(next_dur if next_dur is not None else default_ms) / 1000.0)
                else:
                    self._travel_to = None  # arrived; hold here until resume_following()
        elif self._following:
            target = self._pointer()
            if target is not None:
                offset_x, offset_y = self.cfg.get("ui.companion_offset") or [100, 110]
                tx = target[0] + offset_x
                ty = target[1] + offset_y
                if self._pos is None:
                    self._pos = (tx, ty)
                else:
                    if not hasattr(self, '_vel'):
                        self._vel = [0.0, 0.0]
                    px, py = self._pos
                    # Fun elastic spring physics!
                    tension = 0.12
                    friction = 0.35
                    
                    ax = (tx - px) * tension
                    ay = (ty - py) * tension
                    
                    self._vel[0] = (self._vel[0] + ax) * (1.0 - friction)
                    self._vel[0] = (self._vel[0] + ax) * (1.0 - friction)
                    self._vel[1] = (self._vel[1] + ay) * (1.0 - friction)
                    
                    self._pos = (px + self._vel[0], py + self._vel[1])

                    # Calculate rotation and jump
                    mag = (self._vel[0]**2 + self._vel[1]**2)**0.5
                    if mag > 3.0:
                        target_angle = __import__("math").atan2(self._vel[1], self._vel[0])
                        target_jump = 1.0 + min(0.3, mag * 0.005)
                    else:
                        target_angle = -3.0 * 3.14159 / 4.0
                        target_jump = 1.0
                        
                    # Smooth angle interpolation with wrap around
                    diff = (target_angle - self._current_angle + 3.14159) % (2 * 3.14159) - 3.14159
                    self._current_angle += diff * 0.08
                    
                    # Smooth jump interpolation
                    self._jump_scale += (target_jump - self._jump_scale) * 0.25
        # An override-redirect window is never restacked by the window manager,
        # so anything mapped after it (a new terminal, a focused app) would
        # otherwise bury it. Keep it pinned to the very top of the stack.
        window = self.get_window()
        if window is not None:
            window.raise_()
        if self._display_speech != self._target_speech:
            if self._target_speech.startswith(self._display_speech):
                # Speed: 0.8 chars per frame at 30fps ~= 24 chars/sec (matches speaking rate)
                if self._typewriter_float < len(self._display_speech):
                    self._typewriter_float = float(len(self._display_speech))
                self._typewriter_float += 0.8
                new_len = int(self._typewriter_float)
                if new_len > len(self._target_speech):
                    new_len = len(self._target_speech)
                self._display_speech = self._target_speech[:new_len]
            else:
                self._display_speech = ""
                self._typewriter_float = 0.0
        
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
        x = self._pos[0] - ox
        y = self._pos[1] - oy
        scale = float(self.cfg.get("ui.companion_size", 30)) / 17.0
        elapsed = time.monotonic() - self._t0
        red, green, blue = STATE_COLOURS.get(self.state, STATE_COLOURS["idle"])

        breathe = 1.0
        if self.state in ("listening", "agent_listening"):
            breathe = 1.0 + 0.10 * (0.5 + 0.5 * math.sin(elapsed * 7)) + self._level * 0.12
        elif self.state == "speaking":
            breathe = 1.0 + 0.05 * (0.5 + 0.5 * math.sin(elapsed * 5))

        # The user's video showed a glowing red dot instead of an arrow or triangle.
        
        # Trail animation removed as requested

        ctx.save()
        ctx.translate(x, y)
        ctx.scale(scale * breathe * getattr(self, '_jump_scale', 1.0), scale * breathe * getattr(self, '_jump_scale', 1.0))


        # Glowing vibrant cursor
        if self.state in ("agent", "agent_listening"):
            red, green, blue = 1.0, 0.2, 0.2
        else:
            red, green, blue = 0.1, 0.5, 1.0

        if self.state in ("thinking", "agent"):
            self._draw_spinner(ctx, elapsed, red, green, blue)

        
        # Red equilateral triangle cursor pointing top-left
        ctx.rotate(-3.0 * 3.14159 / 4.0 + 3.14159 / 2.0 + self._bank)
        
        def path_triangle(scale_factor=1.0):
            ctx.new_path()
            ctx.move_to(0, 0)
            ctx.line_to(-6 * scale_factor, 10.39 * scale_factor)
            ctx.line_to(6 * scale_factor, 10.39 * scale_factor)
            ctx.close_path()
            


        # Soft blurred glow behind the cursor -- cairo has no blur filter, so
        # a radial gradient fading to transparent stands in for one.
        glow = cairo.RadialGradient(0, 7, 0, 0, 7, 15)
        glow.add_color_stop_rgba(0.0, red, green, blue, 0.4)
        glow.add_color_stop_rgba(1.0, red, green, blue, 0.0)
        ctx.set_source(glow)
        ctx.new_path()
        ctx.arc(0, 7, 15, 0, 2 * 3.14159)
        ctx.fill()

        # Triangle body, slightly translucent rather than fully opaque.
        path_triangle(1.0)
        ctx.set_source_rgba(red, green, blue, 0.85)
        ctx.fill_preserve()

        ctx.restore()
        
        # Dialog Bubble if there's speech text
        if self._display_speech:
            ctx.save()
            layout = PangoCairo.create_layout(ctx)
            layout.set_text(self._display_speech, -1)
            layout.set_width(450 * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            font_desc = Pango.FontDescription("-apple-system, BlinkMacSystemFont, 'SF Pro', sans-serif Bold 11")
            layout.set_font_description(font_desc)
            
            w, h = layout.get_pixel_size()
            
            pad_x, pad_y = 10, 6
            bubble_w = w + pad_x * 2
            bubble_h = h + pad_y * 2
            
            # Keep the bubble on the current monitor
            screen = self.get_screen()
            ox, oy = self._origin
            mon_id = screen.get_monitor_at_point(int(ox + x), int(oy + y))
            geom = screen.get_monitor_geometry(mon_id)

            mon_x = geom.x - ox
            mon_y = geom.y - oy
            mon_w = geom.width
            mon_h = geom.height

            # A generous bottom margin: browser chrome, taskbars and chat
            # compose boxes almost always live along the bottom edge, and a
            # 10px clamp still lands the bubble right on top of them.
            bottom_margin = 100

            def clamp(cx, cy):
                cx = max(mon_x + 10, min(cx, mon_x + mon_w - bubble_w - 10))
                cy = max(mon_y + 10, min(cy, mon_y + mon_h - bubble_h - bottom_margin))
                return cx, cy

            try:
                obstacles = [(ox2 - ox, oy2 - oy, ow2, oh2)
                            for ox2, oy2, ow2, oh2 in (self._obstacles() or [])]
            except Exception:
                obstacles = []

            def overlaps(cx, cy) -> bool:
                return any(cx < rx + rw and cx + bubble_w > rx
                          and cy < ry + rh and cy + bubble_h > ry
                          for rx, ry, rw, rh in obstacles)

            # Right of the cursor first (the usual spot), then left, above,
            # below -- first one clear of every drawn label wins.
            candidates = [
                (x + 30, y - h / 2 - pad_y),
                (x - 30 - bubble_w, y - h / 2 - pad_y),
                (x - bubble_w / 2, y - 50 - bubble_h),
                (x - bubble_w / 2, y + 50),
            ]
            bx, by = clamp(*candidates[0])
            for cand_x, cand_y in candidates:
                ccx, ccy = clamp(cand_x, cand_y)
                if not overlaps(ccx, ccy):
                    bx, by = ccx, ccy
                    break
                    
            # Apply drag offset
            bx += self._bubble_drag_offset[0]
            by += self._bubble_drag_offset[1]
            
            self._bubble_rect = (bx, by, bubble_w, bubble_h)

            radius = 12.0

            def _bubble_path(gx, gy, gw, gh, gr) -> None:
                ctx.new_path()
                ctx.arc(gx + gr, gy + gr, gr, 3.14159, 1.5 * 3.14159)
                ctx.arc(gx + gw - gr, gy + gr, gr, 1.5 * 3.14159, 0)
                ctx.arc(gx + gw - gr, gy + gh - gr, gr, 0, 0.5 * 3.14159)
                ctx.arc(gx + gr, gy + gh - gr, gr, 0.5 * 3.14159, 3.14159)
                ctx.close_path()

            # Soft blurred glow behind the bubble, standing in for a blur.
            for extra, layer_alpha in ((10.0, 0.05), (5.0, 0.10)):
                _bubble_path(bx - extra, by - extra, bubble_w + extra * 2, bubble_h + extra * 2, radius + extra)
                ctx.set_source_rgba(red, green, blue, layer_alpha)
                ctx.fill()

            # Draw blue/red bubble background, translucent rather than solid.
            _bubble_path(bx, by, bubble_w, bubble_h, radius)
            ctx.set_source_rgba(red, green, blue, 0.82)
            ctx.fill()

            # Draw white text
            # Draw white text
            ctx.set_source_rgba(1, 1, 1, 1)
            ctx.move_to(bx + pad_x, by + pad_y)
            PangoCairo.show_layout(ctx, layout)
            ctx.restore()
            
        # Update click region to ONLY include bubble if present
        try:
            region = cairo.Region()
            if self._display_speech and self._bubble_rect:
                bx, by, bw, bh = self._bubble_rect
                rect = cairo.RectangleInt(int(bx), int(by), int(bw), int(bh))
                region.union(cairo.Region(rect))
            self.input_shape_combine_region(region)
        except Exception:
            pass

        
        # Listening indicator inline next to the cursor
        if self.state in ("listening", "agent_listening"):
            self._draw_listening_bars(ctx, elapsed, x, y)

        return False

    def _draw_spinner(self, ctx, elapsed: float, red, green, blue) -> None:
        ctx.save()
        
        # Position slightly below and right of the cursor tip
        cx, cy = 18, 18
        radius = 8.0
        
        # Base faint ring
        ctx.set_source_rgba(red, green, blue, 0.2)
        ctx.set_line_width(2.5)
        ctx.arc(cx, cy, radius, 0, 2 * 3.14159)
        ctx.stroke()
        
        # Spinning colored arc
        speed = 6.0
        angle = (elapsed * speed) % (2 * 3.14159)
        
        # The arc length pulses for a modern organic feel
        arc_length = 3.14159 * 0.5 + 3.14159 * 0.25 * __import__("math").sin(elapsed * 4.0)
        
        ctx.set_source_rgba(red, green, blue, 0.9)
        ctx.arc(cx, cy, radius, angle, angle + arc_length)
        ctx.set_line_cap(__import__("cairo").LINE_CAP_ROUND)
        ctx.stroke()
        
        ctx.restore()

    def _draw_listening_bars(self, ctx, elapsed: float, anchor_x: float, anchor_y: float) -> None:
        """Voice Memos-style animated vertical bars shown while listening."""
        num_bars = 5  # macOS uses exactly 5 bars
        bar_w = 4.0
        bar_gap = 3.0
        max_h = 16.0
        min_h = 4.0
        total_w = num_bars * (bar_w + bar_gap) - bar_gap

        ctx.save()

        # Inline position: to the right of the triangle tip, vertically centered
        bx = anchor_x + 18.0
        by_center = anchor_y + 8.0

        # "Listening" label above the bars is NOT in the macOS version, removing it.

        # Animated bars — each with its own phase for organic feel
        active_level = 0.2 + 0.8 * self._level
        for i in range(num_bars):
            phase = i * 0.7 + elapsed * 5.5
            wave = math.sin(phase) * 0.6 + math.sin(phase * 1.7 + 1.0) * 0.4
            h = min_h + (max_h - min_h) * abs(wave) * active_level
            bx_i = bx + i * (bar_w + bar_gap)
            ctx.set_source_rgba(1.0, 0.2, 0.2, 0.9) # Solid red matching macOS
            
            # Draw rounded rectangles for the bars
            radius = bar_w / 2.0
            ctx.new_sub_path()
            ctx.arc(bx_i + radius, by_center - h/2.0 + radius, radius, math.pi, 1.5 * math.pi)
            ctx.arc(bx_i + bar_w - radius, by_center - h/2.0 + radius, radius, 1.5 * math.pi, 0)
            ctx.arc(bx_i + bar_w - radius, by_center + h/2.0 - radius, radius, 0, 0.5 * math.pi)
            ctx.arc(bx_i + radius, by_center + h/2.0 - radius, radius, 0.5 * math.pi, math.pi)
            ctx.close_path()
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

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    box.get_style_context().add_class("clicky-menu")
    box.set_border_width(4)
    for label, callback in items:
        if callback is None:
            sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            sep.get_style_context().add_class("clicky-menu-sep")
            box.pack_start(sep, False, False, 2)
            continue
        button = Gtk.Button(label=label)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.get_child().set_halign(Gtk.Align.START)
        button.get_style_context().add_class("clicky-menu-item")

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


def build_ask_dialog(on_submit) -> Gtk.Window:
    """A small cursor-anchored input dialog — same blurred glass look as the
    reply bubble, but with a text entry for the user to type a question.

    Call show_near_pointer() to position and open it.
    Returns the Gtk.Window; call window.hide() to close it.
    """
    window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    window.set_decorated(False)
    window.set_skip_taskbar_hint(True)
    window.set_skip_pager_hint(True)
    window.set_keep_above(True)
    window.set_type_hint(Gdk.WindowTypeHint.UTILITY)
    window.set_resizable(False)

    screen = window.get_screen()
    visual = screen.get_rgba_visual()
    if visual:
        window.set_visual(visual)
    window.set_app_paintable(True)

    def on_draw(widget, ctx):
        alloc = widget.get_allocation()
        w, h = alloc.width, alloc.height

        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()

        ctx.set_operator(cairo.OPERATOR_OVER)
        ctx.set_source_rgba(0.1, 0.5, 1.0, 1.0)

        radius = 12.0
        ctx.new_path()
        ctx.arc(radius, radius, radius, math.pi, 1.5 * math.pi)
        ctx.arc(w - radius, radius, radius, 1.5 * math.pi, 0)
        ctx.arc(w - radius, h - radius, radius, 0, 0.5 * math.pi)
        ctx.arc(radius, h - radius, radius, 0.5 * math.pi, math.pi)
        ctx.close_path()
        ctx.fill()
        return False

    window.connect("draw", on_draw)

    css = b"""
    .clicky-ask-entry {
        background-color: rgba(255, 255, 255, 0.15);
        color: #ffffff;
        border-radius: 8px;
        border: none;
        padding: 6px 10px;
        caret-color: #ffffff;
    }
    .clicky-ask-entry:focus {
        background-color: rgba(255, 255, 255, 0.25);
        box-shadow: none;
    }
    .clicky-ask-btn {
        background-color: transparent;
        color: #ffffff;
        border: none;
        border-radius: 8px;
        font-weight: bold;
    }
    .clicky-ask-btn:hover {
        background-color: rgba(255, 255, 255, 0.2);
    }
    """
    provider = Gtk.CssProvider()
    provider.load_from_data(css)
    Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)

    # ── layout ──────────────────────────────────────────────────────────────
    # Just a single row: entry + button
    outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    outer.set_border_width(8)

    entry = Gtk.Entry()
    entry.set_placeholder_text("Ask about what is on screen...")
    entry.get_style_context().add_class("clicky-ask-entry")
    entry.set_width_chars(28)
    outer.pack_start(entry, True, True, 0)

    send_btn = Gtk.Button(label="↵")
    send_btn.get_style_context().add_class("clicky-ask-btn")
    send_btn.set_relief(Gtk.ReliefStyle.NONE)
    outer.pack_start(send_btn, False, False, 0)

    window.add(outer)

    # ── behaviour ────────────────────────────────────────────────────────────
    def _submit(*_args) -> None:
        text = entry.get_text().strip()
        if not text:
            return
        entry.set_text("")
        window.hide()
        on_submit(text)

    entry.connect("activate", _submit)
    send_btn.connect("clicked", _submit)

    def _on_key(_widget, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            window.hide()
            return True
        return False

    window.connect("key-press-event", _on_key)
    window.connect("focus-out-event", lambda *_a: (window.hide(), False)[1])

    # ── pointer positioning helper ───────────────────────────────────────────
    def show_near_pointer() -> None:
        """Position the dialog near the current pointer position and show it."""
        window.show_all()
        # Get pointer position
        display = Gdk.Display.get_default()
        seat = display.get_default_seat() if display else None
        pointer = seat.get_pointer() if seat else None
        if pointer:
            _screen, px, py = pointer.get_position()
        else:
            px, py = 200, 200

        # Place the dialog slightly below-right of the cursor, keeping it on screen
        monitor = _screen.get_monitor_at_point(px, py) if pointer else 0
        geom = _screen.get_monitor_geometry(monitor) if pointer else None

        alloc = window.get_allocation()
        aw = alloc.width if alloc.width > 1 else 280
        ah = alloc.height if alloc.height > 1 else 50

        dx, dy = px + 20, py + 20
        if geom:
            if dx + aw > geom.x + geom.width:
                dx = px - aw - 10
            if dy + ah > geom.y + geom.height:
                dy = py - ah - 10
        window.move(dx, dy)
        window.present()
        entry.grab_focus()

    window.show_near_pointer = show_near_pointer  # type: ignore[attr-defined]
    return window
