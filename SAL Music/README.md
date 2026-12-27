# SAL Music

Selbst gehostete Musikplattform mit Python/FastAPI, PostgreSQL, Benutzerkonten,
Künstlerverwaltung, Audio-Streaming und einem Wiedergabe-Ranking. MusicBrainz
wird ausschließlich für öffentlich zugängliche Künstler-Metadaten verwendet.
Audiodateien müssen selbst hochgeladen werden und dürfen nur mit den nötigen
Rechten veröffentlicht werden.

## Voraussetzungen

### Verwaltung aus dem SAL-Agency-Hauptordner

Auf dem Server kann SAL Music ohne Verzeichniswechsel verwaltet werden:

```bash
docker compose up -d --build suite sal-videos sal-music
```

Beim ersten Umstieg die bisher eigenständig laufenden Music-Container zunächst
stoppen: `docker compose --project-directory "SAL Music" --env-file "SAL Music/.env" -f "SAL Music/compose.yaml" stop`.
Danach den gemeinsamen Befehl oben ausführen. Die Integration verwendet die
Volumes des bisherigen Standardprojekts `salmusic`. Falls früher ein anderer
Compose-Projektname gewählt wurde, müssen dessen Volume-Namen vorher in
`SAL Music/compose.agency.yaml` eingetragen werden. `SAL Music/.env` bleibt
erforderlich. Niemals beide Music-Stacks gleichzeitig starten.

Alternativ:

```bash
bash sal-music.sh start
bash sal-music.sh build
bash sal-music.sh stop
bash sal-music.sh restart
bash sal-music.sh status
```

Mit `bash sal-music.sh build app` wird nur die Anwendung gezielt gebaut und
gestartet. Für weitere Compose-Befehle steht beispielsweise
`bash sal-music.sh compose ps -a` bereit. Das bestehende Music-Compose-Projekt,
seine `.env` und seine Daten-Volumes bleiben erhalten. Für den ersten Start
muss das gemeinsame Netzwerk `sal-agency_default` bereits bestehen; es wird
beim Start des Agency-Stacks angelegt. Alternativ bietet `sal-dienste.sh` im
Hauptordner ein interaktives Menü für beide Projekte.

- Docker Desktop mit Docker Compose
- Python 3.10+ zum einmaligen Erzeugen der Konfiguration

## Start unter Windows

Im Projektverzeichnis ausführen:

```powershell
python scripts\init_env.py
docker compose up --build -d
```

Das Setup legt `.env` mit einem zufällig ausgewählten, lokal freien Port, einem
zufälligen PostgreSQL-Passwort, einem zufälligen SAL-Music-Admin-Passwort und
einem zufälligen Session-Schlüssel an. Zugangsdaten werden nur in `.env`
gespeichert; das Admin-Passwort wird beim Setup einmal ausgegeben. `.env` ist
von Git ausgeschlossen und darf nicht veröffentlicht werden. Admin-Benutzer:
`admin`. Beim ersten Start wird dieses Konto erzeugt; ein erneuter Start setzt
sein Passwort nicht zurück.

Öffne anschließend `http://localhost:<SAL_MUSIC_PORT>`. Die Portnummer steht
in `.env`. Um den Port später zu ändern, ändere `SAL_MUSIC_PORT` dort und
starte Compose neu:

```powershell
docker compose up -d
```

## Konfiguration

In `.env` lassen sich `SITE_NAME`, `SITE_FOOTER` und `IMPRESSUM_TEXT` anpassen.
Bitte ergänze vor dem öffentlichen Betrieb die rechtlich erforderlichen
Impressumsangaben. Setze `COOKIE_SECURE=true`, sobald die Website ausschließlich
über HTTPS erreichbar ist. Passwörter können nach dem Login unter
„Passwort“ geändert werden.

## Nginx / Remote-Zugriff

