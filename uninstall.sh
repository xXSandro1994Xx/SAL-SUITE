#!/usr/bin/env bash
# ==============================================================================
# SAL Suite - Deinstallations- & Werksreset-Skript (Linux / macOS)
# ------------------------------------------------------------------------------
# Zweck dieses Skripts:
#   Setzt die SAL Suite vollständig auf den Zustand VOR ./setup.sh zurück:
#     1. Stoppt und entfernt alle Docker-Container und Netzwerke der SAL Suite.
#     2. Löscht alle Docker-Volumes (Datenbanken, Uploads, Cloud, Videos, Music,
#        Social, Chat, Zertifikate, NetBIOS-Daten).
#     3. Entfernt optional alle lokal gebauten Docker-Images (--rmi local).
#     4. Löscht generierte Konfigurationsdateien (.env und nginx/subdomains.conf).
#   Der Quellcode und das Git-Repository bleiben vollständig erhalten, sodass
#   ./setup.sh danach direkt sauber neu ausgeführt werden kann.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=================================================================="
echo "  WARNUNG: SAL Suite Vollständige Deinstallation / Werksreset"
echo "=================================================================="
echo "Folgendes wird UNWIDERRUFLICH gelöscht:"
echo "  - Alle laufenden & gestoppten SAL Suite Container und Netzwerke"
echo "  - ALLE Docker-Volumes (Datenbanken, Benutzer, Videos, Musik, Cloud, Fotos, Chat, Social)"
echo "  - Die generierte Konfigurationsdatei .env sowie nginx/subdomains.conf"
echo ""
echo "Der Quellcode (Git-Repository) bleibt erhalten, damit ./setup.sh neu gestartet werden kann."
echo ""
read -r -p "Zum Bestätigen bitte exakt 'LOESCHEN' eingeben (oder Enter zum Abbrechen): " CONFIRM
if [ "${CONFIRM:-}" != "LOESCHEN" ]; then
  echo "Abgebrochen. Es wurden keine Daten gelöscht."
  exit 0
fi

read -r -p "Auch die lokal gebauten Docker-Images entfernen? (j/N): " RM_IMAGES
RMI_FLAG=""
if [[ "${RM_IMAGES:-n}" =~ ^[jJyY]$ ]]; then
  RMI_FLAG="--rmi local"
fi

echo ""
echo "1/3 Stoppe und entferne Container, Netzwerke und Volumes..."
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  # Auch wenn .env schon fehlt/unvollständig ist, trotzdem sauber herunterfahren
  if [ -f .env ]; then
    # shellcheck disable=SC2086
    docker compose down -v --remove-orphans $RMI_FLAG || true
  else
    # Fallback ohne .env über Projektname
    PROJ_NAME="${COMPOSE_PROJECT_NAME:-sal-suite}"
    CONTAINERS="$(docker ps -aq --filter label=com.docker.compose.project=${PROJ_NAME} || true)"
    if [ -n "$CONTAINERS" ]; then
      # shellcheck disable=SC2086
      docker rm -f $CONTAINERS || true
    fi
    VOLUMES="$(docker volume ls -q --filter label=com.docker.compose.project=${PROJ_NAME} || true)"
    if [ -n "$VOLUMES" ]; then
      # shellcheck disable=SC2086
      docker volume rm -f $VOLUMES || true
    fi
    NETWORKS="$(docker network ls -q --filter label=com.docker.compose.project=${PROJ_NAME} || true)"
    if [ -n "$NETWORKS" ]; then
      # shellcheck disable=SC2086
      docker network rm $NETWORKS || true
    fi
  fi
else
  echo "[HINWEIS] Docker ist nicht verfügbar – überspringe Container-/Volume-Bereinigung."
fi

echo "2/3 Entferne generierte Konfigurationsdateien (.env, nginx/subdomains.conf)..."
rm -f .env nginx/subdomains.conf

echo "3/3 Bereinige lokale temporäre Datenverzeichnisse (falls vorhanden)..."
rm -rf data 2>/dev/null || true

echo ""
echo "=================================================================="
echo "  [OK] SAL Suite wurde vollständig zurückgesetzt!"
echo "  Du kannst die Einrichtung jetzt jederzeit frisch starten mit:"
echo "    ./setup.sh"
echo "=================================================================="
