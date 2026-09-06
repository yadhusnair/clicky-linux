"""The background-agent tray.

A small stack of tiles pinned to the top-right corner of the focused monitor,
one per running/recently-finished background agent (clicky/agents.py). Click a
tile to expand it in place and see its live status line and log. Unlike
Overlay/Buddy this window is not full-screen and does not need a click-through
shape -- it is sized to its own content, like ChatPanel/Gallery, just anchored
to a corner instead of centred.
"""

from __future__ import annotations

import time

from .. import gtkcompat  # noqa: F401
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from ..screen import monitor_geometry

TICK_MS = 500
TILE_WIDTH = 260
MARGIN = 16
AUTO_DISMISS_SECONDS = 20.0

STATE_COLOURS = {
    "queued": "#8b8b9e",
    "running": "#ffb84d",
    "done": "#4dd88a",
    "error": "#ff6b6b",
}


class AgentTray(Gtk.Window):
    def __init__(self, manager):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.manager = manager
        manager.on_job_added = lambda job: GLib.idle_add(self.add_tile, job)
        manager.on_job_changed = lambda job: GLib.idle_add(self.refresh_tile, job)

        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.set_app_paintable(True)
        self.stick()

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        self._rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._rows.set_margin_top(MARGIN)
        self._rows.set_margin_end(MARGIN)
        self.add(self._rows)

        self._tiles: dict[str, dict] = {}   # job.id -> {"tile": Box, "expanded": bool, ...}
        self._tick_id: int | None = None
        self.connect("size-allocate", lambda *_a: self._reposition())

    # ------------------------------------------------------------------ tiles

    def add_tile(self, job) -> bool:
        if job.id in self._tiles:
            return False
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.set_size_request(TILE_WIDTH, -1)
        card.get_style_context().add_class("clicky-tile")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.set_margin_top(8)
        header.set_margin_bottom(6)
        header.set_margin_start(10)
        header.set_margin_end(10)

        dot = Gtk.Label(label="●")
        header.pack_start(dot, False, False, 0)

        task_label = Gtk.Label(label=job.task[:36], xalign=0)
        task_label.set_ellipsize(Pango.EllipsizeMode.END)
        task_label.get_style_context().add_class("clicky-title")
        header.pack_start(task_label, True, True, 0)

        close = Gtk.Button(label="×")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.connect("clicked", lambda *_a: self._dismiss(job.id))
        header.pack_start(close, False, False, 0)

        status_label = Gtk.Label(label=job.status_line, xalign=0)
        status_label.set_ellipsize(Pango.EllipsizeMode.END)
        status_label.get_style_context().add_class("clicky-sub")
        status_label.set_margin_start(10)
        status_label.set_margin_end(10)
        status_label.set_margin_bottom(8)

        log_view = Gtk.TextView()
        log_view.set_editable(False)
        log_view.set_cursor_visible(False)
        log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        log_view.set_left_margin(10)
        log_view.set_right_margin(10)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(160)
        scroller.add(log_view)
        scroller.set_margin_start(10)
        scroller.set_margin_end(10)
        scroller.set_margin_bottom(8)
        scroller.set_no_show_all(True)   # hidden until expanded

        click_area = Gtk.EventBox()
        click_area.add(header)
        click_area.connect("button-press-event", lambda *_a: self._toggle(job.id))

        card.pack_start(click_area, False, False, 0)
        card.pack_start(status_label, False, False, 0)
        card.pack_start(scroller, False, False, 0)

        self._rows.pack_start(card, False, False, 0)
        self._tiles[job.id] = {
            "card": card, "dot": dot, "status_label": status_label,
            "log_view": log_view, "scroller": scroller, "expanded": False,
        }
        self._apply_state(job)
        self.show_all()
        scroller.hide()
        self._start_ticking()
        self._reposition()
        return False

    def refresh_tile(self, job) -> bool:
        entry = self._tiles.get(job.id)
        if entry is None:
            return False
        self._apply_state(job)
        if entry["expanded"]:
            self._render_log(job)
        return False

    def _apply_state(self, job) -> None:
        entry = self._tiles.get(job.id)
        if entry is None:
            return
        colour = STATE_COLOURS.get(job.status, "#8b8b9e")
        entry["dot"].set_markup(f"<span foreground='{colour}'>●</span>")
        entry["status_label"].set_text(job.status_line or job.status)
        ctx = entry["card"].get_style_context()
        for state in STATE_COLOURS:
            ctx.remove_class(f"clicky-tile-{state}")
        ctx.add_class(f"clicky-tile-{job.status}")
        if job.status in ("done", "error") and job.finished_at:
            GLib.timeout_add(int(AUTO_DISMISS_SECONDS * 1000),
                             lambda jid=job.id, at=job.finished_at: self._maybe_auto_dismiss(jid, at))

    def _maybe_auto_dismiss(self, job_id: str, finished_at: float) -> bool:
        job = self.manager.get(job_id)
        if job and job.finished_at == finished_at:
            self._dismiss(job_id)
        return False

    def _render_log(self, job) -> None:
        entry = self._tiles.get(job.id)
        if entry is None:
            return
        buffer = entry["log_view"].get_buffer()
        buffer.set_text("\n".join(job.log[-200:]))

    def _toggle(self, job_id: str) -> None:
        entry = self._tiles.get(job_id)
        job = self.manager.get(job_id)
        if entry is None or job is None:
            return
        entry["expanded"] = not entry["expanded"]
        if entry["expanded"]:
            self._render_log(job)
            entry["scroller"].show()
        else:
            entry["scroller"].hide()
        self._reposition()

    def _dismiss(self, job_id: str) -> None:
        entry = self._tiles.pop(job_id, None)
        if entry is not None:
            entry["card"].destroy()
        self.manager.dismiss(job_id)
        if not self._tiles:
            self.hide()
        self._reposition()

    # ------------------------------------------------------------- lifecycle

    def _start_ticking(self) -> None:
        if self._tick_id is None:
            self._tick_id = GLib.timeout_add(TICK_MS, self._tick)

    def _tick(self) -> bool:
        if not self._tiles:
            self._tick_id = None
            return False
        for job in self.manager.list_jobs():
            self.refresh_tile(job)
        return True

    def _reposition(self) -> None:
        if not self._tiles:
            return
        try:
            x, y, width, _height, _idx = monitor_geometry()
        except Exception:
            return
        alloc_w = self.get_allocated_width() or TILE_WIDTH
        self.move(x + width - alloc_w - MARGIN, y + MARGIN)
