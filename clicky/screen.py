"""Screen capture and monitor geometry.

Capture goes through GDK, so there is no dependency on scrot, maim or
gnome-screenshot. On X11 this reads the root window directly. On Wayland the
compositor blocks that, so we fall back to the XDG desktop portal helpers if
they exist, and say so plainly when nothing works.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import cairo

from . import gtkcompat  # noqa: F401  (pins GTK 3 before Gdk resolves)
from gi.repository import Gdk, GdkPixbuf  # noqa: E402

from .config import CACHE_HOME


@dataclass
class Shot:
    path: str
    width: int
    height: int
    origin_x: int = 0
    origin_y: int = 0
    monitor: int = 0

    def to_screen(self, nx: float, ny: float) -> tuple[int, int]:
        """Map a normalised (0..1) point from the agent back to screen pixels."""
        return (
            int(self.origin_x + nx * self.width),
            int(self.origin_y + ny * self.height),
        )


def is_wayland() -> bool:
    return (os.environ.get("XDG_SESSION_TYPE") == "wayland"
            or bool(os.environ.get("WAYLAND_DISPLAY")))


def monitor_geometry(index: int | None = None) -> tuple[int, int, int, int, int]:
    """Return (x, y, width, height, monitor_index) for a monitor."""
    display = Gdk.Display.get_default()
    if display is None:
        raise RuntimeError("no display: set DISPLAY or run inside a desktop session")

    count = display.get_n_monitors()
    monitor = None
    chosen = 0
    if index is None:
        seat = display.get_default_seat()
        pointer = seat.get_pointer() if seat else None
        if pointer:
            # get_position() returns (screen, x, y); follow the mouse.
            _screen, px, py = pointer.get_position()
            monitor = display.get_monitor_at_point(px, py)
    else:
        chosen = max(0, min(count - 1, index))
        monitor = display.get_monitor(chosen)

    if monitor is None:
        monitor = display.get_primary_monitor() or display.get_monitor(0)

    for i in range(count):
        if display.get_monitor(i) is monitor:
            chosen = i
            break

    rect = monitor.get_geometry()
    return rect.x, rect.y, rect.width, rect.height, chosen


def full_screen_geometry() -> tuple[int, int, int, int]:
    """Bounding box that covers every monitor."""
    display = Gdk.Display.get_default()
    if display is None:
        raise RuntimeError("no display available")
    x0 = y0 = 10**9
    x1 = y1 = -(10**9)
    for i in range(display.get_n_monitors()):
        rect = display.get_monitor(i).get_geometry()
        x0, y0 = min(x0, rect.x), min(y0, rect.y)
        x1, y1 = max(x1, rect.x + rect.width), max(y1, rect.y + rect.height)
    return x0, y0, x1 - x0, y1 - y0


def capture(target: str = "focused", scale_max_px: int = 1600,
            exclude_windows: list = ()) -> Shot | None:
    """Grab the screen and write a PNG into the cache directory.

    Must run on the GTK main thread; see clicky/mainloop.py.
    """
    for window in exclude_windows or ():
        try:
            window.hide()
        except Exception:
            pass
    if exclude_windows:
        _pump_events()
        time.sleep(0.12)

    try:
        return _capture_inner(target, scale_max_px)
    finally:
        for window in exclude_windows or ():
            try:
                window.show()
            except Exception:
                pass


def _capture_inner(target: str, scale_max_px: int) -> Shot | None:
    if str(target) == "all":
        x, y, width, height = full_screen_geometry()
        index = -1
    else:
        index = None
        if str(target).isdigit():
            index = int(target)
        x, y, width, height, index = monitor_geometry(index)

    pixbuf = _grab(x, y, width, height)
    if pixbuf is None:
        return None

    shot_w, shot_h = pixbuf.get_width(), pixbuf.get_height()
    longest = max(shot_w, shot_h)
    if scale_max_px and longest > scale_max_px:
        ratio = scale_max_px / longest
        pixbuf = pixbuf.scale_simple(int(shot_w * ratio), int(shot_h * ratio),
                                     GdkPixbuf.InterpType.BILINEAR)

    shots_dir = CACHE_HOME / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    path = shots_dir / f"shot-{int(time.time() * 1000)}.png"
    pixbuf.savev(str(path), "png", [], [])
    # Geometry stays in real screen pixels so overlay maths is unaffected by
    # the downscale we did purely to save tokens.
    return Shot(str(path), width, height, x, y, index)


def _grab(x: int, y: int, width: int, height: int):
    root = Gdk.get_default_root_window()
    if root is not None:
        try:
            pixbuf = Gdk.pixbuf_get_from_window(root, x, y, width, height)
            if pixbuf is not None:
                return pixbuf
        except Exception:
            pass
    return _grab_external(x, y, width, height)


def _grab_external(x: int, y: int, width: int, height: int):
    """Last resort for Wayland or a locked-down X server."""
    tmp = CACHE_HOME / "shots" / f"raw-{int(time.time() * 1000)}.png"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    attempts = []
    if shutil.which("grim"):
        attempts.append(["grim", "-g", f"{x},{y} {width}x{height}", str(tmp)])
    if shutil.which("spectacle"):
        attempts.append(["spectacle", "-b", "-n", "-f", "-o", str(tmp)])
    if shutil.which("gnome-screenshot"):
        attempts.append(["gnome-screenshot", "-f", str(tmp)])
    if shutil.which("import"):
        attempts.append(["import", "-window", "root", "-crop",
                         f"{width}x{height}+{x}+{y}", str(tmp)])
    for argv in attempts:
        try:
            subprocess.run(argv, check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if tmp.exists() and tmp.stat().st_size > 0:
                return GdkPixbuf.Pixbuf.new_from_file(str(tmp))
        except Exception:
            continue
    return None


def cleanup(path: str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def stitch(paths: list[str], out_path: str, horizontal: bool = False,
          cap_px: int = 2400) -> tuple[int, int] | None:
    """Paste a sequence of screenshots end to end into one image.

    Used for a scrolled capture: several viewports of the same window,
    stacked so the model sees a whole tall page in one go instead of one
    reply per screenful. Downscaled if the result would exceed `cap_px`
    on its long edge, same reasoning as the per-shot downscale in
    `capture()` -- a taller image still costs more vision tokens, so an
    unbounded stitch would defeat the point of doing this in one turn.
    """
    pixbufs = [GdkPixbuf.Pixbuf.new_from_file(p) for p in paths if Path(p).exists()]
    if not pixbufs:
        return None

    if horizontal:
        width = sum(pb.get_width() for pb in pixbufs)
        height = max(pb.get_height() for pb in pixbufs)
    else:
        width = max(pb.get_width() for pb in pixbufs)
        height = sum(pb.get_height() for pb in pixbufs)

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(surface)
    offset = 0
    for pb in pixbufs:
        x, y = (offset, 0) if horizontal else (0, offset)
        Gdk.cairo_set_source_pixbuf(ctx, pb, x, y)
        ctx.paint()
        offset += pb.get_width() if horizontal else pb.get_height()

    longest = max(width, height)
    if cap_px and longest > cap_px:
        ratio = cap_px / longest
        result = Gdk.pixbuf_get_from_surface(surface, 0, 0, width, height)
        result = result.scale_simple(max(1, int(width * ratio)), max(1, int(height * ratio)),
                                     GdkPixbuf.InterpType.BILINEAR)
        result.savev(out_path, "png", [], [])
        return result.get_width(), result.get_height()

    surface.write_to_png(out_path)
    return width, height


def _pump_events() -> None:
    from gi.repository import Gtk
    while Gtk.events_pending():
        Gtk.main_iteration_do(False)
