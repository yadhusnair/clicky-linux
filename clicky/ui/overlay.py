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
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from ..screen import full_screen_geometry
from .shape import items_region

FRAME_MS = 16          # 60fps while something is animating
FLY_SECONDS = 0.42     # how long a marker takes to reach its target
STAGGER_SECONDS = 0.16 # gap between consecutive markers landing

DEFAULT_ACCENT = "#7c5cff"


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

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self._composited = visual is not None and screen.is_composited()
        screen.connect("composited-changed", self._on_composited_changed)

        self.connect("draw", self._on_draw)
        self.connect("realize", self._on_realize)

        self._reposition()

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

    def show_annotation(self, annotation, shot) -> None:
        """Draw everything one agent reply asked for."""
        self.show_items([marker.to_screen(shot) for marker in annotation.markers],
                        ttl=annotation.ttl)

    def add_annotation(self, markers: list, shot, ttl: float = 12.0) -> None:
        """Add markers to what is already on screen, for streamed replies."""
        self.add_items([marker.to_screen(shot) for marker in markers], ttl=ttl)

    def show_items(self, items: list[dict], ttl: float = 12.0) -> None:
        if not items:
            self.clear()
            return
        self._reposition()
        self._items = [self._prepare(item, index) for index, item in enumerate(items)]
        self._ttl = max(1.0, float(ttl))
        self._started = time.monotonic()
        self._present()

    def add_items(self, items: list[dict], ttl: float = 12.0) -> None:
        if not items:
            return
        if not self._items:
            self.show_items(items, ttl)
            return
        # Extend the lifetime so early markers do not vanish while it is still
        # talking about them.
        self._ttl = max(self._ttl, (time.monotonic() - self._started) + ttl)
        offset = len(self._items)
        for index, item in enumerate(items):
            prepared = self._prepare(item, offset + index)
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

    # ---------------------------------------------------------------- drawing

    def _prepare(self, item: dict, index: int) -> dict:
        prepared = dict(item)
        prepared.setdefault("kind", "point")
        prepared["colour"] = parse_rgb(item.get("accent") or "", self.accent)
        prepared["born"] = index * STAGGER_SECONDS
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
        if not self._items:
            self._tick_id = None
            self.hide()
            return False
        if time.monotonic() - self._started > self._ttl:
            self._items = []
            self._tick_id = None
            self.hide()
            return False
        self.queue_draw()
        return True

    def _on_draw(self, _widget, ctx: cairo.Context) -> bool:
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)
        if not self._items:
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
            else:
                self._draw_box(ctx, item["x"] - ox, item["y"] - oy, item.get("w", 0), item.get("h", 0), item, alpha, pulse, entry)
        return False

    def _fade(self, elapsed: float) -> float:
        remaining = self._ttl - elapsed
        return max(0.0, min(1.0, remaining / 0.8))

    def _draw_pointer(self, ctx, x, y, item, alpha, pulse, entry) -> None:
        red, green, blue = item["colour"]
        label = item.get("label") or ""

        # The arrow starts up and to the left and flies in to the target.
        reach = 74.0 + pulse * 6.0
        travel = 150.0 * (1.0 - entry)
        tip_x = x - 20.0 - travel
        tip_y = y - 20.0 - travel
        tail_x = x - reach - travel
        tail_y = y - reach - travel

        if entry > 0.55:
            halo = (entry - 0.55) / 0.45
            for index, base in enumerate((26.0, 40.0)):
                radius = (base + pulse * 8.0) * halo
                ctx.set_source_rgba(red, green, blue, alpha * halo * (0.32 - index * 0.14))
                ctx.arc(x, y, radius, 0, math.tau)
                ctx.fill()

            ctx.set_source_rgba(red, green, blue, alpha * 0.95 * halo)
            ctx.set_line_width(3.0)
            ctx.arc(x, y, 16.0, 0, math.tau)
            ctx.stroke()

            ctx.set_source_rgba(1, 1, 1, alpha * halo)
            ctx.arc(x, y, 4.0, 0, math.tau)
            ctx.fill()

        # Apple Pencil style thick red marker stroke (no arrow head)
        red, green, blue = 1.0, 0.2, 0.3  # Override to bright red from the video
        
        ctx.set_source_rgba(red, green, blue, alpha * 0.8)
        ctx.set_line_width(8.0)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        
        ctx.move_to(tail_x, tail_y)
        
        # Elegant bezier curve from tail to tip
        cx1 = tail_x + (tip_x - tail_x) * 0.3
        cy1 = tail_y
        cx2 = tip_x
        cy2 = tail_y + (tip_y - tail_y) * 0.7
        ctx.curve_to(cx1, cy1, cx2, cy2, tip_x, tip_y)
        ctx.stroke()
        
        if label:
            self._draw_label(ctx, tail_x - 6, tail_y - 30, label, alpha)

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
        if item.get("label"):
            self._draw_label(ctx, x, y - 30, item["label"], alpha)

    def _draw_label(self, ctx, x, y, text, alpha) -> None:
        ctx.select_font_face("SF Pro Display", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        ctx.set_font_size(15)
        extents = ctx.text_extents(text)
        pad_x, pad_y = 11, 7
        box_w = extents.width + pad_x * 2
        box_h = extents.height + pad_y * 2

        allocation = self.get_allocation()
        x = min(max(4.0, x), max(4.0, allocation.width - box_w - 4))
        y = min(max(4.0, y), max(4.0, allocation.height - box_h - 4))

        self._rounded_rect(ctx, x, y, box_w, box_h, 12)
        # Bright red background to match the red marker line
        ctx.set_source_rgba(1.0, 0.2, 0.3, alpha * 0.95)
        ctx.fill()
        
        ctx.set_source_rgba(1, 1, 1, alpha)
        ctx.move_to(x + pad_x - extents.x_bearing, y + pad_y - extents.y_bearing)
        ctx.show_text(text)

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
        # A quick expanding ripple for a mouse click (like the FL Studio video)
        if age > 1.0:
            return
        
        progress = age / 1.0
        radius = 5.0 + progress * 40.0
        alpha = 1.0 - progress
        
        ctx.save()
        # Bright orange/yellow click ripple
        ctx.set_source_rgba(1.0, 0.7, 0.1, alpha * 0.8)
        ctx.set_line_width(4.0)
        ctx.arc(x, y, radius, 0, math.tau)
        ctx.stroke()
        
        ctx.set_source_rgba(1.0, 0.7, 0.1, alpha * 0.3)
        ctx.arc(x, y, radius, 0, math.tau)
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
