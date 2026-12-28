#!/usr/bin/env bash
# ==============================================================================
# SAL AI Studio V2 – Ubuntu 22.04 / 24.04 LXC Einrichtungs- & GPU-Assistent
#
# Funktionen:
#   1. Proxmox Host & Ubuntu LXC NVIDIA GPU-Passthrough Assistent
#   2. Ubuntu Systempakete & native PostgreSQL-16-Einrichtung (ohne su-Expiry-Bug)
#   3. Python 3.12 (uv) + FastAPI Backend + Admin-Konto + API-Key
#   4. KI-Runtimes & Modelle (Chat/LLM, Musik ACE-Step, Bild FLUX.2, DAW, Video)
#   5. Systemd Autostart & Dienststart über ./sal-ai-ctl.sh
#
# Optionen:
#   --yes, -y         Ohne Rückfragen mit empfohlenen Standardwerten installieren
#   --gpu-only        Nur den GPU- & Proxmox-LXC-Passthrough-Assistenten ausführen
#   --all-models      Alle KI-Modelle inkl. Video-KI direkt herunterladen
#   --no-video        Video-KI-Modelle überspringen (später im Browser ladbar)
#   --cpu             Ohne CUDA (reiner CPU-Modus)
# ==============================================================================
set -euo pipefail

export LANG=C.UTF-8
export LC_ALL=C.UTF-8
export HF_HUB_DISABLE_XET=1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$ROOT/scripts/common.sh"

AUTO=0
GPU_ONLY=0
INSTALL_ALL_MODELS=0
SKIP_VIDEO=0
FORCE_CPU=0
LM_SIZE="1.7B"

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) AUTO=1 ;;
    --gpu-only) GPU_ONLY=1 ;;
    --all-models) INSTALL_ALL_MODELS=1 ;;
    --no-video) SKIP_VIDEO=1 ;;
    --cpu) FORCE_CPU=1 ;;
    --lm) LM_SIZE="${2:-1.7B}"; shift ;;
    -h|--help)
      sed -n '2,20p' "$0"
      exit 0
      ;;
    *) echo "Unbekannte Option: $1" >&2; exit 2 ;;
  esac
  shift
done

GREEN="\033[0;32m"
RED="\033[0;31m"
YELLOW="\033[0;33m"
CYAN="\033[0;36m"
BOLD="\033[1m"
RESET="\033[0m"

ask_yn() {
  local prompt="$1"
  local default_ans="${2:-y}"
  if [ "$AUTO" = "1" ]; then
    [ "$default_ans" = "y" ]
    return
  fi
  local hint="[J/n]"
  [ "$default_ans" = "n" ] && hint="[j/N]"
  local ans=""
  read -r -p "$prompt $hint " ans || true
  ans="${ans,,}"
  if [ -z "$ans" ]; then
    [ "$default_ans" = "y" ]
    return
  fi
  [[ "$ans" == "j" || "$ans" == "y" || "$ans" == "ja" || "$ans" == "yes" ]]
}

