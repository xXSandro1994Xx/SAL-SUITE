#!/usr/bin/env bash
# ==============================================================================
# SAL Suite - Interaktiver Einrichtungs-Assistent (Linux / macOS)
# ------------------------------------------------------------------------------
# Zweck dieses Skripts:
#   1. Prüft Docker und docker-compose-v2 und installiert beides auf Wunsch
#      automatisch (Ubuntu/Debian/apt, dnf/yum oder offizielles Docker-Skript).
#   2. Fragt alle wichtigen Einstellungen interaktiv ab und schlägt überall
#      sofort nutzbare Beispielwerte bzw. lange, sicher generierte Passwörter
#      und Schlüssel als Standard vor (einfach mit [Enter] bestätigen oder
#      eigene Werte eingeben).
#   3. Unterstützt sowohl:
#      - NetBIOS- / LAN-Modus (Standard: SAL-SUITE) mit Pfad-URLs
#        (/SALCloud/, /Cloud/, /SALPhotos/, /SALVideos/, /SALMUSIC/, /SALChat/, /SALSocial/, /sso)
#      - Echte Hauptdomain ohne Subdomains (Pfad-URLs + reservierte Subdomain-Vorlage)
#      - Echte Hauptdomain mit Subdomains (agency., sso., videos., music., chat., cloud., photos., social.)
#   4. Legt den Test-Admin-Account an, baut und startet alle 8 Plattformen und
#      zeigt anschließend Server-IP, NetBIOS-Name, Login und alle URLs an.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ------------------------------------------------------------------------------
# Hilfsfunktionen
# ------------------------------------------------------------------------------
run_as_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    echo "[FEHLER] Für die automatische Installation werden Root-Rechte (root oder sudo) benötigt."
    return 1
  fi
}

# Erzeugt ein langes, kryptografisch sicheres Zufallspasswort / Secret
gen_secret() {
  local len="${1:-32}"
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex "$len" | cut -c1-"$len"
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import secrets; print(secrets.token_hex($len)[:$len])"
  else
    head -c "$len" /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-"$len"
  fi
}

# Ermittelt die lokale LAN-IP automatisch
detect_ip() {
  local ip=""
  if command -v hostname >/dev/null 2>&1; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [ -z "$ip" ] && command -v ip >/dev/null 2>&1; then
    ip="$(ip route get 1.1.1.1 2>/dev/null | awk '/src/ {for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -n1 || true)"
  fi
  echo "${ip:-127.0.0.1}"
}

# Interaktive Abfrage mit vorgegebenem Beispiel-/Standardwert
ask_default() {
  local prompt="$1"
  local default_val="$2"
  local answer=""
  read -r -p "${prompt} [${default_val}]: " answer
  echo "${answer:-$default_val}"
}

