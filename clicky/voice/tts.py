"""Text to speech.

Piper is the default when present: a small neural voice that runs on CPU,
offline, with no key. espeak-ng and speech-dispatcher are robotic but always
available fallbacks. ElevenLabs is opt-in for anyone who wants the nicest voice
and is willing to set one API key.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..config import CACHE_HOME

PIPER_MODEL_DIRS = (
    Path.home() / ".local/share/piper/voices",
    Path.home() / ".local/share/piper",
    Path("/usr/share/piper-voices"),
    Path("/usr/local/share/piper-voices"),
)
# paplay and aplay only understand uncompressed audio, so a compressed file
# (what ElevenLabs returns) has to go to a player that can decode it.
WAV_PLAYERS = ("paplay", "aplay", "ffplay", "mpv")
COMPRESSED_PLAYERS = ("ffplay", "mpv", "mpg123", "paplay")


class TextToSpeech:
    def __init__(self, cfg, on_speak_start=None):
        self.cfg = cfg
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        # Sentences are spoken in the order they were queued, so a streamed
        # answer comes out as one continuous voice instead of overlapping.
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self._worker: threading.Thread | None = None
        self._generation = 0
        self._on_speak_start = on_speak_start
        self.speaking = False

    # ------------------------------------------------------------- discovery

    def resolve_provider(self) -> str:
        choice = (self.cfg.get("voice.tts.provider") or "auto").lower()
        if choice != "auto":
            return choice
        if self._piper_bin() and self._piper_model():
            return "piper"
        if os.environ.get(self.cfg.get("voice.tts.elevenlabs.api_key_env") or "ELEVENLABS_API_KEY"):
            return "elevenlabs"
        if os.environ.get(self.cfg.get("voice.tts.openai.api_key_env") or "OPENAI_API_KEY"):
            return "openai-compatible"
        if shutil.which("edge-tts"):
            return "edge-tts"
        if shutil.which("espeak-ng") or shutil.which("espeak"):
            return "espeak-ng"
        if shutil.which("spd-say"):
            return "spd-say"
        return "none"

    def describe(self) -> str:
        provider = self.resolve_provider()
        if provider == "piper":
            return f"piper ({Path(self._piper_model() or '?').stem})"
        if provider == "elevenlabs":
            return f"elevenlabs ({self.cfg.get('voice.tts.elevenlabs.model_id')})"
        if provider == "edge-tts":
            return f"edge-tts ({self.cfg.get('voice.tts.edge_tts.voice', 'en-US-AriaNeural')})"
        if provider == "none":
            return "silent"
        return provider

    def available(self) -> bool:
        return self.resolve_provider() != "none"

    def _piper_bin(self) -> str | None:
        configured = self.cfg.get("voice.tts.piper_bin")
        if configured and Path(configured).exists():
            return configured
        return shutil.which("piper") or shutil.which("piper-tts")

    def _piper_model(self) -> str | None:
        configured = self.cfg.get("voice.tts.piper_model")
        if configured and Path(configured).expanduser().exists():
            return str(Path(configured).expanduser())
        for directory in PIPER_MODEL_DIRS:
            if directory.is_dir():
                for found in sorted(directory.glob("*.onnx")):
                    return str(found)
        return None

    # --------------------------------------------------------------- speaking

    def stop(self) -> None:
        """Cut the current line off and drop anything still queued."""
        with self._lock:
            self._generation += 1
            proc, self._proc = self._proc, None
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self.speaking = False
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def speak(self, text: str, blocking: bool = False) -> None:
        """Say one line, replacing anything already in flight."""
        text = (text or "").strip()
        if not text:
            return
        self.stop()
        if blocking:
            with self._lock:
                generation = self._generation
            self._speak_now(text, generation)
        else:
            self.enqueue(text)

    def enqueue(self, text: str) -> None:
        """Add a line to the back of the queue without interrupting the current one."""
        text = (text or "").strip()
        if not text:
            return
        self._queue.put(text)
        self._ensure_worker()

    def wait_until_quiet(self, timeout: float = 120.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.empty() and not self.speaking:
                return
            time.sleep(0.05)

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._drain, daemon=True,
                                            name="clicky-tts")
            self._worker.start()

    def _drain(self) -> None:
        while True:
            try:
                text = self._queue.get(timeout=2.0)
            except queue.Empty:
                return
            with self._lock:
                generation = self._generation
            self.speaking = True
            if self._on_speak_start:
                self._on_speak_start(text)
            try:
                self._speak_now(text, generation)
            finally:
                self.speaking = False

    def _speak_now(self, text: str, generation: int) -> None:
        provider = self.resolve_provider()
        try:
            if provider == "piper":
                self._piper(text, generation)
            elif provider == "elevenlabs":
                self._elevenlabs(text, generation)
            elif provider == "openai-compatible":
                self._openai(text, generation)
            elif provider == "edge-tts":
                self._edge_tts(text, generation)
            elif provider == "espeak-ng":
                self._espeak(text, generation)
            elif provider == "spd-say":
                self._run(["spd-say", "-w", text], generation)
        except Exception as exc:
            print(f"clicky: text-to-speech failed ({provider}): {exc}")

    def _piper(self, text: str, generation: int = 0) -> None:
        binary, model = self._piper_bin(), self._piper_model()
        if not binary or not model:
            return
        out = CACHE_HOME / "audio" / f"say-{int(time.time() * 1000)}.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([binary, "--model", model, "--output_file", str(out)],
                       input=text, text=True, timeout=90,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._play(out, generation)

    def _espeak(self, text: str, generation: int = 0) -> None:
        binary = shutil.which("espeak-ng") or shutil.which("espeak")
        if not binary:
            return
        self._run([binary, "-v", self.cfg.get("voice.tts.espeak_voice", "en-us"),
                   "-s", str(int(self.cfg.get("voice.tts.rate", 175))), text], generation)

    def _elevenlabs(self, text: str, generation: int = 0) -> None:
        settings = self.cfg.get("voice.tts.elevenlabs", {}) or {}
        key = os.environ.get(settings.get("api_key_env") or "ELEVENLABS_API_KEY")
        if not key:
            print("clicky: ELEVENLABS_API_KEY is not set, staying silent")
            return
        voice_id = settings.get("voice_id") or "21m00Tcm4TlvDq8ikWAM"
        url = (f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
               f"?output_format={settings.get('output_format', 'mp3_44100_128')}")
        body = json.dumps({"text": text,
                           "model_id": settings.get("model_id", "eleven_turbo_v2_5")}).encode()
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("xi-api-key", key)
        request.add_header("Content-Type", "application/json")
        request.add_header("Accept", "audio/mpeg")
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                audio = response.read()
        except urllib.error.HTTPError as exc:
            print(f"clicky: ElevenLabs HTTP {exc.code}: {exc.read()[:160]!r}")
            return
        except urllib.error.URLError as exc:
            print(f"clicky: ElevenLabs unreachable: {exc.reason}")
            return
        suffix = ".wav" if str(settings.get("output_format", "")).startswith("pcm") else ".mp3"
        out = CACHE_HOME / "audio" / f"say-{int(time.time() * 1000)}{suffix}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(audio)
        self._play(out, generation)

    def _openai(self, text: str, generation: int = 0) -> None:
        settings = self.cfg.get("voice.tts.openai", {}) or {}
        key = os.environ.get(settings.get("api_key_env") or "OPENAI_API_KEY")
        if not key:
            print("clicky: OPENAI_API_KEY is not set, staying silent")
            return
        
        base_url = settings.get("api_base", "https://api.openai.com/v1")
        url = base_url.rstrip("/") + "/audio/speech"
        
        body = json.dumps({
            "model": settings.get("model", "tts-1"),
            "input": text,
            "voice": settings.get("voice", "alloy"),
            "response_format": settings.get("response_format", "mp3")
        }).encode()
        
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Authorization", f"Bearer {key}")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                audio = response.read()
        except urllib.error.HTTPError as exc:
            print(f"clicky: OpenAI HTTP {exc.code}: {exc.read()[:160]!r}")
            return
        except urllib.error.URLError as exc:
            print(f"clicky: OpenAI unreachable: {exc.reason}")
            return
            
        suffix = f".{settings.get('response_format', 'mp3')}"
        out = CACHE_HOME / "audio" / f"say-{int(time.time() * 1000)}{suffix}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(audio)
        self._play(out, generation)

    def _edge_tts(self, text: str, generation: int = 0) -> None:
        binary = shutil.which("edge-tts")
        if not binary:
            return
        settings = self.cfg.get("voice.tts.edge_tts", {}) or {}
        voice = settings.get("voice", "en-US-AriaNeural")
        rate = settings.get("rate", "+0%")
        out = CACHE_HOME / "audio" / f"say-{int(time.time() * 1000)}.mp3"
        out.parent.mkdir(parents=True, exist_ok=True)
        
        self._run([binary, "--voice", voice, "--rate", rate, "--text", text, "--write-media", str(out)], generation)
        
        if out.exists():
            self._play(out, generation)

    # ---------------------------------------------------------------- helpers

    def _play(self, path: Path, generation: int = 0) -> None:
        candidates = WAV_PLAYERS if path.suffix.lower() == ".wav" else COMPRESSED_PLAYERS
        player = next((shutil.which(name) for name in candidates if shutil.which(name)), None)
        if not player:
            print(f"clicky: no player for {path.suffix} audio "
                  "(install ffmpeg, mpv or pulseaudio-utils)")
            path.unlink(missing_ok=True)
            return
        name = Path(player).name
        if name == "ffplay":
            argv = [player, "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
        elif name == "mpv":
            argv = [player, "--really-quiet", "--no-video", str(path)]
        elif name == "mpg123":
            argv = [player, "-q", str(path)]
        else:
            argv = [player, str(path)]
        self._run(argv, generation)
        path.unlink(missing_ok=True)

    def _run(self, argv: list[str], generation: int = 0) -> None:
        with self._lock:
            if generation and generation != self._generation:
                return          # stopped while this line was being prepared
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            print(f"clicky: could not start {argv[0]}: {exc}")
            return
        with self._lock:
            if generation and generation != self._generation:
                proc.kill()
                return
            self._proc = proc
        proc.wait()
        with self._lock:
            if self._proc is proc:
                self._proc = None
