# SAL Videos – Changelog

## 26. Dezember 2026 – Erweiterte Admin- & Agency-Schnittstellen

- **Benutzerverwaltung via Agency-API:** `/internal/agency/overview` liefert nun zusätzlich Admin-, Premium- und VIP-Flags sowie die Kanalanzahl pro Benutzer.
- **Vollständige Benutzersteuerung:** `/internal/agency/users/{user_id}` unterstützt nun vollständiges Bearbeiten (Benutzername, E-Mail, Status `active`/`inactive`/`blocked`, Admin/Premium/VIP, optionales Passwort), Schnell-Statuswechsel sowie sicheres **Löschen** inkl. Bereinigung zugehöriger Kanäle, Videos und Verknüpfungen (mit Selbstschutz).
- **Erweiterte Channel-Verwaltung:** `/internal/agency/channels/{channel_id}` unterstützt nun das Ändern von Kanal-Titel und `@Slug`, schnelles Umschalten der Sichtbarkeit (`public`/`private`) sowie das vollständige **Löschen** eines Kanals inkl. Videos und Mediendateien.

## 6. Dezember 2026 – PostgreSQL, Benutzer-Portal, Mailserver, Social Login, Live-Bühne & App v1.3

- **PostgreSQL & Performance:** Datenbank vollständig auf PostgreSQL 16 mit Connection-Pool und automatischer Datenmigration aus SQLite (inkl. Wiederherstellung mehrerer Kanäle pro Konto) umgestellt sowie PostgreSQL-Abfragen bei Videos, Playlisten, Live-Chat, Statistiken und Live-Signaling korrigiert. Startseite auf ein übersichtliches 4-Spalten-Raster mit 12-Video-Nachladen (`/api/home/videos`) und serverseitigem 30-Sekunden-Cache optimiert.
- **Benutzer-Portal, Profil-Kanal & individuelle Kanal-Buttons:** Neues Benutzer-Portal (`/account`) mit den Bereichen *Profil bearbeiten*, *Meine Einstellungen*, *SSO & Logins*, *Abos & Mitgliedschaften* und *Meine Kanäle*. Jeder Account erhält automatisch ein eigenes Profil-Channel, das im Kanalwechselmenü direkt als aktive Identität ausgewählt werden kann. Profilbild-Upload, `@`-Kanal-Adresse, Kurztext, LinkStack-URL und Social-Media-Links lassen sich direkt im Profilmenü pflegen. Sowohl der Account als auch jeder einzelne Kanal im „Kanal anpassen“-Menü können ihren eigenen Kanal-Typ (z. B. *Artist-Profil*, *Creator*, *Streamer*, *Podcaster*, *Gaming*, *Label*) sowie ihren eigenen Button/Badge neben dem Namen wählen.
- **2FA, Social Login & Mailserver-Regeln:** Zwei-Faktor-Authentifizierung per Authenticator-App (TOTP) oder E-Mail-Code (inkl. Backup-Codes), Social Login mit Google, Facebook, PayPal und Amazon (inkl. Admin-Tab mit Developer-Konsole-Links und kopierbaren Callback-URLs), SMTP-Mailserver-Konfiguration mit Testmail-Versand, Passwort-vergessen- & Kontoaktivierungs-Ablauf (`/forgot-password`, `/reset-password`, `/verify-email`), Admin-Schalter zum Aktivieren/Deaktivieren von öffentlicher Registrierung und E-Mail-Verifizierung sowie anpassbare und eigene E-Mail-Benachrichtigungsregeln (neue Uploads von abonnierten/gefolgten Kanälen, Live-Start, neue Kommentare, neue Abonnenten/Follower, neue Kanal-Mitgliedschaften, Registrierungen) inkl. persönlicher Opt-out-Optionen im Benutzer-Portal.
- **Live-Studio, Mobile Ansicht & Multi-Gast-Bühne:** Mobiles Live-Studio mit kompakter 4-Spalten-Symbolleiste, einklappbaren Bereichen und Chat-Seitenleiste. Einheitliches In-Video-Chat-Overlay für Host, Gäste, Zuschauer und Restreams (ohne Einlade-Buttons für Zuschauer) sowie externe Chat-Bridge. Eigene Zweitkanäle desselben Accounts (z. B. am Handy) können per Direkt-Button auf der Live-Seite, über den Live-Chat oder im Gäste-Tab als Live-Gast beitreten; WebRTC-Signaling für PostgreSQL beschleunigt und gegen Kanalwechsel-403 sowie parallele ICE-Lock-Fehler (HTTP 500) abgesichert.
- **Follower, LinkStack & Medien-Komprimierung:** Kanalseiten zeigen zusätzlich Follower-Anzahl, Folgen-Button sowie LinkStack-Link und Social-Media-Symbole direkt unter der Kurzbeschreibung. WebM/WebP-Präferenz beim Upload und YouTube-Import, CPU-schonende FFmpeg-Komprimierung (`-threads 1`, niedrige Priorität) und konfigurierbares Nacht-Zeitfenster (z. B. 0–6 Uhr) im Komprimierungs-Panel.
- **Pakete, Offline-Videos & Android-App v1.3:** Gemeinsames Paket- & Creator-Zusatzpaket-System (Kostenlos, Premium, VIP, Community Partner, Livestream-Kontingente, SAL Movies), Offline-Video-Cache (`offline-cache.js`) sowie **SAL Video Android-App v1.3** mit Gastmodus, Registrierung, Konto-Login, SAL Login (SSO) und vergrößertem Aktiv-Indikator in der unteren Navigation.

