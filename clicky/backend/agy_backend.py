"""`agy` CLI backend.

agy is single-shot, so continuity comes from `--continue` / `--conversation`
rather than a held-open pipe. Each turn is a fresh process that rejoins the same
conversation. Screenshots are passed as file paths for agy to read.
"""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Iterable

from .base import Backend, EventSink, Reply


class AgyBackend(Backend):
    name = "agy"

    def __init__(self, cfg, system_prompt: str = "", agent_system_prompt: str = ""):
        self.cfg = cfg
        self.system_prompt = system_prompt
        self.agent_system_prompt = agent_system_prompt
        self.conversation_id = ""
        self._first_turn = True
        self._busy = False
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        return

    def stop(self) -> None:
        self.interrupt()

    def reset(self) -> None:
        self.conversation_id = ""
        self._first_turn = True

    def interrupt(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            proc.kill()

    @property
    def busy(self) -> bool:
        return self._busy

    def _argv(self, mode: str, prompt: str, extra_dirs: Iterable[str] = ()) -> list[str]:
        backend = self.cfg.get("backend", {})
        # `-p` consumes the very next argument as the prompt, so it goes first.
        argv = ["agy", "-p", prompt, "--output-format", "json", "--disable-slash-commands"]
        if self.conversation_id:
            argv += ["--conversation", self.conversation_id]
        elif not self._first_turn:
            argv += ["--continue"]
        model = backend.get(f"{mode}_model") or backend.get("model")
        if model:
            argv += ["--model", model]
        if backend.get("effort") in ("low", "medium", "high"):
            argv += ["--effort", backend["effort"]]
        # agy cannot prompt for permission in print mode, so an unapproved tool
        # call is auto-denied and the turn comes back empty. Talk mode runs
        # sandboxed; agent mode auto-approves so it can actually do the work.
        if mode == "agent":
            argv += ["--dangerously-skip-permissions"]
        elif backend.get("agy_sandbox_talk", True):
            argv += ["--sandbox"]
        for extra_dir in list(backend.get("add_dirs") or []) + list(extra_dirs):
            argv += ["--add-dir", extra_dir]
        argv += list(backend.get("extra_args") or [])
        return argv

    def ask(
        self,
        text: str,
        images: Iterable[str] = (),
        mode: str = "talk",
        on_event: EventSink | None = None,
    ) -> Reply:
        # agy has no --append-system-prompt, so the contract rides in the prompt
        # on the opening turn and is carried by the conversation afterwards.
        preamble = ""
        if self._first_turn:
            preamble = (self.agent_system_prompt if mode == "agent" else self.system_prompt).strip()
            if preamble:
                preamble += "\n\n---\n\n"

        shots = [str(Path(p).expanduser()) for p in images if Path(p).expanduser().is_file()]
        # Screenshots live in ~/.cache, outside the working directory, and the
        # sandbox will not read them unless the directory is in the workspace.
        shot_dirs = sorted({str(Path(p).parent) for p in shots})
        if shots:
            listing = "\n".join(f"- {p}" for p in shots)
            text = f"Read this screenshot of the user's screen first:\n{listing}\n\n{text}"

        prompt = preamble + text
        backend = self.cfg.get("backend", {})
        timeout = float(backend.get("turn_timeout_sec", 300))
        workdir = backend.get("workdir") or str(Path.home())

        if on_event:
            on_event({"type": "status", "text": "thinking"})

        self._busy = True
        try:
            with self._lock:
                self._proc = subprocess.Popen(
                    self._argv(mode, prompt, extra_dirs=shot_dirs),
                    cwd=workdir,
                    env=self.env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                proc = self._proc
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                return Reply("", ok=False, error="turn timed out")
        except FileNotFoundError:
            return Reply("", ok=False, error="agy CLI not found on PATH")
        finally:
            self._busy = False
            with self._lock:
                self._proc = None

        self._first_turn = False
        return self._parse(stdout, stderr)

    def _parse(self, stdout: str, stderr: str) -> Reply:
        stdout = (stdout or "").strip()
        if not stdout:
            return Reply("", ok=False, error=(stderr or "agy returned nothing").strip()[:400])
        try:
            payload = json.loads(stdout)
        except ValueError:
            return Reply(stdout)  # plain-text fallback

        for key in ("conversation_id", "session_id", "conversationId"):
            if payload.get(key):
                self.conversation_id = str(payload[key])
                break

        status = str(payload.get("status", "SUCCESS")).upper()
        text = payload.get("response") or payload.get("result") or payload.get("text") or ""
        if not text and isinstance(payload.get("structured_output"), dict):
            text = json.dumps(payload["structured_output"])
        if status not in ("SUCCESS", "OK", ""):
            return Reply(str(text), ok=False, error=str(payload.get("error") or status))
        if not str(text).strip():
            # agy reports SUCCESS even when a denied tool left it with nothing
            # to say, so an empty response has to be treated as a failure.
            return Reply("", ok=False,
                         error=(stderr.strip() or "agy returned an empty response; "
                                "a tool it needed was probably denied")[:300])
        return Reply(str(text), cost_usd=float(payload.get("total_cost_usd") or 0.0),
                     session_id=self.conversation_id)
