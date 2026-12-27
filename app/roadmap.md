# SAL Agency (Backend) & SAL SSO – Roadmap

## Aktueller Stand (v8.8.0 – Dezember 2026)
- [x] Zentrales Admin-, Benutzer-, Gruppen- und Rechte-Backend (FastAPI + PostgreSQL)
- [x] Integriertes SAL SSO-Portal (`/sso`) mit Single Sign-On für alle verknüpften Plattformen
- [x] Erweiterte Plattformverwaltung (Benutzer aktivieren/deaktivieren/sperren/bearbeiten/löschen; Channels, Artist-Profile & Fanpages)
- [x] Künstlerverwaltung inkl. Websites, Link-Listen, Releases, Shop und Plattform-Content
- [x] Persönliche Dienste: Private Cloud, CalDAV-Kalender, CardDAV-Adressbuch, Passwortmanager, Notizen, Lesezeichen, Aufgaben
- [x] Durchgängige mobile Optimierung (Drawer-Navigation für Künstler, Dienste & Chat, responsive Workspaces)
- [x] Integrierter Nginx-Reverse-Proxy mit Pfad-Routing (`/SALCloud/`, `/Cloud/`, `/SALPhotos/`, …) & Subdomain-Unterstützung

## Kurzfristig geplant
- [ ] Benutzer-Neuanlage direkt aus der Plattformverwaltung heraus (plattformübergreifend)
- [ ] Erweiterte Audit-Logs für administrative Benutzer- und Profiländerungen
- [ ] Domain-Alias-Assistent mit automatischer DNS-Prüfung direkt im Bereich *Domain & Adresse*

## Mittelfristig geplant
- [ ] Passkey / WebAuthn Login direkt im SAL SSO-Portal
- [ ] Rollen-Vorlagen für Künstler-Manager und Redakteure
- [ ] Automatische Backup-Zeitpläne mit verschlüsseltem Offsite-Export