# ==============================================================================
# STUFE 1: Proxmox Host / Ubuntu LXC GPU-Passthrough Assistent
# ==============================================================================
gpu_wizard() {
  echo -e "\n${BOLD}==============================================================${RESET}"
  echo -e "${BOLD}  [1/5] Grafikkarten- & Proxmox-LXC-Einrichtungsassistent${RESET}"
  echo -e "${BOLD}==============================================================${RESET}"

  # Fall A: Skript läuft direkt auf dem Proxmox VE Host -> LXC-Config patchen helfen!
  if [ -d "/etc/pve/lxc" ] && command -v pct >/dev/null 2>&1; then
    echo -e "${CYAN}Proxmox VE Host erkannt!${RESET}"
    echo "Ich kann deine NVIDIA-GPU direkt in die Konfiguration eines Ubuntu-LXC-Containers durchreichen."
    pct list 2>/dev/null || true
    local ctid=""
    read -r -p "LXC Container-ID (CTID) für GPU-Passthrough eingeben (leer zum Abbrechen): " ctid || true
    if [ -z "$ctid" ] || [ ! -f "/etc/pve/lxc/${ctid}.conf" ]; then
      echo -e "${YELLOW}Abgebrochen oder /etc/pve/lxc/${ctid}.conf nicht gefunden.${RESET}"
      return 0
    fi
    local conf="/etc/pve/lxc/${ctid}.conf"
    if grep -q "/dev/nvidia0" "$conf"; then
      echo -e "${GREEN}✓ GPU-Passthrough ist in $conf bereits eingetragen.${RESET}"
    else
      local uvm_major="509"
      if [ -e /dev/nvidia-uvm ]; then
        uvm_major="$(stat -c '%t' /dev/nvidia-uvm 2>/dev/null || echo '1fd')"
        uvm_major="$((16#$uvm_major))"
      fi
      cat >>"$conf" <<EOF

# --- SAL AI Studio V2: NVIDIA GPU Passthrough ---
lxc.cgroup2.devices.allow: c 195:* rwm
lxc.cgroup2.devices.allow: c ${uvm_major}:* rwm
lxc.cgroup2.devices.allow: c 226:* rwm
lxc.mount.entry: /dev/nvidia0 dev/nvidia0 none bind,optional,create=file
lxc.mount.entry: /dev/nvidiactl dev/nvidiactl none bind,optional,create=file
lxc.mount.entry: /dev/nvidia-uvm dev/nvidia-uvm none bind,optional,create=file
lxc.mount.entry: /dev/nvidia-uvm-tools dev/nvidia-uvm-tools none bind,optional,create=file
lxc.mount.entry: /dev/nvidia-modeset dev/nvidia-modeset none bind,optional,create=file
lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir
EOF
      echo -e "${GREEN}✓ NVIDIA GPU-Passthrough in $conf eingetragen!${RESET}"
      echo -e "Starte den Container jetzt neu: ${BOLD}pct reboot ${ctid}${RESET}"
      echo -e "Führe danach IM Ubuntu-LXC dieses Skript erneut aus: ${BOLD}./setup-ubuntu-lxc.sh${RESET}"
    fi
    exit 0
  fi

  if [ "$FORCE_CPU" = "1" ]; then
    echo -e "${YELLOW}• --cpu aktiv: GPU-Einrichtung wird übersprungen.${RESET}"
    GPU_BACKEND="cpu"
    return 0
  fi

  # Fall B: Im Ubuntu-LXC, aber /dev/nvidia0 fehlt noch!
  if [ ! -e /dev/nvidia0 ]; then
    echo -e "${YELLOW}⚠ Kein /dev/nvidia0 im Container gefunden.${RESET}"
    echo -e "Falls dieser Ubuntu-Container in Proxmox läuft, füge auf dem ${BOLD}Proxmox-Host${RESET}"
    echo -e "in ${BOLD}/etc/pve/lxc/<CTID>.conf${RESET} diese Zeilen hinzu (oder starte dieses Skript einmal auf dem Proxmox-Host mit --gpu-only):"
    echo ""
    echo "  lxc.cgroup2.devices.allow: c 195:* rwm"
    echo "  lxc.cgroup2.devices.allow: c 509:* rwm"
    echo "  lxc.cgroup2.devices.allow: c 226:* rwm"
    echo "  lxc.mount.entry: /dev/nvidia0 dev/nvidia0 none bind,optional,create=file"
    echo "  lxc.mount.entry: /dev/nvidiactl dev/nvidiactl none bind,optional,create=file"
    echo "  lxc.mount.entry: /dev/nvidia-uvm dev/nvidia-uvm none bind,optional,create=file"
    echo "  lxc.mount.entry: /dev/nvidia-uvm-tools dev/nvidia-uvm-tools none bind,optional,create=file"
    echo "  lxc.mount.entry: /dev/nvidia-modeset dev/nvidia-modeset none bind,optional,create=file"
    echo "  lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir"
    echo ""
    if [ "$GPU_ONLY" = "1" ]; then
      exit 1
    fi
    if ! ask_yn "Trotzdem im CPU-Modus fortfahren?" "n"; then
      echo "Bitte GPU erst in Proxmox durchreichen, LXC neu starten und ./setup-ubuntu-lxc.sh erneut ausführen."
      exit 1
    fi
    GPU_BACKEND="cpu"
    return 0
  fi

  echo -e "${GREEN}✓ /dev/nvidia0 ist im Ubuntu-Container sichtbar!${RESET}"
  if [ ! -e /dev/nvidia-uvm ] || [ ! -e /dev/nvidiactl ]; then
    echo -e "${YELLOW}⚠ /dev/nvidia-uvm oder /dev/nvidiactl fehlt! Für CUDA bitte auch diese Geräte in Proxmox durchreichen (und auf dem Proxmox-Host 'nvidia-modprobe -u -c=0' ausführen).${RESET}"
  fi

  # Fall C: /dev/nvidia0 vorhanden, aber nvidia-smi oder nvcc fehlt noch im LXC
  if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi -L >/dev/null 2>&1; then
    local drv_full=""
    local drv_major=""
    if [ -r /sys/module/nvidia/version ]; then
      drv_full="$(tr -d '[:space:]' </sys/module/nvidia/version 2>/dev/null || true)"
    fi
    if [ -z "$drv_full" ] && [ -r /proc/driver/nvidia/version ]; then
      drv_full="$(grep -oE '[0-9]{3}\.[0-9]+(\.[0-9]+)?' /proc/driver/nvidia/version | head -n 1 || true)"
    fi
    drv_major="${drv_full%%.*}"

    echo -e "${YELLOW}⚠ nvidia-smi antwortet noch nicht (erkannte Host-Treiberversion: ${drv_full:-unbekannt}).${RESET}"
    echo "Hinweis für Proxmox LXC: Im LXC dürfen NUR Userland-Bibliotheken (ohne Kernelmodul) installiert werden!"

    # 1) Zuerst schnellen Versuch über Ubuntu apt (nvidia-utils-<major>)
    if [ -n "$drv_major" ] && ask_yn "Passende Ubuntu Userland-Pakete (nvidia-utils-${drv_major} + libnvidia-compute-${drv_major}) testen?" "y"; then
      apt-get update -y
      apt-get install -y "nvidia-utils-${drv_major}" "libnvidia-compute-${drv_major}" || true
    fi

    # 2) Falls immer noch Fehler (z. B. Driver/library version mismatch bei abweichender Minor-Version):
    #    Exakten offiziellen NVIDIA Userland-Installer (--no-kernel-modules) für ${drv_full} laden!
    if ! (command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1) && [ -n "$drv_full" ]; then
      echo -e "${YELLOW}• Ubuntu-Paket passt nicht exakt zu Host-Treiber ${drv_full} (Version-Mismatch oder Branch fehlt).${RESET}"
      if ask_yn "Exakten NVIDIA Userland-Treiber (${drv_full}, ohne Kernelmodul) direkt von NVIDIA installieren?" "y"; then
        apt-get update -y
        apt-get install -y curl ca-certificates kmod binutils
        local run_file="/tmp/NVIDIA-Linux-x86_64-${drv_full}.run"
        local url1="https://download.nvidia.com/XFree86/Linux-x86_64/${drv_full}/NVIDIA-Linux-x86_64-${drv_full}.run"
        local url2="https://us.download.nvidia.com/XFree86/Linux-x86_64/${drv_full}/NVIDIA-Linux-x86_64-${drv_full}.run"
        echo "  ↓ Lade ${url1} …"
        if curl -fL --retry 3 -o "$run_file" "$url1" || curl -fL --retry 3 -o "$run_file" "$url2"; then
          chmod +x "$run_file"
          sh "$run_file" --silent --no-kernel-modules --no-kernel-module-source --no-dkms --no-x-check --no-nouveau-check --no-distro-scripts --no-systemd || true
          rm -f "$run_file"
          ldconfig || true
        else
          rm -f "$run_file"
          echo -e "${RED}✗ Download für NVIDIA ${drv_full} fehlgeschlagen.${RESET}"
        fi
      fi
    fi
  fi

  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
    local gpu_info
    gpu_info="$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | head -n 1)"
    echo -e "${GREEN}✓ NVIDIA GPU aktiv: ${gpu_info}${RESET}"
  else
    echo -e "${RED}✗ nvidia-smi funktioniert noch nicht. Prüfe Host/LXC Treiber-Version!${RESET}"
    GPU_BACKEND="cpu"
    return 0
  fi

  if ! command -v nvcc >/dev/null 2>&1; then
    echo -e "${YELLOW}• CUDA Toolkit (nvcc) wird für den CUDA-Build von ace-server & llama-cpp benötigt.${RESET}"
    if ask_yn "Ubuntu nvidia-cuda-toolkit jetzt installieren?" "y"; then
      apt-get update -y
      apt-get install -y nvidia-cuda-toolkit
    fi
  fi

  if command -v nvcc >/dev/null 2>&1; then
    local nvcc_ver
    nvcc_ver="$(nvcc --version | grep -oE 'release [0-9.]+' | head -n 1 || true)"
    echo -e "${GREEN}✓ CUDA Compiler bereit (${nvcc_ver:-nvcc})${RESET}"
    GPU_BACKEND="cuda"
  else
    echo -e "${YELLOW}! Kein nvcc gefunden -> Musik-Engine nutzt CPU, PyTorch-Runtimes (Bild/DAW/Video) nutzen trotzdem CUDA.${RESET}"
    GPU_BACKEND="cpu"
  fi
}

