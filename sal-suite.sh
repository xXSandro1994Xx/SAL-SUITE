#!/usr/bin/env bash
# ==============================================================================
# SAL Suite - Zentrales Verwaltungs-Skript (setup / start / stop / restart / status / logs / update)
# ------------------------------------------------------------------------------
# Zweck dieses Skripts:
#   Stellt einfache Ein-Befehl-Steuerung für die gesamte SAL Suite bereit:
#     - setup:   Startet den interaktiven Einrichtungs-Assistenten
#     - start:   Startet alle Dienste im Hintergrund
#     - stop:    Stoppt alle Dienste sauber (Daten bleiben in Volumes erhalten)
#     - restart: Startet alle Dienste neu
#     - status:  Zeigt Container-Status, IP-Adresse, NetBIOS-Name & alle URLs
#     - logs:    Zeigt Live-Logs (optional für einzelnen Dienst)
#     - update:  Holt neue Updates per Git, baut Images neu & startet sauber neu
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

CMD="${1:-status}"
shift || true

load_env() {
  if [ -f .env ]; then
    set -a
    # shellcheck disable=SC1091
    source .env
    set +a
  fi
}

# Prüft ob .env vorhanden und vollständig ist; startet sonst auf Wunsch den Assistenten
ensure_configured() {
  local missing=0
  if [ ! -f .env ]; then
    missing=1
  else
    load_env
    for var in SAL_DB_PASSWORD SAL_MUSIC_DB_PASSWORD SAL_SOCIAL_DB_PASSWORD SAL_CHAT_DB_PASSWORD SAL_SESSION_SECRET SAL_INITIAL_ADMIN_PASSWORD SAL_PUBLIC_URL; do
      if [ -z "${!var:-}" ]; then
        missing=1
        break
      fi
    done
  fi

  if [ "$missing" -eq 1 ]; then
    echo ""
    echo "[HINWEIS] Die SAL Suite ist noch nicht vollständig eingerichtet (.env fehlt oder ist unvollständig)."
    if [ -t 0 ]; then
      read -r -p "Einrichtungs-Assistent (./setup.sh) jetzt starten? (J/n): " RUN_SETUP
      if [[ "${RUN_SETUP:-J}" =~ ^[jJyY]$ ]]; then
        exec ./setup.sh
      fi
    else
      echo "Bitte führe zuerst ./setup.sh aus."
    fi
    exit 1
  fi
}

print_connection_info() {
  load_env
  local nb="${SAL_NETBIOS_NAME:-SAL-SUITE}"
  local nb_lower
  nb_lower="$(echo "$nb" | tr '[:upper:]' '[:lower:]')"
  local ip="${SAL_SERVER_IP:-$(hostname -I 2>/dev/null | awk '{print $1}' || echo 127.0.0.1)}"
  local pub="${SAL_PUBLIC_URL:-https://sal-suite}"
  local port_sfx=""
  if [ "${SAL_HTTPS_PORT:-443}" != "443" ]; then port_sfx=":${SAL_HTTPS_PORT}"; fi
  echo "------------------------------------------------------------------"
  echo "  Server-IP:        ${ip}  (https://${ip}${port_sfx}/)"
  echo "  NetBIOS-Name:     ${nb}  (https://${nb_lower}${port_sfx}/ | https://${nb_lower}.local${port_sfx}/)"
  echo "  SAL Agency:       ${pub}/"
  echo "  SAL SSO:          ${SAL_SSO_URL:-${pub}/sso}"
  echo "  SAL Videos:       ${SAL_VIDEO_PUBLIC_URL:-${pub}/SALVideos}/"
  echo "  SAL Music:        ${SAL_MUSIC_PUBLIC_URL:-${pub}/SALMUSIC}/"
  echo "  SAL Chat:         ${CHAT_PUBLIC_URL:-${pub}/SALChat}/"
  echo "  SAL Cloud:        ${SAL_CLOUD_PUBLIC_URL:-${pub}/SALCloud}/"
  echo "  SAL Pictures:     ${SAL_PHOTOS_PUBLIC_URL:-${pub}/SALPhotos}/"
  echo "  SAL Social:       ${SAL_SOCIAL_PUBLIC_URL:-${pub}/SALSocial}/"
  echo "  SAL Backend:      ${SAL_BACKEND_PUBLIC_URL:-${pub}/SALBackend}/"
  echo "  SAL Artist:       ${SAL_ARTIST_PUBLIC_URL:-${pub}/SALArtist}/"
  echo "  SAL GitHub:       ${SAL_GIT_PUBLIC_URL:-${pub}/GIT}/"
  echo "------------------------------------------------------------------"
}

