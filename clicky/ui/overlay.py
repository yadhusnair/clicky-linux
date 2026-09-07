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

DEFAULT_ACCENT = "#7c5cff"

# Markers beyond the first in a batch rotate through these so that several
# points/boxes/lines on screen at once stay easy to tell apart at a glance,
# without the model having to think about colour at all.
AUTO_PALETTE = ("#3ba7ff", "#2ecc71", "#f5a623", "#ff5c8a", "#22d3ee")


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

    def _prepare(self, item: dict, index: int) -> dict:
        prepared = dict(item)
        prepared.setdefault("kind", "point")
        accent = item.get("accent") or ""
        if accent:
            prepared["colour"] = parse_rgb(accent, self.accent)
        elif index == 0:
            # The lone/first marker keeps the user's configured accent, so a
            # single point-at-one-thing reply looks exactly as it always has.
            prepared["colour"] = self.accent
        else:
            prepared["colour"] = parse_rgb(AUTO_PALETTE[(index - 1) % len(AUTO_PALETTE)])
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

    def _draw_pointer(self, ctx, x, y, item, alpha, pulse, entry) -> None:
        label = item.get("label") or ""
        red, green, blue = item.get("colour") or self.accent

        # 1. Draw triangle pointing up-left at (x,y)
        ctx.save()
        ctx.translate(x, y)
        
        # Tip at (0,0). Pointing up-left (-45 degrees).
        ctx.rotate(math.radians(-45))
        
        # Scale with entry animation
        scale_factor = 1.5 * entry
        ctx.new_path()
        ctx.move_to(0, 0)
        ctx.line_to(-6 * scale_factor, 10.39 * scale_factor)
        ctx.line_to(6 * scale_factor, 10.39 * scale_factor)
        ctx.close_path()
        
        ctx.set_source_rgba(red, green, blue, alpha * 0.95)
        ctx.fill_preserve()

        ctx.restore()

        if label:
            self._draw_label(ctx, x + 8 * entry, y, label, alpha, (red, green, blue),
                              align_center_y=True)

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
            self._draw_label(ctx, x, y - 30, item["label"], alpha, (red, green, blue))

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

        label = item.get("label") or ""
        if label and entry > 0.6:
            mid_x, mid_y = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            self._draw_label(ctx, mid_x, mid_y, label, alpha, (red, green, blue),
                              align_center_y=True)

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

        if item.get("label"):
            self._draw_label(ctx, x, y - radius - 22, item["label"], alpha, (red, green, blue))

    def _draw_label(self, ctx, x, y, text, alpha, colour, align_center_y=False) -> None:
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