GPU_BACKEND="cpu"
gpu_wizard
[ "$GPU_ONLY" = "1" ] && exit 0

# Ubuntu/Debian prüfen
if [ ! -f /etc/os-release ]; then
  echo -e "${RED}Dieses Setup ist für Ubuntu 22.04 / 24.04 LXC optimiert.${RESET}" >&2
  exit 1
fi
# shellcheck disable=SC1091
source /etc/os-release
if [[ "${ID:-}" != "ubuntu" && "${ID_LIKE:-}" != *"ubuntu"* && "${ID_LIKE:-}" != *"debian"* ]]; then
  echo -e "${RED}Ubuntu/Debian erforderlich (erkannt: ${PRETTY_NAME:-unbekannt}).${RESET}" >&2
  exit 1
fi

# ==============================================================================
# STUFE 2: Ubuntu Systempakete & Native PostgreSQL-Datenbank
# ==============================================================================
echo -e "\n${BOLD}==============================================================${RESET}"
echo -e "${BOLD}  [2/5] Systempakete & PostgreSQL einrichten${RESET}"
echo -e "${BOLD}==============================================================${RESET}"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y \
  locales zstd unzip postgresql postgresql-contrib \
  build-essential cmake ninja-build git curl ca-certificates pkg-config \
  libcurl4-openssl-dev ffmpeg sox libsox-fmt-all lsof iproute2 pciutils \
  python3 python3-venv python3-pip openssl util-linux

