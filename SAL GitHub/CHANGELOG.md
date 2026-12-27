# SAL GitHub – Changelog

## v2.0.0 (2026-12-27)
- Erstveröffentlichung von **SAL GitHub** als eigenständiger Docker-Service (`git.<domain>` / `/GIT/`)
- PostgreSQL-Datenbank (`SAL DATA/SAL GitHub/DB`) & Repository-Speicher (`SAL DATA/SAL GitHub/repos`)
- Echter Git Smart-HTTP-Endpunkt (`git clone`, `git pull`, `git push`) mit Token-/Passwort-Auth
- Integrierte **GitHub.com-Spiegelung** (Auto-Push-Mirror nach jedem Push + manueller Push/Pull-Mirror)
- Code- & Dateibrowser, Commit-Verlauf, Issues, eigene Benutzer-/Admin-Oberfläche (`/admin`)
- Vollständige **SAL SSO**-Integration & Verwaltung über **SAL Backend**
