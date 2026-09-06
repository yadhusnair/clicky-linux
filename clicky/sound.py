"""Short interface sounds.

One chime when an agent task finishes, one soft click when Clicky starts
listening. If no sound file is configured, the tones are synthesised once into
the cache so there is nothing to ship and nothing to download.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import threading
import wave
from pathlib import Path

from .config import CACHE_HOME

PLAYERS = ("paplay", "aplay", "ffplay", "mpv")
RATE = 44100

# name -> (frequencies in Hz, seconds, peak amplitude)
TONES = {
    "done": ((660.0, 880.0, 1174.0), 0.42, 0.30),
    "listening": ((520.0,), 0.07, 0.18),
    "error": ((300.0, 220.0), 0.26, 0.25),
}


def _synthesise(name: str) -> Path:
    frequencies, duration, peak = TONES.get(name, TONES["done"])
    path = CACHE_HOME / "sounds" / f"{name}.wav"
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)

    frames = bytearray()
    per_note = duration / len(frequencies)
    samples_per_note = int(RATE * per_note)
    for index, frequency in enumerate(frequencies):
        for sample in range(samples_per_note):
            position = sample / samples_per_note
            # A soft attack and a long decay, so it reads as a chime not a beep.
            envelope = min(1.0, position * 12.0) * pow(1.0 - position, 1.8)
            value = math.sin(2 * math.pi * frequency * sample / RATE)
            value += 0.3 * math.sin(4 * math.pi * frequency * sample / RATE)
            frames += struct.pack("<h", int(max(-1.0, min(1.0, value / 1.3))
                                            * envelope * peak * 32767))

    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(bytes(frames))
    return path


def play(name: str, override: str = "", enabled: bool = True) -> None:
    """Play a named sound without blocking the caller."""
    if not enabled:
        return
    threading.Thread(target=_play_now, args=(name, override), daemon=True,
                     name="clicky-sound").start()


def _play_now(name: str, override: str) -> None:
    try:
        path = Path(override).expanduser() if override else _synthesise(name)
        if not path.is_file():
            return
        player = next((shutil.which(candidate) for candidate in PLAYERS
                       if shutil.which(candidate)), None)
        if not player:
            return
        base = Path(player).name
        if base == "ffplay":
            argv = [player, "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
        elif base == "mpv":
            argv = [player, "--really-quiet", "--no-video", str(path)]
        else:
            argv = [player, str(path)]
        subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        pass  # a missing chime is never worth surfacing