case "$CMD" in
  setup)
    exec ./setup.sh
    ;;
  start)
    ensure_configured
    echo "Starte SAL Suite..."
    docker compose up -d
    print_connection_info
    ;;
  stop)
    ensure_configured
    echo "Stoppe SAL Suite..."
    docker compose down
    echo "[OK] Alle SAL Suite Container wurden gestoppt."
    ;;
  restart)
    ensure_configured
    echo "Starte SAL Suite neu..."
    docker compose restart
    print_connection_info
    ;;
  status)
    ensure_configured
    echo "=== SAL Suite Container-Status ==="
    docker compose ps
    echo ""
    print_connection_info
    ;;
  reset-admin)
    ensure_configured
    local r_user="${1:-admin}"
    local r_pass="${2:-}"
    if [ -z "$r_pass" ]; then
      read -r -s -p "Neues Admin-Passwort für '${r_user}' (mind. 12 Zeichen): " r_pass
      echo ""
    fi
    if [ "${#r_pass}" -lt 12 ]; then
      echo "[FEHLER] Passwort muss mindestens 12 Zeichen lang sein."
      exit 1
    fi
    docker compose exec -T suite python -c "
import bcrypt
from main import SessionLocal, User
db = SessionLocal()
pw_hash = bcrypt.hashpw('${r_pass}'.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
u = db.query(User).filter_by(username='${r_user}').first()
if u:
    u.password_hash = pw_hash
    u.role = 'admin'
else:
    db.add(User(username='${r_user}', password_hash=pw_hash, role='admin'))
db.commit()
print('[OK] Admin-Account ${r_user} wurde erstellt/zurückgesetzt.')
"
    ;;
  logs)
    ensure_configured
    docker compose logs -f --tail=100 "$@"
    ;;
  update)
    ensure_configured
    echo "=== SAL Suite Update ==="
    if [ -d .git ]; then
      echo "1/3 Lade aktuelle Änderungen aus Git..."
      git pull --ff-only
    else
      echo "1/3 Kein Git-Repository erkannt – überspringe git pull."
    fi
    echo "2/3 Ziehe aktuelle Basis-Images und baue Dienste ressourcenschonend nacheinander..."
    docker compose pull --ignore-pull-failures || true
    for _svc in suite sal-calendar sal-cloud sal-pictures sal-videos sal-music sal-social sal-chat sal-backend sal-artist; do
      if docker compose config --services 2>/dev/null | grep -qx "$_svc"; then
        echo " -> Baue ${_svc}..."
        docker compose build "$_svc" || DOCKER_BUILDKIT=0 docker compose build "$_svc"
      fi
    done
    docker compose up -d --remove-orphans
    echo "3/3 Prüfe Status..."
    docker compose ps
    print_connection_info
    echo "[OK] Update abgeschlossen! (.env und alle Datenbank-Volumes wurden erhalten.)"
    ;;
  uninstall)
    exec ./uninstall.sh
    ;;
  *)
    echo "Verwendung: $0 {setup|start|stop|restart|status|logs [service]|update|uninstall}"
    exit 1
    ;;
esac
