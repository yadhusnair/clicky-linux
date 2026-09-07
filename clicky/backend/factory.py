"""Pick and build the engine that sits underneath Clicky."""

from __future__ import annotations

import subprocess

from ..protocol import AGENT_SYSTEM_PROMPT, TALK_SYSTEM_PROMPT
from .base import Backend, available_engines, which

# claude has no CLI subcommand to list models; this is the current lineup
# from Anthropic's own pricing table, cheapest last. Kept short on purpose --
# Mythos variants are access-gated and not worth surfacing here.
CLAUDE_MODELS = [
    ("claude-fable-5-1", "Claude Fable 5.1"),
    ("claude-fable-5", "Claude Fable 5"),
    ("claude-opus-5", "Claude Opus 5"),
    ("claude-opus-4-8", "Claude Opus 4.8"),
    ("claude-opus-4-7", "Claude Opus 4.7"),
    ("claude-opus-4-6", "Claude Opus 4.6"),
    ("claude-sonnet-5", "Claude Sonnet 5"),
    ("claude-sonnet-4-6", "Claude Sonnet 4.6"),
    ("claude-haiku-4-5", "Claude Haiku 4.5"),
]


def available_models(engine: str) -> list[tuple[str, str]]:
    """[(model_id, display_name), ...] for the given engine, cheapest/simplest
    first isn't guaranteed -- just whatever each CLI actually offers."""
    if engine == "agy":
        if not which("agy"):
            return []
        try:
            result = subprocess.run(["agy", "models"], capture_output=True, text=True, timeout=15)
        except Exception:
            return []
        models = []
        for line in result.stdout.splitlines():
            if "\t" not in line:
                continue
            model_id, _, name = line.partition("\t")
            models.append((model_id.strip(), name.strip() or model_id.strip()))
        return models
    if engine == "claude":
        return list(CLAUDE_MODELS)
    return []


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
