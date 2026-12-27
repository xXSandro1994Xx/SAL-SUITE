# SAL Kalender

Radicale stellt CalDAV bereit und speichert Kalender dauerhaft im Docker-Volume `sal-calendar-data`. Der Dienst ist nur über das interne Docker-Netz mit der Suite verbunden. Nginx prüft die Suite-Sitzung oder HTTP Basic mit Suite-Benutzername und Passwort und setzt die Radicale-Identität serverseitig. Der persönliche Pfad verwendet die unveränderliche Suite-Benutzer-ID (`u<ID>`).

Start im Agency-Hauptordner:

```sh
docker compose up -d --build suite sal-calendar
```

In „Meine Dienste → Meine Kalender“ stehen die Verwaltungsoberfläche und die persönliche CalDAV-Adresse. Externe Clients wie DAVx⁵ benötigen HTTPS, den Suite-Benutzernamen und das Suite-Passwort. Kalender, Karten und Freigaben werden von Radicale verwaltet; Linkfreigaben erlauben den Zugriff ohne Anmeldung. Die Suite-Identität für interne Freigaben ist `u<ID>` und wird auf der Kalenderseite in der CalDAV-Adresse angezeigt.

Unter „Mein Adressbuch“ ist derselbe persönliche DAV-Endpunkt für CardDAV erreichbar. Radicale verwaltet mehrere Adressbücher und speichert die empfangenen vCards. Kontakte einschließlich Bildern, Gruppen und vCard-Import/-Export bearbeitet ein kompatibler CardDAV-Client; die Radicale-Verwaltung selbst ist kein Kontakteditor. Die Unterstützung von Kontaktgruppen und Bildern hängt vom Client und dem verwendeten vCard-Format ab.

Die Kalenderanwendung muss im laufenden Docker-Stack mit mehreren Benutzern und externen Clients geprüft werden. Termine können über CalDAV-Clients erstellt und einem Kalender zugeordnet werden; ein eigener Termineditor im Suite-Design ist noch nicht implementiert. Import und Export sowie Freigaben hängen von der Radicale-Oberfläche beziehungsweise dem verwendeten CalDAV-Client ab.

Das Docker-Volume regelmäßig sichern. Für eine öffentliche Erreichbarkeit muss der vorgeschaltete Reverse Proxy HTTPS und die WebDAV-Methoden einschließlich `PROPFIND`, `REPORT`, `MKCOL`, `MKCALENDAR`, `PUT` und `DELETE` an die Suite weiterleiten.
