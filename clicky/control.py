"""Desktop control: moving the pointer, clicking, typing and scrolling.

This is what turns agent mode from "explains the steps" into "does the thing".
It drives the X server directly through the XTEST extension over ctypes, so
there is no dependency on xdotool or ydotool being installed.

Typing arbitrary text on X11 means turning each character into a keysym, then
finding a keycode that produces it. Characters the current layout cannot reach
are borrowed onto a scratch keycode, used, and handed back.

Everything here runs only in agent mode, and only when `control.enabled` is on.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading
import time

BUTTON_NAMES = {"left": 1, "middle": 2, "right": 3,
                "scroll_up": 4, "scroll_down": 5, "scroll_left": 6, "scroll_right": 7}

MODIFIER_KEYSYMS = {
    "ctrl": "Control_L", "control": "Control_L",
    "alt": "Alt_L", "meta": "Alt_L",
    "shift": "Shift_L",
    "super": "Super_L", "win": "Super_L", "cmd": "Super_L",
    "altgr": "ISO_Level3_Shift",
}

# Names X11 gives to characters that have no printable keysym name.
CHAR_KEYSYM_NAMES = {
    " ": "space", "\t": "Tab", "\n": "Return", "\r": "Return",
    "!": "exclam", '"': "quotedbl", "#": "numbersign", "$": "dollar",
    "%": "percent", "&": "ampersand", "'": "apostrophe", "(": "parenleft",
    ")": "parenright", "*": "asterisk", "+": "plus", ",": "comma",
    "-": "minus", ".": "period", "/": "slash", ":": "colon",
    ";": "semicolon", "<": "less", "=": "equal", ">": "greater",
    "?": "question", "@": "at", "[": "bracketleft", "\\": "backslash",
    "]": "bracketright", "^": "asciicircum", "_": "underscore",
    "`": "grave", "{": "braceleft", "|": "bar", "}": "braceright",
    "~": "asciitilde",
}


class ControlError(RuntimeError):
    pass


class DesktopControl:
    """XTEST-backed input synthesis on its own display connection."""

    def __init__(self):
        # Reentrant: click() holds the lock for its whole action (move + press/
        # release) and calls move() internally, which takes the same lock.
        self._lock = threading.RLock()
        self._x11 = None
        self._xtst = None
        self._display = None
        self._min_keycode = 8
        self._max_keycode = 255
        self._per_keycode = 1
        self.error = ""

    # ------------------------------------------------------------- connection

    def available(self) -> bool:
        try:
            return self._connect()
        except ControlError as exc:
            self.error = str(exc)
            return False

    def _connect(self) -> bool:
        if self._display:
            return True
        x11_path = ctypes.util.find_library("X11")
        xtst_path = ctypes.util.find_library("Xtst")
        if not x11_path or not xtst_path:
            raise ControlError("libX11 or libXtst is missing; desktop control needs X11 "
                               "(on Debian: sudo apt install libxtst6)")
        x11 = ctypes.cdll.LoadLibrary(x11_path)
        xtst = ctypes.cdll.LoadLibrary(xtst_path)

        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XGetKeyboardMapping.restype = ctypes.POINTER(ctypes.c_ulong)
        x11.XGetKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_ubyte,
                                            ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        x11.XChangeKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                               ctypes.POINTER(ctypes.c_ulong), ctypes.c_int]
        x11.XDisplayKeycodes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
                                         ctypes.POINTER(ctypes.c_int)]
        x11.XFree.argtypes = [ctypes.c_void_p]
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XFlush.argtypes = [ctypes.c_void_p]

        xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                              ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                              ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                           ctypes.c_int, ctypes.c_ulong]
        xtst.XTestQueryExtension.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
        xtst.XTestQueryExtension.restype = ctypes.c_int

        display = x11.XOpenDisplay(None)
        if not display:
            raise ControlError("could not open the X display (is DISPLAY set?)")

        event_base, error_base = ctypes.c_int(), ctypes.c_int()
        major, minor = ctypes.c_int(), ctypes.c_int()
        if not xtst.XTestQueryExtension(display, ctypes.byref(event_base), ctypes.byref(error_base),
                                        ctypes.byref(major), ctypes.byref(minor)):
            raise ControlError("this X server has no XTEST extension, so input cannot be synthesised")

        low, high = ctypes.c_int(), ctypes.c_int()
        x11.XDisplayKeycodes(display, ctypes.byref(low), ctypes.byref(high))

        self._x11, self._xtst, self._display = x11, xtst, display
        self._min_keycode, self._max_keycode = low.value, high.value
        return True

    # ----------------------------------------------------------------- actions

    def move(self, x: int, y: int) -> None:
        self._connect()
        with self._lock:
            self._xtst.XTestFakeMotionEvent(self._display, -1, int(x), int(y), 0)
            self._x11.XSync(self._display, False)

    def click(self, x: int | None = None, y: int | None = None,
              button: str | int = "left", count: int = 1) -> None:
        self._connect()
        code = BUTTON_NAMES.get(str(button).lower(), button if isinstance(button, int) else 1)
        # One whole click (move + press/release) is one logical action: hold
        # the lock across all of it so a concurrent agent's input can't land
        # in between the move and the button event.
        with self._lock:
            if x is not None and y is not None:
                self.move(x, y)
                time.sleep(0.04)
            for index in range(max(1, int(count))):
                if index:
                    time.sleep(0.09)  # inside the double-click window
                self._xtst.XTestFakeButtonEvent(self._display, code, True, 0)
                self._xtst.XTestFakeButtonEvent(self._display, code, False, 0)
            self._x11.XSync(self._display, False)

    def scroll(self, amount: int, horizontal: bool = False) -> None:
        self._connect()
        if horizontal:
            button = BUTTON_NAMES["scroll_right"] if amount > 0 else BUTTON_NAMES["scroll_left"]
        else:
            button = BUTTON_NAMES["scroll_down"] if amount > 0 else BUTTON_NAMES["scroll_up"]
        with self._lock:
            for _ in range(min(60, abs(int(amount)))):
                self._xtst.XTestFakeButtonEvent(self._display, button, True, 0)
                self._xtst.XTestFakeButtonEvent(self._display, button, False, 0)
                time.sleep(0.012)
            self._x11.XSync(self._display, False)

    def key(self, combo: str) -> None:
        """Press a chord such as "ctrl+shift+t" or a single named key."""
        self._connect()
        parts = [part for part in str(combo).split("+") if part.strip()]
        if not parts:
            return
        modifiers = [MODIFIER_KEYSYMS[p.lower()] for p in parts[:-1] if p.lower() in MODIFIER_KEYSYMS]
        main = parts[-1]
        keysym = self._keysym_for_name(main)
        if not keysym:
            raise ControlError(f"unknown key: {main}")

        with self._lock:
            held = []
            for name in modifiers:
                code = self._keycode_for_keysym(self._keysym_for_name(name))
                if code:
                    self._xtst.XTestFakeKeyEvent(self._display, code, True, 0)
                    held.append(code)
            code, shifted, restore = self._resolve(keysym)
            try:
                shift_code = 0
                if shifted:
                    shift_code = self._keycode_for_keysym(self._keysym_for_name("Shift_L"))
                    if shift_code:
                        self._xtst.XTestFakeKeyEvent(self._display, shift_code, True, 0)
                self._xtst.XTestFakeKeyEvent(self._display, code, True, 0)
                self._xtst.XTestFakeKeyEvent(self._display, code, False, 0)
                if shifted and shift_code:
                    self._xtst.XTestFakeKeyEvent(self._display, shift_code, False, 0)
            finally:
                for code_held in reversed(held):
                    self._xtst.XTestFakeKeyEvent(self._display, code_held, False, 0)
                if restore:
                    self._release_scratch(restore)
                self._x11.XSync(self._display, False)

    def type_text(self, text: str, delay: float = 0.012) -> None:
        """Type a string one character at a time, borrowing keycodes as needed."""
        self._connect()
        # Hold the lock for the whole string: typing is one logical action,
        # and a concurrent agent's keystrokes must not interleave with it.
        with self._lock:
            for character in str(text):
                keysym = self._keysym_for_char(character)
                if not keysym:
                    continue
                code, shifted, restore = self._resolve(keysym)
                if not code:
                    continue
                shift_code = 0
                if shifted:
                    shift_code = self._keycode_for_keysym(self._keysym_for_name("Shift_L"))
                    if shift_code:
                        self._xtst.XTestFakeKeyEvent(self._display, shift_code, True, 0)
                self._xtst.XTestFakeKeyEvent(self._display, code, True, 0)
                self._xtst.XTestFakeKeyEvent(self._display, code, False, 0)
                if shifted and shift_code:
                    self._xtst.XTestFakeKeyEvent(self._display, shift_code, False, 0)
                if restore:
                    self._release_scratch(restore)
                self._x11.XFlush(self._display)
                time.sleep(max(0.0, delay))

    def pointer_position(self) -> tuple[int, int]:
        self._connect()
        root = ctypes.c_ulong()
        child = ctypes.c_ulong()
        root_x, root_y = ctypes.c_int(), ctypes.c_int()
        win_x, win_y = ctypes.c_int(), ctypes.c_int()
        mask = ctypes.c_uint()
        self._x11.XDefaultRootWindow.restype = ctypes.c_ulong
        self._x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self._x11.XQueryPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint)]
        window = self._x11.XDefaultRootWindow(self._display)
        self._x11.XQueryPointer(self._display, window, ctypes.byref(root), ctypes.byref(child),
                                ctypes.byref(root_x), ctypes.byref(root_y),
                                ctypes.byref(win_x), ctypes.byref(win_y), ctypes.byref(mask))
        return root_x.value, root_y.value

    # ----------------------------------------------------------------- keysyms

    def _keysym_for_name(self, name: str) -> int:
        keysym = self._x11.XStringToKeysym(name.encode())
        if not keysym and len(name) == 1:
            keysym = self._keysym_for_char(name)
        if not keysym:
            keysym = self._x11.XStringToKeysym(name.capitalize().encode())
        return keysym

    def _keysym_for_char(self, character: str) -> int:
        if character in CHAR_KEYSYM_NAMES:
            return self._x11.XStringToKeysym(CHAR_KEYSYM_NAMES[character].encode())
        codepoint = ord(character)
        if 0x20 <= codepoint <= 0xFF:
            return codepoint                      # Latin-1 keysyms equal their codepoint
        return 0x01000000 + codepoint             # the Unicode keysym range

    def _keycode_for_keysym(self, keysym: int) -> int:
        if not keysym:
            return 0
        return self._x11.XKeysymToKeycode(self._display, ctypes.c_ulong(keysym))

    def _resolve(self, keysym: int) -> tuple[int, bool, int]:
        """Find (keycode, needs shift, scratch keycode to hand back)."""
        code = self._keycode_for_keysym(keysym)
        if code:
            shifted = self._needs_shift(code, keysym)
            if shifted is not None:
                return code, shifted, 0
        scratch = self._borrow_scratch(keysym)
        return scratch, False, scratch

    def _needs_shift(self, keycode: int, keysym: int) -> bool | None:
        count = ctypes.c_int()
        mapping = self._x11.XGetKeyboardMapping(self._display, ctypes.c_ubyte(keycode), 1,
                                                ctypes.byref(count))
        if not mapping:
            return None
        try:
            per = count.value
            levels = [mapping[i] for i in range(per)]
        finally:
            self._x11.XFree(mapping)
        if levels and levels[0] == keysym:
            return False
        if len(levels) > 1 and levels[1] == keysym:
            return True
        return None

    def _borrow_scratch(self, keysym: int) -> int:
        """Temporarily bind a keysym the layout cannot otherwise reach."""
        keycode = self._free_keycode()
        if not keycode:
            return 0
        values = (ctypes.c_ulong * 2)(keysym, keysym)
        self._x11.XChangeKeyboardMapping(self._display, keycode, 2, values, 1)
        self._x11.XSync(self._display, False)
        return keycode

    def _release_scratch(self, keycode: int) -> None:
        values = (ctypes.c_ulong * 2)(0, 0)
        self._x11.XChangeKeyboardMapping(self._display, keycode, 2, values, 1)
        self._x11.XSync(self._display, False)

    def _free_keycode(self) -> int:
        """A keycode the current layout leaves unmapped, searched from the top."""
        count = ctypes.c_int()
        span = self._max_keycode - self._min_keycode + 1
        mapping = self._x11.XGetKeyboardMapping(self._display,
                                                ctypes.c_ubyte(self._min_keycode),
                                                span, ctypes.byref(count))
        if not mapping:
            return 0
        try:
            per = count.value or 1
            for index in range(span - 1, -1, -1):
                base = index * per
                if all(mapping[base + level] == 0 for level in range(per)):
                    return self._min_keycode + index
        finally:
            self._x11.XFree(mapping)
        return 0
