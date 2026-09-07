"""The click-through drawing layer.

A borderless, always-on-top, transparent window covering every monitor. Its
input shape is empty, so clicks, scrolls and keystrokes pass straight through to
whatever is underneath while Clicky draws over the top.

Each marker flies in from off to the side, lands on its target, and pulses. When
several arrive at once they land one after another rather than all together, so
the eye can follow them.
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
from .shape import items_region

FRAME_MS = 16          # 60fps while something is animating
FLY_SECONDS = 0.42     # how long a marker takes to reach its target
STAGGER_SECONDS = 0.16 # gap between consecutive markers landing

# The only four accent colours in the system, used interchangeably by
# purpose rather than an arbitrary rotation: blue is the normal/talk-mode
# default, red marks agent-mode work, green marks a teaching walkthrough,
# and yellow marks any additional simultaneous cursor/marker beyond the
# primary one.
BLUE = "#3ba7ff"
RED = "#ff5c5c"
GREEN = "#2ecc71"
YELLOW = "#f5c542"

DEFAULT_ACCENT = BLUE
MODE_ACCENTS = {"agent": RED}

# Markers beyond the first in a batch all use this, so several points/boxes/
# lines on screen at once still read as distinct from the primary one.
AUTO_PALETTE = (YELLOW,)


def parse_rgb(hex_colour: str, fallback: tuple[float, float, float] = (0.49, 0.36, 1.0)):
    value = (hex_colour or "").lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        return fallback
    try:
        return tuple(int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore
    except ValueError:
        return fallback


def ease_out(t: float) -> float:
    """Fast at first, gently settling: the motion a thrown pointer makes."""
    t = max(0.0, min(1.0, t))
    return 1.0 - pow(1.0 - t, 3)


class Overlay(Gtk.Window):
    def __init__(self, accent: str = DEFAULT_ACCENT):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.accent = parse_rgb(accent)
        self._items: list[dict] = []
        self._tick_id: int | None = None
        self._started = 0.0
        self._ttl = 12.0

        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.stick()

        self._dragged_item = None
        self._drag_start_ptr = (0.0, 0.0)
        self._drag_start_offset = [0.0, 0.0]
        
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.connect("button-press-event", self._on_button_press)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("button-release-event", self._on_button_release)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self._composited = visual is not None and screen.is_composited()
        screen.connect("composited-changed", self._on_composited_changed)

        self.connect("draw", self._on_draw)
        self.connect("realize", self._on_realize)

        self._reposition()


    def _on_button_press(self, widget, event):
        if event.button == 1:
            for item in self._items:
                rect = item.get("label_rect")
                if rect:
                    bx, by, bw, bh = rect
                    if bx <= event.x <= bx + bw and by <= event.y <= by + bh:
                        self._dragged_item = item
                        self._drag_start_ptr = (event.x, event.y)
                        self._drag_start_offset = list(item.setdefault("drag_offset", [0.0, 0.0]))
                        # Keep it alive forever while dragging
                        self._ttl = max(self._ttl, (time.monotonic() - self._started) + 120.0)
                        return True
        return False

    def _on_motion(self, widget, event):
        if self._dragged_item:
            dx = event.x - self._drag_start_ptr[0]
            dy = event.y - self._drag_start_ptr[1]
            self._dragged_item["drag_offset"][0] = self._drag_start_offset[0] + dx
            self._dragged_item["drag_offset"][1] = self._drag_start_offset[1] + dy
            self.queue_draw()
            return True
        return False

    def _on_button_release(self, widget, event):
        if event.button == 1 and self._dragged_item:
            self._dragged_item = None
            return True
        return False

    # ------------------------------------------------------------- lifecycle


    def _reposition(self) -> None:
        x, y, width, height = full_screen_geometry()
        self._origin = (x, y)
        self.set_default_size(width, height)
        self.move(x, y)
        self.resize(width, height)

    def _on_realize(self, *_args) -> None:
        self.get_window().set_override_redirect(True)
        self._make_click_through()

    def _on_composited_changed(self, screen) -> None:
        self._composited = screen.get_rgba_visual() is not None and screen.is_composited()
        if self._items:
            self._apply_shape()

    def _make_click_through(self) -> None:
        try:
            self.input_shape_combine_region(cairo.Region())  # empty: nothing is clickable
        except Exception:
            pass

    def _apply_shape(self) -> None:
        """Without a compositor, keep only the pixels we are about to draw on."""
        if self.get_window() is None:
            return
        if self._composited:
            self.shape_combine_region(None)
            return
        allocation = self.get_allocation()
        self.shape_combine_region(
            items_region(self._items, self._origin,
                         (allocation.width or 1, allocation.height or 1)))

    # ----------------------------------------------------------------- public

    def show_annotation(self, annotation, shot, mode: str = "talk") -> None:
        """Draw everything one agent reply asked for."""
        self.show_items([marker.to_screen(shot) for marker in annotation.markers],
                        ttl=annotation.ttl, default_accent=MODE_ACCENTS.get(mode))

    def add_annotation(self, markers: list, shot, ttl: float = 12.0, mode: str = "talk") -> None:
        """Add markers to what is already on screen, for streamed replies."""
        self.add_items([marker.to_screen(shot) for marker in markers], ttl=ttl,
                       default_accent=MODE_ACCENTS.get(mode))

    def show_items(self, items: list[dict], ttl: float = 12.0, default_accent: str | None = None) -> None:
        if not items:
            self.clear()
            return
        self._reposition()
        self._items = [self._prepare(item, index, default_accent) for index, item in enumerate(items)]
        self._ttl = max(1.0, float(ttl))
        self._started = time.monotonic()
        self._present()

    def add_items(self, items: list[dict], ttl: float = 12.0, default_accent: str | None = None) -> None:
        if not items:
            return
        if not self._items:
            self.show_items(items, ttl, default_accent)
            return
        # Extend the lifetime so early markers do not vanish while it is still
        # talking about them.
        self._ttl = max(self._ttl, (time.monotonic() - self._started) + ttl)
        offset = len(self._items)
        for index, item in enumerate(items):
            prepared = self._prepare(item, offset + index, default_accent)
            prepared["born"] = time.monotonic() - self._started
            self._items.append(prepared)
        self._present()

    def point_at(self, x: int, y: int, label: str = "", ttl: float = 12.0,
                 accent: str = "") -> None:
        """Absolute-pixel pointing, used by the local bridge."""
        self.show_items([{"kind": "point", "x": int(x), "y": int(y),
                          "label": label, "accent": accent}], ttl)

    def clear(self) -> None:
        self._items = []
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None
        self.hide()

    @property
    def showing(self) -> bool:
        return bool(self._items)

    def label_rects(self) -> list[tuple[float, float, float, float]]:
        """Rough (x, y, w, h) bounding boxes, in absolute screen pixels, of
        every label currently drawn -- so other widgets (the buddy's own
        speech bubble) can steer clear of them instead of overlapping."""
        rects = []
        for item in self._items:
            label = item.get("label") or ""
            if not label:
                continue
            kind = item.get("kind", "point")
            w, h = 11 * len(label) + 24, 34
            if kind == "box":
                x, y = item["x"], item["y"] - 30
            elif kind in ("line", "arc"):
                x2, y2 = item.get("x2", item["x"]), item.get("y2", item["y"])
                x, y = (item["x"] + x2) / 2, (item["y"] + y2) / 2
            elif kind == "circle":
                x, y = item["x"], item["y"] - item.get("w", 0) - 22
            else:  # point, text
                x, y = item["x"], item["y"]
            rects.append((x - 8, y - h / 2, w, h))
        return rects

    # ---------------------------------------------------------------- drawing

    def _prepare(self, item: dict, index: int, default_accent: str | None = None) -> dict:
        prepared = dict(item)
        prepared.setdefault("kind", "point")
        accent = item.get("accent") or ""
        if accent:
            prepared["colour"] = parse_rgb(accent, self.accent)
        elif index == 0:
            prepared["colour"] = parse_rgb(default_accent, self.accent) if default_accent else self.accent
        else:
            prepared["colour"] = parse_rgb(AUTO_PALETTE[(index - 1) % len(AUTO_PALETTE)])
        prepared["born"] = index * STAGGER_SECONDS

        seat = self.get_display().get_default_seat()
        pointer = seat.get_pointer() if seat else None
        if pointer:
            _screen, mx, my = pointer.get_position()
            prepared["start_x"] = float(mx)
            prepared["start_y"] = float(my)
        else:
            prepared["start_x"] = item.get("x", 0.0)
            prepared["start_y"] = item.get("y", 0.0)
            
        return prepared

    def _present(self) -> None:
        self.show_all()
        window = self.get_window()
        if window is not None:
            window.raise_()
        self._make_click_through()
        self._apply_shape()
        if self._tick_id is None:
            self._tick_id = GLib.timeout_add(FRAME_MS, self._tick)

    def _tick(self) -> bool:
        for item in self._items:
            offset = item.setdefault("drag_offset", [0.0, 0.0])
            if item is not self._dragged_item:
                offset[0] += (0.0 - offset[0]) * 0.15
                offset[1] += (0.0 - offset[1]) * 0.15

        if not self._items:
            self._tick_id = None
            self.hide()
            return False
        # No auto-expiry: a drawing stays up until the user clears it
        # themselves (menu, dismiss hotkey, or the clear-drawing hotkey),
        # not on a timer.
        self.queue_draw()
        return True

    def _draw_overlay_cursor(self, ctx, x, y, r, g, b, alpha=1.0, scale=1.0):
        ctx.save()
        ctx.translate(x, y)
        ctx.scale(scale, scale)
        ctx.rotate(math.radians(-45))
        ctx.new_path()
        ctx.move_to(0, 0)
        ctx.line_to(-6, 10.39)
        ctx.line_to(6, 10.39)
        ctx.close_path()
        ctx.set_source_rgba(r, g, b, alpha)
        ctx.fill_preserve()
        ctx.set_source_rgba(1, 1, 1, alpha * 0.5)
        ctx.set_line_width(1.5)
        ctx.stroke()
        ctx.restore()

    def _point_label_pos(self, item: dict) -> tuple[float, float]:
        """Where a POINT/TEXT/CURSOR marker's label should rest: clear of the
        actual thing being pointed at (which has real on-screen size we don't
        know exactly, so we keep a buffer around it) and clear of the screen
        edges, instead of a fixed offset that a normal-sized label can easily
        overlap the target with."""
        dsx, dsy = item["x"], item["y"]
        label = item.get("label") or ""
        # Cheap width/height estimate -- the real Pango layout is measured
        # later in _draw_label, but we need a number now to pick a side.
        est_w = 11 * len(label) + 20
        est_h = 30
        clearance = 22  # how far from the target the label's own edge must stay

        alloc = self.get_allocation()
        aw = alloc.width or 1920
        ah = alloc.height or 1080

        if dsy - clearance - est_h > 10:
            lpy = dsy - clearance - est_h / 2.0   # room above: rest there
        elif dsy + clearance + est_h < ah - 10:
            lpy = dsy + clearance + est_h / 2.0   # no room above: flip below
        else:
            lpy = max(10 + est_h / 2.0, min(dsy, ah - 10 - est_h / 2.0))

        lpx = dsx
        if lpx + est_w > aw - 10:
            lpx = aw - 10 - est_w
        lpx = max(10.0, lpx)
        return lpx, lpy

    def _on_draw(self, _widget, ctx: cairo.Context) -> bool:
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)
        if not self._items:
            return False

        elapsed = time.monotonic() - self._started

        for index, item in enumerate(self._items):
            age = elapsed - item["born"]
            if age < 0:
                continue

            # No ttl-based fade-out: a drawing stays fully visible until the
            # user clears it themselves, not on a timer.
            alpha = 1.0


            kind = item.get("kind", "point")
            
            # Setup Timeline
            t1, t2, t3 = 0.4, 0.9, 1.3
            
            sx, sy = item.get("start_x", item.get("x", 0.0)), item.get("start_y", item.get("y", 0.0))
            
            if kind == "box":
                dsx, dsy = item["x"], item["y"]
                dex, dey = item["x"] + item.get("width", 50), item["y"] + item.get("height", 50)
                lpx, lpy = item["x"] + item.get("width", 50)/2, item["y"] - 30
            elif kind == "line":
                dsx, dsy = item["x"], item["y"]
                dex, dey = item.get("x2", item["x"]), item.get("y2", item["y"])
                lpx, lpy = (dsx+dex)/2, (dsy+dey)/2 - 30
            elif kind == "circle":
                r = item.get("width", 20)
                dsx, dsy = item["x"], item["y"] - r
                dex, dey = item["x"], item["y"] + r
                lpx, lpy = item["x"], item["y"] - r - 22
            else:
                dsx, dsy = item["x"], item["y"]
                dex, dey = dsx, dsy
                lpx, lpy = self._point_label_pos(item)

            cursor_x, cursor_y = sx, sy
            draw_progress = 0.0
            label_progress = 0.0
            pulse = (0.5 + 0.5 * math.sin(age * 5.0))
            
            if age < t1:
                p = ease_out(age / t1)
                cursor_x = sx + (dsx - sx) * p
                cursor_y = sy + (dsy - sy) * p
                draw_progress = 0.0
            elif age < t2:
                p = ease_out((age - t1) / (t2 - t1))
                cursor_x = dsx + (dex - dsx) * p
                cursor_y = dsy + (dey - dsy) * p
                draw_progress = p
            elif age < t3:
                p = ease_out((age - t2) / (t3 - t2))
                cursor_x = dex + (lpx - dex) * p
                cursor_y = dey + (lpy - dey) * p
                draw_progress = 1.0
            else:
                cursor_x, cursor_y = lpx, lpy
                draw_progress = 1.0
                label_progress = min(1.0, (age - t3) / 0.3)
                
            # Draw the item based on draw_progress!
            if kind == "box":
                self._draw_box(ctx, item["x"], item["y"], item.get("width", 50) * max(0.01, draw_progress), item.get("height", 50) * max(0.01, draw_progress), item, alpha, pulse, draw_progress)
            elif kind == "line":
                self._draw_line(ctx, dsx, dsy, cursor_x, cursor_y, item, alpha, draw_progress)
            elif kind == "arc":
                self._draw_arc(ctx, dsx, dsy, cursor_x, cursor_y, item.get("width", 0.2), item, alpha, draw_progress)
            elif kind == "circle":
                self._draw_circle(ctx, item["x"], item["y"], item.get("width", 20) * draw_progress, item, alpha, pulse, draw_progress)
            elif kind == "point":
                self._draw_point(ctx, dsx, dsy, item, alpha, pulse, draw_progress)
            elif kind == "text":
                self._draw_text(ctx, dsx, dsy, item, alpha, draw_progress)

            # Draw the ghost sub-cursor!
            red, green, blue = item["colour"]
            
            cursor_alpha = alpha
            if age > t3:
                cursor_alpha = alpha * max(0.0, 1.0 - (age - t3) / 0.5)
                
            if cursor_alpha > 0.01:
                self._draw_overlay_cursor(ctx, cursor_x, cursor_y, red, green, blue, alpha=cursor_alpha)
            
            # Draw label if it's time
            if age >= t2 and item.get("label"):
                tx, ty = dsx, dsy
                if kind == "box":
                    tx, ty = dsx + (dex - dsx)/2.0, dsy + (dey - dsy)/2.0
                elif kind == "line":
                    tx, ty = (dsx + dex)/2.0, (dsy + dey)/2.0
                elif kind == "circle":
                    tx, ty = dsx, dsy + item.get("width", 20)
                elif kind == "arc":
                    tx, ty = dsx + (dex - dsx)/2.0, dsy + (dey - dsy)/2.0
                    
                self._draw_label(ctx, lpx, lpy, item["label"], alpha * label_progress, (red, green, blue), item=item, align_center_y=True, target_pos=(tx, ty))

        try:
            region = cairo.Region()
            for item in self._items:
                rect = item.get("label_rect")
                if rect:
                    bx, by, bw, bh = rect
                    region.union(cairo.Region(cairo.RectangleInt(int(bx), int(by), int(bw), int(bh))))
            self.input_shape_combine_region(region)
        except Exception:
            pass

        return False

        elapsed = time.monotonic() - self._started
        fade = self._fade(elapsed)
        ox, oy = self._origin

        for item in self._items:
            age = elapsed - item.get("born", 0.0)
            if age < 0:
                continue
            entry = ease_out(age / FLY_SECONDS)
            pulse = 0.5 + 0.5 * math.sin(age * 4.0)
            alpha = fade * min(1.0, age / 0.12)
            kind = item.get("kind", "point")
            if kind == "point":
                self._draw_pointer(ctx, item["x"] - ox, item["y"] - oy, item, alpha, pulse, entry)
            elif kind == "click":
                self._draw_click(ctx, item["x"] - ox, item["y"] - oy, age)
            elif kind == "drag":
                self._draw_drag(ctx, item["x"] - ox, item["y"] - oy, item.get("dx", 0) - ox, item.get("dy", 0) - oy, age)
            elif kind == "line":
                self._draw_line(ctx, item["x"] - ox, item["y"] - oy,
                                item.get("x2", item["x"]) - ox, item.get("y2", item["y"]) - oy,
                                item, alpha, entry)
            elif kind == "arc":
                self._draw_arc(ctx, item["x"] - ox, item["y"] - oy,
                               item.get("x2", item["x"]) - ox, item.get("y2", item["y"]) - oy,
                               item.get("bulge", 0.0), item, alpha, entry)
            elif kind == "circle":
                self._draw_circle(ctx, item["x"] - ox, item["y"] - oy, item.get("w", 0),
                                  item, alpha, pulse, entry)
            elif kind == "text":
                if item.get("label"):
                    self._draw_label(ctx, item["x"] - ox, item["y"] - oy, item["label"], alpha,
                                     item["colour"], align_center_y=True)
            else:
                self._draw_box(ctx, item["x"] - ox, item["y"] - oy, item.get("w", 0), item.get("h", 0), item, alpha, pulse, entry)
        return False

    def _fade(self, elapsed: float) -> float:
        remaining = self._ttl - elapsed
        return max(0.0, min(1.0, remaining / 0.8))

    def _draw_point(self, ctx, x, y, item, alpha, pulse, entry) -> None:
        red, green, blue = item.get("colour") or self.accent
        # Just a glowing spot
        radius = 15.0 * entry
        ctx.save()
        ctx.set_source_rgba(red, green, blue, alpha * 0.1 * pulse)
        ctx.arc(x, y, radius + 10, 0, 2 * 3.14159)
        ctx.fill()
        
        ctx.set_source_rgba(red, green, blue, alpha * entry)
        ctx.arc(x, y, radius, 0, 2 * 3.14159)
        ctx.fill()
        ctx.restore()

    def _draw_box(self, ctx, x, y, width, height, item, alpha, pulse, entry) -> None:
        red, green, blue = item["colour"]
        # Grow out from the centre as it lands.
        scale = 0.85 + 0.15 * entry
        cx, cy = x + width / 2.0, y + height / 2.0
        width, height = width * scale, height * scale
        x, y = cx - width / 2.0, cy - height / 2.0

        radius = 20.0
        
        # Outer soft glow
        ctx.set_source_rgba(red, green, blue, alpha * 0.1 * pulse)
        self._rounded_rect(ctx, x - 4, y - 4, width + 8, height + 8, radius + 4)
        ctx.fill()
        
        self._rounded_rect(ctx, x, y, width, height, radius)
        ctx.set_source_rgba(red, green, blue, alpha * 0.08 * entry)
        ctx.fill()
        
        self._rounded_rect(ctx, x, y, width, height, radius)
        ctx.set_source_rgba(red, green, blue, alpha * (0.8 + 0.2 * pulse))
        ctx.set_line_width(3.5)
        ctx.stroke()
        
        self._rounded_rect(ctx, x, y, width, height, radius)
        ctx.set_source_rgba(1, 1, 1, alpha * 0.3)
        ctx.set_line_width(1.0)
        ctx.stroke()


    def _draw_line(self, ctx, x1, y1, x2, y2, item, alpha, entry) -> None:
        red, green, blue = item["colour"]
        # Draw as if being sketched: the stroke grows from the start point to
        # the end point rather than popping in all at once.
        cur_x = x1 + (x2 - x1) * entry
        cur_y = y1 + (y2 - y1) * entry

        ctx.save()
        ctx.set_source_rgba(red, green, blue, alpha * 0.9)
        ctx.set_line_width(3.0)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.move_to(x1, y1)
        ctx.line_to(cur_x, cur_y)
        ctx.stroke()
        ctx.restore()



    def _draw_arc(self, ctx, x1, y1, x2, y2, bulge, item, alpha, entry) -> None:
        red, green, blue = item["colour"]
        # A cubic bezier with both control points at the same offset point
        # traces a single smooth curve rather than an S-shape.
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        perp_x, perp_y = -dy / length, dx / length
        offset = bulge * length
        mid_x = (x1 + x2) / 2.0 + perp_x * offset
        mid_y = (y1 + y2) / 2.0 + perp_y * offset
        reveal = min(1.0, entry * 1.4)

        ctx.save()
        ctx.set_source_rgba(red, green, blue, alpha * 0.9 * reveal)
        ctx.set_line_width(3.0)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.move_to(x1, y1)
        ctx.curve_to(mid_x, mid_y, mid_x, mid_y, x2, y2)
        ctx.stroke()
        ctx.restore()

        label = item.get("label") or ""
        if label and entry > 0.6:
            self._draw_label(ctx, mid_x, mid_y, label, alpha, (red, green, blue),
                             align_center_y=True)

    def _draw_circle(self, ctx, x, y, radius, item, alpha, pulse, entry) -> None:
        red, green, blue = item["colour"]
        radius = max(1.0, radius) * (0.85 + 0.15 * entry)

        ctx.save()
        ctx.set_source_rgba(red, green, blue, alpha * 0.12 * entry)
        ctx.arc(x, y, radius, 0, math.tau)
        ctx.fill()

        ctx.set_source_rgba(red, green, blue, alpha * (0.85 + 0.15 * pulse))
        ctx.set_line_width(3.0)
        ctx.arc(x, y, radius, 0, math.tau)
        ctx.stroke()
        ctx.restore()



    def _draw_label(self, ctx, x, y, text, alpha, colour, item=None, align_center_y=False, target_pos=None) -> None:
        red, green, blue = colour

        ctx.save()
        layout = PangoCairo.create_layout(ctx)
        layout.set_text(text, -1)
        layout.set_width(450 * Pango.SCALE)
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        font_desc = Pango.FontDescription("-apple-system, BlinkMacSystemFont, 'SF Pro', sans-serif 11")
        layout.set_font_description(font_desc)
        
        w, h = layout.get_pixel_size()
        
        pad_x, pad_y = 10, 6
        box_w = w + pad_x * 2
        box_h = h + pad_y * 2
        
        if align_center_y:
            y = y - box_h / 2.0
            
        allocation = self.get_allocation()
        x = min(max(4.0, x), max(4.0, allocation.width - box_w - 4))
        y = min(max(4.0, y), max(4.0, allocation.height - box_h - 4))
        
        origin_x, origin_y = x, y
        if item:
            offset = item.setdefault("drag_offset", [0.0, 0.0])
            x += offset[0]
            y += offset[1]
            item["label_rect"] = (x, y, box_w, box_h)
            
            # Draw tail connecting to target position
            ctx.set_source_rgba(red, green, blue, alpha)
            ctx.set_line_width(2.0)
            
            # Target is the object being highlighted
            tx, ty = target_pos if target_pos else (origin_x + box_w/2.0, origin_y + box_h/2.0)
            
            ctx.move_to(tx, ty)
            
            # Draw a nice clean curve that doesn't mess with the label text
            ctrl1_x = tx
            ctrl1_y = y + box_h/2.0
            ctrl2_x = x + box_w/2.0
            ctrl2_y = ty
            ctx.curve_to(ctrl1_x, ctrl1_y, ctrl2_x, ctrl2_y, x + box_w/2.0, y + box_h/2.0)
            ctx.stroke()

        # Draw blue bubble background

        ctx.set_source_rgba(red, green, blue, alpha)
        
        # Rounded rectangle
        radius = 8.0
        ctx.new_path()
        ctx.arc(x + radius, y + radius, radius, math.pi, 1.5 * math.pi)
        ctx.arc(x + box_w - radius, y + radius, radius, 1.5 * math.pi, 0)
        ctx.arc(x + box_w - radius, y + box_h - radius, radius, 0, 0.5 * math.pi)
        ctx.arc(x + radius, y + box_h - radius, radius, 0.5 * math.pi, math.pi)
        ctx.close_path()
        ctx.fill()
        
        # Draw white text
        ctx.set_source_rgba(1, 1, 1, alpha)
        ctx.move_to(x + pad_x, y + pad_y)
        PangoCairo.show_layout(ctx, layout)
        ctx.restore()

    @staticmethod
    def _rounded_rect(ctx, x, y, width, height, radius) -> None:
        radius = max(0.0, min(radius, width / 2, height / 2))
        ctx.new_sub_path()
        ctx.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
        ctx.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
        ctx.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
        ctx.arc(x + radius, y + radius, radius, math.pi, 1.5 * math.pi)
        ctx.close_path()

    def _draw_click(self, ctx, x, y, age: float) -> None:
        # A quick, elegant click pop
        duration = 0.35
        if age > duration:
            return
            
        progress = age / duration
        # Eased out radius: grows quickly then slows down
        eased_out = progress * (2.0 - progress)
        radius = 2.0 + eased_out * 12.0
        alpha = 1.0 - (progress ** 1.5)
        
        ctx.save()
        # Clean vibrant blue click ring
        ctx.set_source_rgba(0.2, 0.6, 1.0, alpha)
        ctx.set_line_width(2.5)
        ctx.arc(x, y, radius, 0, math.tau)
        ctx.stroke()
        
        # Solid center
        ctx.set_source_rgba(1.0, 1.0, 1.0, alpha * 0.8)
        ctx.arc(x, y, radius * 0.4, 0, math.tau)
        ctx.fill()
        ctx.restore()

    def _draw_drag(self, ctx, x1, y1, x2, y2, age: float) -> None:
        # A dashed/solid orange arrow for drag animations
        if age > 3.0:
            return
            
        progress = min(1.0, age / 0.5)  # Animate the line drawing over 0.5s
        fade = 1.0 if age < 2.5 else 1.0 - ((age - 2.5) / 0.5)
        
        dx = x2 - x1
        dy = y2 - y1
        curr_x = x1 + dx * progress
        curr_y = y1 + dy * progress
        
        ctx.save()
        # Orange glowing drag line
        ctx.set_source_rgba(1.0, 0.5, 0.0, 0.8 * fade)
        ctx.set_line_width(6.0)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.move_to(x1, y1)
        ctx.line_to(curr_x, curr_y)
        ctx.stroke()
        
        # Arrowhead at the current position
        if progress > 0.05:
            angle = math.atan2(dy, dx)
            head = 15.0
            ctx.set_source_rgba(1.0, 0.5, 0.0, fade)
            ctx.move_to(curr_x, curr_y)
            ctx.line_to(curr_x - head * math.cos(angle - 0.4),
                        curr_y - head * math.sin(angle - 0.4))
            ctx.line_to(curr_x - head * math.cos(angle + 0.4),
                        curr_y - head * math.sin(angle + 0.4))
            ctx.close_path()
            ctx.fill()
            
        ctx.restore()
