"""Local control bridge.

A small HTTP server bound to the loopback interface so scripts, editors, window
manager keybindings and the agent's own command shims can drive Clicky. The
route names and payloads match OpenClicky's bridge, so tooling written for that
works here unchanged.

Every request except /health must carry the token from
~/.local/state/clicky/bridge.token.

    curl -sS -H "X-Clicky-Token: $(clicky token)" \\
         -d '{"x":640,"y":520,"caption":"Click this menu","durationMs":4500}' \\
         http://127.0.0.1:32123/cursor
"""

from __future__ import annotations

import hmac
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import bridge_token

MAX_BODY = 512 * 1024
MAX_SUBSCRIBERS = 8


class EventHub:
    """Fan-out for the /events stream."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue] = []

    def subscribe(self) -> queue.Queue | None:
        with self._lock:
            if len(self._subscribers) >= MAX_SUBSCRIBERS:
                return None
            channel: queue.Queue = queue.Queue(maxsize=256)
            self._subscribers.append(channel)
            return channel

    def unsubscribe(self, channel: queue.Queue) -> None:
        with self._lock:
            if channel in self._subscribers:
                self._subscribers.remove(channel)

    def publish(self, kind: str, **fields) -> None:
        payload = {"type": kind, "at": time.time(), **fields}
        with self._lock:
            channels = list(self._subscribers)
        for channel in channels:
            try:
                channel.put_nowait(payload)
            except queue.Full:
                pass  # a listener that cannot keep up simply misses events


class _Handler(BaseHTTPRequestHandler):
    server_version = "clicky/0.2"
    protocol_version = "HTTP/1.1"
    app = None
    hub: EventHub = None      # type: ignore
    token = ""

    def log_message(self, *_args) -> None:  # keep the terminal quiet
        return

    # ------------------------------------------------------------------ plumbing

    def _reply(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        if not self.token:
            return True
        supplied = self.headers.get("X-Clicky-Token", "")
        if not supplied:
            from urllib.parse import parse_qs, urlparse
            supplied = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
        return hmac.compare_digest(supplied, self.token)

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0 or length > MAX_BODY:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")) or {}
        except (ValueError, UnicodeDecodeError):
            return {}

    @staticmethod
    def _duration(payload: dict, default: float = 12.0) -> float:
        for key in ("durationMs", "duration_ms"):
            if key in payload:
                try:
                    return max(0.5, min(120.0, float(payload[key]) / 1000.0))
                except (TypeError, ValueError):
                    return default
        try:
            return max(0.5, min(120.0, float(payload.get("ttl", default))))
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------------- routes

    def do_GET(self) -> None:  # noqa: N802
        route = self.path.split("?")[0]
        if route == "/health":
            return self._reply(200, {"ok": True, "app": "clicky",
                                     "version": self.app.version if self.app else ""})
        if not self._authorised():
            return self._reply(401, {"ok": False, "error": "bad or missing token"})
        if route == "/status":
            return self._reply(200, {"ok": True, **self.app.status()})
        if route == "/events":
            return self._stream_events()
        self._reply(404, {"ok": False, "error": "unknown route"})

    def _stream_events(self) -> None:
        channel = self.hub.subscribe()
        if channel is None:
            return self._reply(503, {"ok": False, "error": "too many event listeners"})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    payload = channel.get(timeout=15)
                    chunk = f"data: {json.dumps(payload)}\n\n".encode()
                except queue.Empty:
                    chunk = b": keepalive\n\n"   # keeps proxies and clients honest
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.hub.unsubscribe(channel)

    def do_POST(self) -> None:  # noqa: N802
        route = self.path.split("?")[0]
        if not self._authorised():
            return self._reply(401, {"ok": False, "error": "bad or missing token"})
        payload = self._body()
        app = self.app

        try:
            handler = getattr(self, "_route_" + route.strip("/").replace("/", "_"), None)
            if handler is None:
                return self._reply(404, {"ok": False, "error": "unknown route"})
            return handler(app, payload)
        except Exception as exc:  # never let one bad request take the server down
            return self._reply(500, {"ok": False, "error": str(exc)[:300]})

    # -- conversation ---------------------------------------------------------

    def _route_ask(self, app, payload: dict):
        text = str(payload.get("text") or "").strip()
        if not text:
            return self._reply(400, {"ok": False, "error": "text is required"})
        mode = "agent" if payload.get("mode") == "agent" else "talk"
        capture = bool(payload.get("capture", True))
        app.ask_async(text, capture=capture, mode=mode, source="bridge")
        self._reply(202, {"ok": True, "accepted": True})

    def _route_agent_spawn(self, app, payload: dict):
        task = str(payload.get("task") or "").strip()
        if not task:
            return self._reply(400, {"ok": False, "error": "task is required"})
        job = app.agents.spawn(task)
        if job is None:
            return self._reply(429, {"ok": False, "error": "too many background agents running"})
        self._reply(202, {"ok": True, "id": job.id})

    def _route_reset(self, app, _payload: dict):
        app.reset_conversation()
        self._reply(200, {"ok": True})

    def _route_stop(self, app, _payload: dict):
        app.stop_current()
        self._reply(200, {"ok": True})

    # -- drawing --------------------------------------------------------------

    def _route_cursor(self, app, payload: dict):
        try:
            x, y = float(payload["x"]), float(payload["y"])
        except (KeyError, TypeError, ValueError):
            return self._reply(400, {"ok": False, "error": "x and y are required"})
        app.bridge_cursors(
            [{"x": x, "y": y,
              "label": str(payload.get("caption") or payload.get("label") or ""),
              "accent": str(payload.get("accentHex") or payload.get("accent") or "")}],
            ttl=self._duration(payload),
            normalized=bool(payload.get("normalized")),
            replace=True,
        )
        self._reply(200, {"ok": True})

    # Kept for callers that prefer the older name.
    _route_point = _route_cursor

    def _route_cursors(self, app, payload: dict):
        raw = payload.get("cursors") or payload.get("markers") or []
        cursors = []
        for entry in raw:
            if not isinstance(entry, dict) or "x" not in entry or "y" not in entry:
                continue
            try:
                cursors.append({
                    "x": float(entry["x"]), "y": float(entry["y"]),
                    "label": str(entry.get("caption") or entry.get("label") or ""), "kind": entry.get("kind", "point"), "dx": entry.get("dx", 0), "dy": entry.get("dy", 0),
                    "accent": str(entry.get("accentHex") or entry.get("accent") or ""),
                })
            except (TypeError, ValueError):
                continue
        if not cursors:
            return self._reply(400, {"ok": False, "error": "cursors must be a list of {x, y}"})
        app.bridge_cursors(cursors, ttl=self._duration(payload),
                           normalized=bool(payload.get("normalized")), replace=True)
        self._reply(200, {"ok": True, "count": len(cursors)})

    def _route_caption(self, app, payload: dict):
        text = str(payload.get("text") or payload.get("caption") or "").strip()
        if not text:
            return self._reply(400, {"ok": False, "error": "text is required"})
        try:
            x, y = float(payload["x"]), float(payload["y"])
        except (KeyError, TypeError, ValueError):
            return self._reply(400, {"ok": False, "error": "x and y are required"})
        app.bridge_cursors([{"x": x, "y": y, "label": text,
                             "accent": str(payload.get("accentHex") or "")}],
                           ttl=self._duration(payload),
                           normalized=bool(payload.get("normalized")), replace=True)
        self._reply(200, {"ok": True})

    def _route_clear(self, app, _payload: dict):
        app.bridge_clear()
        self._reply(200, {"ok": True})

    def _route_gallery(self, app, payload: dict):
        images = [str(p) for p in (payload.get("images") or [])]
        if not images:
            return self._reply(400, {"ok": False, "error": "images is required"})
        app.bridge_gallery(images)
        self._reply(200, {"ok": True, "count": len(images)})

    # -- screen and voice -----------------------------------------------------

    def _route_screenshot(self, app, payload: dict):
        monitor = payload.get("monitor")
        if payload.get("full"):
            monitor = "all"
        shot = app.bridge_screenshot(monitor)
        if shot is None:
            return self._reply(503, {"ok": False, "error": "could not capture the screen"})
        self._reply(200, {"ok": True, "path": shot.path, "width": shot.width,
                          "height": shot.height, "originX": shot.origin_x,
                          "originY": shot.origin_y, "monitor": shot.monitor})

    def _route_speak(self, app, payload: dict):
        text = str(payload.get("text") or "").strip()
        if not text:
            return self._reply(400, {"ok": False, "error": "text is required"})
        app.bridge_say(text)
        self._reply(200, {"ok": True})

    # -- desktop control ------------------------------------------------------

    def _control(self, app, action, *args, **kwargs):
        if not app.control_allowed():
            return self._reply(403, {"ok": False,
                                     "error": "desktop control is off; set control.enabled"})
        try:
            result = action(*args, **kwargs)
        except Exception as exc:
            return self._reply(500, {"ok": False, "error": str(exc)[:300]})
        body = {"ok": True}
        if isinstance(result, dict):
            body.update(result)
        return self._reply(200, body)

    def _route_control_click(self, app, payload: dict):
        x, y = _maybe_int(payload.get("x")), _maybe_int(payload.get("y"))
        if x is not None and y is not None:
            app.bridge_click(x, y)
        return self._control(app, app.control.click, x, y,
                             str(payload.get("button") or "left"),
                             int(payload.get("count") or 1))

    def _route_control_move(self, app, payload: dict):
        return self._control(app, app.control.move,
                             int(payload.get("x") or 0), int(payload.get("y") or 0))

    def _route_control_type(self, app, payload: dict):
        text = str(payload.get("text") or "")
        if not text:
            return self._reply(400, {"ok": False, "error": "text is required"})
        return self._control(app, app.control.type_text, text,
                             float(payload.get("delay") or 0.012))

    def _route_control_key(self, app, payload: dict):
        combo = str(payload.get("combo") or payload.get("key") or "")
        if not combo:
            return self._reply(400, {"ok": False, "error": "combo is required"})
        return self._control(app, app.control.key, combo)

    def _route_control_scroll(self, app, payload: dict):
        return self._control(app, app.control.scroll,
                             int(payload.get("amount") or 0),
                             bool(payload.get("horizontal")))

    def _route_control_scroll_capture(self, app, payload: dict):
        return self._control(app, app.bridge_scroll_capture,
                             str(payload.get("direction") or "down"),
                             int(payload.get("times") or 3),
                             bool(payload.get("horizontal")),
                             payload.get("monitor"))

    def _route_control_pointer(self, app, _payload: dict):
        def read():
            x, y = app.control.pointer_position()
            return {"x": x, "y": y}
        return self._control(app, read)


def _maybe_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


class Bridge:
    def __init__(self, app, cfg):
        self.app = app
        self.cfg = cfg
        self.hub = EventHub()
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.host = cfg.get("bridge.host", "127.0.0.1")
        self.port = int(cfg.get("bridge.port", 32123))
        self.token = ""

    def start(self) -> str:
        if not self.cfg.get("bridge.enabled", True):
            return "bridge disabled"
        if self.host not in ("127.0.0.1", "::1", "localhost"):
            # A channel that can drive the desktop must not be reachable off-box.
            print(f"clicky: refusing to bind the bridge to {self.host}; using 127.0.0.1")
            self.host = "127.0.0.1"
        self.token = bridge_token() if self.cfg.get("bridge.require_token", True) else ""

        handler = type("Handler", (_Handler,),
                       {"app": self.app, "hub": self.hub, "token": self.token})
        try:
            self.server = ThreadingHTTPServer((self.host, self.port), handler)
        except OSError as exc:
            return f"bridge unavailable on {self.host}:{self.port} ({exc.strerror})"
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True, name="clicky-bridge")
        self.thread.start()
        return f"bridge on http://{self.host}:{self.port}"

    def publish(self, kind: str, **fields) -> None:
        self.hub.publish(kind, **fields)

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
