# Dating-Portal V7.1.3

Eine deutschsprachige Community- und Kennenlernplattform der SAL Unternehmensgruppe. Im Mittelpunkt stehen persönliche Profile, gemeinsame Interessen und Austausch statt einer Swipe-Mechanik.

## Funktionen

- Registrierung, Anmeldung, Profile und Suche nach Ort und Interessen.
- Community-Ticker mit Beiträgen, Medien, Reaktionen und Kommentaren.
- Freundschaftsanfragen, Folgen und Abonnieren, Direkt- und Gruppenchat sowie Benachrichtigungen.
- Nachrichtenmenü mit Anzeige ungelesener Direktnachrichten und direktem Einstieg in den Chat.
- Foto- und Videoalben, persönliche Seiten, Künstlerprofile und Musik-Uploads.
- Admins können unter **Fanpages & SAL Music** eine vorhandene Fanpage mit einem Künstler aus dem Music-Katalog verbinden oder die Admin-Verknüpfung entfernen. Auf dem Titelbild erscheinen Links zum Künstler und zu dessen zugeordnetem, erreichbarem Video-Kanal. Die Auswahl der Seiteninhaber bleibt gespeichert und gilt nach dem Entfernen wieder. Die Verbindung benötigt die konfigurierten internen Music-/Video-APIs; bei Ausfall werden keine ungeprüften Links angezeigt. Für administrativ verknüpfte Künstler zeigt der Musik-Reiter die für Video freigegebenen öffentlichen Veröffentlichungen.
- Der gemeinsame Profilwechsel erhält für eigene Fanpages die Admin-Verknüpfung einschließlich des im Music-Katalog hinterlegten Video-Kanals. Ist dieser Katalog nicht erreichbar oder eine Zuordnung nicht mehr gültig, bleiben die Fanpages auswählbar: Die API liefert eine Warnung, die bekannte Music-ID und keine ungeprüfte Video-ID, statt auf eine abweichende Inhaber-Auswahl zurückzufallen. Der Wechsel der anderen Plattformprofile erfordert weiterhin deren eigene Berechtigungen.
- Forum, Community-Gruppen, Moderation und Administrationsbereich.
- Live-Bereich mit integriertem MediaMTX: Browser-Übertragung per WHIP/WebRTC, OBS per RTMP oder WHIP, Zuschauervideo und Chat.
- Verbundenes Browser-Cockpit für Kamera, Mikrofon und Bildschirmfreigabe mit Stummschaltung; die separate lokale Studio-Vorschau überträgt weiterhin nicht.
- Mobile Chat-Ansicht und PWA-Grundlagen; bisherige Matrix-Benachrichtigungsschnittstelle und optionales SSO.
- Roadmap und Changelog im Footer; Nutzer können im Profilmenü zwischen heller Community- und dunkler Dating-Darstellung wechseln. Die Auswahl wird lokal im Browser gespeichert.

## Projektstruktur

| Datei / Ordner                               | Zweck                                                                           |
|----------------------------------------------|---------------------------------------------------------------------------------|
| `app.py`                                     | Flask-Anwendung, Datenmodelle, Kernfunktionen und Seitenlayout                  |
| `v5_features.py`                             | Seiten, Musik, Forum, Gruppen und Live-Bereich                                  |
| `v5_1_mobile_live.py`                        | Live-Cockpit, Live-Chat und mobile Endpunkte                                    |
| `v5_2_pro_live.py`                           | Unvollständige Pro-Live-Erweiterung; wird beim normalen Start nicht geladen     |
| `compose.yaml`, `Dockerfile`, `mediamtx.yml` | Container- und Streamingkonfiguration für Webanwendung, PostgreSQL und MediaMTX |
| `data\`                                      | Persistente Datenbankdaten                                                      |
| `static\uploads\`                            | Hochgeladene Medien                                                             |
| `tests\`                                     | Automatisierte Tests für Nachrichten und Live-Anzeige                           |
| `.env`                                       | Lokale Konfiguration und Zugangsdaten; vertraulich behandeln                    |

## Start mit Docker Compose

Voraussetzungen sind Docker und Docker Compose. Die vorhandene PostgreSQL-Compose erwartet eine passende `.env` mit `SECRET_KEY`, `ADMIN_INITIAL_PASS`, `DATABASE_URL`, `POSTGRES_USER`, `POSTGRES_PASSWORD` und `POSTGRES_DB`. Der PostgreSQL-Healthcheck ist aktuell auf Benutzer `sal_dating_user` und Datenbank `sal_dating_db` eingestellt. Verwende sichere, neu erzeugte Zugangsdaten und halte sie geheim. Bei SQLite werden nur `SECRET_KEY`, `ADMIN_INITIAL_PASS` und `DATABASE_URL` benötigt.

Im Projektordner:

```powershell
docker compose up -d --build
docker compose ps
docker compose logs --tail 100 dating-portal
```

Die Anwendung ist lokal unter `http://127.0.0.1:5055` erreichbar. Der Webport ist nur an localhost gebunden. Der MediaMTX-Dienst nutzt RTMP `1935/TCP`, WebRTC/WHIP `8889/TCP` und `8189/UDP`; HLS ist unter `8888/TCP` verfügbar. Nach dem Login als Admin unter `/live` die MediaMTX-Basisadresse setzen, wenn sie nicht unter demselben Host erreichbar ist.

