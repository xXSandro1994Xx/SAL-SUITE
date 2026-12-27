# SAL Music – Changelog

## 26. Dezember 2026 – Benutzer-Status, Artist-Admin-API & SSO-Auto-Login

- **Benutzer-Status & Kontosperre:** Neues `status`-Feld (`active`, `inactive`, `blocked`) inkl. automatischer Datenbank-Migration sowie Login- und Session-Prüfung (deaktivierte/gesperrte Konten werden zuverlässig abgewiesen).
- **Erweiterte Admin- & Artist-API:** `/api/agency/v1/admin/overview` liefert neben vollständigen Benutzerdaten (inkl. E-Mail & Status) nun auch alle Artist-Profile mit Album- und Track-Zählern. Neue Endpunkte für Benutzer-Bearbeitung, Status-Umschaltung & Löschung (`PUT`/`DELETE /api/agency/v1/admin/users/{id}`) sowie vollständige Artist-Profil-Verwaltung (`PUT`/`DELETE /api/agency/v1/admin/artists/{id}`).
- **Nahtloser SSO-Login:** Administratoren werden beim ersten SSO-Login automatisch mit dem passenden lokalen Admin-Konto verknüpft; ohne hinterlegte Rechtstexte blockiert `/sso/consent` den automatischen Login nicht mehr.
- **PostgreSQL-Treiber:** Compose-Konfiguration sauber auf `postgresql+psycopg://` (psycopg v3) ausgerichtet.

## 6. Dezember 2026 – Offline-Musik, Gemeinsame Pakete, Profilwechsel & App v1.3

- **Offline-Musik & Cache-Bibliothek:** Neue Offline-Musik- & Download-Ansicht (`/downloads`, `offline-music.js`) zum Speichern von Titeln im lokalen Browser-Cache (PC) bzw. App-Speicher (Android) für Premium-, VIP- und Community-Partner-Mitglieder inklusive integriertem Offline-Audioplayer sowie direkter Datei-Downloads für vom Künstler freigegebene Titel.
- **Gemeinsame Mitgliedschaften & Pakete:** Synchronisierte Mitgliedschafts- und Paket-Übersicht (`/memberships`, `modules/memberships.py`) mit den plattformübergreifenden Stufen *Kostenlos*, *Premium*, *VIP* und *Community Partner*.
- **Gemeinsamer Profilwechsel:** Der plattformübergreifende Profil-Switcher (`profile-switch.js`) kennzeichnet persönliche Profil-Kanäle direkt als **👤 Profil** neben Artist-, Label-, Channel- und Fanpage-Identitäten.
- **SAL Musik Android-App v1.3:** Aktualisierte Android-APK (`SAL-Musik.apk`) mit Gastmodus, Registrierung, direktem Konto-Login, SAL Login (SSO) und vergrößertem Aktiv-Indikator in der unteren Navigationsleiste.

## 5. Dezember 2026 – Modul- & Plugin-Manager, Downloads, Playlisten & CP-Bedienung

- **Modul- & Plugin-Manager:** Neuer Modul- und Plugin-Manager mit Routen-Guard (`module_manager.py`) im Admin CP zum gezielten Aktivieren und Deaktivieren von Plattform-Modulen.
- **Downloads- & Playlist-Module:** Eigenständige Module für persönliche Track-Downloads (`modules/downloads.py`) und Playlisten (`modules/playlists.py`).
- **Control-Panel & Admin-Bedienung:** Verbesserte CP-Tab-Navigation (`cp-tabs.js`), asynchrones AJAX-Speichern im Admin CP (`admin-ajax.js`) sowie Design- und Layout-Optimierungen (`style.css`).

## 4.–5. Dezember 2026 – Künstler und Label-Releases

- Künstlerprofile unterstützen eigene `@`-Adressen und kompaktere Verknüpfungen zu Video-Channels und Fanpages.
- Label-Kollaborationsalben mit beteiligten Künstlern und Track-Zuordnungen sowie Erstellen und Hochladen im Labelbereich ergänzt.
- Artist-Liste in der Administration und die plattformübergreifende Verknüpfung von Labels erweitert.