# Prüft und installiert Docker + docker-compose-v2 automatisch bei Bedarf
ensure_docker() {
  local has_docker=0
  local has_compose=0

  command -v docker >/dev/null 2>&1 && has_docker=1
  if [ "$has_docker" -eq 1 ] && docker compose version >/dev/null 2>&1; then
    has_compose=1
  fi

  if [ "$has_docker" -eq 1 ] && [ "$has_compose" -eq 1 ]; then
    echo "[OK] Docker ($(docker --version | awk '{print $3}' | tr -d ',')) und Docker Compose v2 sind installiert."
    return 0
  fi

  echo ""
  echo "[HINWEIS] Docker und/oder docker-compose-v2 fehlen auf diesem System."
  local install_ans
  install_ans="$(ask_default "Docker & docker-compose-v2 jetzt automatisch installieren? (J/n)" "J")"
  if [[ ! "$install_ans" =~ ^[jJyY]$ ]]; then
    echo "[ABBRUCH] Bitte installiere Docker und docker-compose-v2 manuell und starte ./setup.sh erneut."
    exit 1
  fi

  if command -v apt-get >/dev/null 2>&1; then
    echo "Installiere Docker und docker-compose-v2 über apt-get..."
    run_as_root apt-get update
    # Versuche zuerst Ubuntu/Debian-Pakete (docker.io + docker-compose-v2 oder docker-compose-plugin)
    run_as_root apt-get install -y ca-certificates curl gnupg openssl docker.io
    if ! docker compose version >/dev/null 2>&1; then
      run_as_root apt-get install -y docker-compose-v2 || run_as_root apt-get install -y docker-compose-plugin || true
    fi
  elif command -v dnf >/dev/null 2>&1; then
    echo "Installiere Docker und docker-compose-plugin über dnf..."
    run_as_root dnf install -y docker docker-compose-plugin openssl || true
  elif command -v yum >/dev/null 2>&1; then
    echo "Installiere Docker und docker-compose-plugin über yum..."
    run_as_root yum install -y docker docker-compose-plugin openssl || true
  else
    echo "Versuche Installation über das offizielle Docker-Installationsskript..."
    curl -fsSL https://get.docker.com | run_as_root sh
  fi

  # Docker-Dienst aktivieren und starten
  if command -v systemctl >/dev/null 2>&1; then
    run_as_root systemctl enable --now docker || true
  elif command -v service >/dev/null 2>&1; then
    run_as_root service docker start || true
  fi

  # Abschlussprüfung
  if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    echo "[FEHLER] Docker oder 'docker compose' konnte nicht automatisch eingerichtet werden."
    echo "Bitte prüfe die Paketquellen (z. B. 'apt install docker.io docker-compose-v2') und starte ./setup.sh erneut."
    exit 1
  fi
  echo "[OK] Docker und docker-compose-v2 wurden erfolgreich installiert!"
}

# Richtet NetBIOS (nmbd) & mDNS (avahi-daemon) ein, damit https://<NETBIOS>/ und
# https://<netbios>.local/ automatisch im gesamten LAN (Windows/macOS/Linux/Handy) funktionieren.
setup_netbios_mdns() {
  local nb_name="$1"
  local srv_ip="$2"
  local nb_lower
  nb_lower="$(echo "$nb_name" | tr '[:upper:]' '[:lower:]')"

  echo ""
  local ans
  ans="$(ask_default "NetBIOS (${nb_name}) & mDNS (${nb_lower}.local) im LAN automatisch aktivieren? (J/n)" "J")"
  if [[ ! "$ans" =~ ^[jJyY]$ ]]; then
    return 0
  fi

  if command -v apt-get >/dev/null 2>&1; then
    echo "Installiere avahi-daemon (mDNS) und samba/nmbd (NetBIOS)..."
    run_as_root apt-get update -qq || true
    DEBIAN_FRONTEND=noninteractive run_as_root apt-get install -y avahi-daemon samba || true
  elif command -v dnf >/dev/null 2>&1; then
    run_as_root dnf install -y avahi samba || true
  fi

  # Hostname & /etc/hosts aktualisieren
  if command -v hostnamectl >/dev/null 2>&1; then
    run_as_root hostnamectl set-hostname "$nb_name" || true
  fi
  if ! grep -qiE "\b${nb_lower}\b" /etc/hosts 2>/dev/null; then
    echo "${srv_ip} ${nb_name} ${nb_lower} ${nb_lower}.local" | run_as_root tee -a /etc/hosts >/dev/null || true
  fi

  # Minimale NetBIOS-Konfiguration für nmbd (ohne Dateifreigaben)
  if [ -d /etc/samba ]; then
    if [ -f /etc/samba/smb.conf ] && ! grep -qi "netbios name" /etc/samba/smb.conf; then
      run_as_root sed -i "/^\[global\]/a \   netbios name = ${nb_name}\n   disable netbios = no" /etc/samba/smb.conf || true
    elif [ ! -f /etc/samba/smb.conf ]; then
      printf "[global]\n   workgroup = WORKGROUP\n   netbios name = %s\n   disable netbios = no\n" "$nb_name" | run_as_root tee /etc/samba/smb.conf >/dev/null || true
    fi
  fi

  # Dienste aktivieren & neu starten (smbd bleibt aus, nur nmbd + avahi-daemon)
  if command -v systemctl >/dev/null 2>&1; then
    run_as_root systemctl enable --now avahi-daemon 2>/dev/null || true
    run_as_root systemctl restart avahi-daemon 2>/dev/null || true
    run_as_root systemctl disable --now smbd 2>/dev/null || true
    run_as_root systemctl enable --now nmbd 2>/dev/null || run_as_root systemctl enable --now nmb 2>/dev/null || true
    run_as_root systemctl restart nmbd 2>/dev/null || run_as_root systemctl restart nmb 2>/dev/null || true
  fi
  echo "[OK] NetBIOS (${nb_name}) & mDNS (${nb_lower}.local) sind im LAN aktiv!"
}