## 5. Dezember 2026 – Kanal-Startseite, Podcasts, Abos, Monetarisierung & Modul-Manager

- **Modul- & Plugin-Manager:** Zentraler Modul-Manager mit Routen-Guard im Admin CP zum Aktivieren und Deaktivieren einzelner Plattform-Module.
- **Kanal-Startseite, Podcasts & Playlisten:** Anpassbare Kanal-Startseiten-Bereiche (`channel_home`), eigenes Podcast-Modul, öffentliche Playlist-Codes sowie Playlist-Wiedergabepanel direkt neben dem Videoplayer.
- **Mitgliedschaften, SAL Coins & Werbung:** Plattform-Abos (Premium & VIP per PayPal und Vorkasse), VIP-Familien- & Freundesgruppen, Kanal-Mitgliedschaften mit eigenen Stufen und Badges, SAL-Coins-Guthaben/Monetarisierung, Werbekampagnen-Verwaltung (Pre-/Mid-/Post-Roll & bezahlte Werbung) sowie Videokomprimierung im Admin CP.
- **Admin-Bedienung:** Asynchrones AJAX-Speichern im Admin CP (`admin-ajax.js`) und überarbeitete Shorts-Interaktionen.

## 4.–5. Dezember 2026 – Live-Studio, Shorts und Kanäle

- Live-Studio für berechtigte Administratoren und Kanalverantwortliche mit WHIP/OBS, Webcam-Modus, Titel und Beschreibung sowie öffentlicher Freigabe und Live-Seite ergänzt.
- Kanalbezogene Streamschlüssel, AJAX-Erneuerung, verdeckte Anzeige und Kopierfunktionen für WHIP und die vorbereitete RTMP-Alternative ergänzt. Bestehende Schlüssel sind nicht nachträglich lesbar.
- Live-Chat im Studio und auf der Live-Seite mit Kanalidentität, höchster vorhandener Kennzeichnung, Emojis, Bild- und Video-Anhängen sowie anklickbaren Links ergänzt. Chat-Link und lesende iframe-Einbettung sind im Studio verfügbar.
- Shorts-Feed mit seitlichen Aktionen, Kommentarpanel und Teilen-Dialog überarbeitet; ein öffentliches normales Video desselben Kanals kann mit einem Short verknüpft werden.
- Social-Media-Vorschau für Kanal-Links mit Name, Beschreibung und Profilbild beziehungsweise Plattformlogo ergänzt.
- Label-Veröffentlichungen mit Künstlerfilter sowie Kanalliste mit administrativen Abonnenten- und Aufrufanpassungen erweitert.
- Hinweise: Der Linkkarten-Preview zeigt Domain und Pfad, jedoch noch keine externen Open-Graph-Bilder oder -Titel. Bereits verbundene Live-Zuschauer werden beim Zurückziehen der Freigabe nicht automatisch getrennt.

## YouTube-Import

- Einzelne YouTube-Videos und Kanäle als Hintergrundauftrag importieren; Dateien liegen lokal und sind zunächst privat.
- Titel, Beschreibung und Schlagwörter werden übernommen, vorhandene Videos im Zielkanal übersprungen.

## Short Videos

- Short Videos bis 180 Sekunden separat hochladen und im Kanalstudio bearbeiten.
- Öffentliche Shorts erscheinen auf der Startseite, im Kanal und im vertikalen Feed.

## Gemeinsamer Profilwechsel

- Artistprofile, Video-Channels und zugeordnete Social-Fanpages erscheinen in einem Menü. Der Wechsel nach SAL Music verwendet die endgültige Proxy-Adresse und vermeidet den bisherigen HTTP-405-Fehler.

## SAL-Social-Profil

- Eine geschützte Suite-Schnittstelle liefert SAL Social eigene Kanäle und deren öffentliche Videos.

## Suche und Studiozugriff

