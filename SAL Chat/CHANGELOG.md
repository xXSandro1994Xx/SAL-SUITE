# SAL Chat – Changelog

## 26. Dezember 2026 – Release-Vorbereitung & Docker-Integration

- **Eigenständiger PostgreSQL-17-Betrieb:** Saubere Trennung in eigenem `sal-chat-db`-Container mit automatischer Schema-Initialisierung (`schema.sql`).
- **Echtzeit-Messaging & Medien:** Python/FastAPI-Backend mit WebSockets, Direktnachrichten, Gruppen-Chats, Datei-/Medienversand und Einladungscode-Registrierung (`CHAT_INVITE`).
- **Reverse-Proxy & Pfad-Routing:** Bereitstellung unter `/SALChat/` (NetBIOS/LAN) bzw. `chat.<domain>` (Subdomain-Modus) inklusive WebSocket-Upgrade-Weiterleitung.
- **Bereinigung:** Alle lokalen Testdaten, Keystores und personenbezogenen Konfigurationen entfernt.