echo "=================================================================="
echo "  SAL Suite - Interaktiver Einrichtungs-Assistent"
echo "=================================================================="
echo "Tipp: Drücke bei jeder Frage einfach [Enter], um den angezeigten"
echo "      Standardwert bzw. das generierte sichere Passwort zu übernehmen."
echo ""

# 1. Docker & docker-compose-v2 sicherstellen
ensure_docker

# Bestehende .env ggf. als Standardwerte laden
if [ -f .env ]; then
  echo ""
  echo "[INFO] Eine bestehende .env-Datei wurde gefunden."
  OVERWRITE="$(ask_default "Möchtest du die Einrichtung neu durchlaufen (bestehende Werte werden als Vorschlag genutzt)? (J/n)" "J")"
  if [[ ! "$OVERWRITE" =~ ^[jJyY]$ ]]; then
    echo "Einrichtung abgebrochen. Bestehende .env bleibt unverändert."
    exit 0
  fi
  set -a
  # shellcheck disable=SC1091
  source .env 2>/dev/null || true
  set +a
fi

# 2. Instanz-ID, Netzwerk, NetBIOS-Name & Ports
echo ""
echo "--- 1/4: Instanz-ID, Server, NetBIOS-Name & Ports ---"
echo "Tipp: Wenn bereits eine andere SAL-Instanz auf demselben Server läuft,"
echo "      vergib hier einfach eine Instanz-ID (z. B. 101 -> SAL-SUITE-101),"
echo "      damit Container, Volumes, Netzwerke und Ports nicht kollidieren."
SAL_INSTANCE_ID="$(ask_default "Instanz-ID (leer = Standard SAL-SUITE, z. B. 101)" "${SAL_INSTANCE_ID:-}")"
SAL_INSTANCE_ID="$(echo "$SAL_INSTANCE_ID" | tr -cd 'A-Za-z0-9_-')"

if [ -n "$SAL_INSTANCE_ID" ]; then
  DEF_PROJECT="sal-suite-$(echo "$SAL_INSTANCE_ID" | tr '[:upper:]' '[:lower:]')"
  DEF_NETBIOS="SAL-SUITE-$(echo "$SAL_INSTANCE_ID" | tr '[:lower:]' '[:upper:]' | cut -c1-5)"
  # Kollisionsfreie Standard-Ports für Zusatz-Instanzen vorschlagen
  if [[ "$SAL_INSTANCE_ID" =~ ^[0-9]+$ ]] && [ "$SAL_INSTANCE_ID" -ge 1 ] && [ "$SAL_INSTANCE_ID" -le 500 ]; then
    DEF_HTTP_PORT=$((10000 + SAL_INSTANCE_ID * 10))
    DEF_HTTPS_PORT=$((10000 + SAL_INSTANCE_ID * 10 + 1))
    DEF_RTMP_PORT=$((11900 + SAL_INSTANCE_ID))
    DEF_WEBRTC_PORT=$((18100 + SAL_INSTANCE_ID))
  else
    DEF_HTTP_PORT="8080"
    DEF_HTTPS_PORT="8443"
    DEF_RTMP_PORT="2936"
    DEF_WEBRTC_PORT="9190"
  fi
else
  DEF_PROJECT="sal-suite"
  DEF_NETBIOS="SAL-SUITE"
  DEF_HTTP_PORT="80"
  DEF_HTTPS_PORT="443"
  DEF_RTMP_PORT="1936"
  DEF_WEBRTC_PORT="8190"
fi