Eine Nginx-Site für `example.local` liegt unter
`nginx/example.local.conf`. Sie leitet HTTPS an den lokal gebundenen
App-Port weiter. Setze in `.env` `COOKIE_SECURE=true`, starte den App-Container
neu und lade Nginx nach dem Einbinden der Konfiguration neu. Die aktualisierte
Nginx-Konfiguration muss auch auf dem Host ersetzt und mit `nginx -t` geprüft
werden. Öffne den
zufälligen App-Port nicht direkt im Router.

## Funktionen

- Registrierung und Login; Passwörter werden mit Argon2id gehasht.
- Adminbereich zum Anlegen eigener Künstlerprofile und zum Verknüpfen bzw.
  Umverknüpfen existierender Benutzerkonten.
- MusicBrainz-Suche zum Übernehmen öffentlicher Künstler-Metadaten.
- Admins können im Sammel-Upload bis zu 30 Audiodateien
  gleichzeitig hochladen (MP3, M4A, OGG, OPUS, WAV, FLAC; höchstens 24 GiB je
  Datei und insgesamt). Titel, Hauptkünstler und MusicBrainz-ID werden aus
  Audio-Tags gelesen, sofern vorhanden. Admins können Künstlerprofile so
  automatisch importieren lassen oder ein bestehendes Profil auswählen.
- Administratoren und verknüpfte Künstlerkonten können Künstlerprofile mit
  Profilbild, Titelbild, Beschreibung, Website und Social-Media-Links pflegen.
  Ein eigener Button auf dem Titelbild kann auf ein Album oder eine Website
  verweisen. Profilbilder werden geprüft, in WebP umgewandelt und in einem
  persistenten Volume gespeichert.
- Navigation mit Entdecken, gespeicherter Musik, privaten Playlisten und einem
  Profilmenü. Downloads sind nur angemeldeten Benutzern und nur für Titel mit
  ausdrücklicher Download-Freigabe des Künstlers möglich. „Meine Downloads“
  zeigt bisher heruntergeladene, weiterhin freigegebene Titel.
- Der Player spielt beim Navigieren innerhalb von SAL Music weiter. Die
  Warteschlange öffnet sich rechts; die Wiederholung kann ausgeschaltet,
  für die gesamte Warteschlange oder für einen Titel aktiviert werden.
  Ein vollständiges Neuladen, An- oder Abmelden beendet die Wiedergabe.
- Beim Wechsel eines verknüpften Künstlerprofils oder Videokanals wird die
  passende Auswahl im anderen Portal ebenfalls gesetzt. Dafür muss das Konto
  dort angemeldet und zum verwalteten Profil bzw. Kanal berechtigt sein;
  andernfalls wird ein Hinweis angezeigt.
- Im Artist-Bereich können Alben angelegt und Titel als Singles oder Alben
  zugeordnet werden. Einzelne Uploads können Cover, Genre, Datum, Liedtext und
  ein MP4-/WebM-Video erhalten; die Künstlerseite kann in ihrer Reihenfolge
  angepasst werden. Neue Künstler-Uploads warten auf Adminfreigabe, während
  Admin-Uploads direkt erscheinen. Bestehende Titel bleiben veröffentlicht.
  Abgelehnte Uploads und der Ablehnungsgrund sind für den Künstler sichtbar;
  sie können bearbeitet und erneut eingereicht werden. Änderungen an bereits
  veröffentlichten Titeln durch Künstlerkonten benötigen ebenfalls Freigabe
  und nehmen den Titel bis dahin aus dem öffentlichen Angebot.
- Der Einreichungsdialog bietet Single (1 Titel), EP (2–6 Titel) und Album
  (7–30 Titel) mit Titel und Cover. Audio und Video dürfen je Datei und
  zusammen höchstens 24 GiB umfassen; das Cover bleibt auf 8 MiB begrenzt.
  Titel werden aus Tags bzw. Dateinamen übernommen und können danach
  einzeln bearbeitet werden. Die Freigabe erfolgt weiterhin pro Titel;
  EPs und Alben erscheinen, sobald mindestens ein Titel freigegeben ist.
