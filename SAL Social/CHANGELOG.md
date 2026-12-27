# SAL Social – Changelog

## 26. Dezember 2026 – Admin-API, Benutzer-Status, Fanpage-Verwaltung & Clean-Release

- **Benutzer- & Fanpage-Status:** Neues `status`-Feld (`active`, `inactive`, `blocked`) inkl. automatischer Migration sowie Prüfung beim Login und in aktiven Sessions.
- **Vollständige Agency-Admin-API:** Neue geschützte Schnittstellen `/internal/agency/overview`, `/internal/agency/users/<id>` und `/internal/agency/fanpages/<id>` für Einstellungen, Benutzerverwaltung (Bearbeiten, Aktivieren/Deaktivieren/Sperren, Löschen) sowie Fanpage-Verwaltung (Name, `@Nickname`, Kategorie, Status, Verifiziert-Haken, Bio, Löschen).
- **Neutrales Erst-Setup:** Voreingerichtete Demo-/Personenprofile wurden aus dem Release entfernt; beim Erststart wird ein neutraler Administrator-Account (`SAL_ADMIN_USERNAME`, Standard `admin`) angelegt.

## Stand der letzten plattform?bergreifenden ?nderungen ? 24.11.2026

- Die j?ngste direkte Benutzerbearbeitung im Agency-Backend betrifft SAL Videos und SAL Music. F?r SAL Social ist eine entsprechende Schnittstelle weiterhin offen.

Alle hier aufgeführten Änderungen beziehen sich auf den im Projektordner vorhandenen Stand. Ältere Versionshistorien wurden nicht rekonstruiert.

## Unveröffentlicht

- Das Profilmenü zeigt Artist, Channel und Fanpage gemeinsam; Fanpages können in ihrem Profil ausdrücklich mit den zugeordneten Suite-Plattformprofilen verbunden werden. Eine einzelne verknüpfte Fanpage wird beim Profilwechsel mitgewechselt.
- Suite-Konten mit signierter Admin-/Entwicklerberechtigung erhalten beim erneuten Anmelden Zugriff auf die SAL-Social-Administration. SAL Social besitzt keine eigene Entwicklerrolle.
- Verknüpfte Suite-Konten zeigen auswählbare SAL-Music-Künstlerprofile und eigene SAL-Video-Kanäle im Profil; nur veröffentlichte Titel und öffentliche Videos werden angezeigt. Music-Releases können im Profil abgespielt werden.
- Die Plattformintegration benötigt `SAL_MUSIC_API_URL`, `SAL_VIDEO_INTERNAL_URL` und den gemeinsamen `SAL_MUSIC_API_KEY`; diese werden im Agency-Compose gesetzt. Bei mehreren Zuordnungen wählt der Profilinhaber die anzuzeigenden Profile aus; der mit dem gewählten Künstler verbundene Videokanal wird bevorzugt.
- SAL Social in den gemeinsamen Compose-Stack und die Weiterleitung unter `/SALSocial/` aufgenommen.
- Standardtitel und Logo auf SAL Social angepasst; Suite-Anmeldung mit eigener Kontozuordnung ergänzt.
- Profilmenü auf ein direkt bedienbares Menü umgestellt und eine Benutzersuche im Adminbereich ergänzt.
- Suite-Chatfenster zusätzlich eingebunden; der bestehende Social-Chat ist weiterhin getrennt.
- Anpassungen für Bewertungen und Kommentare unter dem Unterpfad vorbereitet; der Einsatzstand auf dem Server ist zu prüfen.

- Live-Bereich ist am Desktop und im Profilmenü direkt erreichbar; fehlende Sendeberechtigung und die Schritte zum Browser-Start werden erklärt.
- Die isolierte Docker-Testumgebung enthält MediaMTX für lokale Browser-Tests. Das Cockpit unterscheidet den Aufbau der WebRTC-Verbindung von einer tatsächlich verbundenen Medienverbindung.
- Die isolierte Docker-Testumgebung enthält einen Synapse-Testserver mit eigener PostgreSQL-Datenbank und Servernamen `example.local`. Föderation und öffentliche Registrierung sind ausgeschaltet.
- Der Synapse-Testserver kann Plattform-Accountname und -Passwort für neue Matrix-Anmeldungen prüfen; bestehende Matrix-Sitzungen und Plattformchats werden noch nicht synchronisiert.
- Element Web und die Matrix-Client-API sind in der isolierten Testumgebung über `/webchat/` und `/matrix/` erreichbar.
- Private Direktnachrichten werden nicht mehr an den gemeinsamen Matrix-Benachrichtigungsraum weitergeleitet. Eine Chat-Synchronisierung ist damit noch nicht implementiert.
- Roadmap und Changelog sind im Footer per Popup erreichbar.
- Helle Community- und dunkle Dating-Darstellung sind im Benutzermenü auf dem jeweiligen Gerät wählbar; Textkontraste wurden verbessert.
- Livestreams laufen über den integrierten MediaMTX-Dienst: Browser sendet per WHIP/WebRTC, OBS per RTMP oder WHIP; Zuschauer sehen den MediaMTX-Player.
- Pro Stream werden ein zufälliger Sendepfad und ein separates Publish-Passwort verwendet. MediaMTX prüft Lese- und Senderechte gegen aktive Streams.
- Browser-Cockpit verbindet Kamera und Mikrofon tatsächlich mit dem Stream, unterstützt Bildschirmfreigabe und Stummschaltung; die lokale Vorschau bleibt ausdrücklich getrennt.
- Setup und Compose starten MediaMTX einschließlich WebRTC-UDP-Port; Server-URL ist im Live-Bereich administrierbar.
- Live-Chat-Nachrichten werden sicher als Text ausgegeben und sind nur bei aktiven Streams erreichbar.

## 7.1.2

### Nachrichten

- Briefumschlag zeigt ungelesene Direktnachrichten an und aktualisiert sich regelmäßig ohne Neuladen.
- Die Übersicht zeigt Absender, Nachrichtenvorschau und ungelesene Anzahl je Kontakt. Ein Klick öffnet den zugehörigen Chat.
- Der Lesestatus wird in der Datenbank gespeichert; beim Öffnen werden angezeigte Nachrichten des jeweiligen Kontakts als gelesen markiert.
- Der Chat lädt die neuesten 60 Direktnachrichten in zeitlicher Reihenfolge.
- Bestehende Datenbanken erhalten beim Start eine Lesestatus-Spalte. Vorhandene Nachrichten werden zunächst als ungelesen behandelt.

### Live-Bereich

- Profile zeigen bei aktivem Stream ein LIVE-Badge am Profilbild und einen Link zum Stream unter dem Titelbild.
- Neue Stream-Raumnamen sind kurz und alphanumerisch, um die bisherige Längen- und Zeichenbeschränkung zu berücksichtigen.
- Ein Stream kann nur von seinem Besitzer oder einem Administrator beendet werden.
- Das Live-Studio verweist nicht mehr auf das nicht registrierte Pro-Live-Formular. Mehrkanal-Restream und Aufzeichnung werden nicht als verfügbar ausgegeben.

### Dokumentation und Qualität

- README, Changelog und Roadmap ergänzt; die Setup-Version wurde passend zur jeweiligen Veröffentlichung aktualisiert.
- Gezielt automatisierte Tests für Nachrichten, SQLite-Migration und Live-Anzeige ergänzt.

## Frühere Versionen

Der Ordner enthält Erweiterungen mit V5- und V6-Bezeichnungen. Eine vollständige, verifizierte Historie dieser Versionen liegt nicht vor.