COMPOSE_PROJECT_NAME="$(ask_default "Docker-Projektname (Container-Präfix)" "${COMPOSE_PROJECT_NAME:-$DEF_PROJECT}")"
DETECTED_IP="$(detect_ip)"
SAL_NETBIOS_NAME="$(ask_default "NetBIOS-Name des Servers (max. 15 Zeichen)" "${SAL_NETBIOS_NAME:-$DEF_NETBIOS}")"
SAL_SERVER_IP="$(ask_default "Server-IP im Netzwerk" "${SAL_SERVER_IP:-$DETECTED_IP}")"
SAL_HTTP_PORT="$(ask_default "HTTP-Port" "${SAL_HTTP_PORT:-$DEF_HTTP_PORT}")"
SAL_HTTPS_PORT="$(ask_default "HTTPS-Port" "${SAL_HTTPS_PORT:-$DEF_HTTPS_PORT}")"
SAL_RTMP_PORT="$(ask_default "RTMP-Streaming-Port (MediaMTX)" "${SAL_RTMP_PORT:-$DEF_RTMP_PORT}")"
SAL_WEBRTC_PORT="$(ask_default "WebRTC-UDP-Port (MediaMTX)" "${SAL_WEBRTC_PORT:-$DEF_WEBRTC_PORT}")"

PORT_SUFFIX=""
if [ "$SAL_HTTPS_PORT" != "443" ]; then
  PORT_SUFFIX=":${SAL_HTTPS_PORT}"
fi

# 3. Domain- & Subdomain-Modus
echo ""
echo "--- 2/4: Erreichbarkeit (NetBIOS/Pfad-URLs oder echte Domain/Subdomains) ---"
echo "  1) NetBIOS / LAN-IP (${SAL_NETBIOS_NAME} / ${SAL_SERVER_IP}) -> Pfad-URLs (/SALCloud/, /Cloud/, /SALPhotos/, /SALVideos/, ...)"
echo "  2) Echte Domain OHNE Subdomains (z. B. https://meinedomain.de/SALCloud/, Subdomains werden reserviert)"
echo "  3) Echte Domain MIT Subdomains (agency., sso., videos., music., chat., cloud., photos., social.<domain>)"
DEFAULT_MODE="1"
if [ -n "${SAL_MAIN_DOMAIN:-}" ]; then
  if [ "${SAL_USE_SUBDOMAINS:-false}" = "true" ]; then DEFAULT_MODE="3"; else DEFAULT_MODE="2"; fi
fi
ROUTE_MODE="$(ask_default "Modus wählen (1/2/3)" "$DEFAULT_MODE")"

SAL_MAIN_DOMAIN="${SAL_MAIN_DOMAIN:-}"
SAL_USE_SUBDOMAINS="false"
SAL_SSO_COOKIE_DOMAIN=""
SAL_COOKIE_SECURE="false"
SAL_STREAM_HOST="$SAL_SERVER_IP"

if [ "$ROUTE_MODE" = "2" ] || [ "$ROUTE_MODE" = "3" ]; then
  SAL_MAIN_DOMAIN="$(ask_default "Hauptdomain eingeben (Beispiel: meinedomain.de)" "${SAL_MAIN_DOMAIN:-}")"
  SAL_MAIN_DOMAIN="$(echo "$SAL_MAIN_DOMAIN" | sed 's#^https\?://##; s#/.*$##')"
  if [ -z "$SAL_MAIN_DOMAIN" ]; then
    echo "[HINWEIS] Keine Domain eingegeben -> verwende NetBIOS-Modus (${SAL_NETBIOS_NAME}) mit Pfad-URLs."
    ROUTE_MODE="1"
  fi
fi

if [ "$ROUTE_MODE" = "3" ] && [ -n "$SAL_MAIN_DOMAIN" ]; then
  SAL_USE_SUBDOMAINS="true"
  SAL_PUBLIC_URL="https://agency.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_SSO_URL="https://sso.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_VIDEO_PUBLIC_URL="https://videos.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_MUSIC_PUBLIC_URL="https://music.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  CHAT_PUBLIC_URL="https://chat.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_CLOUD_PUBLIC_URL="https://cloud.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_PHOTOS_PUBLIC_URL="https://photos.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_SOCIAL_PUBLIC_URL="https://social.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_BACKEND_PUBLIC_URL="https://backend.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_ARTIST_PUBLIC_URL="https://artist.${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_SSO_COOKIE_DOMAIN=".${SAL_MAIN_DOMAIN}"
  SAL_COOKIE_SECURE="true"
  SAL_STREAM_HOST="videos.${SAL_MAIN_DOMAIN}"
