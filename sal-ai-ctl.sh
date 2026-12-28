#!/usr/bin/env bash
# ==============================================================================
# SAL AI Studio V2 – Zentraler Dienst-Manager (Ubuntu 22.04 / 24.04 LXC)
# Verwendung:
#   ./sal-ai-ctl.sh start            Alle Dienste starten + Live-Dashboard
#   ./sal-ai-ctl.sh stop             Alle Dienste sauber stoppen
#   ./sal-ai-ctl.sh restart          Alle Dienste neu starten
#   ./sal-ai-ctl.sh status           Live-Status aller Dienste + GPU/RAM/NVMe
#   ./sal-ai-ctl.sh logs             Letzte Logzeilen aller Dienste
#   ./sal-ai-ctl.sh setup-postgres   PostgreSQL reparieren/einrichten & SQLite migrieren
#   ./sal-ai-ctl.sh gpu-check        GPU- & Proxmox-LXC-Passthrough prüfen
#   ./sal-ai-ctl.sh download-models  Fehlende KI-Modelle nachladen
#   ./sal-ai-ctl.sh create-api-key   Neuen API-Key für externe SAL-Dienste erzeugen
# ==============================================================================
set -u

export LANG=C.UTF-8
export LC_ALL=C.UTF-8

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$SOURCE_DIR/scripts/common.sh"
lade_conf

DATA_DIR="${SAL_AI_DATA_DIR:-$DATA}"
LOG_DIR="$DATA_DIR"
PID_DIR="$DATA_DIR/pids"
mkdir -p "$DATA_DIR" "$PID_DIR" "$DATA_DIR/nvme-offload"

for envfile in "$ROOT/.env" "$DATA_DIR/sal-ai.env"; do
  if [ -f "$envfile" ]; then
    set -a
    # shellcheck disable=SC1090
    source "$envfile"
    set +a
  fi
done

WEB_BIND="${MUSIC_BIND_HOST:-0.0.0.0}"
WEB_PORT="${SAL_AI_PORT:-$PORT}"
ACE_PORT="${SAL_AI_ACE_PORT:-$SYNTH_PORT}"
LM_SRV_PORT="${SAL_AI_LM_PORT:-$LM_PORT}"
OLLAMA_PORT="${SAL_AI_OLLAMA_PORT:-11434}"

GREEN="\033[0;32m"
RED="\033[0;31m"
YELLOW="\033[0;33m"
CYAN="\033[0;36m"
BOLD="\033[1m"
RESET="\033[0m"

_http_ok() {
  curl -fsS --max-time 2 "$1" >/dev/null 2>&1
}

_find_ace_server() {
  for cand in "$ENGINE/build/ace-server" "$ENGINE/build/bin/ace-server" "$(command -v ace-server 2>/dev/null || true)"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

_ensure_uv() {
  export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"
  command -v uv >/dev/null 2>&1
}

start_postgres() {
  echo -e "${CYAN}[1/4] PostgreSQL Datenbank …${RESET}"
  if [ -n "${DATABASE_URL:-}" ] && [[ "$DATABASE_URL" == postgres* ]]; then
    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ] && systemctl list-unit-files 2>/dev/null | grep -q "^postgresql\.service"; then
      systemctl start postgresql >/dev/null 2>&1 || true
    elif command -v service >/dev/null 2>&1; then
      service postgresql start >/dev/null 2>&1 || true
    fi
    local ok=0
    for _ in $(seq 1 10); do
      if command -v pg_isready >/dev/null 2>&1 && pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
        ok=1
        break
      fi
      sleep 0.5
    done
    if [ "$ok" = "1" ]; then
      echo -e "  ${GREEN}✓ PostgreSQL erreichbar (127.0.0.1:5432)${RESET}"
    else
      echo -e "  ${RED}✗ PostgreSQL antwortet nicht auf Port 5432! Führe './sal-ai-ctl.sh setup-postgres' aus.${RESET}"
    fi
  else
    echo -e "  ${YELLOW}• Kein DATABASE_URL in .env -> SQLite-Fallback ($DATA_DIR/sal-ai.db)${RESET}"
  fi
}