- Die Videosuche zeigt Vorschaubilder und Metadaten; passende öffentliche Videos und Kanäle erscheinen bereits während der Eingabe.
- „Meine Videos“ ist für angemeldete Benutzer direkt neben „Erstellen“ erreichbar.

## Label-Profilbilder

- Die Labelübersicht und nicht verknüpfte Labelkanäle zeigen das in SAL Music hinterlegte Profilbild, sofern vorhanden.

## Labelsuche und Kanal-Links

- Die öffentliche Labelübersicht kann nach Labelnamen durchsucht werden und führt zum jeweiligen Video-Labelkanal.
- Kanal-Links zeigen bekannte Plattformen als Symbole; für andere Webseiten wird das Favicon unter `/favicon.ico` verwendet, sofern vorhanden. Die Bezeichnung kann im Studio pro Link eingeblendet werden.

## Labelkanäle und Kanalwechsel

- Labelkanäle zeigen den Reiter „Unsere Künstler“. Ohne zugeordneten Video-Channel wird ein eigener Label-Topic-Kanal angezeigt.
- Das Kanalwechselmenü zeigt vorhandene Profilbilder, bei fehlendem Bild eine Initiale.
- Das Video-Wasserzeichen sitzt unten rechts über der Steuerleiste und bleibt im Player-Vollbild sichtbar.

## Kanalteams und Music-Profile

- Kanalinhaber und Kanal-Admins verwalten Teammitglieder im Studio über „Team verwalten“. Admins verwalten Kanal und Team; Moderatoren können Kanalkommentare entfernen; Uploader können Videos hochladen, bearbeiten und löschen. Nur der Inhaber kann den Kanal selbst löschen; die Plattformadministration kann den Inhaber ändern.
- Kanalrollen gelten nur für SAL Videos. Für Änderungen an einem verknüpften Artist-Profil ist zusätzlich ein berechtigtes SAL-Music-Konto erforderlich.
- Profil- und Titelbild verknüpfter Profile werden in SAL Music bearbeitet und auf beiden Profilen angezeigt. Vorhandene Video-Bilder bleiben ein Rückfall, wenn in Music kein Bild hinterlegt ist.
- Topic-Kanäle zeigen Bilder und veröffentlichte, für Video freigegebene Releases des Music-Profils. Ein zugeordnetes Label erscheint mit Link zu seinem Video-Kanal oder Label-Topic.

## Video-Wasserzeichen

- Pro Kanal kann im Studio unter „Anpassen“ ein Wasserzeichen mit transparentem Hintergrund hochgeladen und entfernt werden.
- Die Anzeige erfolgt während des gesamten Videos, ab einem gewählten Zeitpunkt oder in den letzten 15 Sekunden; das Wasserzeichen verlinkt auf den Kanal.
- Es erscheint im Video-Player, im Kanaltrailer und bei Musikvideos des verknüpften Artists, aber nicht während Werbung oder reiner Audiowiedergabe.

## Musik-Wiedergabe

- Öffentliche Music-Releases erscheinen im Video-Studio auch dann, wenn die zusätzliche Music-Anmeldung oder Verwaltungsschnittstelle nicht verfügbar ist; Bearbeitungsrechte bleiben getrennt.
- Singles und Alben spielen direkt in SAL Videos. Vorhandene Musikvideos werden bevorzugt; ansonsten erscheinen Cover und Audio. Alben zeigen ihre Titelliste und spielen den nächsten Titel automatisch ab.

## Videoseite und Kanalvideos

- Kanalvideos zeigen Kanalname, Aufrufe und Veröffentlichungszeit sowie ein Menü zum Öffnen und Teilen.
- Die Videoseite zeigt Beschreibung und Kommentare direkt unter dem Player. Likes und Kommentare einschließlich Antworten werden ohne Neuladen aktualisiert.
- Der Player bietet hellblaue Bedienelemente, Vollbild und einen umschaltbaren Kinomodus.
- Eine Wiedergabewarteschlange und „Später ansehen“ sind noch nicht verfügbar.

## Kanalbereiche

- Die Kanalseite bietet eigene Reiter für Startseite, Videos, Musik-Veröffentlichungen (bei Artist-Verknüpfung), Shorts, Podcasts, Über mich und Beiträge.
- Auf der Startseite folgen auf den Kanaltrailer die ausgewählten Playlists. Die Auswahl und Reihenfolge werden im Studio unter „Playlists“ verwaltet; nur öffentliche Videos erscheinen dort.
- Shorts, Podcasts und Beiträge sind zunächst als Reiter sichtbar; die Inhaltsverwaltung dafür ist noch nicht eingerichtet.

## Upload-Rückmeldungen

