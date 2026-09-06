#!/usr/bin/env bash
# Lighter alternative to building whisper.cpp: the faster-whisper Python package
# (https://github.com/SYSTRAN/faster-whisper, MIT). Slower to start, no compiler
# needed. Clicky picks it up automatically once it is importable.
set -euo pipefail
python3 -m pip install --user --upgrade faster-whisper
python3 - <<'PY'
from faster_whisper import WhisperModel
print("warming the base.en model (first run downloads it)")
WhisperModel("base.en", device="cpu", compute_type="int8")
print("ready")
PY
