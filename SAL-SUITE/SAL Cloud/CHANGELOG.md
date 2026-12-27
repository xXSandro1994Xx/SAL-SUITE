# SAL Cloud – Changelog

## 26. Dezember 2026 – Release-Integration, `/Cloud/`-Alias & SSO

- **Nutzer-Frontend für Dateien & Ordner:** Modernes Web-Interface zum Hochladen, Organisieren, Suchen, Herunterladen und Teilen von Dateien.
- **Pfad- & Subdomain-Unterstützung:** Erreichbar unter `/SALCloud/` und zusätzlich über den Kurzpfad `/Cloud/` (im NetBIOS-/LAN-Modus) sowie `cloud.<domain>` im Subdomain-Modus.
- **SAL SSO & CalDAV/CardDAV-Anbindung:** Authentifizierung über das zentrale SAL SSO-Portal sowie Zugriff auf den internen Kalender-/Adressbuch-Dienst (`sal-calendar`).
- **Startreihenfolge optimiert:** Startet nach dem Haupt-Backend, um eine saubere gemeinsame PostgreSQL-Schema-Initialisierung sicherzustellen.
