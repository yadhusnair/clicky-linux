"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request

from . import __version__
from .config import CONFIG_PATH, Config, bridge_token, ensure_dirs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clicky",
        description="An AI buddy that watches your Linux desktop and points at things.",
    )
    parser.add_argument("--version", action="version", version=f"clicky {__version__}")
    parser.add_argument("--config", default=str(CONFIG_PATH), help="path to config.json")
    parser.add_argument("--engine", choices=("claude", "agy"), help="override the CLI engine")
    parser.add_argument("--model", help="override the model passed to the engine")
    parser.add_argument("--workdir", help="directory the agent works in")
    parser.add_argument("--no-voice", action="store_true", help="run silent, text only")
    parser.add_argument("--hidden", action="store_true", help="start without showing the buddy")
    parser.add_argument("--allow-multiple", action="store_true",
                        help="start even if another Clicky is already running")
    parser.add_argument("--no-control", action="store_true",
                        help="never let agent mode click, type or scroll")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="report what is installed and what is missing")
    sub.add_parser("init", help="write a config file filled with the defaults")
    sub.add_parser("token", help="print the bridge token")
    sub.add_parser("status", help="ask a running Clicky what it is doing")

    ask = sub.add_parser("ask", help="send a question to a running Clicky")
    ask.add_argument("text", nargs="+")
    ask.add_argument("--agent", action="store_true", help="let it act, not just answer")
    ask.add_argument("--no-capture", action="store_true", help="do not attach a screenshot")

    point = sub.add_parser("point", help="draw the pointer at a screen coordinate")
    point.add_argument("x", type=float)
    point.add_argument("y", type=float)
    point.add_argument("--label", default="")
    point.add_argument("--ttl", type=float, default=12.0)
    point.add_argument("--normalized", action="store_true", help="x and y are 0..1")

    say = sub.add_parser("say", help="speak a line through the running Clicky")
    say.add_argument("text", nargs="+")

    sub.add_parser("clear", help="erase whatever is drawn on screen")
    sub.add_parser("shot", help="capture the screen through a running Clicky")
    sub.add_parser("events", help="follow the running Clicky's event stream")

    click = sub.add_parser("click", help="click at a screen coordinate (agent control)")
    click.add_argument("x", type=int)
    click.add_argument("y", type=int)
    click.add_argument("--button", default="left")
    click.add_argument("--count", type=int, default=1)

    type_cmd = sub.add_parser("type", help="type text into the focused window")
    type_cmd.add_argument("text", nargs="+")

    key_cmd = sub.add_parser("key", help="press a key chord, e.g. ctrl+s")
    key_cmd.add_argument("combo")
    return parser


def apply_overrides(cfg: Config, args) -> None:
    if args.engine:
        cfg.set("backend.engine", args.engine)
    if args.model:
        cfg.set("backend.model", args.model)
    if args.workdir:
        cfg.set("backend.workdir", args.workdir)
    if args.no_voice:
        cfg.set("voice.enabled", False)
    if args.hidden:
        cfg.set("ui.start_hidden", True)
    if args.no_control:
        cfg.set("control.enabled", False)


# ------------------------------------------------------------------- bridge client

def _bridge_call(cfg: Config, route: str, payload: dict | None = None, method: str = "POST"):
    host = cfg.get("bridge.host", "127.0.0.1")
    port = int(cfg.get("bridge.port", 32123))
    url = f"http://{host}:{port}{route}"
    data = json.dumps(payload or {}).encode() if method == "POST" else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("X-Clicky-Token", bridge_token())
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}"}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"no running Clicky on {host}:{port} ({exc.reason})"}


# --------------------------------------------------------------------- check

