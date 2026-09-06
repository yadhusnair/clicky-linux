"""Background "tray agents".

A tray agent is an independent CLI-backend conversation that runs concurrently
with the normal foreground push-to-talk turn: its own Backend subprocess, its
own thread, its own task. It shares the one bridge/shim directory the
foreground backend already uses (see tools.agent_env) and the one real
mouse/keyboard, so any desktop-control call it makes still serialises through
DesktopControl's lock -- but thinking, tool calls, file edits and shell all run
fully in parallel with everything else.

The AgentTray window (clicky/ui/tray.py) polls AgentManager.list_jobs() to
render live tiles; this module has no GTK dependency of its own.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

from . import tools
from .backend.factory import build_backend

MAX_CONCURRENT = 4
LOG_LIMIT = 500


@dataclass
class AgentJob:
    id: str
    task: str
    backend: object
    status: str = "queued"          # queued | running | done | error
    status_line: str = "queued…"
    log: list = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float | None = None
    thread: threading.Thread | None = None
    reply_text: str = ""
    error: str = ""

    def append_log(self, line: str) -> None:
        self.log.append(line)
        if len(self.log) > LOG_LIMIT:
            del self.log[: len(self.log) - LOG_LIMIT]


class AgentManager:
    """Owns every spawned background agent job."""

    def __init__(self, app):
        self.app = app
        self._lock = threading.Lock()
        self._jobs: dict[str, AgentJob] = {}
        self.on_job_added = None     # set by AgentTray: fn(job)
        self.on_job_changed = None   # set by AgentTray: fn(job)

    def list_jobs(self) -> list[AgentJob]:
        with self._lock:
            return list(self._jobs.values())

    def get(self, job_id: str) -> AgentJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def _running_count(self) -> int:
        return sum(1 for job in self._jobs.values() if job.status in ("queued", "running"))

    def spawn(self, task: str) -> AgentJob | None:
        task = (task or "").strip()
        if not task:
            return None
        with self._lock:
            if self._running_count() >= MAX_CONCURRENT:
                self.app._note(f"background agents are full ({MAX_CONCURRENT} running); try again shortly")
                return None
            job = AgentJob(id=uuid.uuid4().hex[:8], task=task,
                            backend=build_backend(self.app.cfg, "", self._agent_prompt()))
            self._jobs[job.id] = job

        if self.app.bridge.server is not None:
            job.backend.set_env(tools.agent_env(self.app.bridge.host, self.app.bridge.port,
                                                self.app.bridge.token))
        job.thread = threading.Thread(target=self._run, args=(job,), daemon=True,
                                      name=f"clicky-agent-{job.id}")
        if self.on_job_added:
            self.on_job_added(job)
        job.thread.start()
        return job

    def cancel(self, job_id: str) -> None:
        job = self.get(job_id)
        if not job:
            return
        try:
            job.backend.interrupt()
            job.backend.stop()
        except Exception:
            pass

    def dismiss(self, job_id: str) -> None:
        with self._lock:
            self._jobs.pop(job_id, None)

    # ------------------------------------------------------------------ prompt

    def _agent_prompt(self) -> str:
        # Reuse the app's own prompt assembly (memory context, desktop-tool
        # description) so a tray agent's tool access matches the foreground
        # agent's, then add the one thing that's different about it.
        return self.app._system_prompt("agent") + (
            "\nYou are running as an independent background agent, not the "
            "foreground assistant. Finish the task and stop; nobody is "
            "watching your screen, so do not point or draw, and desktop "
            "control actions will wait their turn behind whatever else is "
            "using the mouse/keyboard right now.\n")

    # -------------------------------------------------------------------- run

    def _run(self, job: AgentJob) -> None:
        job.status = "running"
        job.status_line = "starting…"
        job.started_at = time.time()
        self._changed(job)
        try:
            job.backend.start()

            def on_event(event: dict) -> None:
                kind = event.get("type")
                if kind == "tool":
                    name = event.get("name", "")
                    job.status_line = f"using {name}…"
                    job.append_log(f"[tool] {name}")
                    self._changed(job)
                elif kind == "delta":
                    text = event.get("text", "")
                    if text:
                        job.reply_text += text
                        job.status_line = text.strip().splitlines()[-1][:80] if text.strip() else job.status_line
                        self._changed(job)
                elif kind == "status":
                    text = event.get("text", "")
                    if text:
                        job.status_line = text[:80]
                        self._changed(job)

            reply = job.backend.ask(job.task, mode="agent", on_event=on_event)
            if reply.ok:
                job.reply_text = job.reply_text or reply.text
                job.append_log(f"[done] {job.reply_text.strip()[:2000]}")
                job.status = "done"
                job.status_line = "done"
            else:
                job.error = reply.error or "the agent did not answer"
                job.append_log(f"[error] {job.error}")
                job.status = "error"
                job.status_line = job.error[:80]
        except Exception as exc:  # a background job crashing must never take Clicky down
            job.error = str(exc)
            job.append_log(f"[error] {job.error}")
            job.status = "error"
            job.status_line = job.error[:80]
        finally:
            job.finished_at = time.time()
            try:
                job.backend.stop()
            except Exception:
                pass
            self.app.bridge.publish("agent_done", id=job.id, status=job.status,
                                    task=job.task[:120])
            self._changed(job)

    def _changed(self, job: AgentJob) -> None:
        if self.on_job_changed:
            self.on_job_changed(job)