# PostgreSQL sicher starten (behebt 'su: User account has expired' in LXC!)
chage -E -1 postgres 2>/dev/null || usermod -e "" postgres 2>/dev/null || true
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl enable --now postgresql
else
  service postgresql start
fi

pg_ready=0
for _ in $(seq 1 20); do
  if pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
    pg_ready=1
    break
  fi
  sleep 0.5
done

if [ "$pg_ready" != "1" ]; then
  echo -e "${RED}✗ PostgreSQL antwortet nicht auf 127.0.0.1:5432! Prüfe: pg_lsclusters / journalctl -u postgresql${RESET}" >&2
  exit 1
fi

PG_PASS="$(openssl rand -hex 16)"
runuser -u postgres -- psql -v ON_ERROR_STOP=1 <<SQL >/dev/null
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sal_ai') THEN
    CREATE USER sal_ai WITH PASSWORD '${PG_PASS}';
  ELSE
    ALTER USER sal_ai WITH PASSWORD '${PG_PASS}';
  END IF;
END
\$\$;
SQL
# UTF-8 Datenbank erzwingen (behebt SQL_ASCII / UnicodeEncodeError in minimalen Ubuntu LXCs!)
cur_enc="$(runuser -u postgres -- psql -tAc "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname='sal_ai'" 2>/dev/null || true)"
if [ "$cur_enc" = "SQL_ASCII" ]; then
  echo -e "${YELLOW}• Bestehende Datenbank 'sal_ai' nutzt SQL_ASCII – stelle sauber auf UTF-8 um …${RESET}"
  song_cnt="$(runuser -u postgres -- psql -d sal_ai -tAc "SELECT COUNT(*) FROM songs" 2>/dev/null || echo 0)"
  if [ "${song_cnt:-0}" = "0" ]; then
    runuser -u postgres -- psql -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='sal_ai' AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
    runuser -u postgres -- dropdb --if-exists sal_ai
    cur_enc=""
  else
    dump_file="/tmp/sal_ai_utf8_migrate.sql"
    runuser -u postgres -- pg_dump --encoding=UTF8 sal_ai >"$dump_file"
    runuser -u postgres -- psql -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='sal_ai' AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
    runuser -u postgres -- dropdb --if-exists sal_ai
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE sal_ai OWNER sal_ai TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';" >/dev/null
    runuser -u postgres -- psql -d sal_ai <"$dump_file" >/dev/null
    rm -f "$dump_file"
    cur_enc="UTF8"
  fi
