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
.clicky-panel {
    background-image: linear-gradient(160deg,
        rgba(255, 255, 255, 0.10) 0%,
        rgba(255, 255, 255, 0.03) 35%,
        rgba(20, 20, 30, 0.62) 100%);
    background-color: rgba(22, 22, 32, 0.55);
    border-radius: 18px;
    border: 1px solid rgba(255, 255, 255, 0.14);
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.10);
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro", "San Francisco", "Helvetica Neue", Helvetica, Arial, sans-serif;
}
.clicky-title { color: #f5f5fa; font-weight: 700; font-size: 13px; }
.clicky-sub   { color: #c2c2d4; font-size: 11px; }
.clicky-you   { color: #cfd0e0; }
.clicky-them  { color: #f5f5fa; }
.clicky-err   { color: #ff9a9a; }
.clicky-note  { color: #c2c2d4; font-style: italic; }
.clicky-entry {
    background-image: linear-gradient(160deg, rgba(255, 255, 255, 0.08), rgba(255, 255, 255, 0.02));
    background-color: rgba(255, 255, 255, 0.06);
    color: #f5f5fa;
    border-radius: 12px;
    border: 1px solid rgba(255, 255, 255, 0.16);
    padding: 8px 10px;
    caret-color: #fff;
}
.clicky-btn {
    background-image: linear-gradient(160deg, rgba(255, 255, 255, 0.14), rgba(255, 255, 255, 0.04));
    background-color: rgba(255, 255, 255, 0.06);
    color: #e6e6f0;
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 10px;
    padding: 4px 10px;
    font-size: 11px;
}
.clicky-btn:hover {
    background-image: linear-gradient(160deg, rgba(255, 255, 255, 0.22), rgba(255, 255, 255, 0.06));
    background-color: rgba(255, 255, 255, 0.12);
    border-color: rgba(255, 255, 255, 0.28);
}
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

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.set_visual(visual)
        self.set_app_paintable(True)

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
        header.set_margin_bottom(6)
        header.set_margin_start(14)
        header.set_margin_end(10)

        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title = Gtk.Label(label="", xalign=0)
        title.set_markup("<span foreground='#00dd77'>▶</span> Ask Gemini")
        title.get_style_context().add_class("clicky-title")
        self.subtitle = Gtk.Label(label="ready", xalign=0)
        self.subtitle.get_style_context().add_class("clicky-sub")
        self.subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        titles.pack_start(title, False, False, 0)
        titles.pack_start(self.subtitle, False, False, 0)
        header.pack_start(titles, True, True, 0)

        for label, handler in (("stop", self._stop), ("new", self._reset), ("hide", lambda *_a: self.hide())):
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
