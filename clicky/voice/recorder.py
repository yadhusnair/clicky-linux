"""Push-to-talk microphone capture.

Records 16 kHz mono WAV using whichever of ffmpeg, arecord or parec is
installed. Nothing is written to disk except a single temporary WAV per
utterance, and that file is deleted once transcription finishes.
"""

from __future__ import annotations

import shutil
import signal
import subprocess
import time
import wave
from pathlib import Path

from ..config import CACHE_HOME


class Recorder:
    def __init__(self, cfg):
        self.cfg = cfg
        self._proc: subprocess.Popen | None = None
        self._path: Path | None = None
        self._started = 0.0
        self._stderr_path: Path | None = None
        self.last_error = ""

    # ------------------------------------------------------------- selection

    def backend(self) -> str | None:
        choice = (self.cfg.get("voice.record.backend") or "auto").lower()
        if choice != "auto":
            return choice if shutil.which(choice) else None
        for candidate in ("ffmpeg", "arecord", "parec"):
            if shutil.which(candidate):
                return candidate
        return None

    def available(self) -> bool:
        return self.backend() is not None

    # ------------------------------------------------------------- recording

    @property
    def recording(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> bool:
        if self.recording:
            return True
        tool = self.backend()
        if not tool:
            return False

        audio_dir = CACHE_HOME / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        self._path = audio_dir / f"utt-{int(time.time() * 1000)}.wav"
        rate = int(self.cfg.get("voice.record.sample_rate", 16000))
        device = self.cfg.get("voice.record.device") or ""
        limit = str(int(self.cfg.get("voice.record.max_seconds", 60)))

        if tool == "ffmpeg":
            argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "pulse", "-i", device or "default",
                    "-ac", "1", "-ar", str(rate), "-t", limit, str(self._path)]
        elif tool == "arecord":
            argv = ["arecord", "-q", "-f", "S16_LE", "-c", "1", "-r", str(rate),
                    "-d", limit, "-t", "wav"]
            if device:
                argv += ["-D", device]
            argv.append(str(self._path))
        else:  # parec writes raw PCM, converted on stop
            self._path = self._path.with_suffix(".raw")
            argv = ["parec", "--format=s16le", "--rate", str(rate), "--channels=1"]
            if device:
                argv += ["-d", device]

        # Keep stderr on disk rather than a pipe: a pipe nobody drains will
        # eventually block the recorder, and the message matters when a machine
        # turns out to have no capture device at all.
        self._stderr_path = self._path.with_suffix(".err")
        self.last_error = ""
        try:
            stdout = open(self._path, "wb") if tool == "parec" else subprocess.DEVNULL
            self._proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=stdout,
                                          stderr=open(self._stderr_path, "wb"))
        except OSError as exc:
            self.last_error = str(exc)
            self._proc = None
            return False
        self._started = time.monotonic()
        return True

    def stop(self, min_seconds: float = 0.35) -> str | None:
        """End the recording and return the WAV path, or None if too short."""
        proc, self._proc = self._proc, None
        path, self._path = self._path, None
        if not proc:
            return None

        elapsed = time.monotonic() - self._started
        if elapsed < min_seconds:
            # A tap rather than a hold: throw the fragment away.
            time.sleep(max(0.0, min_seconds - elapsed))

        try:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

        if not path or not path.exists() or path.stat().st_size < 1024:
            self.last_error = self._read_stderr() or (
                "the microphone produced no audio (is a capture device connected?)")
            if path:
                path.unlink(missing_ok=True)
            return None
        self._read_stderr()

        if path.suffix == ".raw":
            path = self._raw_to_wav(path)
        if elapsed < min_seconds:
            path.unlink(missing_ok=True)
            self.last_error = "that was too short to transcribe"
            return None
        return str(path)

    def _read_stderr(self) -> str:
        path, self._stderr_path = self._stderr_path, None
        if not path or not path.exists():
            return ""
        try:
            text = path.read_text(errors="replace").strip()
        except OSError:
            text = ""
        path.unlink(missing_ok=True)
        lines = [line for line in text.splitlines() if line.strip()]
        return lines[-1][:200] if lines else ""

    def _raw_to_wav(self, raw: Path) -> Path:
        rate = int(self.cfg.get("voice.record.sample_rate", 16000))
        wav_path = raw.with_suffix(".wav")
        with wave.open(str(wav_path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes(raw.read_bytes())
        raw.unlink(missing_ok=True)
        return wav_path


def duration_seconds(wav_path: str) -> float:
    try:
        with wave.open(wav_path, "rb") as handle:
            return handle.getnframes() / float(handle.getframerate() or 1)
    except Exception:
        return 0.0
