#!/usr/bin/env bash
set -euo pipefail
export HF_HUB_DISABLE_XET=1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="$ROOT/data/studio-runtime"
MODELS="$ROOT/data/studio-models"
DEVICE=cuda
MODE=all

for arg in "$@"; do
  case "$arg" in
    --all) MODE=all ;;
    --voice) MODE=voice ;;
    --images) MODE=images ;;
    --daw) MODE=daw ;;
    --cpu) DEVICE=cpu ;;
    -h|--help)
      echo "Usage: bash scripts/install-studio-models.sh [--all|--voice|--images|--daw] [--cpu]"
      exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

mkdir -p "$RUNTIME" "$MODELS"
if [ ! -x "$RUNTIME/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.12 "$RUNTIME"
  else
    command -v python3 >/dev/null || { echo "python3 is required for the Studio KI installer." >&2; exit 1; }
    python3 -m venv "$RUNTIME"
  fi
fi
PY="$RUNTIME/bin/python"

# Older installations may have been created by uv without pip.  uv itself can
# install into such an environment, but the portable Python fallback cannot.
if ! command -v uv >/dev/null 2>&1 && ! "$PY" -m pip --version >/dev/null 2>&1; then
  echo "Repairing missing pip in the Studio runtime …"
  "$PY" -m ensurepip --upgrade || {
    echo "pip konnte nicht installiert werden. Installiere mit: apt-get install -y python3-pip python3-venv" >&2
    exit 1
  }
fi

install_packages() {
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY" "$@"
  else
    "$PY" -m pip install --disable-pip-version-check "$@"
  fi
}

download_voice_file() {
  local url="$1" destination="$2"
  if [ ! -s "$destination" ]; then
    curl -fL --retry 3 -o "$destination.part" "$url"
    mv -f -- "$destination.part" "$destination"
  fi
}

if [ "$MODE" = all ] || [ "$MODE" = voice ]; then
  install_packages piper-tts imageio-ffmpeg
  "$PY" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())' > "$RUNTIME/ffmpeg-path.part"
  mv -f -- "$RUNTIME/ffmpeg-path.part" "$RUNTIME/ffmpeg-path"
  VOICES="$MODELS/voices"
  mkdir -p "$VOICES"
  VOICE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium"
  download_voice_file "$VOICE_URL/de_DE-thorsten-medium.onnx" "$VOICES/de_DE-thorsten-medium.onnx"
  download_voice_file "$VOICE_URL/de_DE-thorsten-medium.onnx.json" "$VOICES/de_DE-thorsten-medium.onnx.json"
  echo "Local Piper voice installed."
fi

if [ "$MODE" = all ] || [ "$MODE" = images ]; then
  if [ "$DEVICE" = cuda ]; then
    TORCH_INDEX=https://download.pytorch.org/whl/cu124
  else
    TORCH_INDEX=https://download.pytorch.org/whl/cpu
  fi
  install_packages --index-url "$TORCH_INDEX" 'torch==2.6.0'
  if [ "$DEVICE" = cuda ]; then
    "$PY" -c 'import torch; assert torch.cuda.is_available(), "No CUDA GPU is visible in this LXC."'
  fi
  install_packages 'diffusers>=0.37,<0.39' 'transformers>=4.57,<5' accelerate pillow safetensors huggingface_hub
  "$PY" -c 'from diffusers import Flux2KleinPipeline'
  "$PY" - "$MODELS/flux2-klein" <<'PYTHON'
import sys
from huggingface_hub import snapshot_download

snapshot_download(
    "black-forest-labs/FLUX.2-klein-4B",
    local_dir=sys.argv[1],
    allow_patterns=["model_index.json", "scheduler/*", "text_encoder/*", "tokenizer/*", "transformer/*", "vae/*"],
)
PYTHON
  printf '%s\n' "$DEVICE" > "$MODELS/flux2-klein/.device.part"
  mv -f -- "$MODELS/flux2-klein/.device.part" "$MODELS/flux2-klein/.device"
  echo "Local FLUX.2 Klein installed ($DEVICE)."
fi

if [ "$MODE" = all ] || [ "$MODE" = daw ]; then
  if [ "$DEVICE" = cuda ]; then
    # onnxruntime-gpu <1.22 nutzt CUDA 12 (passend zu torch==2.6.0+cu124 statt CUDA 13!)
    install_packages audio-separator 'onnxruntime-gpu>=1.19,<1.22' soundfile faster-whisper || install_packages audio-separator onnxruntime soundfile faster-whisper
  else
    install_packages audio-separator onnxruntime soundfile faster-whisper
  fi
  # Demucs HTDemucs (nutzt PyTorch CUDA direkt ohne ONNX-cuDNN-Konflikte)
  install_packages --no-deps demucs dora-search einops julius lameenc openunmix treetable submitit retrying || true
  mkdir -p "$MODELS/daw" "$ROOT/data/fonts"
  # Schöne Handschrift- & Display-Schriften (OFL) für 100% fehlerfreie Neon-Cover-Typografie
  download_voice_file "https://github.com/google/fonts/raw/main/ofl/dancingscript/DancingScript%5Bwght%5D.ttf" "$ROOT/data/fonts/DancingScript-Bold.ttf" || true
  download_voice_file "https://github.com/google/fonts/raw/main/ofl/pacifico/Pacifico-Regular.ttf" "$ROOT/data/fonts/Pacifico-Regular.ttf" || true
  download_voice_file "https://github.com/google/fonts/raw/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf" "$ROOT/data/fonts/Montserrat-Bold.ttf" || true
  "$PY" - "$MODELS/daw" <<'PYTHON'
import sys
from audio_separator.separator import Separator
sep = Separator(model_file_dir=sys.argv[1])
sep.load_model("UVR-MDX-NET-Inst_HQ_3.onnx")
PYTHON
  "$PY" -c "from demucs.pretrained import get_model; get_model('htdemucs'); print('Demucs HTDemucs bereit.')" || true
  echo "Studio DAW AI models (UVR-MDX-NET + Demucs HTDemucs CUDA + Faster-Whisper) installed."
fi