Für öffentlichen HTTPS-Betrieb braucht die Anwendung einen Reverse-Proxy. MediaMTX-WebRTC muss ebenfalls über HTTPS erreichbar sein; zusätzlich müssen `8189/UDP` und die öffentliche IP bzw. der Hostname in `mediamtx.yml` unter `webrtcAdditionalHosts` für ICE erreichbar sein. OBS-RTMP nutzt unverschlüsseltes `1935/TCP`; dafür den Port nicht ungeschützt öffentlich freigeben, sondern nur in einem vertrauenswürdigen Netz/VPN oder mit zusätzlicher TLS-Absicherung nutzen. Öffne nur tatsächlich benötigte Ports in der Firewall. Teste Kamera/Mikrofon nur über HTTPS oder `localhost`. OBS-Zugangsdaten werden im Sender-Cockpit angezeigt; der RTMP-Stream-Key enthält bereits Benutzername und Passwort. Für restriktive NATs kann zusätzlich ein eigener TURN-Dienst erforderlich sein.

Roadmap und Changelog werden beim Image-Build aus den Markdown-Dateien übernommen; nach einer Änderung der Dateien das Image neu bauen und den Container neu starten.

Das mitgelieferte `setup.sh` ist für eine Bash-Umgebung vorgesehen und fragt SQLite oder PostgreSQL ab. **Achtung:** Es überschreibt `.env` und `compose.yaml` und erzeugt neue Zugangsdaten. Die Compose-Datei startet MediaMTX und mountet `mediamtx.yml`. Bei einer bestehenden Installation das Skript nicht ohne Sicherung und Prüfung ausführen; das erzeugte Admin-Passwort ändert einen bereits bestehenden Admin-Account nicht automatisch.

### Isolierte Testinstanz

`compose.test.yaml` startet das bestehende Portal, MediaMTX, Element Web und einen isolierten Synapse-Testserver mit separaten PostgreSQL-Datenbanken. Eine Synchronisierung der Plattformchats ist noch nicht enthalten. Datenbanken, Matrix-Daten und Uploads liegen in eigenen Docker-Volumes; vorhandene Projekt-Daten und `.env` werden nicht eingebunden. Für den Start eine separate vertrauliche Env-Datei mit zufälligen alphanumerischen Werten für `TEST_POSTGRES_PASSWORD`, `TEST_SECRET_KEY`, `TEST_ADMIN_PASSWORD` und `TEST_MATRIX_AUTH_SECRET` (mindestens 32 Zeichen) anlegen und dann ausführen:

```powershell
docker compose --env-file <Pfad-zur-Test-Env> -p saldating-test -f compose.test.yaml up -d --build
```

Das Testportal ist nur lokal unter `http://127.0.0.1:15055` erreichbar; der Benutzername ist `admin`. Das Admin-Passwort wird nur beim ersten Initialisieren der Testdatenbank übernommen. Zum Stoppen ohne Datenverlust denselben Compose-Befehl mit `stop` statt `up -d --build` verwenden.

Für einen lokalen Live-Test als Admin über **Live & Studio** den Browser-Modus auswählen, das Cockpit öffnen und **Übertragung starten** anklicken. MediaMTX ist in der Testumgebung nur auf `127.0.0.1:8889` (HTTP) und `127.0.0.1:8189/udp` erreichbar; diese Ports müssen auf dem Testrechner frei sein. Die MediaMTX-URL im Live-Bereich für diesen Test leer lassen oder auf `http://127.0.0.1:8889` setzen. Kamera und Mikrofon im Browser erlauben. Die lokale Vorschau sendet dagegen nicht. Nach Änderungen an Compose das Testprojekt mit dem obigen `up`-Befehl erneut starten.

Für Sender ist üblicherweise keine eingehende Portfreigabe am eigenen Router erforderlich. Für Zuschauer außerhalb des Servers reicht ein lokaler Test jedoch nicht: Neben HTTPS für die Seite und WHIP-Signalisierung muss der WebRTC-Medienpfad erreichbar sein; in restriktiven Netzen kann ein öffentlich erreichbares TURN-Relay nötig sein. Alternativ kann ein externer Streamingdienst die Infrastruktur bereitstellen; auch ein sicherer Tunnel kann HTTP-Zugriff ermöglichen, ersetzt aber nicht automatisch den WebRTC-Medienpfad. Ganz ohne erreichbaren Server oder Relay funktioniert öffentliches Streaming nicht.

