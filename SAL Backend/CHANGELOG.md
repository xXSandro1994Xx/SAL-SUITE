# Changelog – SAL Backend

Alle wesentlichen Änderungen am eigenständigen Administrationsmodul **SAL Backend**.

## [1.0.0] – Erstveröffentlichung (Auslagerung aus SAL Agency)

### Hinzugefügt
- Eigenständige FastAPI-Anwendung speziell für Plattform-Administratoren der gesamten SAL Suite.
- **Plattform-Steuerung:** Starten, Stoppen, Neustarten, sequenzielles Neu-Bauen (`docker compose build <service>`), Update-Ausführung und Aktivieren/Deaktivieren nicht benötigter Plattformen.
- **Zentrale Benutzerübersicht:** Aggregiert Benutzer aus SAL Agency, SAL Videos, SAL Music und SAL Social inklusive Kennzeichnung **„Registriert über“**, Such-/Filterfunktion sowie Status- und Löschaktionen.
- **SAL Login (SSO) erzwingen:** Globale und plattformbezogene SSO-Richtlinie (`/sso` & API `/internal/backend/policy`).
- **Zentrales Branding & SEO:** Verwaltung von Seitentiteln, Startseiten-Inhalten, SEO-Metadaten, Social-Media-Metadaten (OpenGraph) und Logo-Uploads für alle Plattformen (`/branding-seo` & API `/internal/backend/branding`).
- **Statistik-Dashboard:** Live-Kennzahlen über alle angebundenen Plattformen.
- **Optionales Lizenz-Server-Modul:** Nur aktiv bei `SAL_LICENSE_SERVER_ENABLED=true` zur Auswertung aller (auch historischen/deinstallierten) Instanzen, kostenlosen E-Mail-Registrierungen und Sicherheits-Wartungsregeln.
- Einheitliches modernes, mobil-optimiertes SAL-Suite-Design.