elif [ "$ROUTE_MODE" = "2" ] && [ -n "$SAL_MAIN_DOMAIN" ]; then
  SAL_USE_SUBDOMAINS="false"
  SAL_PUBLIC_URL="https://${SAL_MAIN_DOMAIN}${PORT_SUFFIX}"
  SAL_SSO_URL="${SAL_PUBLIC_URL}/sso"
  SAL_VIDEO_PUBLIC_URL="${SAL_PUBLIC_URL}/SALVideos"
  SAL_MUSIC_PUBLIC_URL="${SAL_PUBLIC_URL}/SALMUSIC"
  CHAT_PUBLIC_URL="${SAL_PUBLIC_URL}/SALChat"
  SAL_CLOUD_PUBLIC_URL="${SAL_PUBLIC_URL}/SALCloud"
  SAL_PHOTOS_PUBLIC_URL="${SAL_PUBLIC_URL}/SALPhotos"
  SAL_SOCIAL_PUBLIC_URL="${SAL_PUBLIC_URL}/SALSocial"
  SAL_BACKEND_PUBLIC_URL="${SAL_PUBLIC_URL}/SALBackend"
  SAL_ARTIST_PUBLIC_URL="${SAL_PUBLIC_URL}/SALArtist"
  SAL_COOKIE_SECURE="true"
  SAL_STREAM_HOST="${SAL_MAIN_DOMAIN}"
else
  # NetBIOS / LAN-Modus: immer Pfad-URLs (/ANWENDUNGSNAME/)
  NB_LOWER="$(echo "$SAL_NETBIOS_NAME" | tr '[:upper:]' '[:lower:]')"
  SAL_MAIN_DOMAIN=""
  SAL_PUBLIC_URL="https://${NB_LOWER}${PORT_SUFFIX}"
  SAL_SSO_URL="${SAL_PUBLIC_URL}/sso"
  SAL_VIDEO_PUBLIC_URL="${SAL_PUBLIC_URL}/SALVideos"
  SAL_MUSIC_PUBLIC_URL="${SAL_PUBLIC_URL}/SALMUSIC"
  CHAT_PUBLIC_URL="${SAL_PUBLIC_URL}/SALChat"
  SAL_CLOUD_PUBLIC_URL="${SAL_PUBLIC_URL}/SALCloud"
  SAL_PHOTOS_PUBLIC_URL="${SAL_PUBLIC_URL}/SALPhotos"
  SAL_SOCIAL_PUBLIC_URL="${SAL_PUBLIC_URL}/SALSocial"
  SAL_BACKEND_PUBLIC_URL="${SAL_PUBLIC_URL}/SALBackend"
  SAL_ARTIST_PUBLIC_URL="${SAL_PUBLIC_URL}/SALArtist"
fi

# 4. Test-Admin-Account & Chat-Einladung
echo ""
echo "--- 3/4: Test-Admin-Account & Einladungscode ---"
DEFAULT_ADMIN_PASS="${SAL_INITIAL_ADMIN_PASSWORD:-AdminTest-$(gen_secret 8)!}"
DEFAULT_CHAT_INVITE="${SAL_CHAT_INVITE:-SAL-$(gen_secret 8 | tr '[:lower:]' '[:upper:]')}"
SAL_ADMIN_USERNAME="$(ask_default "Test-Admin Benutzername" "${SAL_ADMIN_USERNAME:-admin}")"
while true; do
  SAL_INITIAL_ADMIN_PASSWORD="$(ask_default "Test-Admin Passwort (mind. 12 Zeichen)" "$DEFAULT_ADMIN_PASS")"
  if [ "${#SAL_INITIAL_ADMIN_PASSWORD}" -ge 12 ] && [ "${#SAL_INITIAL_ADMIN_PASSWORD}" -le 72 ]; then
    break
  fi
  echo "[HINWEIS] Das Passwort muss zwischen 12 und 72 Zeichen lang sein. Bitte erneut eingeben."