start_ollama() {
  echo -e "${CYAN}[2/4] Lokales LLM (Ollama / Chat & Coding KI) …${RESET}"
  if laeuft "$OLLAMA_PORT"; then
    echo -e "  ${GREEN}✓ Ollama läuft bereits (Port $OLLAMA_PORT)${RESET}"
    return 0
  fi
  if command -v ollama >/dev/null 2>&1; then
    export OLLAMA_FLASH_ATTENTION=1
    export OLLAMA_KEEP_ALIVE=5m
    setsid ollama serve >>"$LOG_DIR/ollama.log" 2>&1 &
    echo $! >"$PID_DIR/ollama.pid"
    disown 2>/dev/null || true
    sleep 1
    echo -e "  ${GREEN}✓ Ollama gestartet (Port $OLLAMA_PORT)${RESET}"
  else
    echo -e "  ${YELLOW}• Ollama nicht installiert (integrierte GGUF-Laufzeit / Magnitude SSD-Offload aktiv)${RESET}"
  fi
}

start_ace_server() {
  echo -e "${CYAN}[3/4] ACE-Step Musik-KI Server (GPU) …${RESET}"
  local ace_bin
  ace_bin="$(_find_ace_server || true)"
  if [ -z "$ace_bin" ]; then
    echo -e "  ${YELLOW}• ace-server noch nicht gebaut – installiere mit './setup-ubuntu-lxc.sh'${RESET}"
    return 0
  fi

  local SERVER_ARGS=(--models "$MODELS" --max-batch 1)
  local eff_vae_chunk="${VAE_CHUNK:-}"
  if [ -z "$eff_vae_chunk" ] && command -v nvidia-smi >/dev/null 2>&1; then
    local vram_mb
    vram_mb="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -n 1 | tr -d '[:space:]' || echo 0)"
    if [ "${vram_mb:-0}" -gt 0 ] && [ "${vram_mb:-0}" -le 13000 ]; then
      eff_vae_chunk="256"
      MODE="split"
    fi
  fi
  [ -n "$eff_vae_chunk" ] && SERVER_ARGS+=(--vae-chunk "$eff_vae_chunk")

  if [ "$MODE" = "split" ]; then
    if ! laeuft "$LM_SRV_PORT"; then
      setsid env GGML_BACKEND=CPU LD_LIBRARY_PATH="$LD_LIBRARY_PATH" "$ace_bin" --host 127.0.0.1 --port "$LM_SRV_PORT" "${SERVER_ARGS[@]}" >"$LOG_DIR/ace-lm.log" 2>&1 &
      echo $! >"$PID_DIR/ace-lm.pid"
      disown 2>/dev/null || true
      echo -e "  ${GREEN}✓ Split-LM Server gestartet (Port $LM_SRV_PORT)${RESET}"
    fi
  fi

  if laeuft "$ACE_PORT"; then
    echo -e "  ${GREEN}✓ ace-server läuft bereits (Port $ACE_PORT)${RESET}"
  else
    setsid env LD_LIBRARY_PATH="$LD_LIBRARY_PATH" "$ace_bin" --host 127.0.0.1 --port "$ACE_PORT" "${SERVER_ARGS[@]}" >"$LOG_DIR/ace-server.log" 2>&1 &
    echo $! >"$PID_DIR/ace-server.pid"
    disown 2>/dev/null || true
    for _ in $(seq 1 20); do
      laeuft "$ACE_PORT" && break
      sleep 0.5
    done
    if laeuft "$ACE_PORT"; then
      echo -e "  ${GREEN}✓ ace-server gestartet (Port $ACE_PORT)${RESET}"
    else
      echo -e "  ${RED}✗ ace-server Start fehlgeschlagen – letzte Log-Zeilen:${RESET}"
      tail -n 12 "$LOG_DIR/ace-server.log" 2>/dev/null || true
    fi
  fi
}

