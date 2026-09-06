import json
import os
from pathlib import Path
import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk, Gdk, GLib

def load_config():
    path = Path("~/.config/clicky/config.json").expanduser()
    if not path.exists():
        return {}
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}

def save_config(cfg):
    path = Path("~/.config/clicky/config.json").expanduser()
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)

def build_settings_window(app_instance=None):
    window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    window.set_title("Clicky Settings")
    window.set_default_size(600, 550)
    window.set_position(Gtk.WindowPosition.CENTER)

    cfg = load_config()
    
    header = Gtk.HeaderBar()
    header.set_show_close_button(True)
    header.props.title = "Clicky Settings"
    window.set_titlebar(header)

    save_btn = Gtk.Button(label="Save & Close")
    header.pack_end(save_btn)

    notebook = Gtk.Notebook()
    window.add(notebook)

    # Categories to define
    schema = {
        "General": [
            ("backend.engine", "Engine (claude / agy)", "string"),
            ("backend.model", "Model override", "string"),
            ("backend.effort", "Effort (claude only)", "string"),
            ("backend.workdir", "Agent Working Directory", "string"),
            ("ui.start_hidden", "Start hidden in background", "bool"),
        ],
        "UI & Theme": [
            ("ui.accent", "Accent Color (Hex)", "string"),
            ("ui.companion_size", "Ghost Cursor Size (px)", "int"),
            ("ui.chat_width", "Chat Width", "int"),
            ("ui.chat_height", "Chat Height", "int"),
            ("ui.font_scale", "Font Scale", "float"),
            ("ui.overlay_ttl_sec", "Drawing duration (sec)", "int"),
        ],
        "Hotkeys": [
            ("hotkeys.talk", "Talk (Hold to speak)", "string"),
            ("hotkeys.ask", "Ask Dialog", "string"),
            ("hotkeys.agent", "Agent Mode", "string"),
            ("hotkeys.menu", "Menu", "string"),
            ("hotkeys.dismiss", "Dismiss / Stop", "string"),
        ],
        "Behaviors": [
            ("capture.on_talk", "Capture screen on Talk", "bool"),
            ("capture.on_ask", "Capture screen on Ask", "bool"),
            ("capture.monitor", "Which monitor to capture (focused / all)", "string"),
            ("ui.speak_while_streaming", "Speak while typing", "bool"),
            ("backend.permission_mode", "Talk Mode Permissions", "string"),
            ("backend.agent_permission_mode", "Agent Permissions", "string"),
        ],
        "Voice": [
            ("voice.enabled", "Enable Voice Features", "bool"),
            ("voice.stt.provider", "Speech-to-Text Engine", "string"),
            ("voice.tts.provider", "Text-to-Speech Engine", "string"),
            ("voice.tts.espeak_voice", "ESpeak Voice", "string"),
        ]
    }

    entries = {}

    def get_val(key_path):
        parts = key_path.split('.')
        curr = cfg
        for p in parts:
            if not isinstance(curr, dict) or p not in curr:
                return None
            curr = curr[p]
        return curr

    def set_val(key_path, val):
        parts = key_path.split('.')
        curr = cfg
        for p in parts[:-1]:
            if p not in curr:
                curr[p] = {}
            curr = curr[p]
        curr[parts[-1]] = val

    for tab_name, fields in schema.items():
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(15)
        
        grid = Gtk.Grid()
        grid.set_column_spacing(15)
        grid.set_row_spacing(10)
        box.pack_start(grid, False, False, 0)
        
        for i, (key, label_text, type_) in enumerate(fields):
            label = Gtk.Label(label=label_text)
            label.set_halign(Gtk.Align.START)
            grid.attach(label, 0, i, 1, 1)
            
            val = get_val(key)
            
            if type_ == "bool":
                widget = Gtk.Switch()
                widget.set_active(bool(val))
                widget.set_halign(Gtk.Align.START)
            else:
                widget = Gtk.Entry()
                if val is not None:
                    widget.set_text(str(val))
                widget.set_hexpand(True)
                
            entries[key] = (widget, type_)
            grid.attach(widget, 1, i, 1, 1)

        notebook.append_page(box, Gtk.Label(label=tab_name))

    def on_save(btn):
        for key, (widget, type_) in entries.items():
            if type_ == "bool":
                set_val(key, widget.get_active())
            elif type_ == "int":
                try:
                    set_val(key, int(widget.get_text()))
                except ValueError:
                    pass
            elif type_ == "float":
                try:
                    set_val(key, float(widget.get_text()))
                except ValueError:
                    pass
            else:
                set_val(key, widget.get_text())
                
        save_config(cfg)
        
        # Memory / System Prompt
        mem_buf = memory_textview.get_buffer()
        start, end = mem_buf.get_bounds()
        mem_text = mem_buf.get_text(start, end, True)
        Path("~/.local/state/clicky/memory.md").expanduser().write_text(mem_text)
        
        dialog = Gtk.MessageDialog(
            transient_for=window,
            flags=0,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text="Settings Saved"
        )
        dialog.format_secondary_text("Please restart Clicky to apply all changes.")
        dialog.run()
        dialog.destroy()
        window.close()

    save_btn.connect("clicked", on_save)
    
    # Advanced / Memory tab
    mem_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
    mem_box.set_border_width(15)
    
    mem_label = Gtk.Label(label="System Prompt / Memory (memory.md):")
    mem_label.set_halign(Gtk.Align.START)
    mem_box.pack_start(mem_label, False, False, 0)
    
    scroll = Gtk.ScrolledWindow()
    scroll.set_vexpand(True)
    memory_textview = Gtk.TextView()
    memory_textview.set_wrap_mode(Gtk.WrapMode.WORD)
    try:
        mem_content = Path("~/.local/state/clicky/memory.md").expanduser().read_text()
    except Exception:
        mem_content = ""
    memory_textview.get_buffer().set_text(mem_content)
    
    scroll.add(memory_textview)
    mem_box.pack_start(scroll, True, True, 0)
    
    notebook.append_page(mem_box, Gtk.Label(label="Memory/Prompt"))

    window.show_all()
    return window