done
SAL_CHAT_INVITE="$(ask_default "SAL Chat Einladungscode" "$DEFAULT_CHAT_INVITE")"

# 5. Datenbank-Passwörter & Sicherheits-Schlüssel (lange generierte Vorgaben)
echo ""
echo "--- 4/4: Datenbank-Passwörter & Sicherheits-Schlüssel ---"
DEF_DB_PW="${SAL_DB_PASSWORD:-$(gen_secret 32)}"
DEF_MUSIC_DB_PW="${SAL_MUSIC_DB_PASSWORD:-$(gen_secret 32)}"
DEF_SOCIAL_DB_PW="${SAL_SOCIAL_DB_PASSWORD:-$(gen_secret 32)}"
DEF_CHAT_DB_PW="${SAL_CHAT_DB_PASSWORD:-$(gen_secret 32)}"
DEF_SESSION_SEC="${SAL_SESSION_SECRET:-$(gen_secret 48)}"
DEF_OFFICE_JWT="${SAL_OFFICE_JWT_SECRET:-$(gen_secret 48)}"
DEF_MEDIA_KEY="${SAL_MEDIA_AUTH_KEY:-$(gen_secret 32)}"
DEF_RTMP_PW="${SAL_RTMP_PASSWORD:-$(gen_secret 24)}"

echo "Es wurden automatisch lange, sichere Passwörter und SSO-Schlüssel generiert."
CUSTOM_SECRETS="$(ask_default "Alle generierten Passwörter/Schlüssel direkt übernehmen? (J = automatisch / n = einzeln anpassen)" "J")"
if [[ "$CUSTOM_SECRETS" =~ ^[jJyY]$ ]]; then
  SAL_DB_PASSWORD="$DEF_DB_PW"
  SAL_MUSIC_DB_PASSWORD="$DEF_MUSIC_DB_PW"
  SAL_SOCIAL_DB_PASSWORD="$DEF_SOCIAL_DB_PW"
  SAL_CHAT_DB_PASSWORD="$DEF_CHAT_DB_PW"
  SAL_SESSION_SECRET="$DEF_SESSION_SEC"
  SAL_OFFICE_JWT_SECRET="$DEF_OFFICE_JWT"
  SAL_MEDIA_AUTH_KEY="$DEF_MEDIA_KEY"
  SAL_RTMP_PASSWORD="$DEF_RTMP_PW"
else
  SAL_DB_PASSWORD="$(ask_default "PostgreSQL Passwort (SAL Agency / Videos / Cloud)" "$DEF_DB_PW")"
  SAL_MUSIC_DB_PASSWORD="$(ask_default "PostgreSQL Passwort (SAL Music)" "$DEF_MUSIC_DB_PW")"
  SAL_SOCIAL_DB_PASSWORD="$(ask_default "PostgreSQL Passwort (SAL Social)" "$DEF_SOCIAL_DB_PW")"
  SAL_CHAT_DB_PASSWORD="$(ask_default "PostgreSQL Passwort (SAL Chat)" "$DEF_CHAT_DB_PW")"
  SAL_SESSION_SECRET="$(ask_default "Zentraler Session- & SSO-Schlüssel" "$DEF_SESSION_SEC")"
  SAL_OFFICE_JWT_SECRET="$(ask_default "Office / Cloud JWT-Schlüssel" "$DEF_OFFICE_JWT")"
  SAL_MEDIA_AUTH_KEY="$(ask_default "Livestream Media-Auth-Schlüssel" "$DEF_MEDIA_KEY")"
  SAL_RTMP_PASSWORD="$(ask_default "RTMP Stream-Passwort" "$DEF_RTMP_PW")"
fi

# 6. .env schreiben
if [ "${SAL_USE_SUBDOMAINS}" = "true" ]; then
  SAL_VIDEO_WEBRTC_URL="${SAL_VIDEO_PUBLIC_URL}/media-webrtc/"
else
  SAL_VIDEO_WEBRTC_URL="${SAL_PUBLIC_URL}/MediaWebRTC/"
fi

