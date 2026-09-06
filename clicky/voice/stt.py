"""Speech to text.

Local engines come first, because they need no key, no network and no account:
whisper.cpp if its binary is installed, then faster-whisper if the Python
package is. A hosted OpenAI-compatible endpoint (Groq's free Whisper tier,
Deepgram, or anything else that speaks /audio/transcriptions) is available for
anyone who would rather not run a model locally.
"""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

WHISPERCPP_BINARIES = ("whisper-cli", "whisper-cpp", "whisper", "main")
MODEL_SEARCH_DIRS = (
    Path.home() / ".local/share/whisper.cpp/models",
    Path.home() / ".cache/whisper.cpp",
    Path("/usr/share/whisper.cpp/models"),
    Path("/usr/local/share/whisper.cpp/models"),
)

PROVIDER_DEFAULT_BASES = {
    "groq": "https://api.groq.com/openai/v1",
    "openai": "https://api.openai.com/v1",
}


@dataclass
class Transcript:
    text: str
    provider: str
    ok: bool = True
    error: str = ""


class SpeechToText:
    def __init__(self, cfg):
        self.cfg = cfg

    # ------------------------------------------------------------- discovery

    def resolve_provider(self) -> str:
        choice = (self.cfg.get("voice.stt.provider") or "auto").lower()
        if choice != "auto":
            return choice
        if self._whispercpp_bin() and self._whispercpp_model():
            return "whispercpp"
        if _module_available("faster_whisper"):
            return "faster-whisper"
        if self._api_key():
            return "groq" if "groq" in (self.cfg.get("voice.stt.api_base") or "groq") else "openai-compatible"
        return "none"

    def describe(self) -> str:
        provider = self.resolve_provider()
        if provider == "whispercpp":
            return f"whisper.cpp ({Path(self._whispercpp_model() or '?').name})"
        if provider == "faster-whisper":
            return f"faster-whisper ({self.cfg.get('voice.stt.model', 'base.en')})"
        if provider in ("groq", "openai-compatible"):
            return f"{provider} ({self.cfg.get('voice.stt.api_model')})"
        return "unavailable"

    def available(self) -> bool:
        return self.resolve_provider() != "none"

    def _whispercpp_bin(self) -> str | None:
        configured = self.cfg.get("voice.stt.whispercpp_bin")
        if configured and Path(configured).exists():
            return configured
        for name in WHISPERCPP_BINARIES:
            found = shutil.which(name)
            if found:
                return found
        return None

    def _whispercpp_model(self) -> str | None:
        configured = self.cfg.get("voice.stt.whispercpp_model")
        if configured and Path(configured).expanduser().exists():
            return str(Path(configured).expanduser())
        wanted = self.cfg.get("voice.stt.model", "base.en")
        for directory in MODEL_SEARCH_DIRS:
            candidate = directory / f"ggml-{wanted}.bin"
            if candidate.exists():
                return str(candidate)
            if directory.is_dir():
                for found in sorted(directory.glob("ggml-*.bin")):
                    return str(found)
        return None

    def _api_key(self) -> str | None:
        env_name = self.cfg.get("voice.stt.api_key_env") or ""
        if env_name:
            return os.environ.get(env_name)
        for candidate in ("GROQ_API_KEY", "OPENAI_API_KEY"):
            if os.environ.get(candidate):
                return os.environ[candidate]
        return None

    def warm(self) -> None:
        """Load the model ahead of the first utterance.

        faster-whisper takes tens of seconds the very first time (it downloads
        the weights) and a second or two on later starts. Doing that while the
        user is holding the talk key would feel broken, so it happens at
        startup on a background thread instead.
        """
        if self.resolve_provider() != "faster-whisper":
            return
        global _FW_MODEL
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError:
            return
        name = self.cfg.get("voice.stt.model", "base.en")
        if _FW_MODEL is None or _FW_MODEL[0] != name:
            try:
                _FW_MODEL = (name, WhisperModel(name, device="cpu", compute_type="int8"))
            except Exception as exc:
                print(f"clicky: could not preload {name}: {exc}")

    # ---------------------------------------------------------- transcription

    def transcribe(self, wav_path: str) -> Transcript:
        provider = self.resolve_provider()
        if not wav_path or not Path(wav_path).exists():
            return Transcript("", provider, ok=False, error="no audio recorded")
        try:
            if provider == "whispercpp":
                return self._whispercpp(wav_path)
            if provider == "faster-whisper":
                return self._faster_whisper(wav_path)
            if provider in ("groq", "openai", "openai-compatible"):
                return self._http(wav_path, provider)
        except Exception as exc:  # a failed transcription must never crash the app
            return Transcript("", provider, ok=False, error=str(exc)[:300])
        return Transcript("", provider, ok=False,
                          error="no speech-to-text engine: run scripts/install-voice.sh")

    def _whispercpp(self, wav_path: str) -> Transcript:
        binary = self._whispercpp_bin()
        model = self._whispercpp_model()
        if not binary or not model:
            return Transcript("", "whispercpp", ok=False, error="whisper.cpp binary or model missing")
        argv = [binary, "-m", model, "-f", wav_path, "-nt", "-np",
                "-l", self.cfg.get("voice.stt.language", "en"), "-otxt", "-of", wav_path]
        result = subprocess.run(argv, capture_output=True, text=True, timeout=180)
        transcript_file = Path(wav_path + ".txt")
        if transcript_file.exists():
            text = transcript_file.read_text().strip()
            transcript_file.unlink(missing_ok=True)
        else:
            text = _clean_stdout(result.stdout)
        if not text:
            return Transcript("", "whispercpp", ok=False,
                              error=(result.stderr or "no speech detected").strip()[:200])
        return Transcript(text, "whispercpp")

    def _faster_whisper(self, wav_path: str) -> Transcript:
        from faster_whisper import WhisperModel  # type: ignore

        global _FW_MODEL
        name = self.cfg.get("voice.stt.model", "base.en")
        if _FW_MODEL is None or _FW_MODEL[0] != name:
            _FW_MODEL = (name, WhisperModel(name, device="cpu", compute_type="int8"))
        segments, _info = _FW_MODEL[1].transcribe(
            wav_path, language=self.cfg.get("voice.stt.language") or None, vad_filter=True)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        if not text:
            return Transcript("", "faster-whisper", ok=False, error="no speech detected")
        return Transcript(text, "faster-whisper")

    def _http(self, wav_path: str, provider: str) -> Transcript:
        key = self._api_key()
        if not key:
            env_name = self.cfg.get("voice.stt.api_key_env") or "GROQ_API_KEY"
            return Transcript("", provider, ok=False, error=f"{env_name} is not set")
        base = (self.cfg.get("voice.stt.api_base")
                or PROVIDER_DEFAULT_BASES.get(provider, PROVIDER_DEFAULT_BASES["groq"]))
        url = base.rstrip("/") + "/audio/transcriptions"

        fields = {"model": self.cfg.get("voice.stt.api_model", "whisper-large-v3-turbo"),
                  "response_format": "json"}
        language = self.cfg.get("voice.stt.language")
        if language:
            fields["language"] = language
        body, content_type = _multipart(fields, Path(wav_path))

        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Authorization", f"Bearer {key}")
        request.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return Transcript("", provider, ok=False,
                              error=f"HTTP {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}")
        except urllib.error.URLError as exc:
            return Transcript("", provider, ok=False, error=f"network error: {exc.reason}")
        text = (payload.get("text") or "").strip()
        if not text:
            return Transcript("", provider, ok=False, error="empty transcript")
        return Transcript(text, provider)


_FW_MODEL: tuple[str, object] | None = None


def _module_available(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


def _clean_stdout(stdout: str) -> str:
    lines = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line or line.startswith("[") and "]" in line and line.endswith("]"):
            continue
        lines.append(line)
    return " ".join(lines).strip()


def _multipart(fields: dict, file_path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []
    for key, value in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode())
    mime = mimetypes.guess_type(file_path.name)[0] or "audio/wav"
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{file_path.name}\"\r\nContent-Type: {mime}\r\n\r\n".encode()
    )
    parts.append(file_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