fi
if [ -z "$cur_enc" ]; then
  runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE sal_ai OWNER sal_ai TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';" >/dev/null
fi

DSN="postgresql://sal_ai:${PG_PASS}@127.0.0.1:5432/sal_ai"
mkdir -p "$DATA" "$DATA/nvme-offload"
touch "$ROOT/.env"
grep -v '^DATABASE_URL=' "$ROOT/.env" >"$ROOT/.env.tmp" || true
echo "DATABASE_URL=${DSN}" >>"$ROOT/.env.tmp"
grep -q '^MUSIC_BIND_HOST=' "$ROOT/.env.tmp" || echo "MUSIC_BIND_HOST=0.0.0.0" >>"$ROOT/.env.tmp"
grep -q '^MUSIC_ALLOWED_HOSTS=' "$ROOT/.env.tmp" || echo "MUSIC_ALLOWED_HOSTS=*" >>"$ROOT/.env.tmp"
mv "$ROOT/.env.tmp" "$ROOT/.env"
chmod 600 "$ROOT/.env"
export DATABASE_URL="$DSN"
echo -e "${GREEN}✓ PostgreSQL aktiv (127.0.0.1:5432/sal_ai) und .env geschrieben.${RESET}"

# ==============================================================================
# STUFE 3: Python 3.12 (uv) + FastAPI Backend + Admin & API-Key
# ==============================================================================
echo -e "\n${BOLD}==============================================================${RESET}"
echo -e "${BOLD}  [3/5] Python 3.12 (uv) & FastAPI Backend einrichten${RESET}"
echo -e "${BOLD}==============================================================${RESET}"

if ! command -v uv >/dev/null 2>&1; then
  curl -fsSL https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"

cd "$ROOT"
uv python install 3.12
uv sync --python 3.12

# Datenbank-Tabellen initialisieren
uv run python -c "
from app import accounts, artist_ai, auth, daw, db, external_api, intelligence, news, sal_sso, sharing, studio_media, video_studio
auth.init(); auth.init_account_ids(); sal_sso.init(); db.init(); accounts.init(); external_api.init()
sharing.init(); studio_media.init(); daw.init(); artist_ai.init(); video_studio.init(); intelligence.init(); news.init()
print('PostgreSQL Schema erfolgreich initialisiert:', db.db_info())
"