- Uploadfehler zeigen Serverantwort und HTTP-Status statt einer allgemeinen Fehlermeldung. Bei unterbrochener Verbindung sollte vor einem erneuten Upload die Videoliste geprüft werden.
- Ein bereits gespeichertes Video bleibt bearbeitbar, wenn die automatische Vorschaubilderstellung wegen eines Serverfehlers scheitert.
- Der Upload-Dialog im Studio wird beim erneuten Öffnen zurückgesetzt, sodass dieselbe Datei erneut ausgewählt werden kann.

## Admin und Kanal-Studio

- Die Benutzerverwaltung zeigt pro Konto eine Tabellenzeile mit E-Mail, Status, Passwortänderung und Aktionen. Aktive Konten können zeitlich begrenzt nachgeahmt werden; SAL-Music-Rechte bleiben unabhängig.
- Das Studio trennt Profil-Einstellungen von Inhalte-Reitern für Videos, Podcasts, Musik-Releases und Playlists. Videos und Playlists erscheinen in übersichtlichen Tabellen; Podcasts sind weiterhin noch nicht eingerichtet.

## Music- und Video-Verknüpfung

- Mit Music verknüpfte Kanäle zeigen einen Reiter für veröffentlichte Music-Releases und übernehmen vorhandene Profilbilder, Titelbilder und den Über-mich-Text aus Music.
- Die Kanalverwaltung zeigt nach berechtigter Music-Anmeldung alle eigenen Music-Titel und erlaubt dort Video-Zuordnung und Upload.
- Video-Aufrufe, Likes und Kanal-Abos lassen sich im Admin CP als zusätzliche Werte anpassen.

## Mobile Bedienung

- Suche, Navigation und Video-Upload bleiben auf kleinen Bildschirmen erreichbar; die Navigation ist horizontal scrollbar.

## Neueste ?nderungen ? 24.11.2026

- Videoseiten zeigen rechts weitere ?ffentliche Videos; auf kleineren Bildschirmen r?ckt die Liste unter den Videobereich.
- Kanalverwaltung erhielt Tabs, Trailer mit Player, Titel und Beschreibung, ??ber mich? und Social-Media-Links.
- Administratoren k?nnen im Admin CP einen Channel-Inhaber zeitlich begrenzt nachahmen und zum eigenen Konto zur?ckkehren.
- Kanalwechsel-Men? um eine ?bersicht zum L?schen eigener Kan?le erg?nzt. Der letzte Kanal und Kan?le mit Cloud-Videos sind derzeit gesch?tzt.
- K?nstlerzuordnungen k?nnen im Agency-Backend auf einen anderen freien Channel ge?ndert werden. SAL-Videos-Benutzer lassen sich dort bearbeiten; Gruppen und Channels werden tabellarisch angezeigt.

## Aktuelle Änderungen – 24.11.2026

- Startseite zeigt öffentliche Videos mit Vorschaubild und Kanal in einem flexiblen Raster.
- Admin CP erhielt eine seitliche Navigation; Werbekampagnen können vor oder nach Videos geschaltet und pausiert werden.
- Kommentare mit Antworten und Bewertungen, Videobewertungen, Abonnements und Aufrufanzeige ergänzt.
- Meldungen für Videos, Kommentare und Kanäle sowie Moderationsnotizen und lokale Benachrichtigungen ergänzt.
- Suite-Chatfenster mit Plattformhinweis vorbereitet; Administrator-Sitzung nach Suite-Login verlängert.
- Music-, Video- und Social-Adminansichten gestalterisch angenähert.

## 24.11.2026

- Eigenständige Registrierung, Suite-Anmeldung und mehrere Kanäle pro Konto ergänzt.
- Kanalseiten, Kanalbilder, Titelbilder und Playlist-Verwaltung aufgebaut.
- Video-Upload und Bearbeitung im Dialog sowie Kommentare unter Videos ergänzt.
- Automatische und manuelle Vorschaubilder sowie Auswahl aus SAL Cloud ergänzt.
- Helles und dunkles Design, Label-Ansicht und Administrationsbereich ergänzt.

Die plattformübergreifenden Abläufe müssen noch vollständig geprüft werden.
# Aktuelle Änderungen

- Werbekampagnen im Admin CP mit Clips vor oder nach Videos und pausierbaren Kampagnen ergänzt.

- Die Administrator-Sitzung nach der Suite-Anmeldung gilt acht Stunden.

- Kommentare mit Kanalbild, verschachtelten Antworten und Bewertungen ergänzt.
- Videos können bewertet und zusammen mit Kommentaren zur Moderation gemeldet werden.
- Kanal-Abonnements und eine Aufrufanzeige auf der Videoseite ergänzt.
- Moderation CP für die Bearbeitung von Meldungen ergänzt.
