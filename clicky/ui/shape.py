"""Shape masks for window managers with no compositor.

With a compositor running, an RGBA window's transparent pixels simply show what
is behind them. Without one (bare i3, openbox, or a stray Xvfb), those pixels
paint opaque black and a full-screen overlay would black out the desktop. The
fallback is an X11 shape mask: cut the window down to only the pixels we
actually draw, so everything else is not part of the window at all.
"""

from __future__ import annotations

import math

import cairo


def circle_region(width: int, height: int, margin: int = 0) -> cairo.Region:
    """A circle inscribed in the window, built from one rectangle per scanline."""
    region = cairo.Region()
    cx, cy = width / 2.0, height / 2.0
    radius = max(1.0, min(cx, cy) - margin)
    for y in range(height):
        dy = y + 0.5 - cy
        if abs(dy) > radius:
            continue
        half = math.sqrt(max(0.0, radius * radius - dy * dy))
        x0 = max(0, int(math.floor(cx - half)))
        span = min(int(math.ceil(half * 2)), width - x0)
        if span > 0:
            region.union(cairo.RectangleInt(x0, y, span, 1))
    return region


def items_region(items: list[dict], origin: tuple[int, int],
                 bounds: tuple[int, int]) -> cairo.Region:
    """A loose bounding region around everything the overlay is about to draw."""
    region = cairo.Region()
    ox, oy = origin
    max_w, max_h = bounds

    def add(x: float, y: float, width: float, height: float) -> None:
        x0 = max(0, int(x))
        y0 = max(0, int(y))
        x1 = min(max_w, int(x + width))
        y1 = min(max_h, int(y + height))
        if x1 > x0 and y1 > y0:
            region.union(cairo.RectangleInt(x0, y0, x1 - x0, y1 - y0))

    # These margins are deliberately generous. Guessing the exact ink extent of
    # an arrow plus a text pill goes wrong in the corners, where the label gets
    # pushed back on screen, and a clipped label is worse than a slightly larger
    # opaque patch on the handful of desktops that do not composite.
    for item in items:
        x = item["x"] - ox
        y = item["y"] - oy
        kind = item["kind"]
        if kind == "point":
            # The arrow flies in from the upper left, so the region is
            # deliberately lopsided rather than a square centred on the target.
            add(x - 270, y - 270, 340, 340)
            label = item.get("label") or ""
            if label:
                add(x - 280, y - 290, 60 + 11 * len(label), 60)
        elif kind == "line":
            x2 = item.get("x2", item["x"]) - ox
            y2 = item.get("y2", item["y"]) - oy
            left, top = min(x, x2), min(y, y2)
            add(left - 40, top - 40, abs(x2 - x) + 80, abs(y2 - y) + 80)
            label = item.get("label") or ""
            if label:
                add((x + x2) / 2 - 20, (y + y2) / 2 - 40, 60 + 11 * len(label), 80)
        elif kind == "arc":
            x2 = item.get("x2", item["x"]) - ox
            y2 = item.get("y2", item["y"]) - oy
            bulge = abs(item.get("bulge", 0.0))
            chord = math.hypot(x2 - x, y2 - y)
            pad = 40 + int(bulge * chord)
            left, top = min(x, x2), min(y, y2)
            add(left - pad, top - pad, abs(x2 - x) + 2 * pad, abs(y2 - y) + 2 * pad)
            label = item.get("label") or ""
            if label:
                add((x + x2) / 2 - 20, (y + y2) / 2 - 40, 60 + 11 * len(label), 80)
        elif kind == "circle":
            r = item.get("w", 0)
            add(x - r - 20, y - r - 50, 2 * r + 40, 2 * r + 70)
        elif kind == "poly":
            points = item.get("points") or [(item["x"] + ox, item["y"] + oy)]
            xs = [p[0] - ox for p in points]
            ys = [p[1] - oy for p in points]
            pad = 40
            label = item.get("label") or ""
            extra = 60 if label else 0
            add(min(xs) - pad, min(ys) - pad - extra, max(xs) - min(xs) + 2 * pad,
                max(ys) - min(ys) + 2 * pad + extra)
        elif kind == "text":
            label = item.get("label") or ""
            add(x - 20, y - 40, 60 + 11 * len(label), 80)
        elif kind == "cursor":
            # Nothing persists here -- just the travelling ghost cursor passing
            # through -- so a small reservation is enough, unlike a real shape.
            add(x - 30, y - 30, 60, 60)
        else:
            add(x - 70, y - 90, item.get("w", 0) + 140, item.get("h", 0) + 180)
    return region
