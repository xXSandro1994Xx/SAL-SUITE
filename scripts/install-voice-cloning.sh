#!/usr/bin/env bash
set -euo pipefail
export HF_HUB_DISABLE_XET=1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="$ROOT/data/voice-runtime"
MODELS="$ROOT/data/studio-models/voice-clone"
SEED_VC="$ROOT/data/studio-models/seed-vc"
DEVICE=cuda
INSTALL_SVC=1

for arg in "$@"; do
  case "$arg" in
    --cpu) DEVICE=cpu ;;
    --tts-only) INSTALL_SVC=0 ;;
    -h|--help)
      echo "Usage: bash scripts/install-voice-cloning.sh [--cpu] [--tts-only]"
      exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

mkdir -p "$RUNTIME" "$MODELS"
if [ ! -x "$RUNTIME/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.11 "$RUNTIME" || uv venv --python 3.12 "$RUNTIME"
  else
    command -v python3 >/dev/null || { echo "python3 wird benötigt." >&2; exit 1; }
    python3 -m venv "$RUNTIME"
  fi
fi
PY="$RUNTIME/bin/python"

install_packages() {
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY" "$@"
  else
    "$PY" -m pip install --disable-pip-version-check "$@"
  fi
}

if [ "$DEVICE" = cuda ]; then
  TORCH_INDEX=https://download.pytorch.org/whl/cu124
else
  TORCH_INDEX=https://download.pytorch.org/whl/cpu
fi

echo "[1/3] Installiere PyTorch ($DEVICE) & Basis-Pakete in $RUNTIME …"
install_packages --index-url "$TORCH_INDEX" 'torch==2.6.0' 'torchaudio==2.6.0'
install_packages soundfile numpy scipy huggingface_hub

echo "[2/3] Installiere Chatterbox Multilingual TTS (Zero-Shot Voice Cloning für Deutsch) …"
install_packages chatterbox-tts
HF_HOME="$MODELS" "$PY" -c "from chatterbox.mtl_tts import ChatterboxMultilingualTTS; print('Chatterbox Multilingual bereit.')"

if [ "$INSTALL_SVC" = "1" ]; then
  echo "[3/3] Installiere Seed-VC (Zero-Shot Singing Voice Conversion) …"
  if [ ! -d "$SEED_VC/.git" ]; then
    git clone --depth 1 https://github.com/Plachtaa/seed-vc.git "$SEED_VC"
  else
    git -C "$SEED_VC" pull --ff-only || true
  fi
  if [ -f "$SEED_VC/requirements.txt" ]; then
    # Entferne pip-Flags (--pre, --extra-index-url), torch/torchaudio (schon in passender CUDA-Version installiert) & gradio
    sed 's/--pre//g' "$SEED_VC/requirements.txt" \
      | grep -Ev '^[[:space:]]*(#|$|--|torch([=<>!~ ]|$)|torchaudio([=<>!~ ]|$)|torchvision([=<>!~ ]|$)|gradio([=<>!~ ]|$))' \
      > "$SEED_VC/.requirements-clean.txt" || true
    if [ -s "$SEED_VC/.requirements-clean.txt" ]; then
      install_packages -r "$SEED_VC/.requirements-clean.txt"
    fi
  fi
  install_packages munch einops librosa pydub pyyaml tqdm 'protobuf>=5.26,<7'
  "$PY" -c "import torch, munch, einops, librosa, yaml; from chatterbox.mtl_tts import ChatterboxMultilingualTTS; print('Seed-VC + Chatterbox bereit | CUDA:', torch.cuda.is_available())"
  echo "Seed-VC installiert unter $SEED_VC."
fi

echo "Fertig! Voice-Cloning-Runtime ist bereit ($DEVICE)."
