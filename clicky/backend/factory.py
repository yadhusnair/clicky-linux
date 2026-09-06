"""Pick and build the engine that sits underneath Clicky."""

from __future__ import annotations

from ..protocol import AGENT_SYSTEM_PROMPT, TALK_SYSTEM_PROMPT
from .base import Backend, available_engines, which


def build_backend(cfg, talk_prompt: str = "", agent_prompt: str = "") -> Backend:
    requested = (cfg.get("backend.engine") or "claude").lower()
    engines = available_engines()
    if not engines:
        raise RuntimeError("neither `claude` nor `agy` was found on PATH")
    if requested not in engines:
        fallback = engines[0]
        print(f"clicky: `{requested}` not on PATH, falling back to `{fallback}`")
        requested = fallback

    talk_prompt = talk_prompt or TALK_SYSTEM_PROMPT
    agent_prompt = agent_prompt or AGENT_SYSTEM_PROMPT
    if requested == "agy":
        from .agy_backend import AgyBackend
        return AgyBackend(cfg, talk_prompt, agent_prompt)
    from .claude_backend import ClaudeBackend
    return ClaudeBackend(cfg, talk_prompt, agent_prompt)


__all__ = ["build_backend", "available_engines", "which"]
