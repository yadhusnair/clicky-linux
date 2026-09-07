# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Clicky is a Linux desktop AI buddy (a Linux port of the macOS "Clicky" app). Hold a
hotkey, speak, and it screenshots the focused monitor, sends the question + image to a
persistent `claude` or `agy` CLI session already logged in on the machine, then speaks
the answer back and draws an arrow/box on the desktop pointing at what it's talking
about. No API keys, no subscription — the CLI session itself is the "brain".

## Commands

```bash
./bin/clicky              # run straight from checkout, no install needed
make run                  # same, via the Makefile
make check                # ./bin/clicky check — reports what's installed/missing
make lint                 # python3 -m compileall -q clicky (there is no test suite)
make install               # ./scripts/install.sh — symlinks ~/.local/bin/clicky, desktop file, systemd unit
make voice                 # ./scripts/install-voice.sh — builds whisper.cpp + installs piper (offline voice stack)
```

There are no automated tests in this repo. `make lint` only byte-compiles the
package. Verifying a change generally means running `./bin/clicky check` and then
`./bin/clicky` itself against a real X11/Wayland session.

Talking to a running instance (used while developing/debugging the bridge):

```bash
./bin/clicky ask "..."                 # --agent for agent mode, --no-capture to skip the screenshot
./bin/clicky point 0.5 0.4 --normalized --label "here"
./bin/clicky say "..."
./bin/clicky status
./bin/clicky events                     # follow the SSE event stream
```

## Architecture

**Entry point / flow:** `clicky/main.py` parses argv. With no subcommand it calls
`run_app()`, which builds `ClickyApp` (`clicky/app.py`) and runs `Gtk.main()`. Every
other subcommand (`ask`, `point`, `say`, `clear`, `status`, `click`, `type`, `key`,
`events`) is a thin HTTP client (`_bridge_call`) that talks to the already-running
instance's local bridge — `main.py` never talks to the backend directly.

**The turn loop (`ClickyApp` in `app.py`)** is the core of the app:
1. A hotkey or bridge request enqueues a job onto `self._jobs` (a queue), consumed by
   a single worker thread (`_work`/`_run_job`) so only one turn runs at a time.
2. Voice jobs go through `SpeechToText` first; all jobs then optionally capture a
   screenshot (`screen.capture`, hiding Clicky's own windows first).
3. The text + image path go to `self.backend.ask(...)` (see Backends below), which
   streams events back through an `on_event` callback.
4. Streamed deltas are fed through `MarkerStream` (`protocol.py`), which incrementally
   separates spoken/displayed prose from inline drawing markers so the arrow appears
   and speech starts *before* the model finishes the full reply.
5. `Overlay` draws, `SentenceSpeaker`/`TextToSpeech` speaks, `ChatPanel` displays,
   `Bridge.publish` fans results out to any `/events` subscribers.

**The agent/talk-mode protocol (`protocol.py`)** is the contract between Clicky and
whatever CLI sits underneath it. The model is asked to reply in plain prose with
inline markers — `[POINT:x,y:label]`, `[BOX:x,y,w,h:label]`, `[IMAGE:path]` — so they
can be acted on mid-stream; a trailing ```` ```clicky ```` JSON fenced block is also
accepted for anything a marker can't express (per-marker colour, custom TTL). `x`/`y`
are fractions of the screenshot (0–1) so they survive scaling/multi-monitor; a value
above 1 is treated as a raw pixel coordinate. Two system prompts (`TALK_SYSTEM_PROMPT`,
`AGENT_SYSTEM_PROMPT`) draw the line between "answer and point only" and "actually use
tools to do the task."

**Backends (`clicky/backend/`)** — `factory.build_backend()` picks one based on
`backend.engine` config and what's on PATH:
- `claude_backend.ClaudeBackend` keeps one long-lived `claude -p --input-format
  stream-json --output-format stream-json` subprocess open per conversation (true
  multi-turn memory, streaming, prompt caching). On mode switch it re-execs with
  `--resume <session_id>` and different `--permission-mode`/allowed-tools.
- `agy_backend.AgyBackend` is single-shot: each turn is a fresh `agy -p ...` process
  that rejoins the conversation via `--conversation`/`--continue`.
Both implement the shared `Backend` interface in `base.py` (`ask`, `start`, `stop`,
`reset`, `interrupt`, streaming via `on_event`).

**Agent-mode desktop control (`tools.py` + `control.py` + `bridge.py`)** — instead of
inventing a tool protocol, Clicky writes small executable shims
(`clicky-shot`, `clicky-click`, `clicky-type`, `clicky-key`, `clicky-scroll`,
`clicky-point`, `clicky-say`) into its state dir and puts that dir on the underlying
CLI agent's `PATH` (`tools.agent_env`). Each shim is just an HTTP client that calls
back into Clicky's own **local bridge** — an HTTP server bound to `127.0.0.1` only
(`bridge.py`), token-authenticated via `~/.local/state/clicky/bridge.token`. So "the
agent controls the desktop" really means: the CLI subprocess shells out to a shim,
which calls the bridge, which calls back into the running `ClickyApp` on the GTK main
thread (`DesktopControl` in `control.py`, XTEST-based). `control.enabled` /
`control.agent_only` gate this — talk mode can never move the mouse or type.

**Config (`config.py`)** is a single `DEFAULTS` dict deep-merged with
`~/.config/clicky/config.json`, read via dotted-path `cfg.get("a.b.c")`. Nothing is
required to run — every key has a working default and no API key is read by Clicky at
all (credentials come from the already-logged-in `claude`/`agy` CLI).

**UI (`clicky/ui/`)** is plain GTK 3 (via `gtkcompat.py`, which papers over
PyGObject/Gtk version quirks): `buddy.py` (a full-screen, click-through "ghost arrow"
that continuously trails the real mouse cursor, tinted by state — opening chat/menu is
now hotkey-driven, not a click on it), `chat.py` (the text panel), `overlay.py`
(click-through window that draws the pointer/box annotations — same click-through
technique as `buddy.py`), `gallery.py` (image viewer for `[IMAGE:...]`), `hotkey.py`
(X11 `XGrabKey`-based global hotkeys — Wayland has no equivalent, see `main.py:run_check`).

**Voice (`clicky/voice/`)**: `recorder.py` shells out to `ffmpeg`/`arecord`/`parec`;
`stt.py` supports `whispercpp` / `faster-whisper` / `groq` / `openai-compatible`;
`tts.py` supports `piper` / `espeak-ng` / `spd-say` / `elevenlabs`, each provider
selectable via config or `auto`-detected. `speech.py`'s `SentenceSpeaker` buffers
streamed prose into sentence-sized chunks so speech can start before the full reply
is done.

## Notes for changes

- The turn loop is single-threaded by design (one `_jobs` queue, one worker) — don't
  add concurrency there without understanding why `_busy` gating exists.
- Coordinates crossing any boundary (backend → protocol → overlay → bridge) are
  fractions of the *screenshot*, not raw screen pixels, until `Marker.to_screen()` /
  `Shot.to_screen()` resolves them — keep that distinction when touching drawing code.
- The bridge refuses to bind anywhere but loopback (`bridge.py`'s `Bridge.start`) —
  this is a deliberate security boundary since it can drive the desktop; don't relax it.
- `MarkerStream` in `protocol.py` is deliberately conservative about holding back
  partial matches (`PARTIAL_RE`) so a marker split across two stream deltas is never
  spoken/drawn half-formed — be careful with regex changes there.

## Agent skills

### Issue tracker

Issues live as GitHub Issues in `yadhusnair/clicky-linux`, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: one `CONTEXT.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.
