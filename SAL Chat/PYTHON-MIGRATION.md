# Python-Migration – Phase 1 (Vorschau)
Bestehende Dateien und Datenbank sichern. Patch in den vorhandenen Projektordner kopieren. Der PHP-Dienst bleibt unverändert aktiv. Python liest dieselbe PostgreSQL-Datenbank, ohne Daten zu ändern.

Start: `docker compose --profile python-preview up -d --build sal-chat-python`

Test: `curl http://127.0.0.1:8787/health` (nach erfolgreicher bisheriger PHP-Migration).

API: GET /v1/me, /v1/spaces, /v1/history/{peer}. Authentifizierung über bestehendes sal_chat-Session-Cookie. Nur für lokale Tests; noch nicht öffentlich freigeben. Kein OAuth, keine E2EE, keine Schreiboperationen, keine Bridges. Vorhandene Nachrichten sind weiterhin im bisherigen Format gespeichert. Keine Änderung der Clients. Rückbau: docker compose --profile python-preview stop sal-chat-python. Keine Volumes löschen.
