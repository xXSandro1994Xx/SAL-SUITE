#!/usr/bin/env bash
set -euo pipefail
export HF_HUB_DISABLE_XET=1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="$ROOT/data/video-runtime"
DEVICE=cuda

for arg in "$@"; do
  case "$arg" in
    --cpu) DEVICE=cpu ;;
    -h|--help)
      echo "Usage: bash scripts/install-video-runtime.sh [--cpu]"
      exit 0 ;;
  esac
done

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"

UV_BIN="$(command -v uv 2>/dev/null || true)"

mkdir -p "$RUNTIME" "$ROOT/data/video-models" "$ROOT/data/video-studio/offload"

# Falls bereits eine inkompatible Python-Version (>=3.13) in $RUNTIME liegt und Python 3.12/uv verfügbar ist, sauber neu anlegen
if [ -x "$RUNTIME/bin/python" ]; then
  RT_MINOR="$("$RUNTIME/bin/python" -c 'import sys; print(sys.version_info.minor)' 2>/dev/null || echo 0)"
  if [ "$RT_MINOR" -ge 13 ] && { [ -n "$UV_BIN" ] || command -v python3.12 >/dev/null 2>&1 || command -v python3.11 >/dev/null 2>&1; }; then
    echo "Vorhandene Runtime nutzt Python 3.$RT_MINOR (ohne CUDA-Wheels für ältere PyTorch-Builds) – erstelle sauber mit Python 3.12 neu …"
    rm -rf "$RUNTIME"
  fi
fi

if [ ! -x "$RUNTIME/bin/python" ]; then
  if [ -n "$UV_BIN" ]; then
    "$UV_BIN" venv --python 3.12 "$RUNTIME"
  elif command -v python3.12 >/dev/null 2>&1; then
    python3.12 -m venv "$RUNTIME"
  elif command -v python3.11 >/dev/null 2>&1; then
    python3.11 -m venv "$RUNTIME"
  else
    python3 -m venv "$RUNTIME"
  fi
fi
PY="$RUNTIME/bin/python"
echo "Verwende Python: $("$PY" --version)"

install_pkgs() {
  if [ -n "$UV_BIN" ]; then
    "$UV_BIN" pip install --python "$PY" "$@"
  else
    "$PY" -m pip install --disable-pip-version-check "$@"
  fi
}

if [ "$DEVICE" = cuda ]; then
  # Versuche CUDA 12.4, dann 12.6, dann 12.8 (unterstützt RTX 3080 & Python 3.11–3.13)
  if ! install_pkgs --index-url https://download.pytorch.org/whl/cu124 'torch>=2.5' torchvision; then
    if ! install_pkgs --index-url https://download.pytorch.org/whl/cu126 'torch>=2.6' torchvision; then
      install_pkgs --index-url https://download.pytorch.org/whl/cu128 'torch>=2.7' torchvision
    fi
  fi
else
  install_pkgs --index-url https://download.pytorch.org/whl/cpu 'torch>=2.5' torchvision
fi

install_pkgs 'diffusers>=0.32' 'transformers>=4.48' 'accelerate>=1.3' safetensors huggingface_hub pillow imageio-ffmpeg ftfy sentencepiece tiktoken protobuf psutil pynvml

"$PY" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())' > "$RUNTIME/ffmpeg-path"
echo "SAL AI Video Runtime erfolgreich installiert ($DEVICE) in $RUNTIME"
