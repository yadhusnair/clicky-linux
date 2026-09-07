"""Configuration for Clicky for Linux.

Config lives at ~/.config/clicky/config.json. Everything has a working default,
so the app runs with no config file at all. No API key is required for the
core loop -- the brain is a local `claude` or `agy` CLI session.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "clicky"
CONFIG_PATH = CONFIG_HOME / "config.json"
STATE_HOME = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "clicky"
CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "clicky"

DEFAULTS: dict[str, Any] = {
    "backend": {
        # Both "claude" and "agy" keep one long-lived streaming session alive
        # (true multi-turn memory with prompt-cache reuse across turns).
        "engine": "claude",
        "model": "",                    # overrides claude_model/agy_model below, whichever engine is active
        "talk_model": "",               # overrides "model" for 'talk'/'ask' hotkeys
        "agent_model": "",              # overrides "model" for 'agent' hotkey
        # Cheapest current model per engine, used when nothing above overrides it.
        "claude_model": "claude-haiku-4-5",
        "agy_model": "gemini-3.8-flash-low",
        "effort": "",                   # claude: low|medium|high|xhigh|max
        "permission_mode": "dontAsk",   # talk mode; agent mode overrides this
        "agent_permission_mode": "acceptEdits",
        # Tools agent mode may use without asking. [] falls back to the built-in
        # list, which is Clicky's desktop shims plus the file tools.
        "agent_allowed_tools": [],
        "workdir": str(Path.home()),
        "add_dirs": [],
        "extra_args": [],
        "bare": False,                  # True = ignore user CLAUDE.md/hooks/plugins
        "turn_timeout_sec": 300,
        "stream": True,                 # draw and speak while the answer arrives
        "agy_sandbox_talk": True,
        # claude only: "auto" lets the CLI summarise older turns once context
        "autocompact": "auto",           # gets large instead of resending it in full forever.
        "idle_reset_minutes": 30,        # start a fresh conversation after this long with no turns; 0 disables
    },
    "control": {
        # Desktop control (click, type, key, scroll) for agent mode only.
        # Talk mode can never touch the pointer or keyboard.
        "enabled": True,
        "agent_only": True,
    },
    "hotkeys": {
        # X11 keysym names, with modifiers: "ctrl", "alt", "shift", "super".
        "talk": "super+alt+grave",      # hold to talk (push-to-talk)
        "ask": "super+alt+space",       # open the text prompt box
        "agent": "super+alt+a",         # one-shot agent task
        "menu": "super+alt+m",          # open Clicky's menu at the pointer
        "dismiss": "super+alt+d",       # a bare Escape grab would steal it from every app
        "clear_drawing": "super+alt+n", # erase whatever is drawn on screen
    },
    "capture": {
        "on_talk": True,                # attach a screenshot to every voice turn
        "on_ask": True,
        "scale_max_px": 2000,           # downscale longest edge before sending
        "keep_screenshots": False,      # False = delete after the turn ends
        "monitor": "focused",           # focused | all | 0,1,2...
    },
    "voice": {
        "enabled": True,
        "stt": {
            # auto | whispercpp | faster-whisper | groq | openai-compatible | none
            "provider": "auto",
            "model": "base.en",
            "whispercpp_bin": "",       # autodetected if empty
            "whispercpp_model": "",     # path to a .bin ggml model
            "language": "en",
            "api_base": "",             # for groq / openai-compatible
            "api_key_env": "",          # name of the env var holding the key
            "api_model": "whisper-large-v3-turbo",
        },
        "tts": {
            # auto | piper | espeak-ng | elevenlabs | spd-say | none
            "provider": "auto",
            "piper_bin": "",
            "piper_model": "",
            "espeak_voice": "en-us",
            "rate": 175,
            "elevenlabs": {
                "api_key_env": "ELEVENLABS_API_KEY",
                "voice_id": "21m00Tcm4TlvDq8ikWAM",
                "model_id": "eleven_turbo_v2_5",
                "output_format": "mp3_44100_128",
            },
            "openai": {
                "api_key_env": "OPENAI_API_KEY",
                "api_base": "https://api.openai.com/v1",
                "model": "tts-1",
                "voice": "alloy",
                "response_format": "mp3",
            },
            "edge_tts": {
                "voice": "en-US-AriaNeural",
                "rate": "+0%",
            },
        },
        "record": {
            "backend": "auto",          # auto | ffmpeg | arecord | parec
            "device": "",
            "max_seconds": 60,
            "sample_rate": 16000,
        },
    },
    "sounds": {
        "enabled": True,
        "agent_done": "",               # path to a sound file; "" uses a synthesised chime
    },
    "memory": {
        "enabled": True,
        "path": "",                     # "" means ~/.local/state/clicky/memory.md
    },
    "ui": {
        "companion_size": 30,           # ghost-arrow scale, in pixels
        "companion_offset": [16, 20],   # x, y the ghost arrow trails behind the real cursor
        "accent": "#3ba7ff",           # blue: the normal/talk-mode default (see overlay.py's 4-colour palette)
        "overlay_ttl_sec": 12,
        "chat_width": 460,
        "chat_height": 520,
        "font_scale": 1.0,
        "start_hidden": False,
        "speak_while_streaming": True,  # start talking at the first full sentence
    },
    "bridge": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 32123,
        "require_token": True,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class Config:
    def __init__(self, data: dict | None = None, path: Path = CONFIG_PATH):
        self.path = path
        self.data = _deep_merge(DEFAULTS, data or {})

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        raw: dict = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text())
            except (ValueError, OSError) as exc:
                print(f"clicky: ignoring unreadable config {path}: {exc}")
        return cls(raw, path)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2) + "\n")

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted: str, value: Any) -> None:
        parts = dotted.split(".")
        node = self.data
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value


def ensure_dirs() -> None:
    for directory in (CONFIG_HOME, STATE_HOME, CACHE_HOME, CACHE_HOME / "shots", CACHE_HOME / "audio"):
        directory.mkdir(parents=True, exist_ok=True)


def bridge_token() -> str:
    """Read (or mint) the shared secret local clients must present to the bridge."""
    ensure_dirs()
    token_path = STATE_HOME / "bridge.token"
    if not token_path.exists():
        token_path.write_text(os.urandom(24).hex())
        token_path.chmod(0o600)
    return token_path.read_text().strip()
