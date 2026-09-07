"""Persistent `agy` CLI session.

Despite what the name once implied, agy is not actually single-shot: it
supports the same bidirectional `--input-format stream-json --output-format
stream-json` mode Clicky already uses for `claude`, and holding one process
open across turns gets the same prompt-cache reuse (confirmed live: a second
turn on the same process reread the first turn's context from cache instead
of reprocessing it, and answered correctly from it). The previous
implementation reconnected via `--continue`/`--conversation` and paid full
process-spawn and cold-context cost on every single turn -- this is what made
Clicky feel much slower on agy than the same CLI does kept open in a
terminal. Screenshots are still passed as file paths for agy to read, same
as before.

agy's event schema differs from claude's: input lines use `"event": "user"`
(not `"type"`), and streamed output arrives as `step_update` events with a
`text_delta` field rather than `stream_event`/`assistant` blocks.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Iterable

from .base import Backend, EventSink, Reply
from ..config import CACHE_HOME


class AgyBackend(Backend):
    name = "agy"

    def __init__(self, cfg, system_prompt: str = "", agent_system_prompt: str = ""):
        self.cfg = cfg
        self.system_prompt = system_prompt
        self.agent_system_prompt = agent_system_prompt
        self._proc: subprocess.Popen | None = None
        self._events: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._busy = False
        self._mode = "talk"
        self._stderr_tail: list[str] = []
        self._generation = 0
        self._first_turn = True
        self.conversation_id = ""

    # ---------------------------------------------------------------- process

    def _argv(self, mode: str) -> list[str]:
        backend = self.cfg.get("backend", {})
        # `-p` consumes the very next argument as the prompt; the real message
        # goes over stdin in stream-json mode, so it gets an empty one.
        argv = ["agy", "-p", "", "--input-format", "stream-json",
                "--output-format", "stream-json", "--disable-slash-commands"]
        model = backend.get(f"{mode}_model") or backend.get("model") or backend.get("agy_model")
        if model:
            argv += ["--model", model]
        # `backend.effort` is a Claude-only setting (see claude_backend.py) --
        # agy's own model catalog already bakes an effort tier into the model
        # id itself (gemini-3.8-flash-low/medium/high, etc.), so passing a
        # separate --effort here conflicts with whatever the chosen model
        # already implies as soon as the two disagree.
        # agy cannot prompt for permission in print mode, so an unapproved tool
        # call is auto-denied. Talk mode runs sandboxed; agent mode auto-approves
        # so it can actually do the work.
        if mode == "agent":
            argv += ["--dangerously-skip-permissions"]
        elif backend.get("agy_sandbox_talk", True):
            argv += ["--sandbox"]
        # Screenshots always land here; add it once up front rather than trying
        # to widen a running process's allowed directories mid-session.
        argv += ["--add-dir", str(CACHE_HOME / "shots")]
        for extra_dir in backend.get("add_dirs") or []:
            argv += ["--add-dir", extra_dir]
        argv += list(backend.get("extra_args") or [])
        return argv

    def start(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                return
            workdir = self.cfg.get("backend", {}).get("workdir") or str(Path.home())
            self._generation += 1
            generation = self._generation
            self._drain()
            self._stderr_tail = []
            self._first_turn = True
            self._proc = subprocess.Popen(
                self._argv(self._mode),
                cwd=workdir,
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            proc = self._proc
        threading.Thread(target=self._read_stdout, args=(proc, generation),
                         daemon=True, name="clicky-agy-out").start()
        threading.Thread(target=self._read_stderr, args=(proc,),
                         daemon=True, name="clicky-agy-err").start()

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            self._generation += 1
            self._drain()
        if not proc:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def reset(self) -> None:
        self.stop()
        self.conversation_id = ""
        self.start()

    def interrupt(self) -> None:
        """stream-json has no mid-turn cancel, so drop the process and reconnect."""
        self.stop()
        self.start()

    @property
    def busy(self) -> bool:
        return self._busy

    def _drain(self) -> None:
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                return

    # ------------------------------------------------------------------ pumps

    def _read_stdout(self, proc: subprocess.Popen, generation: int) -> None:
        if not proc.stdout:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._events.put((generation, json.loads(line)))
            except ValueError:
                continue
        self._events.put((generation, {"event": "__eof__"}))

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        if not proc.stderr:
            return
        for line in proc.stderr:
            self._stderr_tail.append(line.rstrip())
            del self._stderr_tail[:-20]

    # ------------------------------------------------------------------- turn

    def ask(
        self,
        text: str,
        images: Iterable[str] = (),
        mode: str = "talk",
        on_event: EventSink | None = None,
    ) -> Reply:
        if mode != self._mode:
            # Agent mode needs different permissions, so it needs its own process.
            self._mode = mode
            self.stop()
        self.start()
        with self._lock:
            proc = self._proc
            generation = self._generation
        if not proc or not proc.stdin:
            return Reply("", ok=False, error="agy CLI did not start")

        # agy has no --append-system-prompt, so the contract rides in the
        # prompt on the opening turn of each process and is carried by the
        # conversation afterwards.
        preamble = ""
        if self._first_turn:
            preamble = (self.agent_system_prompt if mode == "agent" else self.system_prompt).strip()
            if preamble:
                preamble += "\n\n---\n\n"
            self._first_turn = False

        shots = [str(Path(p).expanduser()) for p in images if Path(p).expanduser().is_file()]
        if shots:
            listing = "\n".join(f"- {p}" for p in shots)
            text = f"Read this screenshot of the user's screen first:\n{listing}\n\n{text}"

        payload = {"event": "user", "message": {"role": "user",
                  "content": [{"type": "text", "text": preamble + text}]}}
        self._busy = True
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, ValueError) as exc:
            self._busy = False
            return Reply("", ok=False, error=f"lost the agy session: {exc}")

        return self._collect(on_event, generation)

    def _collect(self, on_event: EventSink | None, generation: int) -> Reply:
        timeout = float(self.cfg.get("backend", {}).get("turn_timeout_sec", 300))
        deadline = time.monotonic() + timeout
        chunks: list[str] = []

        def emit(piece: str) -> None:
            if not piece:
                return
            chunks.append(piece)
            if on_event:
                on_event({"type": "delta", "text": piece})

        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return Reply("".join(chunks), ok=False, error="turn timed out")
                try:
                    event_generation, event = self._events.get(timeout=min(0.5, remaining))
                except queue.Empty:
                    continue
                if event_generation != generation:
                    continue  # left over from a session we already replaced

                kind = event.get("event")
                if kind == "__eof__":
                    tail = "; ".join(self._stderr_tail[-3:])
                    return Reply("".join(chunks), ok=False, error=tail or "agy session ended")

                if kind == "init":
                    self.conversation_id = str(event.get("conversation_id") or self.conversation_id)
                    if on_event:
                        on_event({"type": "status", "text": "thinking"})
                elif kind == "step_update":
                    update = event.get("step_update") or {}
                    if update.get("step_type") == "agent_response":
                        emit(str(update.get("text_delta") or ""))
                elif kind == "result":
                    result = event.get("result") or {}
                    self.conversation_id = str(result.get("conversation_id") or self.conversation_id)
                    usage = result.get("usage") or {}
                    in_tokens = int(usage.get("input_tokens") or 0)
                    out_tokens = int(usage.get("output_tokens") or 0)
                    status = str(result.get("status") or "SUCCESS").upper()
                    if status not in ("SUCCESS", "OK"):
                        return Reply("".join(chunks), ok=False,
                                     error=str(result.get("error") or status)[:400],
                                     input_tokens=in_tokens, output_tokens=out_tokens)
                    text = "".join(chunks) or str(result.get("response") or "")
                    if not text.strip():
                        # agy reports SUCCESS even when a denied tool left it with
                        # nothing to say, so an empty response is still a failure.
                        return Reply("", ok=False,
                                     error=(("; ".join(self._stderr_tail[-3:])) or
                                            "agy returned an empty response; a tool "
                                            "it needed was probably denied")[:300])
                    return Reply(text, session_id=self.conversation_id,
                                input_tokens=in_tokens, output_tokens=out_tokens)
        finally:
            self._busy = False
