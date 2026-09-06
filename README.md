# Clicky for Linux

An AI buddy that lives on your Linux desktop. Hold a key, ask a question out
loud, and it looks at your screen, answers in your ear, and draws an arrow at
the thing you were asking about.

It is a Linux take on [Clicky](https://www.heyclicky.com/) and
[OpenClicky](https://github.com/jasonkneen/openclicky), both of which are
macOS-only. The difference underneath: **there are no API keys and no
subscription**. The brain is a persistent [Claude
Code](https://claude.com/claude-code) or `agy` CLI session that is already
logged in on your machine, and the voice stack is open source and runs offline.

```
   hold super+alt+`  ─▶  microphone  ─▶  whisper.cpp  ─▶  "where do I turn off notifications?"
                                                              │
   screenshot of the focused monitor  ────────────────────────┤
                                                              ▼
                                              persistent `claude` / `agy` session
                                                              │
              arrow drawn on screen  ◀───────────────────────┤
              spoken answer via piper ◀──────────────────────┘
```

## What it does

- **Push to talk.** Hold a hotkey, speak, release. Nothing is recorded between presses.
- **Screen aware.** Each turn attaches a screenshot of the monitor your mouse is on.
- **Points at things.** The answer can carry coordinates, and Clicky draws a pulsing arrow, a highlight box and a label straight onto the desktop. The overlay is click-through, so it never gets in your way.
- **Agent mode.** Say "clicky agent, ..." and the same session gets its tools back to actually do the task.
- **Remembers.** One CLI session stays open for the whole conversation, so follow-up questions work.
- **Local control bridge.** A loopback HTTP endpoint so scripts, editors and window-manager keybindings can drive it.
- **Gallery.** Images an answer references open in a built-in viewer.

## Requirements

| Piece | Needed | Notes |
|---|---|---|
| Python | 3.10+ | |
| PyGObject / GTK 3 | yes | `sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0` |
| `claude` or `agy` on PATH | yes | already logged in; no API key is read by Clicky |
| X11 session | for hotkeys and capture | Wayland works for capture with `grim`; see below |
| Microphone tool | for voice | `ffmpeg`, `arecord` or `parec`, any one |
| whisper.cpp or faster-whisper | for voice input | `scripts/install-voice.sh` |
| piper or espeak-ng | for voice output | `scripts/install-voice.sh` |

## Install

```bash
git clone <this repo> clicky-linux && cd clicky-linux
./scripts/install.sh          # symlinks ~/.local/bin/clicky, desktop file, systemd unit
clicky check                  # tells you exactly what is missing
```

Then, for voice (open source, offline, no account):

```bash
./scripts/install-voice.sh    # builds whisper.cpp, fetches a model, installs piper
```

`install-voice.sh` builds [whisper.cpp](https://github.com/ggml-org/whisper.cpp)
from source and installs [piper](https://github.com/rhasspy/piper), both MIT
licensed. If you would rather not build anything, run
`scripts/install-faster-whisper.sh` instead, which installs
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) from PyPI. Clicky
picks up whichever it finds.

Run it:

```bash
clicky                        # or: systemctl --user enable --now clicky
```

## Using it

| Key | What happens |
|---|---|
| hold `Super`+`` ` `` | talk: record, transcribe, screenshot, answer, point |
| hold `Super`+`Shift`+`` ` `` | agent mode: same, but it is allowed to act |
| `Super`+`Space` | open the text box |
| `Super`+`Shift`+`M` | open Clicky's menu (engine info, new conversation, quit) |
| `Super`+`Esc` | erase the drawing and stop the voice |

`Super`+`Space` is GNOME's input-source switcher by default. If you use more
than one keyboard layout, pick another combination in the config or clear
GNOME's binding. Hotkeys are never grabbed without a modifier, so a bare `Esc`
still belongs to whatever app you are in.

Clicky itself is a small ghost arrow that trails your real mouse cursor
everywhere it goes, tinted by what it's doing (idle, listening, thinking,
speaking, agent, error). It is click-through, so it never gets in the way --
use the hotkeys above to open the chat panel or the menu.

Saying "clicky agent, rename these files by date" from talk mode switches that
one turn into agent mode, the same way the macOS app does.

## How the agent draws on your screen

Clicky asks the model to end its reply with one fenced block. Coordinates are
fractions of the screenshot, so they survive scaling and multiple monitors.

````
```clicky
{"speak": "the toggle is in the top right",
 "point": {"x": 0.86, "y": 0.09, "label": "Notifications"},
 "boxes": [{"x": 0.80, "y": 0.05, "w": 0.18, "h": 0.10}],
 "ttl": 12}
```
````

Everything outside the block is what lands in the chat panel; `speak` is what
gets read aloud.

## The local bridge

Bound to `127.0.0.1` only, and every request needs the token from
`~/.local/state/clicky/bridge.token`.

```bash
TOKEN=$(clicky token)

clicky ask "what is this error telling me?"        # convenience wrappers
clicky point 1240 90 --label "here"
clicky say "build finished"
clicky clear
clicky status

curl -H "X-Clicky-Token: $TOKEN" \
     -d '{"x":0.5,"y":0.4,"normalized":true,"label":"here"}' \
     http://127.0.0.1:32123/point
```

| Route | Method | Body |
|---|---|---|
| `/health` | GET | no token needed, used for the single-instance check |
| `/status` | GET | engine, state, voice stack |
| `/ask` | POST | `text`, `mode` (`talk`/`agent`), `capture` |
| `/point` | POST | `x`, `y`, `label`, `ttl`, `normalized` |
| `/clear` | POST | erase the overlay |
| `/say` | POST | `text` |
| `/gallery` | POST | `images` |
| `/reset` | POST | start a fresh conversation |

## Configuration

`~/.config/clicky/config.json`. Write one filled with the defaults using
`clicky init`. The parts worth knowing:

```jsonc
{
  "backend": {
    "engine": "claude",          // or "agy"
    "model": "",                 // "" uses whatever the CLI defaults to
    "permission_mode": "dontAsk",      // talk mode: answers only
    "agent_permission_mode": "acceptEdits",
    "workdir": "/home/you/projects",   // where agent mode does its work
    "bare": false                // true ignores your CLAUDE.md, hooks and plugins
  },
  "hotkeys": { "talk": "super+alt+grave", "agent": "super+alt+a",
               "ask": "super+alt+space", "menu": "super+alt+m", "dismiss": "super+alt+d" },
  "capture": { "on_talk": true, "scale_max_px": 1600, "monitor": "focused" },
  "voice": {
    "stt": { "provider": "auto", "model": "base.en" },
    "tts": { "provider": "auto" }
  }
}
```

### Voice options

Speech to text, in the order `auto` tries them:

| Provider | Cost | Notes |
|---|---|---|
| `whispercpp` | free, offline | best default; `scripts/install-voice.sh` |
| `faster-whisper` | free, offline | no compiler needed, slower first run |
| `groq` | free tier | set `GROQ_API_KEY`; hosted Whisper, very fast |
| `openai-compatible` | varies | set `voice.stt.api_base` and `api_key_env` |

Speech out:

| Provider | Cost | Notes |
|---|---|---|
| `piper` | free, offline | small neural voice, the default when installed |
| `espeak-ng` | free, offline | robotic but tiny |
| `spd-say` | free, offline | already on most desktops |
| `elevenlabs` | paid, optional | best quality; see below |

### ElevenLabs (optional)

Nothing about Clicky requires it. If you want it:

```bash
export ELEVENLABS_API_KEY=...           # or put it in the systemd unit
```

```jsonc
"voice": { "tts": {
  "provider": "elevenlabs",
  "elevenlabs": { "voice_id": "21m00Tcm4TlvDq8ikWAM", "model_id": "eleven_turbo_v2_5" }
}}
```

The key is read from the environment only. It is never written to the config
file and never leaves your machine except in the request to ElevenLabs.

## Wayland

Two things behave differently:

- **Capture.** Wayland will not let an app read the screen directly. Install
  `grim` (wlroots compositors) and Clicky uses it. GNOME and KDE need a portal
  screencast, which is not wired up yet.
- **Hotkeys.** Global key grabs are an X11 concept. Bind your compositor's own
  shortcut to `clicky ask "..."` instead, or run the session on X11.

Everything else, including the overlay, works on both.

## Privacy

- Screenshots go to `~/.cache/clicky/shots` and are deleted as soon as the turn
  ends, unless you set `capture.keep_screenshots`.
- Recordings go to `~/.cache/clicky/audio` and are deleted right after
  transcription.
- With the default local voice stack, audio never leaves the machine. Screen
  contents go wherever your `claude` or `agy` CLI already sends them.
- The bridge listens on loopback only and refuses to bind anywhere else.

## Layout

```
clicky/
  app.py            the loop: hotkey, capture, ask, draw, speak
  protocol.py       the ```clicky contract and its parser
  screen.py         GDK screen capture and monitor geometry
  bridge.py         the loopback HTTP control server
  backend/
    claude_backend.py   one long-lived stream-json session
    agy_backend.py      per-turn process rejoining one conversation
  ui/
    buddy.py        the ghost-arrow companion that trails the real cursor
    overlay.py      the click-through drawing layer
    chat.py         the conversation panel
    gallery.py      the image viewer
    hotkey.py       X11 XGrabKey through ctypes
    shape.py        shape masks for desktops with no compositor
  voice/
    recorder.py     push to talk capture
    stt.py          whisper.cpp / faster-whisper / hosted
    tts.py          piper / espeak-ng / spd-say / ElevenLabs
```

## Credits

Clicky is by [Farza](https://www.heyclicky.com/). OpenClicky, the macOS open
source take, is by [Jason Kneen](https://github.com/jasonkneen/openclicky). This
is an independent Linux implementation of the same idea.

MIT.
