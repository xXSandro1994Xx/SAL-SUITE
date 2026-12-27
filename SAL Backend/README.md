# SAL Backend – Zentrale Plattform-Administration der SAL Suite

**SAL Backend** ist die ausgelagerte, rein für Administratoren gedachte Verwaltungszentrale für alle Plattformen der **SAL Suite**. Durch die Trennung von `SAL Agency` (Tagesgeschäft/Agentur), `SAL Artist` (Künstler- & Label-Portal) und `SAL Backend` (System- & Plattform-Administration) bleibt jede Oberfläche übersichtlich, schnell und klar nach Rollen getrennt.

## Funktionsumfang

- **Plattform-Steuerung:** Starten, Stoppen, Neustarten, sequenzielles Neu-Bauen (schützt vServer vor PID-Limits), Aktualisieren (`git pull` + Build) sowie Aktivieren/Deaktivieren einzelner Plattformen, wenn ein Modul nicht benötigt wird.
- **Plattformübergreifende Benutzerverwaltung:** Zeigt alle Benutzer aus **SAL Agency**, **SAL Videos**, **SAL Music** und **SAL Social** an – inklusive der Information, **über welche Plattform** sich der Benutzer registriert hat, mit direkter Suche, Status-Änderung (`Aktiv` / `Inaktiv` / `Gesperrt`) und Löschfunktion.
- **SAL Login (SSO) erzwingen:** Globaler Schalter, um auf allen Plattformen die zentrale Anmeldung über SAL SSO zu erzwingen.
- **Branding, Startseiten, SEO & Social-Media-Metadaten:** Zentrale Verwaltung von Seitentiteln, Startseiten-Texten, SEO-Titeln/Beschreibungen, OpenGraph-Metadaten und Logos für alle Plattformen.
- **Plattform-Statistiken:** Live-Übersicht über Nutzer, Kanäle, Videos, Künstler, Releases/Tracks, Fanpages und Container-Status.
- **Lizenz- & Instanzen-Server (optional / nur für den Projekt-Betreiber):** Nur aktiv, wenn `SAL_LICENSE_SERVER_ENABLED=true` gesetzt ist. Zeigt alle aktiven und historischen (auch deinstallierten) Installationen, kostenlose E-Mail-Registrierungen, IP-Sperren und den Sicherheits-Wartungsmodus.

## Konfiguration (Umgebungsvariablen)

| Variable | Beschreibung | Standard |
| :--- | :--- | :--- |
| `SAL_ADMIN_USERNAME` | Administrator-Benutzername | `admin` |
| `SAL_INITIAL_ADMIN_PASSWORD` | Administrator-Passwort (Fallback-Login) | *(aus `.env`)* |
| `SAL_SESSION_SECRET` | Geheimer Schlüssel für signierte Admin-Sessions | *(aus `.env`)* |
| `SAL_SUITE_SSO_SECRET` | Gemeinsames SSO-Secret mit SAL Agency / SAL Social | *(aus `.env`)* |
| `SAL_VIDEO_SSO_SECRET` | Internes API-Secret für SAL Videos | *(aus `.env`)* |
| `SAL_MUSIC_API_KEY` | Interner API-Schlüssel für SAL Music | *(aus `.env`)* |
| `SAL_COMPOSE_DIR` | Pfad zum Docker-Compose-Projektverzeichnis (für Start/Stop/Build/Update) | `/workspace` |
| `SAL_LICENSE_SERVER_ENABLED` | Lizenz-Server-Modul im Menü anzeigen (`true` nur auf dem Hauptserver) | `false` |

## Schnellstart (Standalone oder via Docker Compose)

```bash
docker build -t sal-backend .
docker run -d -p 8090:8000 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v $(pwd)/..:/workspace \
  -e SAL_ADMIN_USERNAME=admin \
  -e SAL_INITIAL_ADMIN_PASSWORD=SicheresAdminPasswort123 \
  sal-backend
```
