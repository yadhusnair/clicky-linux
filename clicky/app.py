"""The Clicky application.

The loop: a hotkey starts listening, speech becomes text, the screen is
captured, both go to a persistent CLI agent session, and the answer comes back
as speech in your ear and arrows on your desktop. In agent mode the same session
can also click, type and scroll for you.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from pathlib import Path

from . import gtkcompat  # noqa: F401
from gi.repository import GLib, Gtk  # noqa: E402

from . import __version__, memory, screen as screen_mod, sound, tools
from .agents import AgentManager
from .backend.factory import build_backend
from .bridge import Bridge
from .config import CACHE_HOME, Config, ensure_dirs
from .control import DesktopControl
from .mainloop import run_on_main
from .protocol import (AGENT_SYSTEM_PROMPT, MarkerStream, TALK_SYSTEM_PROMPT,
                       parse_reply, spoken_form)
from .speech import SentenceSpeaker
from .ui.buddy import Buddy, build_popup, build_ask_dialog
from .ui.chat import ChatPanel, install_css
from .ui.gallery import Gallery
from .ui.hotkey import HotkeyManager
from .ui.overlay import Overlay
from .ui.tray import AgentTray
from .voice.recorder import Recorder
from .voice.stt import SpeechToText
from .voice.tts import TextToSpeech

AGENT_TRIGGER = re.compile(r"^\s*(hey\s+)?clicky[\s,]+agent\b[:,]?\s*", re.IGNORECASE)
WAKE_PREFIX = re.compile(r"^\s*(hey\s+)?clicky[\s,]*", re.IGNORECASE)
BG_TRIGGER = re.compile(r"^\s*/bg\s+", re.IGNORECASE)


class ClickyApp:
    version = __version__

    def __init__(self, cfg: Config):
        self.cfg = cfg
        ensure_dirs()
        install_css()

        self.control = DesktopControl()
        self.backend = build_backend(cfg, self._system_prompt("talk"),
                                     self._system_prompt("agent"))
        self.recorder = Recorder(cfg)
        self.stt = SpeechToText(cfg)
        # Marker positions queued up while streaming, applied one at a time as
        # each sentence actually starts being spoken -- so the buddy visits a
        # second location only once it is done talking about the first one,
        # instead of racing ahead of its own speech.
        self._pending_moves: list[tuple[float, float]] = []
        self.tts = TextToSpeech(cfg, lambda text: GLib.idle_add(self._on_speak_start, text))

        self.overlay = Overlay(cfg.get("ui.accent", "#3ba7ff"))
        self.gallery = Gallery(cfg)
        self.chat = ChatPanel(cfg, self._submit_typed, self.stop_current, self.reset_conversation)
        self.ask_dialog = build_ask_dialog(self._submit_typed)
        self.buddy = Buddy(cfg)
        self.buddy.set_obstacle_source(self.overlay.label_rects)
        self.overlay.set_speech_rect_source(self.buddy.bubble_rect)
        self.agents = AgentManager(self)
        self.agent_tray = AgentTray(self.agents)

        self.hotkeys = HotkeyManager()
        self.bridge = Bridge(self, cfg)
        self._jobs: queue.Queue = queue.Queue()
        self._worker = threading.Thread(target=self._work, daemon=True, name="clicky-worker")
        self._last_shot: screen_mod.Shot | None = None
        self._busy = False
        self._generation = 0
        self._last_activity = time.monotonic()
        self._conversation_active = False
        self._notes: list[str] = []
        self._menu: Gtk.Window | None = None  # built lazily, reused after that

    # ------------------------------------------------------------------ prompts

    def _system_prompt(self, mode: str) -> str:
        base = AGENT_SYSTEM_PROMPT if mode == "agent" else TALK_SYSTEM_PROMPT
        extra = memory.prompt_section(self.cfg)
        if mode == "agent" and self.control_allowed():
            extra += ("\nDesktop control is available. These are on your PATH:\n"
                      + tools.describe()
                      + "\nCoordinates are absolute screen pixels. Take a fresh "
                        "clicky-shot after anything that changes the screen, and "
                        "never type into a password field.\n")
        return base + extra

    # -------------------------------------------------------------------- start

    def start(self) -> None:
        self._worker.start()
        if self.cfg.get("voice.enabled", True) and self.stt.available():
            threading.Thread(target=self.stt.warm, daemon=True, name="clicky-stt-warm").start()

        self._notes.append(self.bridge.start())
        if self.bridge.server is not None:
            self.backend.set_env(tools.agent_env(self.bridge.host, self.bridge.port,
                                                 self.bridge.token))
        elif self.control_allowed():
            self._notes.append("desktop control off: the bridge did not start")

        self._bind_hotkeys()
        self.backend.start()
        GLib.timeout_add_seconds(60, self._check_idle_reset)

        if not self.cfg.get("ui.start_hidden", False):
            self.buddy.show_all()
        self.set_state("idle")
        self.chat.set_status(self._status_line())
        for note in self._notes:
            print(f"clicky: {note}", flush=True)

    def _bind_hotkeys(self) -> None:
        if not self.hotkeys.available():
            self._notes.append(f"hotkeys off ({self.hotkeys.error})")
            return
        plan = [
            ("talk", self._talk_press, self._talk_release),
            ("agent", self._agent_press, self._agent_release),
            ("ask", lambda: GLib.idle_add(self._open_chat), None),
            ("dismiss", lambda: GLib.idle_add(self._dismiss), None),
            ("menu", lambda: GLib.idle_add(self._trigger_menu), None),
            ("clear_drawing", lambda: GLib.idle_add(self.overlay.clear), None),
        ]
        bound = []
        for name, press, release in plan:
            spec = self.cfg.get(f"hotkeys.{name}")
            if spec and self.hotkeys.bind(spec, on_press=press, on_release=release):
                bound.append(f"{spec} {name}")
        self.hotkeys.start()
        self._notes.append("hotkeys: " + (", ".join(bound) if bound
                                          else f"none bound ({self.hotkeys.error})"))

    # ------------------------------------------------------------------- state

    def set_state(self, state: str) -> None:
        GLib.idle_add(self.buddy.set_state, state)
        self.bridge.publish("state", state=state)

    def _apply_state(self, generation: int, state: str) -> None:
        """Like set_state, but a no-op if this turn was interrupted since it
        started -- otherwise a slow-to-unwind old turn can stomp the state a
        newer one already set, leaving the buddy showing a stale state."""
        if generation == self._generation:
            self.set_state(state)

    def control_allowed(self, mode: str = "agent") -> bool:
        if not self.cfg.get("control.enabled", True):
            return False
        if self.cfg.get("control.agent_only", True) and mode != "agent":
            # Talk mode answers and points. It never touches the pointer.
            return mode == "agent"
        return True

    def status(self) -> dict:
        return {
            "version": self.version,
            "engine": self.backend.name,
            "busy": self._busy,
            "state": self.buddy.state,
            "stt": self.stt.describe(),
            "tts": self.tts.describe(),
            "control": self.control_allowed() and self.control.available(),
            "hotkeys": self.cfg.get("hotkeys"),
            "agents": len(self.agents.list_jobs()),
        }

    def _status_line(self) -> str:
        return f"{self.backend.name} · ears {self.stt.describe()} · voice {self.tts.describe()}"

    # ------------------------------------------------------- push to talk flow

    def _talk_press(self) -> None:
        self._begin_listening("talk")

    def _talk_release(self) -> None:
        self._end_listening("talk")

    def _agent_press(self) -> None:
        self._begin_listening("agent")

    def _agent_release(self) -> None:
        self._end_listening("agent")

    def _begin_listening(self, mode: str) -> None:
        if self._busy:
            # Interrupt whatever is in flight and start fresh, rather than
            # refusing -- the hotkey should always mean "listen now".
            self.stop_current()
        if not self.cfg.get("voice.enabled", True) or not self.recorder.available():
            GLib.idle_add(self._open_chat)
            return
        if not self.stt.available():
            self._note("no speech-to-text engine yet, opening the text box instead")
            GLib.idle_add(self._open_chat)
            return
        self.tts.stop()                     # barge-in: talking over Clicky stops it
        if self.recorder.start():
            # A distinct state from plain "listening" so the buddy stays red
            # (agent-mode's colour) through the whole interaction instead of
            # flashing blue while recording and only turning red once the
            # turn actually starts.
            self.set_state("agent_listening" if mode == "agent" else "listening")
        if mode == "agent":
            sound.play("launch", enabled=self.cfg.get("sounds.enabled", True))
        else:
            sound.play("listening", enabled=self.cfg.get("sounds.enabled", True))

    def _end_listening(self, mode: str) -> None:
        if not self.recorder.recording:
            return
        wav = self.recorder.stop()
        self.set_state("idle")
        if not wav:
            if self.recorder.last_error:
                self._note(self.recorder.last_error)
            return
        self._jobs.put({"kind": "voice", "wav": wav, "mode": mode})
        self.set_state("agent" if mode == "agent" else "thinking")

    # -------------------------------------------------------------- entry points

    def ask_async(self, text: str, capture: bool = True, mode: str = "talk",
                  source: str = "ui") -> None:
        self._jobs.put({"kind": "text", "text": text, "capture": capture,
                        "mode": mode, "source": source})
        self.set_state("agent" if mode == "agent" else "thinking")

    def _submit_typed(self, text: str) -> None:
        if BG_TRIGGER.match(text):
            task = BG_TRIGGER.sub("", text)
            self.chat.append("you", f"/bg {task}", "you")
            job = self.agents.spawn(task)
            if job:
                self.chat.append("", f"background agent {job.id} started", "note")
            return
        mode = "talk"
        if AGENT_TRIGGER.match(text):
            mode = "agent"
            text = AGENT_TRIGGER.sub("", text)
        self.chat.append("you", text, "you")
        self.ask_async(text, capture=bool(self.cfg.get("capture.on_ask", True)), mode=mode)

    def stop_current(self) -> None:
        self._generation += 1
        self.tts.stop()
        self.backend.interrupt()
        self.overlay.clear()
        self.buddy.resume_following()
        self._pending_moves.clear()
        self._busy = False
        self.set_state("idle")
        self.chat.set_status("stopped")
        self.bridge.publish("stopped")

    def _on_speak_start(self, text: str) -> None:
        """Fires right as a queued line of speech starts playing -- the cue
        to advance to wherever the buddy was told to point at next, so a
        move and the sentence about it land together."""
        if self._pending_moves:
            x, y = self._pending_moves.pop(0)
            self.buddy.move_to(x, y)
        self.buddy.set_speech(text)

    def _queue_move(self, x: float, y: float) -> None:
        def _append() -> None:
            if self._pending_moves and self._pending_moves[-1] == (x, y):
                return
            self._pending_moves.append((x, y))
        GLib.idle_add(_append)


    def cycle_engine(self) -> None:
        from .backend.factory import available_engines, build_backend
        engines = available_engines()
        if len(engines) < 2:
            return
            
        current = self.backend.name.lower()
        try:
            idx = engines.index(current)
            next_engine = engines[(idx + 1) % len(engines)]
        except ValueError:
            next_engine = engines[0]
            
        self.backend.stop()
        self.cfg.set("backend.engine", next_engine)
        self.cfg.save()
        self.backend = build_backend(self.cfg, self._system_prompt("talk"),
                                     self._system_prompt("agent"))
        self.backend.set_env(tools.agent_env(self.bridge.host, self.bridge.port, self.bridge.token) if self.bridge.server else {})
        self.backend.start()
        
        # Notify the user
        self._note(f"Switched engine to {next_engine}")

    def _current_model_name(self) -> str:
        engine = self.backend.name.lower()
        return self.cfg.get(f"backend.{engine}_model") or "default"

    def open_model_picker(self, x: int, y: int) -> None:
        from .backend.factory import available_models
        engine = self.backend.name.lower()
        self._note(f"loading {engine} models…")

        def _fetch() -> None:
            models = available_models(engine)
            GLib.idle_add(self._show_model_picker, engine, models, x, y)

        threading.Thread(target=_fetch, daemon=True).start()

    def _show_model_picker(self, engine: str, models: list, x: int, y: int) -> bool:
        if not models:
            self._note(f"no model list available for {engine}")
            return False

        current = self.cfg.get(f"backend.{engine}_model") or ""
        items = []
        for model_id, name in models:
            label = f"{name} (current)" if model_id == current else name
            items.append((label, lambda m=model_id, n=name: self._switch_model(engine, m, n)))

        if self._menu is not None:
            try:
                self._menu.destroy()
            except Exception:
                pass
        self._menu = build_popup(items)
        self._menu.move(x, y)
        self._menu.show_all()
        self._menu.present()
        return False

    def _switch_model(self, engine: str, model_id: str, name: str) -> None:
        self.backend.stop()
        self.cfg.set(f"backend.{engine}_model", model_id)
        self.cfg.save()
        self.backend = build_backend(self.cfg, self._system_prompt("talk"),
                                     self._system_prompt("agent"))
        self.backend.set_env(tools.agent_env(self.bridge.host, self.bridge.port, self.bridge.token) if self.bridge.server else {})
        self.backend.start()
        self._note(f"Switched model to {name}")

    def reset_conversation(self) -> None:
        self.stop_current()
        self.backend.reset()
        self.chat.clear()
        self.chat.append("", "new conversation", "note")
        self.chat.set_status(self._status_line())
        self._conversation_active = False

    def _check_idle_reset(self) -> bool:
        """Start a fresh conversation after a long enough silence, so an
        all-day Clicky session doesn't keep resending an ever-growing
        transcript on every turn. A no-op once the conversation is already
        fresh, so this can tick forever without repeatedly resetting."""
        minutes = self.cfg.get("backend.idle_reset_minutes", 30)
        if minutes and self._conversation_active and not self._busy:
            if time.monotonic() - self._last_activity >= minutes * 60:
                self.reset_conversation()
        return True

    # ------------------------------------------------------------------ worker

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                self._run_job(job)
            except Exception as exc:  # one bad turn must never take the app down
                self._note(f"something went wrong: {exc}")
                self._flash_error()
            finally:
                self._busy = False

    def _run_job(self, job: dict) -> None:
        generation = self._generation
        self._busy = True
        self._last_activity = time.monotonic()
        self._conversation_active = True
        mode = job.get("mode", "talk")
        timing = {"start": time.monotonic()}

        text = self._job_text(job, generation)
        timing["transcribed"] = time.monotonic()
        if text is None:
            return
        if job["kind"] == "voice":
            if AGENT_TRIGGER.match(text):
                mode = "agent"
                text = AGENT_TRIGGER.sub("", text)
            else:
                text = WAKE_PREFIX.sub("", text)
            self.chat.append("you", text, "you")
            self.bridge.publish("heard", text=text, mode=mode)

        capture = self._should_capture(job)
        self._apply_state(generation, "agent" if mode == "agent" else "thinking")
        print(f"clicky: [{mode}] {text[:120]}", flush=True)

        shot = None
        images: list[str] = []
        if capture:
            self.chat.set_status("looking at your screen…")
            shot = self.capture_screen()
            if shot:
                images = [shot.path]
                text = (f"[screenshot attached: monitor {shot.monitor}, "
                        f"{shot.width}x{shot.height} logical pixels, "
                        f"origin {shot.origin_x},{shot.origin_y}]\n\n{text}")
            else:
                self._note("could not capture the screen"
                           + (" (Wayland blocks direct capture; install grim)"
                              if screen_mod.is_wayland() else ""))
        timing["captured"] = time.monotonic()

        self.chat.set_status("thinking…")
        reply, streamed = self._converse(text, images, mode, shot, generation)
        timing["replied"] = time.monotonic()

        if shot and not self.cfg.get("capture.keep_screenshots", False):
            screen_mod.cleanup(shot.path)

        if not reply.ok:
            self._note(reply.error or "the agent did not answer")
            self._flash_error(generation)
            return

        self._finish_turn(reply, streamed, shot, mode, generation, timing)

    # ------------------------------------------------------------- turn helpers

    def _job_text(self, job: dict, generation: int) -> str | None:
        if job["kind"] != "voice":
            if job.get("source") == "bridge":
                self.chat.append("bridge", job["text"], "you")
            return job["text"]

        self.chat.set_status("transcribing…")
        transcript = self.stt.transcribe(job["wav"])
        Path(job["wav"]).unlink(missing_ok=True)
        if not transcript.ok or not transcript.text:
            self._note(f"did not catch that ({transcript.error or 'no speech'})")
            self._apply_state(generation, "idle")
            return None
        return transcript.text

    def _should_capture(self, job: dict) -> bool:
        if job["kind"] == "voice":
            return bool(self.cfg.get("capture.on_talk", True))
        return bool(job.get("capture", True))

    def _converse(self, text: str, images: list[str], mode: str, shot, generation: int):
        """Run one turn, drawing and speaking as the answer arrives."""
        active_shot = shot or self._last_shot
        axis = (active_shot.width, active_shot.height) if active_shot else None
        stream = MarkerStream(axis)
        speaker = SentenceSpeaker(
            self.tts,
            enabled=bool(self.cfg.get("voice.enabled", True)
                         and self.cfg.get("ui.speak_while_streaming", True)
                         and self.tts.available()),
        )
        state = {"prose": "", "drew": False, "spoke": False, "ttl": None}

        def consume(chunk) -> None:
            if chunk.prose:
                state["prose"] += chunk.prose
                self.chat.append_stream(chunk.prose)
                speaker.feed(chunk.prose)
                pass
            if chunk.markers and (shot or self._last_shot):
                state["drew"] = True
                active_shot = shot or self._last_shot
                GLib.idle_add(self.overlay.add_annotation, chunk.markers,
                              active_shot, chunk.ttl or 12.0, mode)
                for marker in chunk.markers:
                    if marker.kind not in ("point", "cursor"):
                        # Shape markers (box/line/arc/circle/poly) already get
                        # their own fly-to-and-sketch animation from the
                        # overlay's per-item ghost cursor -- the buddy's own
                        # avatar should only travel for an explicit "look
                        # here" gesture, not chase every shape's anchor too.
                        continue
                    target = marker.to_screen(active_shot)
                    if speaker.enabled:
                        # Held back until speech actually reaches this point,
                        # so the buddy doesn't race ahead to the next spot
                        # while still explaining the previous one.
                        self._queue_move(target["x"], target["y"])
                    else:
                        GLib.idle_add(self.buddy.move_to, target["x"], target["y"])
                target_state = "agent" if mode == "agent" else "speaking"
                if self.buddy.state != target_state:
                    self._apply_state(generation, target_state)
            if chunk.images:
                GLib.idle_add(self.gallery.show_images, chunk.images)
            if chunk.ttl is not None:
                state["ttl"] = chunk.ttl
            if chunk.speak:
                speaker.drop()
                self.tts.enqueue(spoken_form(chunk.speak))
                state["spoke"] = True

        def on_event(event: dict) -> None:
            kind = event.get("type")
            if kind == "delta":
                consume(stream.feed(event.get("text", "")))
            elif kind == "tool":
                self.chat.set_status(f"using {event.get('name')}…")
                self.bridge.publish("tool", name=event.get("name"))

        self.chat.begin_stream("clicky")
        reply = self.backend.ask(text, images=images, mode=mode, on_event=on_event)

        if reply.ok and not state["prose"]:
            # A backend that cannot stream hands the whole answer over at once.
            consume(stream.feed(reply.text))
        consume(stream.flush())
        speaker.flush()
        state["spoke"] = state["spoke"] or speaker.spoke_anything
        return reply, state

    def _finish_turn(self, reply, streamed: dict, shot, mode: str, generation: int,
                     timing: dict | None = None) -> None:
        prose = streamed["prose"].strip()
        if not prose:
            active_shot = shot or self._last_shot
            axis = (active_shot.width, active_shot.height) if active_shot else None
            prose, annotation = parse_reply(reply.text, axis)
            if annotation.markers and active_shot:
                GLib.idle_add(self.overlay.show_annotation, annotation, active_shot, mode)
                streamed["drew"] = True
                for marker in annotation.markers:
                    if marker.kind not in ("point", "cursor"):
                        continue
                    target = marker.to_screen(active_shot)
                    GLib.idle_add(self.buddy.move_to, target["x"], target["y"])
            if annotation.images:
                GLib.idle_add(self.gallery.show_images, annotation.images)
            if annotation.speak and not streamed["spoke"] and self.tts.available() \
                    and self.cfg.get("voice.enabled", True):
                self.tts.enqueue(spoken_form(annotation.speak))
                streamed["spoke"] = True

        self.chat.end_stream(prose or "(no answer)")
        self.chat.set_status(self._status_line())
        self.bridge.publish("reply", text=prose, mode=mode, drew=streamed["drew"])
        print(f"clicky: reply {len(reply.text)} chars, drew={streamed['drew']}", flush=True)
        if reply.input_tokens or reply.output_tokens or reply.cost_usd:
            spend = (f"{reply.input_tokens + reply.output_tokens} tokens "
                    f"({reply.input_tokens} in / {reply.output_tokens} out)")
            if reply.cost_usd:
                spend += f" · ${reply.cost_usd:.4f}"
            print(f"clicky: {spend}", flush=True)
            self.chat.append("", spend, "note")

        if timing:
            transcribe_s = timing["transcribed"] - timing["start"]
            capture_s = timing["captured"] - timing["transcribed"]
            model_s = timing["replied"] - timing["captured"]
            pieces = []
            if transcribe_s > 0.05:
                pieces.append(f"transcribe {transcribe_s:.2f}s")
            if capture_s > 0.05:
                pieces.append(f"screenshot {capture_s:.2f}s")
            pieces.append(f"model {model_s:.2f}s")
            breakdown = f"{timing['replied'] - timing['start']:.2f}s to reply ({', '.join(pieces)})"
            print(f"clicky: {breakdown}", flush=True)
            self.chat.append("", breakdown, "note")

        if streamed["spoke"]:
            self._apply_state(generation, "agent" if mode == "agent" else "speaking")
            if self.tts.available() and self.cfg.get("voice.enabled", True):
                self.tts.wait_until_quiet(timeout=180)
            else:
                # Wait for the typewriter animation to finish
                while self.buddy._display_speech != self.buddy._target_speech:
                    time.sleep(0.1)
                # Give the user time to read it (2s + 0.05s per character)
                time.sleep(2.0 + len(self.buddy._target_speech) * 0.05)
            GLib.idle_add(self.buddy.set_speech, "")
        if mode == "agent":
            sound.play("done", self.cfg.get("sounds.agent_done", ""),
                       enabled=self.cfg.get("sounds.enabled", True))
        # Done showing whatever it pointed at -- go back to trailing the mouse.
        GLib.idle_add(self.buddy.resume_following)
        self._apply_state(generation, "idle")
        self._last_activity = time.monotonic()

    def _flash_error(self, generation: int | None = None) -> None:
        if generation is None:
            generation = self._generation
        self._apply_state(generation, "error")
        sound.play("error", enabled=self.cfg.get("sounds.enabled", True))
        time.sleep(1.2)
        self._apply_state(generation, "idle")

    def _note(self, text: str) -> None:
        # Also goes to the terminal: the chat panel is usually hidden, and a
        # silent failure is the worst kind for something driven by a hotkey.
        print(f"clicky: {text}", flush=True)
        self.chat.append("", text, "err")
        self.chat.set_status(text[:90])
        self.bridge.publish("error", message=text)

    # ------------------------------------------------------------------ capture

    def capture_screen(self, monitor=None):
        """Grab the screen with Clicky's own windows out of the way."""
        hide = [self.overlay]
        for window in (self.buddy, self.chat, self.gallery, self.agent_tray):
            if window.get_visible():
                hide.append(window)
        shot = run_on_main(
            screen_mod.capture,
            monitor if monitor is not None else self.cfg.get("capture.monitor", "focused"),
            int(self.cfg.get("capture.scale_max_px", 1600)),
            exclude_windows=hide,
            timeout=40.0,
        )
        if shot:
            self._last_shot = shot
        return shot

    # ------------------------------------------------------------------ bridge

    def bridge_cursors(self, cursors: list[dict], ttl: float, normalized: bool,
                       replace: bool = True) -> None:
        items = []
        for cursor in cursors:
            if normalized:
                x, y = self._normalised_to_screen(cursor["x"], cursor["y"])
            else:
                x, y = int(cursor["x"]), int(cursor["y"])
            items.append({"kind": cursor.get("kind", "point"), "x": x, "y": y, "dx": cursor.get("dx", 0), "dy": cursor.get("dy", 0),
                          "label": cursor.get("label", ""),
                          "accent": cursor.get("accent", "")})
        action = self.overlay.show_items if replace else self.overlay.add_items
        GLib.idle_add(action, items, ttl)

    def _normalised_to_screen(self, x: float, y: float) -> tuple[int, int]:
        if self._last_shot is not None:
            return self._last_shot.to_screen(x, y)
        bx, by, bw, bh = screen_mod.full_screen_geometry()
        return int(bx + x * bw), int(by + y * bh)

    def bridge_click(self, x: float, y: float, normalized: bool = False) -> None:
        if normalized:
            px, py = self._normalised_to_screen(x, y)
        else:
            px, py = int(x), int(y)
        self.overlay.add_items([{"kind": "click", "x": px, "y": py}], ttl=1.5)

    def bridge_drag(self, x1: float, y1: float, x2: float, y2: float, normalized: bool = False) -> None:
        if normalized:
            px1, py1 = self._normalised_to_screen(x1, y1)
            px2, py2 = self._normalised_to_screen(x2, y2)
        else:
            px1, py1 = int(x1), int(y1)
            px2, py2 = int(x2), int(y2)
        self.overlay.add_items([{"kind": "drag", "x": px1, "y": py1, "dx": px2, "dy": py2}], ttl=3.0)

    def bridge_clear(self) -> None:
        GLib.idle_add(self.overlay.clear)

    def bridge_say(self, text: str) -> None:
        self.tts.speak(text)

    def bridge_gallery(self, images: list[str]) -> None:
        GLib.idle_add(self.gallery.show_images, images)

    def bridge_screenshot(self, monitor=None):
        return self.capture_screen(monitor)

    def bridge_scroll_capture(self, direction: str = "down", times: int = 3,
                              horizontal: bool = False, monitor=None) -> dict | None:
        """Scroll repeatedly, screenshotting each viewport, and stitch them into
        one image -- for when a single screenshot doesn't show enough (a long
        log, a tall page) and re-asking after every scroll would be wasteful."""
        times = max(1, min(6, int(times or 3)))
        amount = 5 if direction in ("down", "right") else -5

        shots = []
        first = self.capture_screen(monitor)
        if first:
            shots.append(first)
        for _ in range(times):
            self.control.scroll(amount, horizontal)
            time.sleep(0.25)
            shot = self.capture_screen(monitor)
            if shot:
                shots.append(shot)

        if not shots:
            return None
        if len(shots) == 1:
            return {"path": shots[0].path, "width": shots[0].width, "height": shots[0].height}

        shots_dir = CACHE_HOME / "shots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        out_path = shots_dir / f"scroll-{int(time.time() * 1000)}.png"
        size = screen_mod.stitch([shot.path for shot in shots], str(out_path), horizontal=horizontal)
        for shot in shots:
            if not self.cfg.get("capture.keep_screenshots", False):
                screen_mod.cleanup(shot.path)
        if size is None:
            return None
        return {"path": str(out_path), "width": size[0], "height": size[1]}

    # ---------------------------------------------------------------- buddy UI

    def _open_settings(self) -> None:
        from .ui.settings import build_settings_window
        if hasattr(self, '_settings_win') and self._settings_win:
            self._settings_win.present()
        else:
            self._settings_win = build_settings_window(self)
            self._settings_win.connect("destroy", lambda w: setattr(self, '_settings_win', None))

    def _open_chat(self) -> bool:
        self.ask_dialog.show_near_pointer()
        return False

    def _dismiss(self) -> bool:
        self.overlay.clear()
        self.tts.stop()
        self.gallery.hide()
        self.buddy.resume_following()
        return False

    def _trigger_menu(self) -> None:
        if self._menu and self._menu.get_visible():
            self._menu.hide()
            return

        # Use GDK to get the pointer position — we are on the GTK main thread
        # here (called via GLib.idle_add), so GDK is safe. Using
        # control.pointer_position() opens a separate X11 display connection
        # without any coordination with the hotkey thread and can deadlock.
        try:
            from gi.repository import Gdk
            display = Gdk.Display.get_default()
            seat = display.get_default_seat() if display else None
            ptr = seat.get_pointer() if seat else None
            if ptr:
                _scr, px, py = ptr.get_position()
            else:
                px, py = 100, 100
        except Exception:
            px, py = 100, 100

        self._on_buddy_menu(px, py)

    def _on_buddy_menu(self, x: int, y: int) -> None:
        control_state = "on" if (self.control_allowed() and self.control.available()) else "off"
        items = [
            ("Ask…", lambda: GLib.idle_add(self._open_chat)),
            ("Show chat log", lambda: GLib.idle_add(self.chat.present_focused)),
            ("Look at my screen", lambda: self.ask_async(
                "What am I looking at? Give me a brief summary.")),
            (None, None),
            ("Clear drawing", lambda: GLib.idle_add(self.overlay.clear)),
            ("Stop talking", self.tts.stop),
            ("New conversation", self.reset_conversation),
            (None, None),
            (f"Engine: {self.backend.name}", self.cycle_engine),
            (f"Model: {self._current_model_name()}",
             lambda: GLib.idle_add(self.open_model_picker, x, y)),
            (f"Ears: {self.stt.describe()}", lambda: None),
            (f"Voice: {self.tts.describe()}", lambda: None),
            (f"Desktop control: {control_state}", lambda: None),
            (None, None),
            ("Settings", lambda: GLib.idle_add(self._open_settings)),
            ("Quit", self.quit),
        ]

        # Rebuild popup each time so labels (engine name, state) are current,
        # but destroy the old one first so we never accumulate dead windows
        # with live blur refresh timers behind them.
        if self._menu is not None:
            try:
                self._menu.destroy()
            except Exception:
                pass
        self._menu = build_popup(items)  # keep a reference so it is not GC'd

        # Move then show via a fresh idle_add so that the window is fully
        # realized before blur's refresh() fires — showing it inline here
        # would call gdk_win.hide() before the GdkWindow exists, causing a crash.
        def _show_menu() -> bool:
            self._menu.move(x, y)
            self._menu.show_all()
            self._menu.present()
            return False  # remove from idle queue

        GLib.idle_add(_show_menu)

    # ------------------------------------------------------------------- exit

    def quit(self) -> None:
        try:
            self.cfg.save()
        except Exception:
            pass
        self.hotkeys.stop()
        self.bridge.stop()
        self.tts.stop()
        self.backend.stop()
        Gtk.main_quit()
