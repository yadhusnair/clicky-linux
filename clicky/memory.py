"""Durable notes that survive restarts.

Every conversation starts a fresh CLI session, so anything worth keeping has to
live in a file. Clicky reads this file into the system prompt at startup and
tells the agent where it is, so agent mode can write to it directly with the
file tools it already has.
"""

from __future__ import annotations

from pathlib import Path

from .config import STATE_HOME

TEMPLATE = """\
# Clicky memory

Long-lived notes about this user and their machine. Clicky reads this file at
startup. Keep it short: stable preferences, project locations, recurring
workflows, and anything that saves asking the same question twice.

## User

## Machine

## Projects

## Preferences
"""

MAX_CHARS = 8000


def path(cfg) -> Path:
    configured = (cfg.get("memory.path") or "").strip()
    return Path(configured).expanduser() if configured else STATE_HOME / "memory.md"


def ensure(cfg) -> Path:
    file = path(cfg)
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(TEMPLATE)
    return file


def read(cfg) -> str:
    if not cfg.get("memory.enabled", True):
        return ""
    file = ensure(cfg)
    try:
        text = file.read_text()
    except OSError:
        return ""
    body = "\n".join(line for line in text.splitlines() if not line.startswith("# Clicky memory"))
    body = body.strip()
    # Drop the untouched template so a fresh install does not spend tokens on
    # four empty headings.
    if body and body.replace("#", "").strip() and any(
            line.strip() and not line.startswith("##") and not line.startswith("Long-lived")
            and not line.startswith("startup.") and not line.startswith("workflows,")
            for line in body.splitlines()):
        return body[:MAX_CHARS]
    return ""


def prompt_section(cfg) -> str:
    """The block appended to the system prompt, memory or not."""
    if not cfg.get("memory.enabled", True):
        return ""
    file = ensure(cfg)
    body = read(cfg)
    header = (f"\nYour long-term memory lives at {file}. In agent mode you may "
              "edit it when the user tells you something worth keeping. Do not "
              "mention the file unless asked.\n")
    if body:
        header += f"\nWhat you already know:\n\n{body}\n"
    return header
