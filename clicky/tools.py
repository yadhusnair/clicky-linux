"""Command-line shims the agent uses to touch the desktop.

The agent underneath Clicky is a normal CLI coding agent: it can run commands.
So instead of inventing a tool protocol, Clicky writes a handful of tiny
executables into its state directory and puts that directory on the agent's
PATH. Each one is a thin client for the local bridge, which does the real work
on the main thread.

    clicky-shot                     take a screenshot, print its path
    clicky-click 820 460            click at a point (--button, --count)
    clicky-type "hello"             type text into the focused window
    clicky-key ctrl+s               press a chord
    clicky-scroll -5                scroll up 5 notches (--horizontal)
    clicky-scroll-shot               scroll + screenshot repeatedly, stitched into one image
    clicky-point 820 460 "Save"     draw Clicky's arrow at a point
    clicky-say "done"               speak a line
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .config import STATE_HOME

SHIM_TEMPLATE = '''#!/usr/bin/env python3
"""Clicky desktop tool. Generated; edits are overwritten on start."""
import json, sys, urllib.error, urllib.request

ROUTE = {route!r}
POSITIONAL = {positional!r}
FLAGS = {flags!r}
USAGE = {usage!r}


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    payload = {{}}
    rest = []
    index = 0
    while index < len(args):
        token = args[index]
        if token.startswith("--"):
            name = token[2:].replace("-", "_")
            if name not in FLAGS:
                print(USAGE, file=sys.stderr)
                return 2
            kind = FLAGS[name]
            if kind == "bool":
                payload[name] = True
            else:
                index += 1
                if index >= len(args):
                    print(USAGE, file=sys.stderr)
                    return 2
                payload[name] = _cast(args[index], kind)
            index += 1
            continue
        rest.append(token)
        index += 1

    for slot, value in zip(POSITIONAL, rest):
        payload[slot[0]] = _cast(value, slot[1])
    if len(rest) < len([s for s in POSITIONAL if s[2]]):
        print(USAGE, file=sys.stderr)
        return 2

    request = urllib.request.Request({url!r}, data=json.dumps(payload).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("X-Clicky-Token", {token!r})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode() or "{{}}")
    except urllib.error.HTTPError as exc:
        print(exc.read()[:400].decode("utf-8", "replace"), file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"clicky is not running: {{exc.reason}}", file=sys.stderr)
        return 1
    if not body.get("ok"):
        print(body.get("error") or "failed", file=sys.stderr)
        return 1
    for key in ("path", "message", "x", "y"):
        if key in body:
            print(body[key])
            break
    return 0


def _cast(value, kind):
    if kind == "int":
        return int(float(value))
    if kind == "float":
        return float(value)
    return value


if __name__ == "__main__":
    raise SystemExit(main())
'''

SHIMS = {
    "clicky-shot": {
        "route": "/screenshot",
        "positional": [],
        "flags": {"monitor": "str", "full": "bool"},
        "usage": "clicky-shot [--monitor N|focused|all] [--full]\n"
                 "  Capture the screen and print the PNG path. Read that file to see it.",
    },
    "clicky-click": {
        "route": "/control/click",
        "positional": [("x", "int", True), ("y", "int", True)],
        "flags": {"button": "str", "count": "int"},
        "usage": "clicky-click X Y [--button left|middle|right] [--count 2]\n"
                 "  Click at absolute screen pixels.",
    },
    "clicky-move": {
        "route": "/control/move",
        "positional": [("x", "int", True), ("y", "int", True)],
        "flags": {},
        "usage": "clicky-move X Y\n  Move the pointer without clicking.",
    },
    "clicky-type": {
        "route": "/control/type",
        "positional": [("text", "str", True)],
        "flags": {"delay": "float"},
        "usage": 'clicky-type "some text" [--delay 0.02]\n'
                 "  Type into whatever window has focus. Click it first.",
    },
    "clicky-key": {
        "route": "/control/key",
        "positional": [("combo", "str", True)],
        "flags": {},
        "usage": "clicky-key ctrl+s | Return | Escape | alt+Tab\n  Press one chord.",
    },
    "clicky-scroll": {
        "route": "/control/scroll",
        "positional": [("amount", "int", True)],
        "flags": {"horizontal": "bool"},
        "usage": "clicky-scroll N [--horizontal]\n"
                 "  Positive scrolls down or right, negative up or left.",
    },
    "clicky-scroll-shot": {
        "route": "/control/scroll_capture",
        "positional": [],
        "flags": {"direction": "str", "times": "int", "horizontal": "bool", "monitor": "str"},
        "usage": "clicky-scroll-shot [--direction down|up] [--times 3] [--horizontal] [--monitor focused]\n"
                 "  Only when one clicky-shot genuinely isn't enough to see what you need\n"
                 "  (a long log, a tall page): scrolls repeatedly, screenshots each\n"
                 "  viewport, and stitches them into one image. Prints its path -- read\n"
                 "  that file, don't call clicky-shot again for the same content.",
    },
    "clicky-point": {
        "route": "/cursor",
        "positional": [("x", "int", True), ("y", "int", True), ("caption", "str", False)],
        "flags": {"durationMs": "int", "accentHex": "str"},
        "usage": 'clicky-point X Y ["caption"] [--durationMs 4500] [--accentHex "#7c5cff"]\n'
                 "  Draw Clicky's arrow at absolute screen pixels.",
    },
    "clicky-say": {
        "route": "/speak",
        "positional": [("text", "str", True)],
        "flags": {},
        "usage": 'clicky-say "text"\n  Say a line out loud.',
    },
    "clicky-spawn-agent": {
        "route": "/agent/spawn",
        "positional": [("task", "str", True)],
        "flags": {},
        "usage": 'clicky-spawn-agent "task description"\n'
                 "  Delegate an independent subtask to a background agent (its own "
                 "session, shown as a tile in the tray) and keep working on your own.",
    },
}


def bin_dir() -> Path:
    return STATE_HOME / "bin"


def write_shims(host: str, port: int, token: str) -> Path:
    """(Re)write the shims so they point at this session's bridge and token."""
    directory = bin_dir()
    directory.mkdir(parents=True, exist_ok=True)
    for name, spec in SHIMS.items():
        path = directory / name
        source = SHIM_TEMPLATE.format(
            route=spec["route"],
            positional=spec["positional"],
            flags=spec["flags"],
            usage=spec["usage"],
            url=f"http://{host}:{port}{spec['route']}",
            token=token,
        )
        path.write_text(source)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    return directory


def agent_env(host: str, port: int, token: str) -> dict:
    """Environment for a backend process, with the shims on its PATH."""
    directory = write_shims(host, port, token)
    env = dict(os.environ)
    env["PATH"] = f"{directory}:{env.get('PATH', '')}"
    env["CLICKY_BRIDGE"] = f"http://{host}:{port}"
    env["CLICKY_TOKEN"] = token
    return env


def describe() -> str:
    return "\n".join(f"  {spec['usage'].splitlines()[0]}" for spec in SHIMS.values())
