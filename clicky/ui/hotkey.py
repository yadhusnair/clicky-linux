"""Global hotkeys on X11.

GTK cannot grab keys that belong to other applications, so this talks to libX11
directly through ctypes on its own display connection and its own thread. It
reports press and release separately, which is what push-to-talk needs, and it
filters out the synthetic release/press pair X11 emits for key auto-repeat.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading
from typing import Callable

KEY_PRESS = 2
KEY_RELEASE = 3
GRAB_MODE_ASYNC = 1
QUEUED_AFTER_READING = 1

MOD_MASKS = {
    "shift": 1 << 0,
    "lock": 1 << 1,
    "caps": 1 << 1,
    "ctrl": 1 << 2,
    "control": 1 << 2,
    "alt": 1 << 3,
    "mod1": 1 << 3,
    "num": 1 << 4,
    "mod2": 1 << 4,
    "mod3": 1 << 5,
    "super": 1 << 6,
    "meta": 1 << 6,
    "win": 1 << 6,
    "mod4": 1 << 6,
    "mod5": 1 << 7,
    "altgr": 1 << 7,
}
# Lock modifiers that must not stop a hotkey from firing.
IGNORED_MASKS = (0, MOD_MASKS["lock"], MOD_MASKS["num"], MOD_MASKS["lock"] | MOD_MASKS["num"])

KEY_ALIASES = {
    "grave": "grave",
    "backtick": "grave",
    "tilde": "grave",
    "space": "space",
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "tab": "Tab",
    "backspace": "BackSpace",
    "insert": "Insert",
    "delete": "Delete",
    "comma": "comma",
    "period": "period",
    "slash": "slash",
    "semicolon": "semicolon",
}


class XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xkey", XKeyEvent), ("pad", ctypes.c_long * 24)]


def parse_accelerator(spec: str) -> tuple[int, str]:
    """Turn "super+shift+grave" into (modifier mask, keysym name)."""
    mask = 0
    key = ""
    for part in str(spec).replace("<", "").replace(">", "").split("+"):
        part = part.strip()
        if not part:
            continue
        lowered = part.lower()
        if lowered in MOD_MASKS:
            mask |= MOD_MASKS[lowered]
        else:
            key = KEY_ALIASES.get(lowered, part)
    return mask, key


class HotkeyManager:
    """Grabs a set of accelerators and calls back on press and release."""

    def __init__(self):
        self._xlib = None
        self._display = None
        self._root = None
        self._bindings: dict[tuple[int, int], dict] = {}
        self._thread: threading.Thread | None = None
        self._running = False
        self.error = ""

    def available(self) -> bool:
        return self._load() is not None

    def _load(self):
        if self._xlib is not None:
            return self._xlib
        path = ctypes.util.find_library("X11")
        if not path:
            self.error = "libX11 not found; global hotkeys need an X11 session"
            return None
        try:
            xlib = ctypes.cdll.LoadLibrary(path)
        except OSError as exc:
            self.error = f"could not load libX11: {exc}"
            return None
        xlib.XOpenDisplay.restype = ctypes.c_void_p
        xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        xlib.XDefaultRootWindow.restype = ctypes.c_ulong
        xlib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        xlib.XStringToKeysym.restype = ctypes.c_ulong
        xlib.XStringToKeysym.argtypes = [ctypes.c_char_p]
        xlib.XKeysymToKeycode.restype = ctypes.c_ubyte
        xlib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        xlib.XGrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint,
                                  ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        xlib.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong]
        xlib.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
        xlib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(XEvent)]
        xlib.XPeekEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(XEvent)]
        xlib.XPending.argtypes = [ctypes.c_void_p]
        xlib.XPending.restype = ctypes.c_int
        xlib.XEventsQueued.argtypes = [ctypes.c_void_p, ctypes.c_int]
        xlib.XEventsQueued.restype = ctypes.c_int
        xlib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._xlib = xlib
        return xlib

    def _open(self) -> bool:
        xlib = self._load()
        if xlib is None:
            return False
        if self._display:
            return True
        self._display = xlib.XOpenDisplay(None)
        if not self._display:
            self.error = "could not open the X display (is DISPLAY set?)"
            return False
        self._root = xlib.XDefaultRootWindow(self._display)
        return True

    def bind(self, spec: str, on_press: Callable[[], None] | None = None,
             on_release: Callable[[], None] | None = None) -> bool:
        if not self._open():
            return False
        mask, key = parse_accelerator(spec)
        if not key:
            return False
        keysym = self._xlib.XStringToKeysym(key.encode())
        if not keysym:
            # Retry with the capitalisation X11 expects for named keys.
            keysym = self._xlib.XStringToKeysym(key.capitalize().encode())
        if not keysym:
            self.error = f"unknown key in hotkey '{spec}'"
            return False
        keycode = self._xlib.XKeysymToKeycode(self._display, keysym)
        if not keycode:
            self.error = f"key '{key}' is not on this keyboard layout"
            return False

        for extra in IGNORED_MASKS:
            self._xlib.XGrabKey(self._display, keycode, mask | extra, self._root,
                                True, GRAB_MODE_ASYNC, GRAB_MODE_ASYNC)
        self._bindings[(keycode, mask)] = {"press": on_press, "release": on_release, "spec": spec}
        self._xlib.XSync(self._display, False)
        return True

    def start(self) -> None:
        if self._running or not self._display:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="clicky-hotkeys")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _lookup(self, keycode: int, state: int) -> dict | None:
        clean = state & ~(MOD_MASKS["lock"] | MOD_MASKS["num"])
        binding = self._bindings.get((keycode, clean))
        if binding:
            return binding
        for (code, mask), candidate in self._bindings.items():
            if code == keycode and (clean & mask) == mask:
                return candidate
        return None

    def _loop(self) -> None:
        xlib = self._xlib
        event = XEvent()
        peek = XEvent()
        while self._running:
            xlib.XNextEvent(self._display, ctypes.byref(event))
            if event.type not in (KEY_PRESS, KEY_RELEASE):
                continue
            keycode = event.xkey.keycode
            state = event.xkey.state
            binding = self._lookup(keycode, state)
            if not binding:
                continue

            if event.type == KEY_RELEASE:
                # Auto-repeat arrives as a release immediately followed by a
                # press with an identical timestamp. Swallow both.
                if xlib.XEventsQueued(self._display, QUEUED_AFTER_READING):
                    xlib.XPeekEvent(self._display, ctypes.byref(peek))
                    if (peek.type == KEY_PRESS
                            and peek.xkey.keycode == keycode
                            and peek.xkey.time == event.xkey.time):
                        xlib.XNextEvent(self._display, ctypes.byref(peek))
                        continue
                callback = binding.get("release")
            else:
                callback = binding.get("press")

            if callback:
                try:
                    callback()
                except Exception as exc:
                    print(f"clicky: hotkey handler for {binding['spec']} failed: {exc}")