cat > .env <<EOF
# ==============================================================================
# SAL Suite - Automatisch generierte Umgebungskonfiguration (.env)
# Erstellt von ./setup.sh — NIEMALS öffentlich auf GitHub committen!
# ==============================================================================

# --- Instanz, Server, NetBIOS & Netzwerk ---
COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME}
SAL_INSTANCE_ID=${SAL_INSTANCE_ID}
SAL_NETBIOS_NAME=${SAL_NETBIOS_NAME}
SAL_SERVER_IP=${SAL_SERVER_IP}
SAL_HTTP_PORT=${SAL_HTTP_PORT}
SAL_HTTPS_PORT=${SAL_HTTPS_PORT}
SAL_STREAM_HOST=${SAL_STREAM_HOST}
SAL_RTMP_PORT=${SAL_RTMP_PORT}
SAL_WEBRTC_PORT=${SAL_WEBRTC_PORT}

# --- Domain & Routing-Modus ---
SAL_MAIN_DOMAIN=${SAL_MAIN_DOMAIN}
SAL_USE_SUBDOMAINS=${SAL_USE_SUBDOMAINS}
SAL_COOKIE_SECURE=${SAL_COOKIE_SECURE}
SAL_SSO_COOKIE_DOMAIN=${SAL_SSO_COOKIE_DOMAIN}

# --- Anwendungs-URLs ---
SAL_PUBLIC_URL=${SAL_PUBLIC_URL}
SAL_SSO_URL=${SAL_SSO_URL}
SAL_VIDEO_PUBLIC_URL=${SAL_VIDEO_PUBLIC_URL}
SAL_VIDEO_WEBRTC_URL=${SAL_VIDEO_WEBRTC_URL}
SAL_MUSIC_PUBLIC_URL=${SAL_MUSIC_PUBLIC_URL}
CHAT_PUBLIC_URL=${CHAT_PUBLIC_URL}
SAL_CLOUD_PUBLIC_URL=${SAL_CLOUD_PUBLIC_URL}
SAL_PHOTOS_PUBLIC_URL=${SAL_PHOTOS_PUBLIC_URL}
SAL_SOCIAL_PUBLIC_URL=${SAL_SOCIAL_PUBLIC_URL}
SAL_BACKEND_PUBLIC_URL=${SAL_BACKEND_PUBLIC_URL}
SAL_ARTIST_PUBLIC_URL=${SAL_ARTIST_PUBLIC_URL}

# --- Test-Admin-Account (nach dem Testen bitte Passwort ändern!) ---
SAL_ADMIN_USERNAME=${SAL_ADMIN_USERNAME}
SAL_INITIAL_ADMIN_PASSWORD=${SAL_INITIAL_ADMIN_PASSWORD}

# --- Generierte Datenbank-Passwörter ---
SAL_DB_PASSWORD=${SAL_DB_PASSWORD}
SAL_MUSIC_DB_PASSWORD=${SAL_MUSIC_DB_PASSWORD}
SAL_SOCIAL_DB_PASSWORD=${SAL_SOCIAL_DB_PASSWORD}
SAL_CHAT_DB_PASSWORD=${SAL_CHAT_DB_PASSWORD}

# --- Generierte Sicherheits- & SSO-Schlüssel ---
SAL_SESSION_SECRET=${SAL_SESSION_SECRET}
SAL_SUITE_SSO_SECRET=${SAL_SESSION_SECRET}
SAL_VIDEO_SSO_SECRET=${SAL_SESSION_SECRET}
SAL_MUSIC_SSO_SECRET=${SAL_SESSION_SECRET}
SAL_MUSIC_API_KEY=${SAL_SESSION_SECRET}
SAL_CLOUD_SSO_SECRET=${SAL_SESSION_SECRET}
SAL_PICTURES_SSO_SECRET=${SAL_SESSION_SECRET}
SAL_CHAT_VIDEO_KEY=${SAL_SESSION_SECRET}
SAL_OFFICE_JWT_SECRET=${SAL_OFFICE_JWT_SECRET}
SAL_MEDIA_AUTH_KEY=${SAL_MEDIA_AUTH_KEY}
SAL_RTMP_PASSWORD=${SAL_RTMP_PASSWORD}
SAL_CHAT_INVITE=${SAL_CHAT_INVITE}
EOF
chmod 600 .env

