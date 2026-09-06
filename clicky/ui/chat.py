"""The conversation panel.

A small dark window that shows the running transcript and takes typed input.
It is deliberately not the main interface -- Clicky is meant to be driven by
voice and the overlay -- but typing is the fallback when the microphone is not
set up, and the transcript is where longer answers go.
"""

from __future__ import annotations

from .. import gtkcompat  # noqa: F401
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402


CSS = b"""
/* -- Clicky UI ----------------------------------------------------------- */

/* Chat panel: solid dark background */
.clicky-panel {
    background-color: #1c1c1e;
    border-radius: 14px;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text",
                 "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
    color: rgba(255, 255, 255, 0.88);
}

/* Header title */
.clicky-title {
    color: rgba(255, 255, 255, 0.95);
    font-weight: 600;
    font-size: 13px;
    letter-spacing: -0.2px;
}

/* Subtitle / status */
.clicky-sub {
    color: rgba(255, 255, 255, 0.38);
    font-size: 11px;
    font-weight: 400;
}

/* Message text colours */
.clicky-you  { color: rgba(255, 255, 255, 0.45); }
.clicky-them { color: rgba(255, 255, 255, 0.92); }
.clicky-err  { color: #ff6b6b; }
.clicky-note { color: rgba(255, 255, 255, 0.30); font-style: italic; }

/* Input field */
.clicky-entry {
    background-color: rgba(255, 255, 255, 0.07);
    color: rgba(255, 255, 255, 0.90);
    border-radius: 10px;
    border: 1px solid rgba(255, 255, 255, 0.11);
    padding: 7px 12px;
    caret-color: rgba(255, 255, 255, 0.9);
    font-size: 13px;
}
.clicky-entry:focus {
    background-color: rgba(255, 255, 255, 0.10);
    border-color: rgba(100, 180, 255, 0.45);
    box-shadow: 0 0 0 3px rgba(100, 180, 255, 0.16);
}

/* Header buttons: ghost style, no border */
.clicky-btn {
    background: transparent;
    color: rgba(255, 255, 255, 0.45);
    border: none;
    border-radius: 6px;
    padding: 3px 8px;
    font-size: 12px;
    font-weight: 400;
    min-width: 0;
}
.clicky-btn:hover {
    background-color: rgba(255, 255, 255, 0.09);
    color: rgba(255, 255, 255, 0.90);
}
.clicky-btn:active {
    background-color: rgba(255, 255, 255, 0.05);
}

/* Menu popup: solid dark background */
.clicky-menu {
    background-color: #2c2c2e;
    border-radius: 10px;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text",
                 "Helvetica Neue", Arial, sans-serif;
}

/* Menu item buttons */
.clicky-menu-item {
    background: transparent;
    color: rgba(255, 255, 255, 0.88);
    border: none;
    border-radius: 6px;
    padding: 5px 14px;
    font-size: 13px;
    font-weight: 400;
    min-width: 200px;
}
.clicky-menu-item:hover {
    background-color: rgba(60, 120, 255, 0.80);
    color: #ffffff;
}
.clicky-menu-item:active {
    background-color: rgba(40, 100, 240, 0.90);
}

.clicky-tile {
    background-image: linear-gradient(160deg,
        rgba(255, 255, 255, 0.10) 0%,
        rgba(255, 255, 255, 0.03) 35%,
        rgba(20, 20, 30, 0.68) 100%);
    background-color: rgba(22, 22, 32, 0.62);
    border-radius: 14px;
    border: 1px solid rgba(255, 255, 255, 0.14);
    box-shadow: 0 6px 22px rgba(0, 0, 0, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.08);
}
.clicky-tile-running { border-color: rgba(255, 184, 77, 0.45); }
.clicky-tile-done     { border-color: rgba(77, 216, 138, 0.4); }
.clicky-tile-error    { border-color: rgba(255, 107, 107, 0.5); }
"""


