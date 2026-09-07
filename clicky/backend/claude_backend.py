"""Persistent `claude` CLI session.

One long-lived process is held open in bidirectional stream-json mode, so every
turn lands in the same conversation with the same prompt cache. There is no API
key here -- the CLI's own login is the credential.

Text streams out token by token when `stream` is on, which is what lets Clicky
start speaking and start drawing before the model has finished the sentence.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Iterable

from .base import Backend, EventSink, Reply

# The line that closes a turn has no "type" of its own in some CLI versions, so
# it is recognised by the fields only a result carries.
TERMINAL_KEYS = ("stop_reason", "total_cost_usd")

# Clicky's own desktop shims, plus the file and search tools an agent task
# normally needs. Anything else still goes through the usual permission flow.
DEFAULT_AGENT_TOOLS = [
    "Bash(clicky-shot:*)", "Bash(clicky-click:*)", "Bash(clicky-move:*)",
    "Bash(clicky-type:*)", "Bash(clicky-key:*)", "Bash(clicky-scroll:*)",
    "Bash(clicky-scroll-shot:*)", "Bash(clicky-point:*)", "Bash(clicky-say:*)",
    "Bash(clicky-spawn-agent:*)",
    "Read", "Glob", "Grep", "Edit", "Write",
]


class ClaudeBackend(Backend):
    name = "claude"

    def __init__(self, cfg, system_prompt: str = "", agent_system_prompt: str = ""):
        self.cfg = cfg
        self.system_prompt = system_prompt
        self.agent_system_prompt = agent_system_prompt
        self.session_id = str(uuid.uuid4())
        self._proc: subprocess.Popen | None = None
        self._events: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._busy = False
        self._mode = "talk"
        self._stderr_tail: list[str] = []
        # Every process gets a generation number. A reader thread belonging to a
        # process we have already replaced would otherwise push its end-of-file
        # marker into the queue and cut the next turn short.
        self._generation = 0
        # The first process claims the session id; every later one rejoins it.
        # Claiming it twice is refused ("Session ID ... is already in use").
        self._session_claimed = False

    # ---------------------------------------------------------------- process

    def _argv(self, mode: str) -> list[str]:
        backend = self.cfg.get("backend", {})
        argv = [
            "claude",
            "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--disable-slash-commands",
        ]
        argv += (["--resume", self.session_id] if self._session_claimed
                 else ["--session-id", self.session_id])
        if backend.get("stream", True):
            argv.append("--include-partial-messages")
        if mode == "agent":
            argv += ["--permission-mode", backend.get("agent_permission_mode", "acceptEdits")]
            # Nothing can answer a permission prompt in this mode, so the tools
            # the agent needs are named up front rather than being auto-denied.
            allowed = backend.get("agent_allowed_tools") or DEFAULT_AGENT_TOOLS
            if allowed:
                argv += ["--allowedTools", " ".join(allowed)]
            if self.agent_system_prompt:
                argv += ["--append-system-prompt", self.agent_system_prompt]
        else:
            argv += ["--permission-mode", backend.get("permission_mode", "dontAsk")]
            if self.system_prompt:
                argv += ["--append-system-prompt", self.system_prompt]
        model = backend.get(f"{mode}_model") or backend.get("model") or backend.get("claude_model")
        if model:
            argv += ["--model", model]
        if backend.get("effort"):
            argv += ["--effort", backend["effort"]]
        if backend.get("autocompact"):
            argv += ["--autocompact", str(backend["autocompact"])]
        if backend.get("bare"):
            # --bare forces ANTHROPIC_API_KEY/apiKeyHelper auth and never reads
            # the OAuth/keychain login Clicky relies on. --safe-mode drops the
            # same CLAUDE.md/hooks/plugins/MCP weight while leaving auth alone.
            argv.append("--safe-mode")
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
                         daemon=True, name="clicky-claude-out").start()
        threading.Thread(target=self._read_stderr, args=(proc,),
                         daemon=True, name="clicky-claude-err").start()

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
        self.session_id = str(uuid.uuid4())
        self._session_claimed = False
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
        self._events.put((generation, {"type": "__eof__"}))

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
            return Reply("", ok=False, error="claude CLI did not start")

        content: list[dict] = []
        for path in images:
            block = _image_block(path)
            if block:
                content.append(block)
        content.append({"type": "text", "text": text})

        payload = {"type": "user", "message": {"role": "user", "content": content}}
        self._busy = True
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, ValueError) as exc:
            self._busy = False
            return Reply("", ok=False, error=f"lost the claude session: {exc}")

        return self._collect(on_event, generation)

    def _collect(self, on_event: EventSink | None, generation: int) -> Reply:
        timeout = float(self.cfg.get("backend", {}).get("turn_timeout_sec", 300))
        deadline = time.monotonic() + timeout
        chunks: list[str] = []
        streamed_ids: set[str] = set()
        current_id = ""
        cost = 0.0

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

                kind = event.get("type")
                if kind == "__eof__":
                    tail = "; ".join(self._stderr_tail[-3:])
                    return Reply("".join(chunks), ok=False, error=tail or "claude session ended")

                if kind == "stream_event":
                    piece, current_id = _partial_text(event, current_id)
                    if piece:
                        streamed_ids.add(current_id)
                        emit(piece)
                elif kind == "assistant":
                    message = event.get("message", {})
                    message_id = message.get("id", "")
                    for block in message.get("content", []) or []:
                        if block.get("type") == "text" and block.get("text"):
                            # Skip text we already delivered as partial deltas.
                            if message_id and message_id in streamed_ids:
                                continue
                            emit(block["text"])
                        elif block.get("type") == "tool_use" and on_event:
                            on_event({"type": "tool", "name": block.get("name", "tool")})
                elif kind == "system" and event.get("subtype") == "init" and on_event:
                    on_event({"type": "status", "text": "thinking"})
                elif kind == "result" or any(key in event for key in TERMINAL_KEYS):
                    cost = float(event.get("total_cost_usd") or 0.0)
                    usage = event.get("usage") or {}
                    # Deliberately excludes cache_read_input_tokens: those are
                    # the accumulated conversation history replayed from cache,
                    # not tokens this specific message added. Only what was
                    # actually processed fresh this turn counts as "spent" here.
                    in_tokens = int(usage.get("input_tokens") or 0) + \
                        int(usage.get("cache_creation_input_tokens") or 0)
                    out_tokens = int(usage.get("output_tokens") or 0)
                    if event.get("subtype") in ("error_during_execution", "error_max_turns"):
                        detail = (str(event.get("result") or event.get("error") or "").strip()
                                  or "; ".join(self._stderr_tail[-3:]))
                        return Reply("".join(chunks), ok=False,
                                     error=f"{event.get('subtype')}: {detail}"[:400],
                                     cost_usd=cost, input_tokens=in_tokens, output_tokens=out_tokens)
                    # The conversation only exists on disk once a turn has run,
                    # so only now is it safe to rejoin it with --resume.
                    self._session_claimed = True
                    text = "".join(chunks) or str(event.get("result") or "")
                    return Reply(text, cost_usd=cost, session_id=event.get("session_id", ""),
                                input_tokens=in_tokens, output_tokens=out_tokens)
        finally:
            self._busy = False


def _partial_text(event: dict, current_id: str) -> tuple[str, str]:
    """Pull the text out of one streaming delta, tracking which message it is."""
    inner = event.get("event") or {}
    kind = inner.get("type")
    if kind == "message_start":
        return "", str((inner.get("message") or {}).get("id") or current_id)
    if kind == "content_block_delta":
        delta = inner.get("delta") or {}
        if delta.get("type") == "text_delta":
            return str(delta.get("text") or ""), current_id
    return "", current_id


def _image_block(path: str) -> dict | None:
    file = Path(path).expanduser()
    if not file.is_file():
        return None
    media_type = mimetypes.guess_type(file.name)[0] or "image/png"
    try:
        data = base64.b64encode(file.read_bytes()).decode("ascii")
    except OSError:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
