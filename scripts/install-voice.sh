#!/usr/bin/env bash
# Install Clicky's local voice stack from source. No API key, no account.
#
#   speech to text : whisper.cpp        https://github.com/ggml-org/whisper.cpp  (MIT)
#   text to speech : piper              https://github.com/rhasspy/piper         (MIT)
#
# Both run offline on CPU. Everything lands under ~/.local, nothing needs root
# except the optional build-dependency step.
set -euo pipefail

PREFIX="${PREFIX:-$HOME/.local}"
SRC_DIR="${SRC_DIR:-$HOME/.local/src}"
WHISPER_MODEL="${WHISPER_MODEL:-base.en}"
PIPER_VOICE="${PIPER_VOICE:-en_US-amy-medium}"
JOBS="$(nproc 2>/dev/null || echo 4)"

say() { printf '\n\033[1;35m==>\033[0m %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

mkdir -p "$PREFIX/bin" "$SRC_DIR" \
         "$HOME/.local/share/whisper.cpp/models" \
         "$HOME/.local/share/piper/voices"

# ---------------------------------------------------------------- build deps
if ! have cc || ! have cmake || ! have git; then
  say "Installing build dependencies (needs sudo)"
  if have apt-get; then
    sudo apt-get update
    sudo apt-get install -y build-essential cmake git curl ffmpeg pulseaudio-utils
  elif have dnf; then
    sudo dnf install -y gcc-c++ cmake git curl ffmpeg pulseaudio-utils
  elif have pacman; then
    sudo pacman -S --needed --noconfirm base-devel cmake git curl ffmpeg libpulse
  else
    echo "Install a C++ toolchain, cmake, git and curl, then re-run." >&2
    exit 1
  fi
fi

# ------------------------------------------------------- whisper.cpp (speech to text)
say "Building whisper.cpp"
if [ -d "$SRC_DIR/whisper.cpp/.git" ]; then
  git -C "$SRC_DIR/whisper.cpp" pull --ff-only
else
  git clone --depth 1 https://github.com/ggml-org/whisper.cpp "$SRC_DIR/whisper.cpp"
fi

cd "$SRC_DIR/whisper.cpp"
cmake -B build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON
cmake --build build -j "$JOBS" --config Release

WHISPER_BIN=""
for candidate in build/bin/whisper-cli build/bin/main main; do
  [ -x "$candidate" ] && WHISPER_BIN="$PWD/$candidate" && break
done
if [ -z "$WHISPER_BIN" ]; then
  echo "whisper.cpp built but no CLI binary was found" >&2
  exit 1
fi
ln -sf "$WHISPER_BIN" "$PREFIX/bin/whisper-cli"
say "whisper-cli -> $WHISPER_BIN"

MODEL_PATH="$HOME/.local/share/whisper.cpp/models/ggml-${WHISPER_MODEL}.bin"
if [ ! -f "$MODEL_PATH" ]; then
  say "Downloading the ${WHISPER_MODEL} model (about 150 MB for base.en)"
  curl -fL --progress-bar \
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-${WHISPER_MODEL}.bin" \
    -o "$MODEL_PATH.part"
  mv "$MODEL_PATH.part" "$MODEL_PATH"
fi
say "model -> $MODEL_PATH"

# ------------------------------------------------------------ piper (text to speech)
if have piper; then
  say "piper is already installed, skipping"
else
  say "Installing piper"
  ARCH="$(uname -m)"
  case "$ARCH" in
    x86_64)  PIPER_ARCH="x86_64" ;;
    aarch64) PIPER_ARCH="aarch64" ;;
    armv7l)  PIPER_ARCH="armv7l" ;;
    *)       PIPER_ARCH="" ;;
  esac
  if [ -n "$PIPER_ARCH" ]; then
    TARBALL="$SRC_DIR/piper_linux_${PIPER_ARCH}.tar.gz"
    curl -fL --progress-bar \
      "https://github.com/rhasspy/piper/releases/latest/download/piper_linux_${PIPER_ARCH}.tar.gz" \
      -o "$TARBALL"
    tar -xzf "$TARBALL" -C "$SRC_DIR"
    ln -sf "$SRC_DIR/piper/piper" "$PREFIX/bin/piper"
    rm -f "$TARBALL"
  else
    echo "No piper build for $ARCH; falling back to espeak-ng." >&2
    have apt-get && sudo apt-get install -y espeak-ng || true
  fi
fi

VOICE_ONNX="$HOME/.local/share/piper/voices/${PIPER_VOICE}.onnx"
if [ ! -f "$VOICE_ONNX" ] && have piper; then
  say "Downloading the ${PIPER_VOICE} voice"
  LANG_CODE="${PIPER_VOICE%%-*}"           # en_US
  SHORT="${LANG_CODE%%_*}"                 # en
  NAME_QUALITY="${PIPER_VOICE#*-}"         # amy-medium
  NAME="${NAME_QUALITY%%-*}"               # amy
  QUALITY="${NAME_QUALITY##*-}"            # medium
  BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/${SHORT}/${LANG_CODE}/${NAME}/${QUALITY}/${PIPER_VOICE}"
  curl -fL --progress-bar "${BASE}.onnx"      -o "$VOICE_ONNX"
  curl -fL --progress-bar "${BASE}.onnx.json" -o "${VOICE_ONNX}.json"
fi

say "Done"
echo
echo "  speech to text : $($PREFIX/bin/whisper-cli --help 2>&1 | head -1 || echo whisper-cli)"
echo "  model          : $MODEL_PATH"
echo "  text to speech : $(command -v piper || echo 'espeak-ng fallback')"
echo
echo "Make sure $PREFIX/bin is on your PATH, then run:  clicky --check"
