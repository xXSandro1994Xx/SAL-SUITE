#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/data/llm-runtime/bin/python"
export PATH="/usr/local/cuda/bin:$HOME/.local/bin:/usr/local/bin:$PATH"
UV_BIN="$(command -v uv 2>/dev/null || true)"

if [ ! -x "$PY" ]; then
  echo "data/llm-runtime nicht gefunden – bitte zuerst ein Modell im KI Chat installieren." >&2
  exit 1
fi

run_build() {
  export FORCE_CMAKE=1
  if [ -n "$UV_BIN" ]; then
    "$UV_BIN" pip install --no-cache --python "$PY" --reinstall --no-binary=llama-cpp-python llama-cpp-python
  else
    "$PY" -m pip install --no-cache-dir --force-reinstall --no-binary=llama-cpp-python llama-cpp-python
  fi
}

echo "Kompiliere llama-cpp-python mit NVIDIA CUDA GPU-Beschleunigung (behebt CPU-Modus & Proxmox SIGILL) …"

# Falls NVIDIA-GPU vorhanden ist, aber nvcc fehlt -> nvidia-cuda-toolkit nachinstallieren
if command -v nvidia-smi >/dev/null 2>&1 && ! command -v nvcc >/dev/null 2>&1; then
  if [ "$(id -u)" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
    echo "NVIDIA GPU erkannt, aber nvcc fehlt – installiere nvidia-cuda-toolkit + cmake + build-essential …"
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nvidia-cuda-toolkit cmake build-essential
  else
    echo "WARNUNG: NVIDIA GPU erkannt, aber nvcc fehlt! Bitte 'apt-get install -y nvidia-cuda-toolkit cmake build-essential' als root ausführen." >&2
  fi
fi

BUILT=0
if command -v nvcc >/dev/null 2>&1; then
  export CUDACXX="$(command -v nvcc)"
  HOST_CXX="$(command -v g++-13 2>/dev/null || command -v g++-12 2>/dev/null || true)"
  GPU_CAP="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n 1 | tr -d '.[:space:]' || true)"
  CUDA_ARCH="${GPU_CAP:-86}"
  if [ -n "$HOST_CXX" ]; then
    export CMAKE_ARGS="-DGGML_CUDA=ON -DGGML_NATIVE=ON -DGGML_AVX512=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DCMAKE_CUDA_ARCHITECTURES=$CUDA_ARCH -DCMAKE_CUDA_HOST_COMPILER=$HOST_CXX"
  else
    export CMAKE_ARGS="-DGGML_CUDA=ON -DGGML_NATIVE=ON -DGGML_AVX512=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DCMAKE_CUDA_ARCHITECTURES=$CUDA_ARCH -DCMAKE_CUDA_FLAGS=-allow-unsupported-compiler"
  fi
  echo "Starte CUDA-Build (Arch: sm_$CUDA_ARCH, CUDACXX=$CUDACXX) mit CMAKE_ARGS=$CMAKE_ARGS"
  if run_build; then
    BUILT=1
  else
    echo "CUDA-Build fehlgeschlagen – wechsle auf nativen CPU-Fallback …" >&2
  fi
fi

if [ "$BUILT" -eq 0 ]; then
  export CMAKE_ARGS="-DGGML_CUDA=OFF -DGGML_NATIVE=ON -DGGML_AVX512=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF"
  run_build
fi

"$PY" -c "import llama_cpp; llama_cpp.llama_backend_init(); gpu = llama_cpp.llama_supports_gpu_offload(); print('OK: llama-cpp-python bereit! GPU/CUDA Offload:', 'AKTIV (NVIDIA GPU)' if gpu else 'INAKTIV (CPU-Modus)')"
