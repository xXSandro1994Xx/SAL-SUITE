# SAL Suite – Roadmap

Übersicht über erreichte Meilensteine und geplante Weiterentwicklungen der gesamten **SAL Suite**. Einzelne Plattform-Roadmaps liegen in den jeweiligen Modul-Ordnern und können zentral im **SAL Backend → Roadmap & Changelog** gepflegt werden.

---

## Erledigt (v2.0.0)
- [x] Eigenständige Docker-Services für **SAL Backend** (`backend.<domain>`) und **SAL Artist** (`artist.<domain>`) inkl. SAL SSO & Profil-Wechsler
- [x] Vollständige Auslagerung aller Künstler- & Website-Module aus SAL Agency in **SAL Artist** (direkte PostgreSQL-Anbindung)
- [x] Zentrale Daten- & Datenbank-Struktur unter `./SAL DATA/<Anwendungsname>/` (inkl. `/DB`)
- [x] Zentrale `VERSION`-Datei (`2.0.0`) mit Footer-Anzeige auf allen Plattformen und Integritätsprüfung
- [x] recordJet-Style Streaming-Statistiken in **SAL Artist** (SAL Music, SAL Videos & SAL Social, Tag/Monat/Jahr/Von–Bis, CSV-Export)
- [x] Plattformübergreifende Benutzerverwaltung inkl. Erstellen, Bearbeiten, Live-Suche und Multi-Plattform-Account-Verknüpfung
- [x] Zentrale Verknüpfungs-Verwaltung (Inhaber, Channel-Admins, Artist, Channel, Label, Fanpage) mit Live-Such-Dropdowns
- [x] Zentrale Roadmap- & Changelog-Verwaltung per Tabs in **SAL Backend**
- [x] Direkte Docker Engine Unix-Socket-Anbindung für die Plattform-Steuerung
- [x] Instanz-Föderation für Chat (`name@adresse`), Video-Channels & Musik-Kataloge ohne Weiterleitung
- [x] Modernes Cover-Grid & AJAX-Popup-Bearbeitung im **SAL Music Artist Studio**
- [x] Eingebetteter **SAL Chat** am rechten Rand in SAL Backend und SAL Artist

---

## Nächste Schritte (v2.1.0+)
- [ ] **SAL Cloud** weiter ausbauen (Datei-Vorschauen, Ordner-Synchronisation, feingranulare Freigaben & Papierkorb)
- [ ] **SAL Music** Performance- & Streaming-Optimierungen (HLS/Opus-Adaption, erweiterte Play-Historie pro Tag für Live-Statistiken)
- [ ] **Föderation v2**: Instanzübergreifende Kommentare, Likes & Abonnements für föderierte Video-Channels und Musik-Artists
- [ ] **Vollständiger Rückbau von SAL Agency**: Verbleibende Legacy-Ansichten vollständig in SAL Backend & SAL Artist überführen
- [ ] **Native Clients (Android & Windows)**: Stabile Beta-Releases für SAL Video, SAL Music, SAL Chat, SAL Cloud und SAL Remote
- [ ] **Automatische Backups**: Zeitgesteuerte, verschlüsselte Sicherung von `./SAL DATA/` direkt im SAL Backend konfigurierbar
