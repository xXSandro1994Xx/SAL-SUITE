#!/usr/bin/env bash
# ==============================================================================
# SAL DATA – Zentrale, nach Anwendung sortierte Daten- & Datenbank-Struktur
# ==============================================================================
# Zweck: Legt den Ordner ./SAL DATA/ mit Unterordnern pro Anwendung an, damit
#        ALLE Nutzerdaten, Bilder, Uploads und Datenbanken zentral und getrennt
#        vom Programmcode liegen (Updates ohne Risiko für Daten!).
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE="$ROOT_DIR/SAL DATA"

mkdir -p \
  "$BASE/SAL Agency/DB" \
  "$BASE/SAL Agency/uploads" \
  "$BASE/SAL Agency/backups" \
  "$BASE/SAL Agency/certs" \
  "$BASE/SAL Agency/netbios" \
  "$BASE/SAL Artist/data" \
  "$BASE/SAL Artist/uploads" \
  "$BASE/SAL Backend/data" \
  "$BASE/SAL Cloud/files" \
  "$BASE/SAL Photos/files" \
  "$BASE/SAL Photos/thumbs" \
  "$BASE/SAL Video/data" \
  "$BASE/SAL Video/restreamer-config" \
  "$BASE/SAL Video/restreamer-data" \
  "$BASE/SAL Music/DB" \
  "$BASE/SAL Music/audio" \
  "$BASE/SAL Music/artists" \
  "$BASE/SAL Music/temp" \
  "$BASE/SAL Music/whisper-cache" \
  "$BASE/SAL Social/DB" \
  "$BASE/SAL Social/data" \
  "$BASE/SAL Social/uploads" \
  "$BASE/SAL Chat/DB" \
  "$BASE/SAL Calendar/data" \
  "$BASE/SAL GitHub/DB" \
  "$BASE/SAL GitHub/repos"

# Non-Root-Container (salvideo & salmusic nutzen UID 10001) Schreibrechte auf ihre SAL DATA-Ordner geben
chown -R 10001:10001 "$BASE/SAL Video" "$BASE/SAL Music" 2>/dev/null || \
  chmod -R a+rwX "$BASE/SAL Video" "$BASE/SAL Music" 2>/dev/null || true

# Einmalige verlustfreie Übernahme bestehender Bilder aus dem alten Docker-Volume agency-uploads
if command -v docker >/dev/null 2>&1; then
  if [ -z "$(ls -A "$BASE/SAL Artist/uploads" 2>/dev/null || true)" ]; then
    for vol in sal-agency_agency-uploads sal-suite_agency-uploads; do
      if docker volume inspect "$vol" >/dev/null 2>&1; then
        echo "[INFO] Übernehme bestehende Artist-Uploads/Bilder aus Volume $vol nach ./SAL DATA/SAL Artist/uploads ..."
        docker run --rm -v "$vol:/src:ro" -v "$BASE/SAL Artist/uploads:/dst" alpine sh -c 'cp -an /src/. /dst/ 2>/dev/null || true'
        break
      fi
    done
  fi
fi

echo "[OK] Zentrale Datenstruktur bereit unter: $BASE"
find "$BASE" -maxdepth 2 -type d | sort
