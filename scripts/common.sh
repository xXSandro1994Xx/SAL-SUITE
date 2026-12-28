# shellcheck shell=bash
# Gemeinsame Einstellungen für SAL AI Studio V2 (Ubuntu 22.04 / 24.04 LXC).

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENGINE="$ROOT/engine/acestep.cpp"
MODELS="$ENGINE/models"
DATA="${SAL_AI_DATA_DIR:-$ROOT/data}"
CONF="$DATA/engine.conf"

PORT="${SAL_AI_PORT:-8765}"         # FastAPI Web-App & REST API v1
SYNTH_PORT="${SAL_AI_ACE_PORT:-8085}"  # ace-server Synthese (CUDA/Vulkan/CPU)
LM_PORT="${SAL_AI_LM_PORT:-8086}"      # ace-server Sprachmodell (nur bei MODE=split)

# Getestete acestep.cpp-Revision & SHA-256-verifizierte Modelle
ACESTEP_REPO="https://github.com/ServeurpersoCom/acestep.cpp"
ACESTEP_REV="b7ba6d9ce2f19ca7627fb8f340032c3ebe8ae253"
HF_BASE="https://huggingface.co/Serveurperso/ACE-Step-1.5-GGUF/resolve/666ac70204440867d8c01ba4b119cc79c95b370a"

MODEL_FILES="vae-BF16.gguf:340:0599862ac5d15cd308e1d2e368373aea6c02e25ebd1737ad4a4562a0901b0ef8
Qwen3-Embedding-0.6B-Q8_0.gguf:780:972f23255e46adfe744a0eb9a0039f3c63988f65753b0968d776e8b27168c321
acestep-v15-sft-Q8_0.gguf:2550:17f1984e48aaab27b3eb8ccbf0b754a6656e677884c60ea7003845cfc0059b70
acestep-v15-xl-sft-Q8_0.gguf:5060:d7b06fadab214375ef5ebcfa44bf4a10489ea364b119f5b9ecbcd870408bdab9
acestep-5Hz-lm-0.6B-Q8_0.gguf:710:bdaf9e292d4470f31c19cafeaca1b74936a114667e3a85e5d33b65247e9908ec
acestep-5Hz-lm-1.7B-Q8_0.gguf:1980:726f99a82f050b32ebc5c5e36acaa9d7acd06bfe5e579a62b00e0d0d6d0b7ec6
acestep-5Hz-lm-4B-Q8_0.gguf:4460:972f91147a167f0c041f1b158d67985a82c0f6a852e68cdf70e46030cf08b1bc"

export PATH="$HOME/.local/bin:/usr/local/cuda/bin:/usr/local/bin:$PATH"
export LD_LIBRARY_PATH="$ENGINE/build:$ENGINE/build/bin:$ENGINE/build/ggml/src:$ENGINE/build/ggml/src/ggml-cuda:/usr/local/cuda/lib64:/usr/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH:-}"

laeuft() {
  if command -v ss >/dev/null 2>&1; then
    ss -tlpn "sport = :$1" 2>/dev/null | grep -q LISTEN
  elif command -v lsof >/dev/null 2>&1; then
    lsof -i :"$1" -sTCP:LISTEN -t >/dev/null 2>&1
  elif command -v fuser >/dev/null 2>&1; then
    fuser "$1"/tcp >/dev/null 2>&1
  else
    return 1
  fi
}

port_pids() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -i :"$1" -sTCP:LISTEN -t 2>/dev/null || true
  elif command -v ss >/dev/null 2>&1; then
    (ss -tlpn "sport = :$1" 2>/dev/null | grep -oP 'pid=\K[0-9]+') || true
  elif command -v fuser >/dev/null 2>&1; then
    fuser "$1"/tcp 2>/dev/null || true
  fi
}

lade_conf() {
  MODE=single
  LM_FILE=""
  VAE_CHUNK=""
  LM_DEVICE=""
  [ -f "$CONF" ] || return 0
  MODE=$(sed -n 's/^MODE=//p' "$CONF" | tail -1)
  LM_FILE=$(sed -n 's/^LM_FILE=//p' "$CONF" | tail -1)
  VAE_CHUNK=$(sed -n 's/^VAE_CHUNK=//p' "$CONF" | tail -1)
  LM_DEVICE=$(sed -n 's/^LM_DEVICE=//p' "$CONF" | tail -1)
  [ -n "$MODE" ] || MODE=single
  [ "$LM_DEVICE" = "cpu" ] && MODE=split
  return 0
}