## Player und Navigation

- Der Player bietet gespeicherte positive und negative Titelbewertungen sowie ein Menü für Warteschlange, Teilen und Playlists. Positive Bewertungen entsprechen den Favoriten.
- Die Desktop-Seitenleiste lässt sich schmal oder erweitert anzeigen; auf kleinen Bildschirmen wird sie über das Menü geöffnet.
- Kommentare sind direkt im Player und bei Titeln erreichbar; Titelkacheln zeigen Likes und Kommentare.

## Titelaktionen und Live-Suche

- Titel lassen sich abspielen, zur Warteschlange hinzufügen oder als Nächstes einreihen, ohne die laufende Wiedergabe zu unterbrechen. Eine leere Warteschlange startet erst beim Abspielen.
- Das Titelmenü fügt freigegebene Titel ohne Seitenwechsel zu eigenen Playlisten hinzu oder erstellt dafür eine neue Playlist. Für Playlisten ist eine Anmeldung erforderlich.
- Die obere Suche zeigt während der Eingabe Künstler, Titel und eigenständige SAL-Video-Channels mit Bildern. Freigabepflichtige Titel bleiben ausgeblendet.

## Gemeinsamer Profilwechsel

- Artist, Video-Channel und ausdrücklich zugeordnete Social-Fanpage erscheinen gemeinsam im Profilmenü. Die Buttons öffnen die jeweilige Plattform; verknüpfte Identitäten werden mitgewechselt.
- Der Wechsel verwendet die endgültige Music-Adresse und eine JSON-Antwort statt eines POSTs über die alte Weiterleitung.

## SAL-Social-Profil

- Eine geschützte Suite-Schnittstelle liefert SAL Social zugeordnete Künstlerprofile und veröffentlichte Releases.

## Künstlerseite: Musikvideos

- Der Bereich „Neuerscheinung“ entfällt. „Musikvideos“ zeigt nur mit veröffentlichten Titeln verknüpfte Videos als kleine Vorschaubilder und startet sie im Videomodus.

## Mehrere Künstlerprofile

- Ein Benutzerkonto kann mehrere Künstlerprofile verwalten und im Profilmenü zwischen ihnen wechseln. Die Benutzer- und Künstlerverwaltung erlaubt einzelne Zuordnungen; bestehende Verknüpfungen bleiben erhalten.
- Die Labelübersicht von SAL Videos kann die in SAL Music hinterlegten Label-Profilbilder anzeigen.

## Labelkanal bearbeiten

- Labelverwalter können im Label-CP unter „Kanalprofil“ Profilbild, Titelbild und den „Über uns“-Text für den öffentlichen Music-Labelkanal bearbeiten. Bilder können ersetzt oder entfernt werden.
- Der Text verwendet die vorhandene Labelbeschreibung. Die Bilder gelten für SAL Music; ein zugeordneter SAL-Videos-Kanal behält seine eigenen Bilder.

## Benutzerverwaltung und Gastwiedergabe

- Die Benutzerverwaltung bietet Kontenerstellung, Passwort- und Rollenänderung, Mitgliedschaft sowie Zuordnungen zu Künstlerprofilen und mehreren Labels. Das eigene Administratorkonto kann dort nicht gelöscht oder herabgestuft werden.
- Beim Löschen eines Kontos bleiben Künstler, Labels und Veröffentlichungen erhalten; persönliche Daten wie Playlists und Kommentare sowie die Suite-Verknüpfung werden entfernt.
- Künstler können in der Profilübersicht einem Label zugeordnet werden. Eine öffentliche Labelübersicht und die Labelverwaltung bieten eine Suche.
- Gäste können freigegebene Titel und Musikvideos ohne Anmeldung abspielen. Persönliche Funktionen wie Favoriten, Playlists und Kommentare bleiben anmeldepflichtig.

## Labelkanäle und Kanalwechsel