# Optional Admin-Konto anlegen, falls noch keines existiert
has_admin="$(uv run python -c "from app import db; print('1' if db.one(\"SELECT username FROM users WHERE role='admin'\") else '0')")"
if [ "$has_admin" = "0" ]; then
  if [ "$AUTO" = "1" ]; then
    ADMIN_PW="$(openssl rand -base64 14 | tr -dc 'A-Za-z0-9' | head -c 16)"
    uv run python -c "from app import auth; auth.create_account('admin', '${ADMIN_PW}', 'admin', first_admin_only=True)"
    echo -e "${GREEN}✓ Admin-Konto erstellt -> Benutzer: ${BOLD}admin${RESET}  Passwort: ${BOLD}${ADMIN_PW}${RESET}"
  else
    echo "Erstes Administratorkonto einrichten:"
    uv run python -m app.auth admin || true
  fi
fi

# ==============================================================================
# STUFE 4: KI-Runtimes & Modelle installieren (Chat, Musik, Bild, DAW, Video)
# ==============================================================================
echo -e "\n${BOLD}==============================================================${RESET}"
echo -e "${BOLD}  [4/5] KI-Modelle & Runtimes installieren${RESET}"
echo -e "${BOLD}==============================================================${RESET}"

MODEL_CHOICE="1"
if [ "$AUTO" = "0" ] && [ "$INSTALL_ALL_MODELS" = "0" ]; then
  echo "Welche KI-Modelle sollen jetzt direkt heruntergeladen & eingerichtet werden?"
  echo "  [1] Basis-Komplettpaket: Chat-LLM (Ollama Qwen3 + Coder) + Musik (ACE-Step) + Bild (FLUX.2) + Audio-DAW (Empfohlen)"
  echo "  [2] ALLES inkl. Video-KI Runtime + SDXL + Wan 2.1 (~30 GB zusätzlich auf NVMe)"
  echo "  [3] Nur Backend jetzt (Modelle später über ./sal-ai-ctl.sh download-models oder UI laden)"
  read -r -p "Auswahl [1/2/3] (Standard: 1): " MODEL_CHOICE || true
  MODEL_CHOICE="${MODEL_CHOICE:-1}"
elif [ "$INSTALL_ALL_MODELS" = "1" ]; then
  MODEL_CHOICE="2"
fi

if [ "$MODEL_CHOICE" = "1" ] || [ "$MODEL_CHOICE" = "2" ]; then
  # 4a) Chat / Text / Coding KI (Ollama)
  echo -e "\n${CYAN}--- [4a] Text-, Chat- & Coding-KI (Ollama) ---${RESET}"
  if ! command -v ollama >/dev/null 2>&1; then
    command -v zstd >/dev/null 2>&1 || apt-get install -y zstd
    curl -fsSL https://ollama.com/install.sh | sh || echo -e "${YELLOW}! Ollama-Install übersprungen (integriertes GGUF bleibt nutzbar).${RESET}"
  fi
  if command -v ollama >/dev/null 2>&1; then
    if ! laeuft 11434; then
      setsid ollama serve >>"$DATA/ollama.log" 2>&1 &
      for _ in $(seq 1 10); do
        laeuft 11434 && break
        sleep 1
      done
    fi
    ollama pull qwen3:8b || true
    ollama pull qwen2.5-coder:7b || true
    if [ "$MODEL_CHOICE" = "2" ]; then
      ollama pull deepseek-r1:14b || true
    fi
  fi

  # 4b) Musik-KI (acestep.cpp + Modelle mit $ORIGIN RPATH -> kein libggml.so.0 Fehler!)
  echo -e "\n${CYAN}--- [4b] Musik-Generierung (ACE-Step 1.5 / acestep.cpp) ---${RESET}"
  mkdir -p "$ENGINE" "$MODELS"
  (
    cd "$ENGINE"
    if [ ! -d ".git" ]; then
      git init -q
    fi
    if git remote get-url origin >/dev/null 2>&1; then
      git remote set-url origin "$ACESTEP_REPO"
    else
      git remote add origin "$ACESTEP_REPO"
    fi
    git cat-file -e "${ACESTEP_REV}^{commit}" 2>/dev/null || git fetch --depth 1 origin "$ACESTEP_REV"
    git checkout --force "$ACESTEP_REV"
    git submodule update --init --recursive --depth 1
    local_rpath='$ORIGIN;$ORIGIN/..;$ORIGIN/ggml/src;$ORIGIN/ggml/src/ggml-cuda'
    cmake_flags=(
      -DCMAKE_BUILD_TYPE=Release
      -DGGML_CPU_ALL_VARIANTS=OFF
      "-DCMAKE_BUILD_RPATH=${local_rpath}"
      "-DCMAKE_INSTALL_RPATH=${local_rpath}"
    )
    if [ "$GPU_BACKEND" = "cuda" ]; then
      cmake_flags+=(-DGGML_CUDA=ON "-DCMAKE_CUDA_COMPILER=$(command -v nvcc)" -DCMAKE_CUDA_ARCHITECTURES=native)
    fi
    rm -rf build
    cmake -S . -B build -G Ninja "${cmake_flags[@]}"
    cmake --build build --config Release -j "$(nproc)"
  ) >"$DATA/build.log" 2>&1 && echo -e "${GREEN}✓ ace-server (${GPU_BACKEND}) erfolgreich kompiliert!${RESET}" \
    || { echo -e "${RED}✗ ace-server Build fehlgeschlagen – letzte Zeilen aus $DATA/build.log:${RESET}"; tail -n 20 "$DATA/build.log" 2>/dev/null || true; }

  LM_FILE="acestep-5Hz-lm-${LM_SIZE}-Q8_0.gguf"
  for mf in vae-BF16.gguf Qwen3-Embedding-0.6B-Q8_0.gguf acestep-v15-sft-Q8_0.gguf "$LM_FILE"; do
    rec="$(printf '%s\n' "$MODEL_FILES" | grep -F "${mf}:" | head -n 1 || true)"
    [ -n "$rec" ] || continue
    IFS=: read -r _ mb sha <<<"$rec"
    if [ -f "$MODELS/$mf" ] && printf '%s  %s\n' "$sha" "$MODELS/$mf" | sha256sum -c --status; then
      echo "  ✓ $mf bereits verifiziert"
      continue
    fi
    echo "  ↓ Lade $mf (${mb} MB) …"
    curl -fL -C - --retry 3 -o "$MODELS/$mf.part" "$HF_BASE/$mf"
    if printf '%s  %s\n' "$sha" "$MODELS/$mf.part" | sha256sum -c --status; then
      mv "$MODELS/$mf.part" "$MODELS/$mf"
    else
      rm -f "$MODELS/$mf.part"
      echo -e "  ${RED}✗ SHA256-Prüfung fehlgeschlagen für $mf${RESET}"
    fi
  done
  # RTX 3080 (10 GB VRAM) & <= 12 GB GPUs: Split-Modus (LM auf CPU/RAM, DiT+VAE auf GPU) + VAE_CHUNK=256 verhindert VRAM-OOM-Crashes!
  ace_mode="single"
  ace_vae_chunk=""
  if command -v nvidia-smi >/dev/null 2>&1; then
    vram_mb="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -n 1 | tr -d '[:space:]' || echo 0)"
    if [ "${vram_mb:-0}" -gt 0 ] && [ "${vram_mb:-0}" -le 13000 ]; then
      ace_mode="split"
      ace_vae_chunk="256"
    fi
  fi
  printf 'MODE=%s\nLM_FILE=%s\nTESTED_REV=%s\nVAE_CHUNK=%s\nBACKEND=%s\n' "$ace_mode" "$LM_FILE" "$ACESTEP_REV" "$ace_vae_chunk" "$GPU_BACKEND" >"$CONF"

  # 4c) Bild-KI (FLUX.2 Klein) & Audio-DAW (UVR-MDX-NET GPU + Whisper + Piper)
  echo -e "\n${CYAN}--- [4c] Bild-KI (FLUX.2) & Musik-Aufnahme-Studio (DAW) ---${RESET}"
  if [ "$GPU_BACKEND" = "cuda" ]; then
    bash "$ROOT/scripts/install-studio-models.sh" --all || echo -e "${YELLOW}! Studio-Modelle teilweise übersprungen (später nachladbar).${RESET}"
  else
    bash "$ROOT/scripts/install-studio-models.sh" --all --cpu || true
  fi

  # 4d) Video-KI Runtime (+ optional Modelle bei Wahl 2)
  if [ "$SKIP_VIDEO" = "0" ]; then
    echo -e "\n${CYAN}--- [4d] Video-KI Runtime (PyTorch CUDA + Diffusers + NVMe-Offload) ---${RESET}"
    if [ "$GPU_BACKEND" = "cuda" ]; then
      bash "$ROOT/scripts/install-video-runtime.sh" || true
    else
      bash "$ROOT/scripts/install-video-runtime.sh" --cpu || true
    fi
    if [ "$MODEL_CHOICE" = "2" ]; then
      free_gb="$(df -BG "$DATA" | awk 'NR==2 {gsub("G","",$4); print $4}')"
      if [ "${free_gb:-0}" -ge 35 ]; then
        echo "  ↓ Lade SDXL-Base & Wan 2.1 T2V 1.3B (freier Platz: ${free_gb} GB) …"
        "$DATA/video-runtime/bin/python" -c "
from huggingface_hub import snapshot_download
snapshot_download('stabilityai/stable-diffusion-xl-base-1.0', local_dir='${DATA}/video-models/sdxl-base')
snapshot_download('Wan-AI/Wan2.1-T2V-1.3B-Diffusers', local_dir='${DATA}/video-models/wan21-t2v-1.3b')
" || echo -e "${YELLOW}! Video-Modell-Download kann jederzeit im Video Studio nachgeholt werden.${RESET}"
      else
        echo -e "${YELLOW}! Weniger als 35 GB frei (${free_gb} GB) – Video-Modelle bitte im Video Studio einzeln laden.${RESET}"
      fi
    fi
  fi
fi

# ==============================================================================
# STUFE 5: Systemd-Dienst & Alle Dienste starten
# ==============================================================================
echo -e "\n${BOLD}==============================================================${RESET}"
echo -e "${BOLD}  [5/5] Systemd-Autostart & Dienststart${RESET}"
echo -e "${BOLD}==============================================================${RESET}"

chmod +x "$ROOT/sal-ai-ctl.sh" "$ROOT/setup-ubuntu-lxc.sh" "$ROOT/scripts/"*.sh

if ask_yn "NetBIOS (SAL-AI-Studio / SAL-AI / SALAI), lokale SSL-Zertifikate (ai.sal-sys.de, aistudio.sal-sys.de) & Nginx HTTPS einrichten?" "y"; then
  bash "$ROOT/scripts/setup-network-ssl.sh" || echo -e "${YELLOW}! Netzwerk/SSL-Setup teilweise übersprungen (später über ./sal-ai-ctl.sh setup-ssl wiederholbar).${RESET}"
fi

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  if ask_yn "Systemd-Autostart-Dienst (sal-ai-studio.service) einrichten?" "y"; then
    cat >/etc/systemd/system/sal-ai-studio.service <<EOF
[Unit]
Description=SAL AI Studio V2 (Chat, Musik, DAW, Bild-KI, Video-KI & API)
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=${ROOT}
ExecStart=${ROOT}/sal-ai-ctl.sh start
ExecStop=${ROOT}/sal-ai-ctl.sh stop
ExecReload=${ROOT}/sal-ai-ctl.sh restart

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable sal-ai-studio.service
    echo -e "${GREEN}✓ systemd-Dienst sal-ai-studio.service aktiviert.${RESET}"
  fi
fi

bash "$ROOT/sal-ai-ctl.sh" start
echo -e "${GREEN}${BOLD}Einrichtung abgeschlossen!${RESET} Öffne: ${CYAN}http://<LXC-IP>:${PORT}${RESET}"
echo -e "API-Dokumentation (Swagger): ${CYAN}http://<LXC-IP>:${PORT}/docs${RESET}"