# 7. Reservierte Subdomain-Konfiguration erzeugen, falls eine echte Hauptdomain angegeben wurde
if [ -n "$SAL_MAIN_DOMAIN" ] && [ -f nginx/subdomains.conf.example ]; then
  sed "s/__DOMAIN__/${SAL_MAIN_DOMAIN}/g" nginx/subdomains.conf.example > nginx/subdomains.conf
  echo "[OK] Reservierte Subdomain-Vorlage erstellt: nginx/subdomains.conf"
fi

# 8. Skripte ausführbar machen & NetBIOS/mDNS im LAN einrichten (falls NetBIOS-Modus)
chmod +x sal-suite.sh start.sh stop.sh status.sh update.sh setup.sh uninstall.sh init-sal-data.sh 2>/dev/null || true
if [ -f ./init-sal-data.sh ]; then
  bash ./init-sal-data.sh
fi
if [ -z "$SAL_MAIN_DOMAIN" ]; then
  setup_netbios_mdns "$SAL_NETBIOS_NAME" "$SAL_SERVER_IP"
fi

# 9. Stack bauen und starten (mit ressourcenschonendem Fallback bei wenig RAM/PIDs)
echo ""
echo "Baue und starte alle SAL Suite Container (dies dauert beim ersten Mal einige Minuten)..."
if ! docker compose up -d --build; then
  echo ""
  echo "[HINWEIS] Paralleler Build wurde wegen Ressourcen-Limits (RAM/PIDs) unterbrochen."
  echo "          Baue die Dienste jetzt ressourcenschonend nacheinander..."
  for svc in suite sal-calendar sal-cloud sal-pictures sal-videos sal-music sal-social sal-chat sal-backend sal-artist; do
    echo " -> Baue ${svc}..."
    docker compose build "$svc"
  done
  docker compose up -d
fi

echo ""
echo "=================================================================="
echo "  SAL Suite erfolgreich eingerichtet! (Instanz: ${COMPOSE_PROJECT_NAME})"
echo "=================================================================="
echo "  Server-IP:        ${SAL_SERVER_IP}  (direkt: https://${SAL_SERVER_IP}${PORT_SUFFIX}/)"
echo "  NetBIOS-Name:     ${SAL_NETBIOS_NAME}  (mDNS: https://$(echo "$SAL_NETBIOS_NAME" | tr '[:upper:]' '[:lower:]').local${PORT_SUFFIX}/)"
echo "  Test-Admin:       ${SAL_ADMIN_USERNAME}"
echo "  Test-Passwort:    ${SAL_INITIAL_ADMIN_PASSWORD}"
echo "  Chat-Einladung:   ${SAL_CHAT_INVITE}"
echo "------------------------------------------------------------------"
echo "  Anwendungs-URLs:"
echo "    SAL Agency:     ${SAL_PUBLIC_URL}/"
echo "    SAL SSO:        ${SAL_SSO_URL}"
echo "    SAL Videos:     ${SAL_VIDEO_PUBLIC_URL}/"
echo "    SAL Music:      ${SAL_MUSIC_PUBLIC_URL}/"
echo "    SAL Chat:       ${CHAT_PUBLIC_URL}/"
echo "    SAL Cloud:      ${SAL_CLOUD_PUBLIC_URL}/  (oder ${SAL_PUBLIC_URL}/Cloud/)"
echo "    SAL Pictures:   ${SAL_PHOTOS_PUBLIC_URL}/"
echo "    SAL Social:     ${SAL_SOCIAL_PUBLIC_URL}/"
echo "    SAL Backend:    ${SAL_BACKEND_PUBLIC_URL}/"
echo "    SAL Artist:     ${SAL_ARTIST_PUBLIC_URL}/"
echo "------------------------------------------------------------------"
echo "  Verwaltungsbefehle:"
echo "    ./start.sh   | ./sal-suite.sh start"
echo "    ./stop.sh    | ./sal-suite.sh stop"
echo "    ./status.sh  | ./sal-suite.sh status"
echo "    ./update.sh  | ./sal-suite.sh update"
echo "=================================================================="