- Die Label-Verwaltung bietet eine Tabelle zum Erstellen, Bearbeiten und Löschen von Labels sowie zur Zuordnung mehrerer Verwalter, Künstler und eines Video-Channels. Beim Löschen bleiben Künstler und Veröffentlichungen erhalten.
- Jedes Label hat eine öffentliche Music-Seite mit dem Reiter „Unsere Künstler“. Artist-Profile verlinken auf die jeweilige Labelseite.
- Im Profilmenü können angemeldete Nutzer zwischen ihren SAL-Videos-Kanälen mit Profilbild wechseln. Dafür ist eine separate Anmeldung bei SAL Videos erforderlich.

## Artist- und Label-Verwaltung

- Die Künstlerverwaltung zeigt pro Profil eine Tabellenzeile für verwaltendes Konto und SAL-Videos-Channel. Beide Zuordnungen werden jeweils separat gespeichert.
- In der Label-Verwaltung kann ein SAL-Videos-Channel zugeordnet werden. Bei zugeordneten Artists erscheint das Label mit einem Link zur jeweiligen Plattform.
- Verknüpfte Music-/Video-Profile verwenden die Bilder aus dem Music-Profil; vorhandene Video-Bilder dienen bei fehlenden Music-Bildern als Rückfall.

## Wiedergabe in SAL Videos

- Für Video freigegebene, veröffentlichte Titel können ihre Musikvideos ohne zusätzliche Music-Anmeldung in SAL Videos wiedergeben. Verknüpfte Video-Kanäle und die öffentliche Sichtbarkeit werden weiterhin geprüft.

## Music- und Video-Verknüpfung

- Öffentliche Videos des verknüpften Video-Channels können mit Music-Titeln verbunden und im Player wiedergegeben werden.
- Das Admin CP ermöglicht zusätzliche Video-Aufrufe, Likes und Kanal-Abos, getrennt von tatsächlichen Ereignissen.

## Mobile Bedienung

- Der Player zeigt auf kleinen Bildschirmen eine kompakte Leiste. Über das Cover öffnet sich die Vollansicht mit weiteren Bedienelementen.

## Neueste ?nderungen ? 24.11.2026

- Agency-Backend zeigt Music-Konten in einer durchsuchbaren Tabelle; Rolle, Mitgliedschaft und Passwort k?nnen ?ber die interne Schnittstelle bearbeitet werden.
- Das Music-Benutzermodell besitzt weiterhin keine eigene Gruppenverwaltung.

## Aktuelle Änderungen – 24.11.2026

- Startseite mit horizontalen Reihen für Favoriten, beliebte und neue Titel sowie einer Schnellauswahl gestaltet.
- Adminnavigation und Benutzersuche an die anderen Portale angeglichen.
- Music-Dienste in den gemeinsamen Compose-Stack eingebunden und vorhandene Music-Volumes als extern konfiguriert.
- Interne API-Konfiguration für die Verbindung zur Suite ergänzt; Suite-Chatfenster mit Plattformhinweis vorbereitet.

## 24.11.2026

- Suite-Anmeldung und Profilmenü ergänzt.
- Dialog für den Upload von Singles, EPs und Alben mit Drag-and-drop aufgebaut.
- Moderationsansicht zum Anhören, Freigeben und Ablehnen von Künstler-Uploads ergänzt.
- Kommentare für Titel, Alben und EPs ergänzt.
- Eingebettete Coverbilder aus Audiodateien und eigene Cover werden unterstützt.
- Labeldaten können über verknüpfte Suite-Konten in SAL Videos bearbeitet werden.
# Anmeldung

- Bei der Suite-Anmeldung erhalten Suite-Administratoren und das Suite-Konto `sandro` Administratorrechte im verknüpften Music-Konto.

- Der gemeinsame Docker-Stack übergibt einen gemeinsamen Schlüssel für die Anmeldung mit einem SAL-Suite-Konto.
- Nach einer gegebenenfalls erforderlichen Suite-Anmeldung wird der Music-Anmeldevorgang fortgesetzt.
