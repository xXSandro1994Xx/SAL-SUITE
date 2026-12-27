# SAL Suite – Changelog

Alle wesentlichen Änderungen der gesamten **SAL Suite** auf einen Blick. Plattform-spezifische Changelogs liegen zusätzlich in den jeweiligen Anwendungsordnern und lassen sich zentral über **SAL Backend → Roadmap & Changelog** bearbeiten.

---

## v2.0.0 (2026-12-27)

### Neue eigenständige Plattformen & Architektur
- **SAL Artist (`artist.<domain>` / `/Artist/` / `/SALArtist/`)**: Vollständig eigenständiges Künstler- & Label-Portal mit direkter PostgreSQL-Anbindung (`artist_engine.py`) und allen ausgelagerten Artist-Modulen (`SAL Artist/modules/`):
  - Künstler-Websites inkl. eigener Domains (`empathicleon.de` ohne `/@slug`), Backup-Adresse (`artist.<domain>/@slug`), Linklisten (`/@link_slug`), Header-Banner, News & Blog Pro, Fotos/Galerie, Kummerkasten, Forum, Mail-Server, Modul-Umschalter und Künstler-Shop (Spreadconnect, Shirtee, PayPal, Bestellungen & Rechnungen).
  - Vollständige Musik- & Release-Verwaltung (Cover-Grid, `Tracks öffnen →`, recordJet Preflight-Check, ZIP-Export, 2-Spalten-Bearbeitungs-Popup ohne Scroll-Sprung) und Video-Verwaltung.
  - **recordJet-Style Streaming-Statistiken (`/stats`)** über SAL Music, SAL Videos (inkl. verknüpfter Musikvideos) und SAL Social – filterbar nach Artist, Song/Album/EP, Tag/Monat/Jahr/Von–Bis inkl. CSV-Export.
  - Eingebetteter **SAL Chat** als aufklappbarer Reiter am rechten Bildschirmrand.
- **SAL Backend (`backend.<domain>` / `/SALBackend/`)**: Eigenständige Admin-Zentrale:
  - **Plattform-Steuerung**: Direkte Docker Engine Unix-Socket-API (`/var/run/docker.sock`) für zuverlässigen Live-Status sowie Start, Stop, Neustart, Neu bauen & Deaktivieren einzelner Plattformen.
  - **Plattformübergreifende Benutzerverwaltung (`/users`)**: Live-Suche beim Tippen, Benutzer erstellen & bearbeiten, sowie **Account-Verknüpfung** mehrerer Plattform-Konten zu einem gemeinsamen Eintrag (höhere Rolle gewinnt, alle Plattform-Badges nebeneinander).
  - **Zentrale Verknüpfungen (`/links`)**: Inhaber/Owner, Channel-Admins, SAL Music Artists, SAL Videos Channels, Labels und SAL Social Fanpages zentral suchen (Live-Dropdowns), anzeigen, filtern und bearbeiten.
  - **Zentrale Roadmap- & Changelog-Verwaltung (`/docs-manager`)** mit Tabs für die gesamte Suite und jede einzelne Plattform.
  - **Föderation & Nachrichten-Banner**, Wartungsmodus, Lizenz- & Update-Status sowie opt-in Remote-Support & Support-Chat.
  - Eingebetteter **SAL Chat** am rechten Rand.

### Zentrale Infrastruktur & Plattform-Verbesserungen
- **Zentrale `SAL DATA/<Anwendungsname>/`-Struktur**: Alle Uploads, Medien und Datenbanken (`SAL DATA/<Anwendung>/DB`) sind sauber vom Programmcode getrennt (`init-sal-data.sh`).
- **Zentrale `VERSION`-Datei (`2.0.0`)**: Schreibgeschützt gemountet (`/app/VERSION:ro`), einheitlich im Footer aller Plattformen angezeigt (inkl. SHA-256 Code-Fingerprint & Git-Commit-Prüfung).
- **SAL Music Artist Studio**: Modernes Album-/EP-/Single-Cover-Grid mit Live-Filter, ausklappbarer Trackliste und großen AJAX-Popup-Bearbeitungsfenstern.
- **Instanz-Föderation**: Partner-Channels aus föderierten SAL-Videos-Instanzen erscheinen direkt in Suche & Kanalübersicht und laufen lokal im Player ohne Weiterleitung.
- **SEO-Footer („Mehr aus dem SAL Universum“)**: Standardmäßig auf allen Plattformen deaktiviert, jederzeit in den SEO-Einstellungen aktivierbar.
- **Datenbank-Stabilität**: PostgreSQL `max_connections=300`, Connection-Pooling und API-Caching gegen `500`-Fehler bei hoher Last.

---

## v1.0.0 (Initial Open-Source Self-Hosted Release)
- Erstes vollständiges Docker-Compose-Release der SAL Suite (SAL Agency, SAL SSO, SAL Videos, SAL Music, SAL Chat, SAL Cloud, SAL Pictures, SAL Social, SAL RDP) mit interaktivem `setup.sh`, `sal-suite.sh`, `update.sh`, `uninstall.sh` und Multi-Instanz-Unterstützung.
