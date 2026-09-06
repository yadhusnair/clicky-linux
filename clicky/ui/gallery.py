"""Image gallery.

When an answer references pictures -- a diagram it generated, screenshots it
cropped, files it found -- they open here rather than in an external viewer.
"""

from __future__ import annotations

from pathlib import Path

from .. import gtkcompat  # noqa: F401
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

from ..config import CACHE_HOME


class Gallery(Gtk.Window):
    def __init__(self, cfg):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.cfg = cfg
        self.paths: list[str] = []
        self.index = 0

        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_default_size(900, 620)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual:
            self.set_visual(visual)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.get_style_context().add_class("clicky-panel")
        self.add(box)

        self.caption = Gtk.Label(label="", xalign=0.5)
        self.caption.get_style_context().add_class("clicky-sub")
        self.caption.set_margin_top(10)
        box.pack_start(self.caption, False, False, 0)

        self.image = Gtk.Image()
        frame = Gtk.EventBox()
        frame.add(self.image)
        frame.connect("button-press-event", self._on_click)
        box.pack_start(frame, True, True, 0)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls.set_halign(Gtk.Align.CENTER)
        controls.set_margin_bottom(12)
        for label, handler in (("‹ prev", self.previous), ("next ›", self.next), ("close", self.hide)):
            button = Gtk.Button(label=label)
            button.get_style_context().add_class("clicky-btn")
            button.connect("clicked", lambda _w, cb=handler: cb())
            controls.pack_start(button, False, False, 0)
        box.pack_start(controls, False, False, 0)

        self.connect("key-press-event", self._on_key)
        self.connect("delete-event", lambda *_a: (self.hide(), True)[1])

    def _allowed_roots(self) -> list[Path]:
        roots = [CACHE_HOME.resolve()]
        workdir = self.cfg.get("backend.workdir")
        if workdir:
            roots.append(Path(workdir).expanduser().resolve())
        return roots

    def show_images(self, paths: list[str]) -> None:
        roots = self._allowed_roots()
        usable = []
        for raw in paths:
            try:
                resolved = Path(raw).expanduser().resolve()
            except OSError:
                continue
            if not resolved.is_file():
                continue
            if any(resolved == root or root in resolved.parents for root in roots):
                usable.append(str(resolved))
        if not usable:
            return
        GLib.idle_add(self._show_now, usable)

    def _show_now(self, paths: list[str]) -> bool:
        self.paths = paths
        self.index = 0
        self._render()
        self.show_all()
        self.present()
        return False

    def next(self) -> None:
        if self.paths:
            self.index = (self.index + 1) % len(self.paths)
            self._render()

    def previous(self) -> None:
        if self.paths:
            self.index = (self.index - 1) % len(self.paths)
            self._render()

    def _render(self) -> None:
        if not self.paths:
            return
        path = self.paths[self.index]
        allocation = self.get_allocation()
        max_w = max(320, allocation.width - 40)
        max_h = max(240, allocation.height - 110)
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, max_w, max_h, True)
        except GLib.Error:
            self.caption.set_text(f"could not open {Path(path).name}")
            return
        self.image.set_from_pixbuf(pixbuf)
        self.caption.set_text(f"{Path(path).name}   ({self.index + 1}/{len(self.paths)})")

    def _on_click(self, _widget, event) -> bool:
        if event.button == 1:
            self.next()
        elif event.button == 3:
            self.previous()
        return True

    def _on_key(self, _widget, event) -> bool:
        if event.keyval in (Gdk.KEY_Escape, Gdk.KEY_q):
            self.hide()
        elif event.keyval in (Gdk.KEY_Right, Gdk.KEY_space):
            self.next()
        elif event.keyval == Gdk.KEY_Left:
            self.previous()
        return True
