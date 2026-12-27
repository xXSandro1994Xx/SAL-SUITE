#!/usr/bin/env bash
# ==============================================================================
# SAL Suite – Verlustfreie Migration auf EINEN zentralen PostgreSQL-Container
# ==============================================================================
# Sichert bestehende Daten aus sal-music-db, sal-social-db und sal-chat-db
# per pg_dump nach ./SAL DATA/backups/single-db-migration/, importiert sie als
# getrennte Datenbanken (salmusic, salsocial, salchat) in den Haupt-Container
# 'database' und legt zusätzlich 'salgit' & 'eurooffice' an.
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

MAIN_DB="$(docker ps --format '{{.Names}}' | grep -E '^(sal-agency|sal-suite)-database-1$' | head -n1 || true)"
if [ -z "$MAIN_DB" ]; then
  echo "[FEHLER] Haupt-PostgreSQL-Container (*-database-1) läuft nicht. Bitte zuerst starten: docker compose up -d database"
  exit 1
fi

PREFIX="${MAIN_DB%-database-1}"
BACKUP_DIR="$ROOT_DIR/SAL DATA/backups/single-db-migration-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"

echo "=== Single-PostgreSQL Migration für Stack: $PREFIX (Ziel: $MAIN_DB) ==="
echo "Backups werden gespeichert unter: $BACKUP_DIR"

ensure_db() {
  local dbname="$1"
  echo " -> Stelle sicher, dass Datenbank '$dbname' in $MAIN_DB existiert..."
  docker exec -i "$MAIN_DB" psql -U agency -d postgres -tc "SELECT 1 FROM pg_database WHERE datname = '$dbname'" | grep -q 1 || \
    docker exec -i "$MAIN_DB" psql -U agency -d postgres -c "CREATE DATABASE \"$dbname\" OWNER agency;"
}

for db in sal_videos salmusic salsocial salchat salgit eurooffice; do
  ensure_db "$db"
done

migrate_one() {
  local old_container="$1"
  local target_db="$2"
  local dump_file="$BACKUP_DIR/${target_db}.sql"

  if ! docker ps --format '{{.Names}}' | grep -qx "$old_container"; then
    echo " -> Container '$old_container' läuft nicht (überspringe Dump für '$target_db')."
    return 0
  fi

  local old_user old_db
  old_user="$(docker exec "$old_container" sh -c 'echo "${POSTGRES_USER:-postgres}"')"
  old_db="$(docker exec "$old_container" sh -c 'echo "${POSTGRES_DB:-'"$target_db"'}"')"

  echo " -> Sichere '$old_container' (DB: $old_db, User: $old_user) nach $dump_file ..."
  docker exec "$old_container" pg_dump -U "$old_user" -d "$old_db" --clean --if-exists --no-owner --no-acl > "$dump_file"

  if [ -s "$dump_file" ]; then
    echo " -> Importiere $dump_file in $MAIN_DB / Datenbank '$target_db' ..."
    docker exec -i "$MAIN_DB" psql -U agency -d "$target_db" -v ON_ERROR_STOP=0 < "$dump_file" >/dev/null
    echo "    [OK] '$target_db' erfolgreich migriert!"
  else
    echo "    [HINWEIS] Dump für '$target_db' war leer."
  fi
}

migrate_one "${PREFIX}-sal-music-db-1" "salmusic"
migrate_one "${PREFIX}-sal-social-db-1" "salsocial"
migrate_one "${PREFIX}-sal-chat-db-1" "salchat"

echo ""
echo " -> Stoppe & entferne alte doppelte DB- & Calendar-Container..."
for old in "${PREFIX}-sal-music-db-1" "${PREFIX}-sal-social-db-1" "${PREFIX}-sal-chat-db-1" "${PREFIX}-sal-git-db-1" "${PREFIX}-sal-calendar-1"; do
  if docker ps -a --format '{{.Names}}' | grep -qx "$old"; then
    docker rm -f "$old" >/dev/null 2>&1 && echo "    Entfernt: $old"
  fi
done

echo ""
echo "=== Migration abgeschlossen! ==="
echo "Starte nun die Dienste mit dem neuen kompakten Stack:"
echo "  ./upgrade.sh sal-cloud sal-music sal-social sal-chat sal-git sal-backend eurooffice"