def run_check(cfg: Config) -> int:
    from .backend.base import available_engines
    from .voice.recorder import Recorder
    from .voice.stt import SpeechToText
    from .voice.tts import TextToSpeech

    lines: list[tuple[str, str, bool]] = []

    engines = available_engines()
    lines.append(("engine", ", ".join(engines) or "none found on PATH", bool(engines)))
    chosen = cfg.get("backend.engine")
    lines.append(("selected", chosen, chosen in engines))

    display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or ""
    session = os.environ.get("XDG_SESSION_TYPE", "unknown")
    lines.append(("display", f"{display or 'not set'} ({session})", bool(display)))

    if session == "wayland":
        lines.append(("capture", "Wayland: needs grim or a portal helper", bool(shutil.which("grim"))))
        lines.append(("hotkeys", "Wayland blocks X11 key grabs; bind clicky ask in your compositor", False))
    else:
        lines.append(("capture", "X11 root window via GDK", True))
        lines.append(("hotkeys", "X11 XGrabKey", True))

    recorder = Recorder(cfg)
    lines.append(("microphone", recorder.backend() or "install ffmpeg, alsa-utils or pulseaudio-utils",
                  recorder.available()))
    stt = SpeechToText(cfg)
    lines.append(("speech to text", stt.describe() if stt.available()
                  else "none: run scripts/install-voice.sh", stt.available()))
    tts = TextToSpeech(cfg)
    lines.append(("text to speech", tts.describe(), tts.available()))

    from .control import DesktopControl
    control = DesktopControl()
    if not cfg.get("control.enabled", True):
        lines.append(("desktop control", "disabled in config", True))
    elif control.available():
        lines.append(("desktop control", "XTEST (click, type, key, scroll)", True))
    else:
        lines.append(("desktop control", control.error or "unavailable", False))

    try:
        from . import gtkcompat  # noqa: F401
        from gi.repository import Gtk  # noqa: F401
        lines.append(("gtk", "GTK 3 via PyGObject", True))
    except Exception as exc:
        lines.append(("gtk", f"missing: {exc}", False))

    lines.append(("config", str(cfg.path) + ("" if cfg.path.exists() else " (defaults, not written yet)"), True))

    width = max(len(label) for label, _, _ in lines)
    all_ok = True
    print()
    for label, value, ok in lines:
        mark = "ok  " if ok else "MISS"
        all_ok = all_ok and ok
        print(f"  [{mark}] {label.ljust(width)}  {value}")
    print()
    if not all_ok:
        print("  Missing voice pieces? Run scripts/install-voice.sh (whisper.cpp + piper, both offline).")
        print()
    return 0


# ---------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    # Clicky is usually launched from a desktop file with its output redirected
    # to a log. Block buffering would hide everything until it exits.
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    args = build_parser().parse_args(argv)
    ensure_dirs()
    from pathlib import Path
    cfg = Config.load(Path(args.config))
    apply_overrides(cfg, args)

    command = args.command
    if command == "init":
        cfg.save()
        print(f"wrote {cfg.path}")
        return 0
    if command == "token":
        print(bridge_token())
        return 0
    if command == "check":
        return run_check(cfg)
    if command == "status":
        print(json.dumps(_bridge_call(cfg, "/status", method="GET"), indent=2))
        return 0
    if command == "ask":
        result = _bridge_call(cfg, "/ask", {
            "text": " ".join(args.text),
            "mode": "agent" if args.agent else "talk",
            "capture": not args.no_capture,
        })
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "point":
        result = _bridge_call(cfg, "/point", {"x": args.x, "y": args.y, "label": args.label,
                                              "ttl": args.ttl, "normalized": args.normalized})
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "say":
        result = _bridge_call(cfg, "/say", {"text": " ".join(args.text)})
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "clear":
        result = _bridge_call(cfg, "/clear")
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "shot":
        result = _bridge_call(cfg, "/screenshot", {})
        print(result.get("path") or json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "click":
        result = _bridge_call(cfg, "/control/click", {"x": args.x, "y": args.y,
                                                      "button": args.button, "count": args.count})
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "type":
        result = _bridge_call(cfg, "/control/type", {"text": " ".join(args.text)})
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "key":
        result = _bridge_call(cfg, "/control/key", {"combo": args.combo})
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if command == "events":
        return _follow_events(cfg)

    return run_app(cfg, allow_multiple=args.allow_multiple)


def already_running(cfg: Config) -> bool:
    if not cfg.get("bridge.enabled", True):
        return False
    host = cfg.get("bridge.host", "127.0.0.1")
    port = int(cfg.get("bridge.port", 32123))
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=1.5) as response:
            return json.loads(response.read().decode() or "{}").get("app") == "clicky"
    except Exception:
        return False


def run_app(cfg: Config, allow_multiple: bool = False) -> int:
    if not allow_multiple and already_running(cfg):
        print("clicky: already running. Use `clicky ask ...` to talk to it, "
              "or --allow-multiple to start a second one.", file=sys.stderr)
        return 1
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("clicky: no graphical session found. Set DISPLAY, or run `clicky check`.",
              file=sys.stderr)
        return 2

    from . import gtkcompat  # noqa: F401
    from gi.repository import Gtk

    from .app import ClickyApp

    try:
        app = ClickyApp(cfg)
    except RuntimeError as exc:
        print(f"clicky: {exc}", file=sys.stderr)
        return 2

    app.start()
    print(f"clicky {__version__} running on {app.backend.name}. "
          f"Hold {cfg.get('hotkeys.talk')} to talk, {cfg.get('hotkeys.ask')} to type.")
    try:
        Gtk.main()
    except KeyboardInterrupt:
        app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