- Kurzbeschreibung und ausführlicher „Über den Künstler“-Text werden getrennt
  gepflegt. Die Kurzbeschreibung zeigt höchstens 500 Zeichen; vorhandene längere
  Beschreibungen werden beim Upgrade zusätzlich in den ausführlichen Text
  übernommen. Changelog, Roadmap sowie GitHub- und Spendenlinks lassen sich im
  Adminbereich unter „Website & Footer“ bearbeiten.
- Premium/VIP sind vom Admin vergebene Kennzeichnungen ohne Bezahlfunktion.
- User-, Artist-, Label- und Admin-CPs sind rollenabhängig im Profilmenü
  erreichbar. Admins können Labels mit Konten verknüpfen und Künstler
  zuordnen.
- Veröffentlichungen werden per AJAX mit Uploadfortschritt übertragen. Die
  Reihenfolge der Tracks lässt sich vor der Einreichung und auf der jeweiligen
  Album-/EP-Bearbeitungsseite per Drag-and-drop festlegen. Im Artist CP werden
  Alben, EPs und Singles getrennt aufgeführt.
- Künstler, zuständige Labels und Administratoren können Titel und Singles
  sowie Alben und EPs nach einer Bestätigung endgültig löschen. Beim Löschen
  eines Albums oder einer EP werden auch alle zugehörigen Titel samt Medien
  sowie ihre Einträge in Favoriten, Playlisten und Downloads entfernt.
- Musikvideos können beim Bearbeiten eines Titels oder im Artist-/Label-CP
  durch Auswahl eines bestehenden Titels hochgeladen bzw. ersetzt werden.
  Änderungen durch Künstler oder Labels benötigen erneut eine Adminfreigabe
  und der Titel ist bis dahin nicht öffentlich sichtbar.
- Die Künstlerseite zeigt unter „Musikvideos“ nur veröffentlichte Titel mit
  verknüpftem Video. SAL-Videos-Vorschaubilder beziehungsweise Vorschaubilder
  aus hochgeladenen Videos öffnen den Music-Player im Videomodus.
- Die Menüpunkte in den CPs wechseln zwischen Ansichten; ohne JavaScript
  bleiben alle Bereiche über ihre Anker erreichbar.
- Alben und Playlisten können über einen seitenweiten Player abgespielt werden;
  die Warteschlange ist im Player einsehbar. Das Titelcover oder, falls nicht
  vorhanden, ein verfügbares Cover des Albums erscheint in der Leiste und in
  der Vollansicht, die auch als Browser-Vollbild geöffnet werden kann. Bei
  verknüpften Musikvideos kann während der Wiedergabe
  zwischen Song und Video gewechselt werden; die Zeitposition wird übernommen.
- Ein mit einem Video-Channel verknüpftes Artist-Profil zeigt seine für SAL
  Videos freigegebenen Veröffentlichungen im Reiter „Musik-Veröffentlichungen“
  des Channels. Profilbild, Titelbild und „Über den Künstler“ werden dort aus
  SAL Music übernommen; fehlende Bilder fallen auf die Kanalbilder zurück.
- Angemeldete Benutzer können Künstlerprofile in SAL Music und Channels in
  SAL Videos abonnieren und über „Abonniert · Abo beenden“ wieder abbestellen.
  Video-Abos sind auch direkt neben dem Kanalnamen auf Videoseiten erreichbar.
  Abos gehören zum jeweils aktiven Künstlerprofil bzw. Video-Kanal; ein Profil
  kann andere Profile desselben Kontos, aber nicht sich selbst abonnieren.
  Ohne eigenes Profil bleiben Abos dem Benutzerkonto zugeordnet. Bestehende
  Konto-Abos werden beim ersten Aufruf einer Aboseite bzw. des Video-Abo-Feeds
  mit einem eigenen aktiven Profil diesem zugeordnet; bisherige Selbst-Abos
  entfallen. Die Plattformen speichern ihre Abos weiterhin unabhängig
  voneinander.
- Aktive Video-Werbung startet automatisch, soweit der Browser dies erlaubt,
  und kann im Player übersprungen werden. Blockiert der Browser Ton beim
  Autostart, wird ein stummer Start versucht; ansonsten kann die Werbung
  manuell gestartet oder übersprungen werden.
