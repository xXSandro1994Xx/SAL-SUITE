#!/usr/bin/env bash
set -e

echo "====================================================="
echo " 💜 Setup für dating.example.local (Version 7.1.3)        "
echo "====================================================="
echo ""
echo "Welche Datenbank möchtest du verwenden?"
echo "  1) SQLite (Standard, einzelne Datei in ./data/dating.db)"
echo "  2) PostgreSQL (Eigener Datenbank-Container, automatische Passwort-Generierung)"
echo ""
read -p "Deine Auswahl [1/2]: " DB_CHOICE

SECRET_KEY=$(openssl rand -hex 24)
ADMIN_PASS=$(openssl rand -base64 12 | tr -d '/+=')

mkdir -p data static/uploads

if [ "$DB_CHOICE" == "2" ]; then
    echo "⚙️  Generiere PostgreSQL-Zugangsdaten und compose.yaml..."
    PG_USER="sal_dating_user"
    PG_PASS=$(openssl rand -hex 16)
    PG_DB="sal_dating_db"

    cat > .env <<EOF
SECRET_KEY=${SECRET_KEY}
ADMIN_INITIAL_PASS=${ADMIN_PASS}
DATABASE_URL=postgresql://${PG_USER}:${PG_PASS}@db:5432/${PG_DB}
POSTGRES_USER=${PG_USER}
POSTGRES_PASSWORD=${PG_PASS}
POSTGRES_DB=${PG_DB}
EOF

    cat > compose.yaml <<EOF
services:
  db:
    image: postgres:16-alpine
    container_name: dating-postgres
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data/postgres:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${PG_USER} -d ${PG_DB}"]
      interval: 5s
      timeout: 5s
      retries: 5

  dating-portal:
    build: .
    container_name: dating-s-sal
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
    ports:
      - "127.0.0.1:5055:5000"
    env_file: .env
    volumes:
      - ./data:/app/data
      - ./static/uploads:/app/static/uploads

  rtmp-server:
    image: bluenviron/mediamtx:1.21.3
    container_name: dating-obs-rtmp
    restart: unless-stopped
    command: ["/mediamtx.yml"]
    ports:
      - "1935:1935"
      - "8888:8888"
      - "8889:8889"
      - "8189:8189/udp"
    volumes:
      - ./mediamtx.yml:/mediamtx.yml:ro
EOF
    echo "✅ PostgreSQL-Konfiguration wurde erstellt!"
else
    echo "⚙️  Konfiguriere SQLite und erstelle compose.yaml..."
    cat > .env <<EOF
SECRET_KEY=${SECRET_KEY}
ADMIN_INITIAL_PASS=${ADMIN_PASS}
DATABASE_URL=sqlite:////app/data/dating.db
EOF

    cat > compose.yaml <<EOF
services:
  dating-portal:
    build: .
    container_name: dating-s-sal
    restart: unless-stopped
    ports:
      - "127.0.0.1:5055:5000"
    env_file: .env
    volumes:
      - ./data:/app/data
      - ./static/uploads:/app/static/uploads

  rtmp-server:
    image: bluenviron/mediamtx:1.21.3
    container_name: dating-obs-rtmp
    restart: unless-stopped
    command: ["/mediamtx.yml"]
    ports:
      - "1935:1935"
      - "8888:8888"
      - "8889:8889"
      - "8189:8189/udp"
    volumes:
      - ./mediamtx.yml:/mediamtx.yml:ro
EOF
    echo "✅ SQLite-Konfiguration wurde erstellt!"
fi

echo ""
echo "🚀 Baue und starte Docker-Container..."
docker compose up -d --build

echo ""
echo "====================================================="
echo " 🎉 Fertig! dating.example.local v7.1.3 läuft auf Port 5055 "
echo "====================================================="
echo " Dein Admin-Login:"
echo "   Benutzername: admin"
echo "   Passwort:     ${ADMIN_PASS}"
echo " (Zugangsdaten liegen auch in der Datei .env)"
echo "====================================================="