start_web() {
  echo -e "${CYAN}[4/4] SAL AI Studio V2 Web & REST API (FastAPI) …${RESET}"
  if laeuft "$WEB_PORT"; then
    echo -e "  ${GREEN}✓ FastAPI läuft bereits (Port $WEB_PORT)${RESET}"
    return 0
  fi
  (
    cd "$ROOT" || exit 1
    if _ensure_uv; then
      setsid uv run uvicorn app.main:app --host "$WEB_BIND" --port "$WEB_PORT" --proxy-headers --forwarded-allow-ips=127.0.0.1 >"$LOG_DIR/server.log" 2>&1 &
      echo $! >"$PID_DIR/web.pid"
      disown 2>/dev/null || true
    elif [ -x "$ROOT/.venv/bin/python" ]; then
      setsid "$ROOT/.venv/bin/python" -m uvicorn app.main:app --host "$WEB_BIND" --port "$WEB_PORT" --proxy-headers --forwarded-allow-ips=127.0.0.1 >"$LOG_DIR/server.log" 2>&1 &
      echo $! >"$PID_DIR/web.pid"
      disown 2>/dev/null || true
    else
      echo "Weder uv noch .venv gefunden! Bitte ./setup-ubuntu-lxc.sh ausführen." >"$LOG_DIR/server.log"
      exit 1
    fi
  )

  for _ in $(seq 1 30); do
    laeuft "$WEB_PORT" && break
    sleep 0.5
  done

  if laeuft "$WEB_PORT"; then
    echo -e "  ${GREEN}✓ SAL AI Studio V2 gestartet (http://${WEB_BIND}:${WEB_PORT})${RESET}"
  else
    echo -e "  ${RED}✗ Web-App nicht gestartet! Letzte Zeilen aus ${LOG_DIR}/server.log:${RESET}"
    tail -n 18 "$LOG_DIR/server.log" 2>/dev/null || true
  fi
}

do_stop() {
  echo -e "${BOLD}=== SAL AI Studio V2 – Alle Dienste stoppen ===${RESET}"
  for P in "$WEB_PORT" "$ACE_PORT" "$LM_SRV_PORT"; do
    local pids
    pids="$(port_pids "$P")"
    if [ -n "$pids" ]; then
      echo "  Stoppe Port $P (PID: $pids) …"
      kill $pids 2>/dev/null || true
    fi
  done
  sleep 1
  for P in "$WEB_PORT" "$ACE_PORT" "$LM_SRV_PORT"; do
    local pids
    pids="$(port_pids "$P")"
    [ -n "$pids" ] && kill -9 $pids 2>/dev/null || true
  done
  for name in web ace-server ace-lm ollama; do
    rm -f "$PID_DIR/$name.pid"
  done
  echo -e "${GREEN}✓ Alle SAL AI Studio Dienste gestoppt.${RESET}"
}

do_setup_postgres() {
  echo -e "${BOLD}=== PostgreSQL einrichten & SQLite migrieren ===${RESET}"
  chage -E -1 postgres 2>/dev/null || usermod -e "" postgres 2>/dev/null || true
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl enable --now postgresql
  else
    service postgresql start
  fi
  if ! pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
    echo -e "${RED}✗ PostgreSQL läuft nicht auf 127.0.0.1:5432.${RESET}"
    exit 1
  fi
  local pg_pass
  pg_pass="$(openssl rand -hex 16)"
  runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='sal_ai') THEN CREATE USER sal_ai WITH PASSWORD '${pg_pass}'; ELSE ALTER USER sal_ai WITH PASSWORD '${pg_pass}'; END IF; END \$\$;" >/dev/null
  local cur_enc
  cur_enc="$(runuser -u postgres -- psql -tAc "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname='sal_ai'" 2>/dev/null || true)"
  if [ "$cur_enc" = "SQL_ASCII" ]; then
    runuser -u postgres -- psql -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='sal_ai' AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
    runuser -u postgres -- dropdb --if-exists sal_ai
    cur_enc=""
  fi
  if [ -z "$cur_enc" ]; then
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE sal_ai OWNER sal_ai TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';" >/dev/null
  fi
  local dsn="postgresql://sal_ai:${pg_pass}@127.0.0.1:5432/sal_ai"
  touch "$ROOT/.env"
  grep -v '^DATABASE_URL=' "$ROOT/.env" >"$ROOT/.env.tmp" || true
  echo "DATABASE_URL=${dsn}" >>"$ROOT/.env.tmp"
  mv "$ROOT/.env.tmp" "$ROOT/.env"
  chmod 600 "$ROOT/.env"
  export DATABASE_URL="$dsn"
  echo -e "${GREEN}✓ PostgreSQL bereit und DATABASE_URL in .env gespeichert.${RESET}"

  for old_db in "$DATA_DIR/music.db" "$DATA_DIR/sal-ai.db"; do
    if [ -f "$old_db" ] && _ensure_uv; then
      echo "Migriere SQLite ($old_db) nach PostgreSQL …"
      (cd "$ROOT" && uv run python scripts/migrate_sqlite_to_postgres.py --sqlite "$old_db" --postgres "$dsn")
      break
    fi
  done
}