- Titel, Alben, EPs und Künstlerprofile können über „Teilen“ versendet oder
  kopiert werden. Eigene Music-Playlisten bleiben privat, bis ein Freigabelink
  erstellt wird; jeder mit diesem Link sieht die veröffentlichten Titel. Die
  Freigabe lässt sich jederzeit beenden. Video-Playlisten bieten ebenfalls
  einen widerrufbaren Freigabelink und zeigen nur öffentliche Videos.
  Playlists, die auf einer Video-Kanalstartseite stehen, bleiben dort auch
  nach dem Widerruf eines separaten Freigabelinks öffentlich sichtbar.
- In der Music-Künstlerverwaltung unter „Musikvideo hochladen“ kann ein
  öffentliches Video des verknüpften Video-Channels mit einem Titel verbunden
  werden. Der Music-Player spielt dann dieses Video ab. Künstleränderungen
  benötigen wie beim Hochladen eine erneute Freigabe. Beim Entfernen der
  Verknüpfung bleibt ein zuvor in Music hochgeladenes Video erhalten. Wird
  das Video privat, gelöscht oder der Channel getrennt, ist es im Player nicht
  mehr abspielbar. Die öffentliche SAL-Video-Adresse wird über `SAL_VIDEO_URL`
  oder `SAL_SUITE_URL` konfiguriert.
- Im Video-Studio unter „Musik-Releases“ lassen sich die Music-Titel ebenfalls
  anzeigen und Videos verknüpfen oder hochladen. Dafür ist zusätzlich eine
  Anmeldung mit einem berechtigten SAL-Music-Konto erforderlich.
- In den Adminbereichen beider Plattformen können zusätzliche Video-Aufrufe,
  Likes und Kanal-Abos gesetzt werden. Sie werden zu den echten Ereignissen
  addiert; die tatsächlichen Werte bleiben erhalten und sind im Adminbereich
  getrennt sichtbar.
- Changelog und Roadmap stammen aus `CHANGELOG.md` und `ROADMAP.md`, öffnen
  sich über AJAX-Popups und sind im Admin CP editierbar. Der Roadmap-Fortschritt
  wird als Prozentwert gepflegt und als Fortschrittsbalken angezeigt.
- Gäste und angemeldete Benutzer können Titel abspielen oder zur Warteschlange
  hinzufügen, ohne die laufende Wiedergabe zu unterbrechen. Im Titelmenü können
  angemeldete Benutzer Titel zu bestehenden oder neu erstellten Playlisten
  hinzufügen. Die obere Suche zeigt passende Titel, Künstler und eigenständige
  Video-Channels bereits bei der Eingabe.
- Das Künstler-Ranking zählt die Wiedergaben auf SAL Music.
- PostgreSQL-Daten und Audiodateien liegen in getrennten persistenten Compose-
  Volumes; Künstlerbilder werden in einem eigenen Volume gespeichert.
- Große Uploads werden vor der Verarbeitung im Compose-Volume `upload_temp`
  zwischengespeichert und danach in das Audio-Volume kopiert. Für einen Upload
  von 24 GiB muss auf beiden Speichern ausreichend Platz vorhanden sein
  (insgesamt mindestens etwa 48 GiB plus Reserve, wenn sie denselben Datenträger
  nutzen). Der Upload ist nicht fortsetzbar; ein Verbindungsabbruch erfordert
  einen erneuten Upload. Die Nginx-Grenze von 25 GiB lässt Platz für Multipart-
  Metadaten und Cover.

## Betriebshinweise

Dies ist eine Grundlage für einen selbst betriebenen Dienst, kein Ersatz für
eine Produktionsprüfung. Vor öffentlichem Betrieb sind insbesondere HTTPS,
Backups, Monitoring, Datenschutz/Impressum, Moderation und die Rechte an
hochgeladenen Inhalten einzurichten. Das Ranking zählt gestartete Stream-
Anfragen und ist nicht gegen automatisierte Mehrfachaufrufe abgesichert.
`docker compose down` erhält Daten; lösche keine Volumes, wenn du sie behalten
möchtest.