def install_css() -> None:
    provider = Gtk.CssProvider()
    try:
        provider.load_from_data(CSS)
    except Exception as exc:
        # Styling is cosmetic; a theme mismatch must not stop the app from running.
        print(f"clicky: skipping stylesheet ({exc})")
        return
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


class ChatPanel(Gtk.Window):
    def __init__(self, cfg, on_submit, on_stop=None, on_reset=None):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.cfg = cfg
        self._on_submit = on_submit
        self._on_stop = on_stop
        self._on_reset = on_reset

        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.set_default_size(int(cfg.get("ui.chat_width", 460)),
                              int(cfg.get("ui.chat_height", 520)))

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.get_style_context().add_class("clicky-panel")
        self.add(root)

        root.pack_start(self._build_header(), False, False, 0)

        self.log = Gtk.TextView()
        self.log.set_editable(False)
        self.log.set_cursor_visible(False)
        self.log.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log.set_left_margin(14)
        self.log.set_right_margin(14)
        self.log.set_top_margin(6)
        self.log.get_style_context().add_class("clicky-panel")
        buffer = self.log.get_buffer()
        self._tags = {
            "you": buffer.create_tag("you", foreground="#9dc4ff", weight=Pango.Weight.BOLD),
            "them": buffer.create_tag("them", foreground="#f5f5fa"),
            "note": buffer.create_tag("note", foreground="#c2c2d4", style=Pango.Style.ITALIC),
            "err": buffer.create_tag("err", foreground="#ff9a9a"),
        }

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add(self.log)
        root.pack_start(scroller, True, True, 0)

        root.pack_start(self._build_input(), False, False, 0)

        self._stream_mark = None

        self.connect("key-press-event", self._on_key)
        self.connect("delete-event", lambda *_a: (self.hide(), True)[1])

    # ------------------------------------------------------------------ build

    def _build_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.set_margin_top(12)
        header.set_margin_bottom(8)
        header.set_margin_start(14)
        header.set_margin_end(10)

        # Traffic light dots (macOS style) — just decorative circles via Gtk.DrawingArea
        dots_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dots_box.set_margin_end(8)
        for color in (("#ff5f57", self.hide),   # red  → close
                      ("#ffbd2e", None),          # yellow → unused
                      ("#28c940", None)):         # green  → unused
            hex_c, action = color
            da = Gtk.DrawingArea()
            da.set_size_request(12, 12)
            r = int(hex_c[1:3], 16) / 255.0
            g = int(hex_c[3:5], 16) / 255.0
            b = int(hex_c[5:7], 16) / 255.0
            def _make_draw(ri, gi, bi):
                def _draw(w, ctx):
                    ctx.set_source_rgb(ri, gi, bi)
                    ctx.arc(6, 6, 5, 0, 6.2832)
                    ctx.fill()
                return _draw
            da.connect("draw", _make_draw(r, g, b))
            if action:
                eb = Gtk.EventBox()
                eb.add(da)
                eb.connect("button-press-event", lambda _w, _e, fn=action: fn())
                dots_box.pack_start(eb, False, False, 0)
            else:
                dots_box.pack_start(da, False, False, 0)
        header.pack_start(dots_box, False, False, 0)

        # Title + status
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label="Clicky", xalign=0)
        title.get_style_context().add_class("clicky-title")
        self.subtitle = Gtk.Label(label="ready", xalign=0)
        self.subtitle.get_style_context().add_class("clicky-sub")
        self.subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        titles.pack_start(title, False, False, 0)
        titles.pack_start(self.subtitle, False, False, 0)
        header.pack_start(titles, True, True, 0)

        # Ghost action buttons on the right
        for label, handler in (("new", self._reset), ("hide", lambda *_a: self.hide())):
            button = Gtk.Button(label=label)
            button.get_style_context().add_class("clicky-btn")
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.connect("clicked", handler)
            header.pack_start(button, False, False, 0)

        event_box = Gtk.EventBox()
        event_box.add(header)
        event_box.connect("button-press-event", self._begin_drag)
        return event_box


    def _build_input(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_top(6)
        box.set_margin_bottom(12)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("ask about what is on screen…")
        self.entry.get_style_context().add_class("clicky-entry")
        self.entry.connect("activate", self._submit)
        box.pack_start(self.entry, True, True, 0)
        return box

    # --------------------------------------------------------------- handlers

    def _begin_drag(self, _widget, event) -> bool:
        if event.button == 1:
            self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
        return False

    def _on_key(self, _widget, event) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        return False

    def _submit(self, _entry) -> None:
        text = self.entry.get_text().strip()
        if not text:
            return
        self.entry.set_text("")
        self._on_submit(text)

    def _stop(self, *_args) -> None:
        if self._on_stop:
            self._on_stop()

    def _reset(self, *_args) -> None:
        if self._on_reset:
            self._on_reset()

    # ----------------------------------------------------------------- public

    def set_status(self, text: str) -> None:
        def update():
            t = text[:90]
            if "thinking" in t or "running" in t or "transcribing" in t or "looking" in t or "working" in t or "using" in t:
                # Add a pulsing/colored red dot for active/running state
                self.subtitle.set_markup(f"<span foreground='#ff4444'>●</span> {t}")
            else:
                self.subtitle.set_markup(t)
        GLib.idle_add(update)

    def append(self, speaker: str, text: str, kind: str = "them") -> None:
        GLib.idle_add(self._append_now, speaker, text, kind)

    def _append_now(self, speaker: str, text: str, kind: str) -> bool:
        buffer = self.log.get_buffer()
        end = buffer.get_end_iter()
        if buffer.get_char_count():
            buffer.insert(end, "\n\n")
            end = buffer.get_end_iter()
        if speaker:
            buffer.insert_with_tags(end, f"{speaker}\n", self._tags.get("you"))
            end = buffer.get_end_iter()
        buffer.insert_with_tags(end, text, self._tags.get(kind, self._tags["them"]))
        self._scroll_to_end()
        return False

    # -- streaming ------------------------------------------------------------

    def begin_stream(self, speaker: str = "clicky") -> None:
        """Open a reply that will be filled in as the words arrive."""
        GLib.idle_add(self._begin_stream_now, speaker)

    def _begin_stream_now(self, speaker: str) -> bool:
        buffer = self.log.get_buffer()
        end = buffer.get_end_iter()
        if buffer.get_char_count():
            buffer.insert(end, "\n\n")
            end = buffer.get_end_iter()
        buffer.insert_with_tags(end, f"{speaker}\n", self._tags["you"])
        self._stream_mark = buffer.create_mark(None, buffer.get_end_iter(), True)
        return False

    def append_stream(self, text: str) -> None:
        if text:
            GLib.idle_add(self._append_stream_now, text)

    def _append_stream_now(self, text: str) -> bool:
        buffer = self.log.get_buffer()
        buffer.insert_with_tags(buffer.get_end_iter(), text, self._tags["them"])
        self._scroll_to_end()
        return False

    def end_stream(self, final_text: str) -> None:
        """Replace the streamed text with the tidied final version."""
        GLib.idle_add(self._end_stream_now, final_text)

    def _end_stream_now(self, final_text: str) -> bool:
        buffer = self.log.get_buffer()
        if self._stream_mark is not None:
            start = buffer.get_iter_at_mark(self._stream_mark)
            buffer.delete(start, buffer.get_end_iter())
            buffer.delete_mark(self._stream_mark)
            self._stream_mark = None
            buffer.insert_with_tags(buffer.get_end_iter(), final_text, self._tags["them"])
        else:
            self._append_now("clicky", final_text, "them")
        self._scroll_to_end()
        return False

    def _scroll_to_end(self) -> None:
        buffer = self.log.get_buffer()
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.log.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        buffer.delete_mark(mark)

    def clear(self) -> None:
        def wipe() -> bool:
            self.log.get_buffer().set_text("")
            self._stream_mark = None
            return False
        GLib.idle_add(wipe)

    def present_focused(self) -> None:
        self.show_all()
        self.present()
        self.entry.grab_focus()