do_create_api_key() {
  local key_name="${1:-Externer SAL-Dienst}"
  _ensure_uv || { echo "uv nicht gefunden." >&2; exit 1; }
  (
    cd "$ROOT" || exit 1
    uv run python -c "
from app import auth, db, external_api
auth.init(); auth.init_account_ids(); db.init(); external_api.init()
u = db.one(\"SELECT account_id, username FROM users WHERE role='admin' ORDER BY username LIMIT 1\")
if not u:
    raise SystemExit('Kein Admin-Konto gefunden. Bitte zuerst: uv run python -m app.auth admin')
res = external_api.create_key_for_owner(u['account_id'], '''${key_name}''', '*')
print('Neuer API-Key erstellt:')
print('  Dienst : ' + res['name'])
print('  Key    : ' + res['api_key'])
print('  Header : Authorization: Bearer ' + res['api_key'])
"
  )
}

do_status() {
  echo -e "\n${BOLD}==============================================================${RESET}"
  echo -e "${BOLD}  SAL AI Studio V2 – System- & Dienste-Status${RESET}"
  echo -e "${BOLD}==============================================================${RESET}"

  if laeuft "$WEB_PORT"; then
    local wpids
    wpids="$(port_pids "$WEB_PORT" | tr '\n' ' ')"
    echo -e "  Web & API (FastAPI)    : ${GREEN}● AKTIV${RESET}   Port ${WEB_PORT} (PID: ${wpids}) -> http://${WEB_BIND}:${WEB_PORT}"
  else
    echo -e "  Web & API (FastAPI)    : ${RED}○ GESTOPPT${RESET} (Port ${WEB_PORT})"
  fi

  if laeuft "$ACE_PORT"; then
    local h="Port offen"
    _http_ok "http://127.0.0.1:${ACE_PORT}/health" && h="Health OK"
    echo -e "  Musik-KI (ace-server)  : ${GREEN}● AKTIV${RESET}   Port ${ACE_PORT} (${h})"
  else
    echo -e "  Musik-KI (ace-server)  : ${RED}○ GESTOPPT${RESET} (Port ${ACE_PORT})"
  fi

  if laeuft "$OLLAMA_PORT"; then
    echo -e "  LLM-Server (Ollama)    : ${GREEN}● AKTIV${RESET}   Port ${OLLAMA_PORT}"
  else
    echo -e "  LLM-Server (Ollama)    : ${YELLOW}○ AUS${RESET}     (Integrierte GGUF-Laufzeit / Magnitude SSD-Offload)"
  fi

  if [ -n "${DATABASE_URL:-}" ] && [[ "$DATABASE_URL" == postgres* ]]; then
    if command -v pg_isready >/dev/null 2>&1 && pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
      echo -e "  Datenbank              : ${GREEN}● PostgreSQL (verbunden · 127.0.0.1:5432)${RESET}"
    else
      echo -e "  Datenbank              : ${RED}○ PostgreSQL (nicht erreichbar!)${RESET}"
    fi
  else
    echo -e "  Datenbank              : ${YELLOW}● SQLite (${DATA_DIR}/sal-ai.db)${RESET}"
  fi

  if laeuft 443; then
    echo -e "  Nginx HTTPS Proxy      : ${GREEN}● AKTIV${RESET}   Port 443 -> https://sal-ai-studio | https://ai.sal-sys.de | https://aistudio.sal-sys.de"
  fi
  if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet nmbd 2>/dev/null; then
    echo -e "  NetBIOS / mDNS         : ${GREEN}● AKTIV${RESET}   SAL-AI-Studio (Aliase: SAL-AI, SALAI)"
  fi

  echo -e "${BOLD}--------------------------------------------------------------${RESET}"
  if command -v nvidia-smi >/dev/null 2>&1; then
    local gpu_line
    gpu_line="$(nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu --format=csv,noheader 2>/dev/null | head -n 1 || true)"
    echo -e "  NVIDIA GPU             : ${CYAN}${gpu_line:-nicht erkannt}${RESET}"
  else
    echo -e "  NVIDIA GPU             : ${YELLOW}nicht erkannt (CPU-Modus)${RESET}"
  fi
  if command -v free >/dev/null 2>&1; then
    local ram_line
    ram_line="$(free -h | awk '/^Mem:/ {printf "%s / %s belegt (frei: %s)", $3, $2, $7}')"
    echo -e "  Arbeitsspeicher (RAM)  : ${ram_line}"
  fi
  if command -v df >/dev/null 2>&1; then
    local disk_line
    disk_line="$(df -h "$DATA_DIR" | awk 'NR==2 {printf "%s frei von %s (%s belegt)", $4, $2, $5}')"
    echo -e "  NVMe/SSD-Speicher      : ${disk_line}  [Offload: ${DATA_DIR}/nvme-offload]"
  fi
  echo -e "${BOLD}==============================================================${RESET}\n"
}

do_logs() {
  echo -e "${BOLD}=== Letzte Log-Zeilen ===${RESET}"
  [ -f "$LOG_DIR/server.log" ] && { echo -e "${CYAN}--- server.log ---${RESET}"; tail -n 30 "$LOG_DIR/server.log"; }
  [ -f "$LOG_DIR/ace-server.log" ] && { echo -e "${CYAN}--- ace-server.log ---${RESET}"; tail -n 20 "$LOG_DIR/ace-server.log"; }
  [ -f "$LOG_DIR/ollama.log" ] && { echo -e "${CYAN}--- ollama.log ---${RESET}"; tail -n 15 "$LOG_DIR/ollama.log"; }
}

case "${1:-status}" in
  start)
    echo -e "${BOLD}=== SAL AI Studio V2 wird gestartet ===${RESET}"
    start_postgres
    start_ollama
    start_ace_server
    start_web
    do_status
    ;;
  stop)
    do_stop
    ;;
  restart)
    do_stop
    sleep 1
    echo -e "${BOLD}=== SAL AI Studio V2 wird neu gestartet ===${RESET}"
    start_postgres
    start_ollama
    start_ace_server
    start_web
    do_status
    ;;
  status)
    do_status
    ;;
  logs)
    do_logs
    ;;
  setup-postgres)
    do_setup_postgres
    ;;
  gpu-check)
    bash "$ROOT/setup-ubuntu-lxc.sh" --gpu-only
    ;;
  download-models)
    bash "$ROOT/scripts/install-studio-models.sh" --all
    bash "$ROOT/scripts/install-video-runtime.sh"
    ;;
  create-api-key)
    do_create_api_key "${2:-Externer SAL-Dienst}"
    ;;
  setup-ssl)
    bash "$ROOT/scripts/setup-network-ssl.sh"
    ;;
  *)
    echo "Verwendung: $0 {start|stop|restart|status|logs|setup-postgres|setup-ssl|gpu-check|download-models|create-api-key}"
    exit 2
    ;;
esac
