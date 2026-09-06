"""Running work on the GTK main thread.

GDK and Xlib are not thread-safe. Every call that touches a window, a pixbuf
from the server, or the display connection has to happen on the thread that
owns the main loop, or X replies get delivered to the wrong caller and the
connection desynchronises ("sequence lost ... in reply type").

Clicky's turns run on a worker thread, so anything graphical they need goes
through `run_on_main`, which schedules the call and waits for its result.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from . import gtkcompat  # noqa: F401
from gi.repository import GLib  # noqa: E402

_MAIN_THREAD = threading.current_thread()


def on_main_thread() -> bool:
    return threading.current_thread() is _MAIN_THREAD


def run_on_main(function: Callable[..., Any], *args, timeout: float = 30.0, **kwargs) -> Any:
    """Call `function` on the GTK main thread and return what it returns."""
    if on_main_thread():
        return function(*args, **kwargs)

    done = threading.Event()
    box: dict[str, Any] = {}

    def invoke() -> bool:
        try:
            box["value"] = function(*args, **kwargs)
        except BaseException as exc:  # re-raised on the calling thread below
            box["error"] = exc
        finally:
            done.set()
        return False

    GLib.idle_add(invoke, priority=GLib.PRIORITY_DEFAULT)
    if not done.wait(timeout):
        raise TimeoutError(f"{getattr(function, '__name__', function)} did not finish on the main thread")
    if "error" in box:
        raise box["error"]
    return box.get("value")