Element ist unter `http://127.0.0.1:15055/webchat/` und die Matrix-Test-API unter `http://127.0.0.1:15055/matrix/` erreichbar; diese Adressen gelten nur auf dem Testrechner. Der Testserver prüft Passwörter gegen das Portal und erstellt Matrix-Konten bei der ersten Anmeldung. Ihre unveränderliche Matrix-ID verwendet die interne Nutzer-ID: `@sal_<Nutzer-ID>:example.local`. Zur Anmeldung kann der Plattform-Accountname oder die vollständige Matrix-ID verwendet werden; der veränderliche Nickname wird nicht unterstützt. Reine SSO-Konten ohne Plattform-Passwort können sich so nicht anmelden. Bestehende Matrix-Testsitzungen werden bei Portal-Passwortänderungen oder Kontolöschung noch nicht automatisch widerrufen.

Im Testportal verweisen die Chat-Seitenleiste und die Nutzereinstellungen auf diesen separaten Webchat. Der bestehende Plattformchat und der Matrix-Webchat zeigen noch unterschiedliche Unterhaltungen; eine Bridge-Verwaltung ist noch nicht verfügbar.

Der Authentifizierungsendpunkt ist nur für diese isolierte Testumgebung vorgesehen und mit einem gemeinsamen Geheimnis geschützt; die interne Verbindung ist nicht TLS-verschlüsselt. Portal und Element teilen sich dort denselben Browser-Origin: Eine Sicherheitslücke im Portal könnte daher auch Matrix-Zugangstoken und Verschlüsselungsschlüssel gefährden. Föderation und öffentliche Registrierung sind deaktiviert. Ihre Daten und Schlüssel dürfen nicht als produktiver Server verwendet werden. Die Synapse-Konfiguration wird nur beim ersten Start des Test-Volumes erstellt; spätere Änderungen am Initialisierungsskript migrieren vorhandene Volumes nicht.

Für den öffentlichen Betrieb müssen der Reverse-Proxy und HTTPS separat eingerichtet werden. Für die Erkennung von `example.local` durch Clients und andere Matrix-Server sind dort `.well-known`-Einträge erforderlich; Föderation benötigt außerdem die standardisierten Matrix-Server-API-Pfade. Ein bloßer Unterpfad `/matrix/` genügt dafür nicht. Die konkrete Proxy-Konfiguration und eine sichere gemeinsame Anmeldung sind noch nicht implementiert.

## Daten und Betrieb

Vor Änderungen oder Umzug `.env`, Datenbank und Uploads sichern. PostgreSQL benötigt für eine zuverlässige Sicherung ein konsistentes Datenbank-Backup; das bloße Kopieren eines laufenden Datenverzeichnisses ist keine geeignete Ersatzlösung. Der Lesestatus für Direktnachrichten wird beim Start älterer Datenbanken ergänzt. Bereits vorhandene Nachrichten gelten danach zunächst als ungelesen.

## Tests

Mit Python 3.12 und installierten Abhängigkeiten:

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Die Tests verwenden eine isolierte SQLite-Datenbank. Sie ersetzen keine Prüfung mit PostgreSQL, im Browser oder mit realen Streamingdiensten.

## Bekannte Einschränkungen

- Die bisherige Matrix-Schnittstelle synchronisiert weder Direkt- noch Gruppenchats. Der reguläre Compose-Stack enthält noch keinen integrierten Homeserver oder Element; diese sind ausschließlich in der isolierten Testumgebung verfügbar. Die ältere automatische Matrix-Kontoerstellung synchronisiert keine späteren Passwortänderungen und ersetzt kein gemeinsames Login.
- Die Anzeige „live“ basiert auf dem gespeicherten Streamstatus und bestätigt nicht, dass tatsächlich ein Videosignal anliegt.
- Mehrkanal-Restream zu YouTube/Facebook, gesteuerte Gast-Einladungen und Aufzeichnung sind noch nicht umgesetzt.
- Für öffentliche WebRTC-Streams müssen Reverse-Proxy, HTTPS, ICE-Hostname und UDP-Erreichbarkeit passend eingerichtet sein. Die Compose-Datei kann den externen Proxy und die Firewall nicht konfigurieren.
- Private Gruppen und weitere Datenschutz- und Sicherheitsfunktionen müssen vor öffentlichem Betrieb umfassend geprüft werden. Installierbarkeit als PWA bedeutet nicht automatisch vollständige Hintergrund-Push-Unterstützung.

Geplante Arbeiten stehen in `ROADMAP.md`, dokumentierte Änderungen in `CHANGELOG.md`.
# Betrieb im gemeinsamen SAL-Stack

Nach dem Start von `suite` und `sal-social` ist SAL Social unter
`https://example.local/SALSocial/` erreichbar. Ohne abschließenden Schrägstrich
wird auf diese Adresse weitergeleitet. Die Suite übernimmt die Weiterleitung;
der Social-Port bleibt nur lokal auf dem Server erreichbar.

