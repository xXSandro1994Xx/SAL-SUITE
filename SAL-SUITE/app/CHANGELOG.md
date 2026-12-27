# SAL Agency (Backend) & SAL SSO – Changelog

## Version 8.8.0 – 26. Dezember 2026

### Plattformverwaltung (Verknüpfte Plattformen)
- Umfangreiche Benutzerverwaltung direkt im SAL Agency Backend für SAL Videos, SAL Social und SAL Music mit Suche, Status-Filter (Aktiv / Inaktiv / Gesperrt), Live-Statistik-Pills sowie Schnellaktionen (**Aktivieren**, **Deaktivieren**, **Sperren**, **Löschen** mit Selbstschutz) und vollständigem Bearbeiten.
- Plattform-spezifische Profilverwaltung ergänzt: **Channel Verwaltung** (SAL Videos inkl. Slug, Sichtbarkeits-Toggle & Löschen), **Artist-Profile verwalten** (SAL Music inkl. Social-Links & Löschen) und **Fanpage Verwaltung** (SAL Social inkl. Status, Kategorie, Verifiziert-Haken & Löschen) sowie Allgemeine Einstellungen für SAL Social.

### Mobile Optimierung (Gesamtes Backend)
- Globales Responsive-Layout (`viewport`-Meta-Tag, mobile Topbar mit horizontal wischbarer Hauptnavigation).
- **Mobile Slide-in-Drawer** für die linke Seitenleiste (**Künstlerverwaltung** & **Meine Dienste**: Cloud, Kalender, Adressbuch, Passwortmanager, Lesezeichen, Notizen, Aufgaben, Fernwartung) sowie separater Chat-Drawer.
- Einspaltige mobile Layouts ab `≤ 900px` für Plattformen, Künstlerverwaltung, Admin CP, Profil, Aufgaben, Notizen, Kalender, Adressbuch, DAV, Passwortmanager und Fernwartung inklusive iOS-zoomfreier Eingabefelder (`16px`).

### Stabilität, SSO & Release-Härtung
- Sichere Datenbank-Initialisierung auf frischen PostgreSQL-Instanzen: Legacy-Migrationen prüfen Tabellenexistenz (`has_table`), veraltete `repmix`-Migration entfernt, fehlende `users`-Spalten (`password_hash`, `role`, `department`) werden automatisch ergänzt.
- Doppeltes `/SALMUSIC/SALMUSIC/`-Präfix beim SAL-Music-SSO-Redirect behoben.
- Integrierter Nginx-Reverse-Proxy unterstützt neben `/SALCloud/` auch `/Cloud/` sowie automatische TLS-Zertifikate für NetBIOS (`SAL-SUITE`), `.local`, IP und optionale Hauptdomain + Subdomains.

## Version 8.7.1 – 29.11.2026

### News, Frontpages und Rechte
- Website-News besitzen nun getrennte Veröffentlichungsziele für SAL Agency, SAL Record und automatisch geladene Künstlerseiten.
- Administratoren können interne Empfänger auf alle Backend-Nutzer, Rollen oder Berechtigungsgruppen eingrenzen, Beiträge anheften und ausgewählte Meldungen auf der öffentlichen Startseite hervorheben.
- Neue öffentliche Übersichten für SAL Agency und SAL Record sind unter `/sal-agency/news` beziehungsweise `/sal-record/news` verfügbar.
- Künstler und zugeordnete Manager können weiterhin ausschließlich Beiträge für die eigene Künstlerseite veröffentlichen.

### SAL Music & SAL Videos
- Verknüpfte SAL-Videos-Channels werden beim nächsten Music-Abgleich am Artist-Profil hinterlegt.
- Das SAL-Music-Artist-Profil zeigt bei einer Verknüpfung den gemeinsamen Plattformkopf sowie zusammengeführte Likes aus Musik-Favoriten und Video-Reaktionen; die Video-Abos werden direkt vom Channel angezeigt.

### Künstler-Shop
- Öffentlicher Warenkorb direkt auf den Künstlerprofilen, inklusive Artikelmengen, Preisübersicht und geschützter Warenkorb-Sitzung.
- Gastbestellung sowie Shop-Konto-Registrierung und Anmeldung mit bestehenden SAL-Portal-Konten ergänzt.
- Kasse mit Rechnungs- und optional abweichender Versandadresse, Bestellübersicht, Vorkasse und PayPal-Auswahl.
- Künstler verwalten Bankverbindung und verschlüsselte PayPal-Zugangsdaten je Shop; PayPal erstellt und bestätigt Checkout-Aufträge serverseitig.
- Bestellungen, Positionen und Zahlungsstatus werden je Künstler gespeichert. Kunden erhalten eine Rechnung mit Künstlerlogo und ihrem Bestellverlauf im Konto.

### Kalender
- Kalenderlisten und bereits geladene Termine werden pro Portalbenutzer für fünf Minuten im Browser zwischengespeichert. Bei einem temporären 503 bleibt der letzte gespeicherte Stand sichtbar; „Aktualisieren“ lädt bewusst direkt vom DAV-Dienst nach.

### SAL Mail, Domains & DNS
- Mailboxen können mit einem eigenen Mail-Passwort angelegt oder mit einem bestehenden Portal-Benutzer verbunden werden. Bereits vorhandene Postfächer lassen sich nachträglich über die Bearbeitung mit einem Portal-Konto verbinden.
- DKIM-Schlüssel werden beim ersten Postfach einer Domain automatisch erzeugt und können im DNS-Dialog kontrolliert oder neu erstellt werden. Der erwartete TXT-Wert wird direkt angezeigt; der private Schlüssel bleibt auf dem Server.
- Die Mail-DNS-Prüfung verwendet für A-, MX-, SPF-, DMARC-, DKIM- und PTR-Abfragen öffentliche Resolver statt der internen Docker-Auflösung. Vorhandene strengere SPF-, DMARC- und DKIM-Regeln erhalten weiterhin einen grünen Status.
- Die verwaltete Beispieldomain kann aus der Mailbox- und Domainverwaltung entfernt werden.

### Front Pages & Hauptnavigation
- Neue **Front Page Verwaltung** für die öffentlichen Seiten SAL Record, SAL Agency, SAL Studios und SAL Shop. Die Seiten werden beim ersten Aufruf angelegt und sind über `/@salrecord`, `/@salagency`, `/@salstudios` und `/@salshop` erreichbar.
- Front Pages besitzen Titel, Beschreibung, Inhalt, Veröffentlichungsstatus und eine optionale Alias-Domain. Alias-Domains leiten auf die zugehörige Front Page, sobald DNS und Reverse-Proxy auf die Suite zeigen.
- Das Hauptmenü ist größer und mit zusätzlichen Symbolen für Startseite, News, Kamera System, SAL Videos, SAL Music, SAL Social und SAL Mail ergänzt.
- Der obere Menüpunkt „Beiträge“ heißt jetzt **News & Beitragsverwaltung**.

### Persönliche Dienste & Kontakte
- Das Adressbuch speichert CardDAV-Kontakte als durchsuchbaren lokalen Cache, lädt Ergebnisse seitenweise und bietet eine manuelle Dublettenprüfung nach E-Mail-Adresse, Telefonnummer oder Namen. Zusammenführungen werden erst nach Bestätigung ausgeführt.
- Kontakte öffnen sich in einem Dialog mit vollständigen Daten und Bearbeitungsmöglichkeit.
- Private Cloud, Dateivorschauen, Euro-Office/Markdown-Öffnen, globale Audiowiedergabe, Freigaben sowie Aufgabenlisten wurden weiter stabilisiert und an die neue Agency-Oberfläche angepasst.

### Plattformen & Kamera System
- SAL Music und SAL Videos zeigen Künstlerprofile, verknüpfte Channels, Topic-Kennzeichnung sowie gegenseitig sichtbare Musik- und Videoinhalte einheitlicher an. SAL Music bleibt im Dark Mode, SAL Videos im hellen Design.
- Kamera System bündelt Live-Kameras und Aufnahmen als Ansichten; Gruppenfilter und eine Gesamtansicht erleichtern die Verwaltung.

## Version 8.7.0 – 26.11.2026

### Persönliche Dienste
- **Private Cloud:** Überarbeitete Dateiansicht mit lesbaren Speichergrößen, eindeutigen Download-Schaltflächen und direktem Öffnen über den Dateinamen. Word-, Excel- und PowerPoint-Dateien öffnen Euro‑Office, Markdown öffnet den Editor, PDFs und Bilder öffnen eine Vorschau und Audiodateien den unteren Musikplayer.
- **Globaler Musikplayer:** Der Player wird im Suite-Layout auf allen Seiten angezeigt und stellt beim Navigieren Titel sowie Wiedergabeposition wieder her.
- **Private Cloud – Freigaben:** Teilen erfolgt ohne Seitenwechsel im Dialog. Freigaben für einzelne Benutzer, Portalgruppen und öffentliche Kurzlinks; eigene Link-Codes, Rechte für Lesen, Bearbeiten oder Upload sowie das Ausblenden des Downloads sind hinterlegt.
- **Passwortmanager:** Ordner, Account-Einträge, zusätzliche Vault-Felder, Passwortgenerator sowie Anzeigen- und Kopieren-Schaltflächen ergänzt. Die Einstellungen erklären die Abgrenzung zwischen der eigenen Oberfläche und Bitwarden/Vaultwarden.
- **Lesezeichen:** Persönliche Links können getrennt gespeichert und später über eine Browser-Erweiterung an Firefox angebunden werden.
- **Aufgaben:** Eigene Listen, Unteraufgaben, Fälligkeiten, Fortschritt, Verknüpfungen zu Listen/Aufgaben, Drag-and-drop und das aufklappbare Aufgaben-Seitenpanel ergänzt. Admin-Aufgaben bleiben geschützt; eigene Aufgaben können verwaltet werden.

### Künstler, Profile und Navigation
- **Künstlerverwaltung:** Auswahl eines Künstlers mit Bild/Logo, aufgeräumte Verwaltungsbereiche für Profil, Musik, Videos, Website und Shop. Shop-Bereiche für Artikel, Kategorien, Bestellungen und Einstellungen vorbereitet.
- **Plattform-Kanäle:** Dialoggestützte Verknüpfung von Künstlerprofilen mit SAL Videos und SAL Music; Übertragungsabläufe und Löschschutz für verknüpfte Dateien vorbereitet.
- **Mein Profil:** Anzeige-Name neben dem Profilbild im Kopfbereich, ein eigenes Mitarbeiter-Profilmenü und getrennte Bereiche für Stammdaten, Vertrag, Bescheinigungen, Urlaub, Anfragen und Statistik.
- **Menüs:** Adminmenü übersichtlicher gruppiert; entfernte Shop-/Shirtee-Administrationspunkte. Die Benutzerverwaltung steuert nun pro Benutzer die sichtbaren Einträge des oberen Hauptmenüs.

### Kamera, Mail und Plattform
- **Kamera System:** Kameras und Aufnahmen unter einem Kopfmenüpunkt zusammengeführt. Kamera-Ansicht und Aufnahmen-Ansicht sind getrennte Tabs; Kameragruppen und „Alle anzeigen“ filtern die Kachelansicht.
- **SAL Mail:** Docker-Maildienst mit SMTP, IMAPS und ManageSieve vorbereitet; Statusansicht und Mailboxverwaltung ergänzt. Webmail bleibt optional.
- **Header:** Nicht mehr benötigte Geräteanzeige entfernt; Kopfmenüs lassen sich über Benutzerrechte ausblenden.
- **SAL Portal Android:** Neues natives Android-Projekt mit Login gegen das Suite-Konto, gesicherter Web-Sitzung, mobiler Cloud-Startseite, Dienst- und Profilmenü sowie fester Navigation für Cloud, Chat, Kalender und Aufgaben ergänzt.

### Datenbank und Betrieb
- Datenbankmigrationen für persönliche Cloud-Freigaberechte und Download-Sichtbarkeit ergänzt.
- Diverse Darstellungs-, Rechte- und Navigationskorrekturen für die Agency-Oberfläche.

## Neueste ?nderungen ? 24.11.2026

- Agency-Backend um bearbeitbare SAL-Videos- und SAL-Music-Benutzerlisten und tabellarische Gruppen- und Channel?bersichten erweitert.
- K?nstlerprofile k?nnen mit SAL-Videos-Channels verkn?pft und auf freie Channels umverkn?pft werden.
- SAL Videos um Administrator-Nachahmung, Kanalverwaltung, Trailer und weitere Videovorschl?ge erweitert.

## SAL Agency / SAL Record

- **Künstlerwebsite:** Der Name bleibt auf einer Zeile und passt sich der verfügbaren Breite an. Veröffentlichte Alben und Singles erscheinen unter „Releases“ mit Cover, Titelliste und Audioplayer.

- **Künstlerwebsites:** Öffentliche Seiten unter `/@künstler-name` mit Profilbild, Bio, Linklisten, Kontaktformular per SMTP und SAL-Agency-Impressum.

- **Live Studio:** Vollständiges serverseitiges OBS Studio als optionaler Docker-Dienst. Admins können die Regie im Portal, im Vollbild oder in einem eigenen Tab öffnen.

- **SAL Cloud:** Upload-Dialog mit Drag-and-drop sowie Freigabedialog mit automatischem oder eigenem Link-Code. Ansichtsfreigaben für Audio und Video öffnen einen integrierten Player. Die Cloud-Dateien liegen dauerhaft im Projekt-Datenordner.
- **Künstler:** Profile öffnen als Dialog. Pro Künstler sind mehrere öffentliche Linklisten mit klickbezogener Herkunftsstatistik möglich.

- **Agenturnavigation:** Warteliste, Rep Mix und Kameras ausgeblendet.
- **Werbekanäle:** Eigene Agenturkonten und getrennte Künstlerkonten lassen sich optional über eine gehostete Freigabe verbinden. Pro Beitrag das gewünschte Veröffentlichungskonto und seine Kanäle auswählen.

- **Künstlerprofile:** Profilbilder und Logos hochladen, Kurzvorschau und „Über mich“ pflegen und Website, Musik- sowie Social-Media-Profile mit Symbolen verlinken.
- **Talk Room:** Separate Links für Gäste und OBS-Browserquellen. Eine eigene HTTPS-Einladungsdomain kann über `SAL_TALK_INVITE_URL` konfiguriert werden.

- **Navigation:** Shop-Verwaltung aus der oberen Agenturnavigation entfernt. Die linke Seitenleiste zeigt verwaltete Künstler als Kacheln.
- **Beiträge und Künstler:** Eigene Untermenüs für Übersicht, Erstellung und Verbreitung. Künstlerprofile können mit Bild, Genre und Website ergänzt werden. Die Künstlerbewerbung übernimmt Profildaten in einen neuen Beitrag.
- **Live Studio und Talk Room:** RTMP-/RTMPS-Ziele über datarhei Restreamer verwalten und VDO.Ninja-Gäste mit Einladung und Regieansicht im Portal empfangen.

- **Agenturmodus:** Die bisherige Portaloberfläche bleibt erhalten. Beiträge und Künstler ersetzen darin Retouren-Erfassung, Rechnungs-Erfassung und Auftrags-Status.
- **Beitragseditor:** SEO-Titel, Meta-Beschreibung und kanonische URL sowie Titel, Beschreibung und Vorschaubild für Social Media lassen sich pro Beitrag speichern und an den Versandanschluss übergeben.
- **Künstlermanagement:** Künstlerprofile mit Kontaktdaten und Notizen anlegen und bearbeiten.
- **News & Social Media:** Beiträge mit Suchbegriffen, Hashtags und Textvarianten je Kanal erstellen. Ausgewählte Kanäle einzeln oder gesammelt über Webhook-Anschlüsse bedienen. HTTPS-Endpunkte und API-Tokens lassen sich im Admin-Menü hinterlegen und testen.
- **SAL Radio und Live-Studio:** Musikbibliothek mit Upload und Browser-Player, Radio-Livestream, RTMP-Empfang für OBS und zeitlich begrenzte WebRTC-Einladungen für Gäste.
- **Docker:** Eigenes Compose-Projekt `sal-agency` mit separatem Netzwerk und eigenen Volumes. Die Weboberfläche nutzt HTTP 380 und HTTPS 3443. RTMP nutzt TCP 1936 und WebRTC UDP 8190.

## Version 8.5.5 (Aktuelles Release)

- **Name:** Das Portal verwendet den Standardnamen SAL Operation Suite. Bekannte alte Standardnamen werden aktualisiert.
- **Retouren:** Technik01 und Technik02 kennzeichnen laufende Vorgänge nach mehr als drei Tagen rot. Eine Übergabe setzt das Alter nicht zurück.
- **Auftragsstatus:** Admins können den Bearbeitungsbeginn von Rechnungspositionen und Retoureneinträgen korrigieren und einen Auftrag samt interner Historie, Fotos und Bearbeitungszeiten löschen.
- **Offene Rechnungen:** Mitarbeitende sehen eigene Entwürfe. Admins sehen alle Entwürfe mit dem zuständigen Benutzer.

## Version 8.5.4

### Rep-Mix
- Administratoren können einzelne Positionen sowie ganze aktive oder archivierte Paletten nach einer Bestätigung endgültig löschen. Positionsnummern verbleibender Geräte bleiben unverändert und gelöschte Nummern werden nicht erneut vergeben.
- Paletten können auch mit offenen Positionen manuell archiviert werden. Die Positionen bleiben erhalten und können nach dem Wiederöffnen weiterbearbeitet werden.

### Retouren-Erfassung
- Retourenformulare werden über „Retoure erfassen“ geöffnet; mehrere Entwürfe können gleichzeitig unabhängig bearbeitet und einzeln gebucht oder abgeschlossen werden.
- Eingaben und ausgewählte Fotos werden automatisch gespeichert. Eigene Entwürfe stehen links unter Technik01 und können dort wieder geöffnet oder verworfen werden. Für Fotos gilt ein Limit von 10 MB je Datei.
- Die Bearbeitungszeit läuft pro Entwurf auch im Hintergrund weiter, wird im Formular und links angezeigt und beim Buchen in der Historie gespeichert. Bei bereits vorhandenen Entwürfen beginnt die Zeit mangels älterem Startzeitpunkt beim letzten gespeicherten Stand.

### Shop-Verwaltung – Darstellung und Korrekturen
- **Shop-Aktivierung:** Das Kontrollkästchen zum Aktivieren und Deaktivieren öffentlicher Shops wird wieder korrekt angezeigt.
- **Produktbilder:** Unter „Sortiment → Artikel & Bestand“ können Produktbilder als PNG hochgeladen, ersetzt und entfernt werden. Sie erscheinen in allen Shops, denen der aktive Artikel zugeordnet ist; ohne Bild wird ein Platzhalter angezeigt.
- **Shop-Oberflächen:** Die Hardware- und Software-Themes zeigen kompaktere Produktkarten und passen sich kleineren Bildschirmen an.
- **Verwaltung:** Das Haupt- und Untermenü der Shop-Verwaltung ist im Inhaltsbereich zentriert.
- **Tests:** 34 Suite-Tests bestanden in getrennten Testläufen. Beide Shop-Themes wurden im Browser auf Desktop und Mobilgeräten mit Suche, Kategorien, Warenkorb und Kassenansicht geprüft. Zwei bestehende Tests der Windows-Diagnose schlugen unter Windows fehl; die Client-GUI wurde nicht getestet.
- **Bereinigung:** 38 regenerierbare Python-Cachedateien wurden entfernt. Nutzdaten und der Unterordner blieben erhalten.
- **Weiterhin offen:** Die vollständige Funktionsgleichheit mit den Shop-Vorlagen und echte Zahlungsabläufe sind nicht nachgewiesen. Vor öffentlichem Verkauf müssen insbesondere Zahlungsabwicklung, Sicherheit und rechtliche Anforderungen geprüft werden.

### Matrix-/Element-Testvorbereitung
- **Isolierter Teststack:** Unter `matrix-test` liegen Docker-Compose-Konfigurationen für Synapse und Element mit separatem Test-Volume und nur lokal erreichbaren Ports. Anmeldung, private Räume, Nachrichtenversand und lokale Benutzersuche wurden auf dem Testserver geprüft.
- **Nicht integriert:** Es gibt noch keine automatische Synchronisierung mit dem Suite-Chat, keine Suite-Anmeldung für Element und keine produktive Matrix-Einrichtung.

### Shop-Verwaltung – neue Ausbaustufe
- **Warenwirtschaft:** Kategorien und Hersteller, Artikel mit Preisen und gemeinsamen Lagerbeständen sowie gezielt freigebare Mitarbeiterberechtigung.
- **Shop-Mengenlimits:** Je Artikel und Shop kann die angezeigte und anfragbare Menge begrenzt werden; der gemeinsame Bestand wird dadurch nicht aufgeteilt.
- **Beispielshops:** Inaktive Hardware- und Software-Shops für GPC und FBS lassen sich mit eigenen Themes einrichten; Suche und Kategoriefilter stehen bereit.
- **Mehrere Shop-Seiten:** Eigene Artikelauswahl und Themes pro Shop; Demo-Artikel können bei Bedarf angelegt werden.
- **Kundenkonto und Checkout:** Registrierung und Anmeldung auch aus der Kasse, Profilbearbeitung sowie eigene Bestellungen mit Positionen und Zahlungsart. Der browserlokale Warenkorb wird im Shopmenü und in der Seitenleiste angezeigt.
- **Shop-Verwaltung:** Haupt- und Untermenüs strukturieren Shops, Sortiment und Vorgänge. Admins erhalten eine Kundenübersicht mit Bestellungen und können ein zufälliges Testkundenkonto erstellen.
- **Shop-Logos:** Admins können pro Shop ein PNG hochladen, austauschen oder entfernen. Die gewünschten Logos müssen zunächst hochgeladen werden.
- **Zahlungsarten:** Vorkasse per Überweisung ist vorgesehen; die Bankdaten werden in der Shop-Verwaltung hinterlegt. PayPal ist standardmäßig deaktiviert und benötigt separat konfigurierte API-Zugangsdaten.
- **Checkout-Bestellungen:** In der Shop-Verwaltung werden Kundenname, E-Mail, Positionen, Zahlungs- und Bestellstatus angezeigt. Es gibt eine Druckansicht, eine Druckmarkierung und ein Feld für die Rechnungsnummer.
- **Konfigurationserfassung:** Bestellpositionen können beim Speichern der Rechnungsnummer übernommen werden. Gerätetypen und technische Angaben müssen geprüft und ergänzt werden.
- **Bestellanfragen und interne Aufträge:** Anfragen bleiben unverbindlich. Nach manueller Übernahme wird der Bestand abgebucht; eine Stornierung vor Bearbeitungsbeginn bucht ihn einmalig zurück.
- **Teststand:** Shop-Integrationstests prüfen unter anderem Vorkasse, Kundenkonten und Berechtigungen. PayPal-Echtzahlungen und der vollständige Browserablauf sind nicht verifiziert. Keine automatische Bestell-E-Mail oder Rechnungserstellung; nicht öffentlich einsetzen, bevor Technik und Recht geprüft wurden. Einrichtung und Betriebsgrenzen: `docs/shop-verwaltung.md`.

## Version 8.5.3
- **Rechnungsentwürfe & Timer:** Die Rechnungserfassung startet ohne offenes Formular. Entwürfe speichern Formular und Bearbeitungszeit automatisch, laufen im Hintergrund weiter und sind seitenübergreifend im Seitenpanel erreichbar. Abbrechen verwirft den Entwurf.
- **Retouren-Abbruch:** Offene Retourenvorgänge lassen sich im Seitenpanel abbrechen. Sie verschwinden aus den offenen Vorgängen, bleiben aber als abgebrochener Eintrag in der Historie erhalten.
- **Admin-Auftragsbearbeitung:** Admins können Rechnungsnummer und Shop sowie Rechnungspositionen, Hardwaredaten und Retourendetails im Auftragsverlauf korrigieren. Zugehörige Datensätze werden mitgeführt; bereits verwendete Rechnungsnummern werden abgewiesen.
- **Shops & Firmendaten:** Oineus ist als Shop hinterlegt. Admins können Shops hinzufügen, deren Support-Kanal festlegen und Firmen-, Kontakt- und Bankdaten je Shop pflegen.
- **NetBIOS & SSL:** Standardname ist `SAL-SUITE`; Samba meldet den eingestellten Namen tatsächlich. Namen sind auf gültige NetBIOS-Zeichen und maximal 15 Zeichen begrenzt. Gespeicherte Namen und IP-Adressen bleiben bei Neustarts erhalten; der NetBIOS-Dienst startet nur, wenn die konfigurierte IP auf dem Host vorhanden ist.
- **HTTP-Zertifikatseinrichtung:** Eine gestaltete HTTP-Startseite bietet Zertifikatsdownload, SHA-256-Dateihash und einen HTTPS-Button. Andere HTTP-Aufrufe werden auf HTTPS umgeleitet. Die Webports sind auf 80/443 gesetzt; das Zertifikat wird für den NetBIOS-Namen und die Server-IP ausgestellt.

## Version 8.5.2
- **Lohnabrechnungs-Vorschau:** Neue, einseitige Brutto-/Netto-Vorlage mit Personal-, Steuer-, Sozialversicherungs-, Arbeitszeit-, Verdienst- und Bankdaten.
- **Mitarbeiter-Stammdaten:** Ergänzte Abrechnungsfelder lassen sich im persönlichen Profil pflegen; Änderungen werden weiterhin erst nach Freigabe durch Personalabteilung oder Admin wirksam.
- **Demo-PDF:** Personalabteilung und Admin können eine Vorschau mit ausdrücklich fiktiven Daten öffnen. Fehlende Steuer- und Sozialabgaben werden nicht durch erfundene Echtwerte ersetzt.

## Version 8.5.1
- **Kontoeinstellungen:** E-Mail-Adresse und Passwort lassen sich im Profilmenü ändern; Änderungen erfordern das aktuelle Passwort.
- **Personalprofil:** Abrechnungsrelevante Profildaten und Vergütung können Mitarbeiter zur Prüfung einreichen. Personalabteilung oder Admin genehmigen oder lehnen die Änderungen ab.
- **Verdienstbescheinigungen:** Personalabteilung und Admin erstellen monatliche PDF-Bescheinigungen anhand erfasster Nettoarbeitszeit und Stundenlohn; bei Festgehalt gilt das hinterlegte Monatsgehalt.
- **Arbeitsverträge:** Personalabteilung und Admin hinterlegen PDF-Verträge im Admin-Menü. Beschäftigte sehen den eigenen Vertrag und die eigenen Verdienstbescheinigungen im Profil.

## Version 8.5
- **Mitarbeiterprofil:** Profilbild mit Standard-Avatar, persönliches Profilmenü, Nachrichten-Link und persönlicher Geräte- und Vorgangsstatistik.
- **Urlaub & Abwesenheit:** Mitarbeiter können Urlaubsanträge stellen und offene Anträge zurückziehen sowie Krankheitszeiträume ohne Diagnoseangaben melden. Admins verwalten individuelle Urlaubsansprüche und genehmigen oder lehnen Anträge ab; Arbeitstage werden von Montag bis Freitag gezählt.
- **Mitarbeiteranfragen:** Anfragen an das Unternehmen oder eine Abteilung sowie Arbeitszeugnis-Anfragen können eingereicht und im Admin-Bereich bearbeitet und beantwortet werden.
- **Hilfe & FAQ:** Eigener Admin-Menüpunkt zum Bearbeiten der Prüfliste und der häufigen Fehler und Lösungen.
- **Administration:** Administratorkonten sind vor dem Löschen geschützt; Nummerierungen bei Roadmap- und Serversteuerungs-Menüpunkten wurden entfernt.
- **Projektordner:** Projektverzeichnis auf `SAL-Operation-Portal-V8.5` umbenannt.

## Version 8.4
- **Live-Erfassung, Statistik & Roadmap:** Die erfassten Rechnungspositionen aktualisieren sich automatisch. Die Statistik weist Rechnungen und Retouren getrennt aus. Die Projekt-Roadmap lässt sich über einen Footer-Link als interaktives Popup öffnen und im Admin-Menü bearbeiten.
- **Auftrags-Status:** Die Übersicht kennzeichnet Vorgänge als Rechnung, Retoure oder beides. Administratoren können Rechnungspositionen inklusive Hardwaredaten und Notiz direkt dort korrigieren.
- **Aufgabenverwaltung & Live-Abgleich:** Mitarbeiter können eigene Aufgaben mit Unteraufgaben und Zieldatum/Uhrzeit verwalten. Administratoren sehen Fortschritt und Aufgaben aller Mitarbeiter, können Aufgaben bearbeiten oder verschieben. Aufgabenstatus und Rep-Mix aktualisieren sich automatisch, ohne aktive Eingaben zu überschreiben.
- **Rechnungs-Timer & Erfassungs-UX:** Jede Rechnung erhält einen eigenen Timer, dessen Bearbeitungszeit pro Rechnungsnummer gespeichert und angezeigt wird. Speichern-Buttons sind rechts ausgerichtet; RAM-/SSD-Schnellwahl bezieht sich auf die zuletzt aktive Gerätezeile.
- **Parallele Rechnungs-Erfassung:** Mehrere Rechnungsformulare können gleichzeitig bearbeitet und einzeln gespeichert werden; jedes Formular verwaltet seine eigenen Gerätepositionen.
- **AJAX Bild-Popup (Lightbox-Modal):** Hochgeladene Gerätefotos in der Retouren-Erfassung sowie gesendete Bilder im Gruppen- und Direkt-Chat öffnen sich ab sofort per Klick als kompaktes, interaktives **AJAX-Popup-Fenster** direkt auf der Seite statt in einem neuen Browser-Tab.
- **Live-Metadaten & Schnellaktionen im Popup:** Das Bild-Popup lädt per `/api/image_info` live die Bilddetails (Kategorie Eingang/Ausgang, Rechnungsnummer, Bearbeiter, Zeitstempel, Dateigröße) und bietet einen **Zoom-Umschalter**, einen direkten **Download-Button** sowie das Schließen per `ESC`-Taste oder Hintergrundklick.

## Version 8.3
- **Neues Branding:** Umbenennung des Gesamtsystems in **SAL Operations Suite V8.3**.
- **Live-Changelog auf dem Login-Screen:** Anzeige der aktuellen Versionshistorie direkt neben der Anmeldemaske, geladen aus `CHANGELOG.md`.
- **Anpassbarer System-Footer & AJAX-Popup:** Neuer globaler Footer (*„Ein Projekt von SAL Suite Maintainer & der GPC GmbH“*) mit direktem Link zum Changelog-Popup (AJAX-Modal ohne Seiten-Reload).
- **Admin-Menü „🎨 10. Branding & Changelog“:** Projektname, Versionsnummer, Footer-Text und der Inhalt der `CHANGELOG.md` lassen sich direkt im Browser bearbeiten und speichern.

## Version 8.2
- **Dynamischer Plugin-Manager (`modules/plugin_manager.py`):** Automatischer Scanner für `/app/plugins/` mit ZIP-/Python-Upload, Aktivieren/Deaktivieren und Live-Einbindung.
- **Server-Steuerung (`plugins/server_control.py`):** SSH-basierte Fernsteuerung (Start, Stop, Restart) für Proxmox-Nodes, LXC-Container und Linux-Server direkt aus dem Admin-Panel.
- **RTSP-Frame-Engine & ZoneMinder-Support:** Asynchrones Laden der Kamerakacheln ohne Seitenverzögerung, Unterstützung für ZoneMinder-MJPEG-Streams sowie Low-Latency FFmpeg-Konvertierung.

## Version 8.1
- **Vertikales Admin-Bearbeitungsmenü:** Übersichtliches Seitenmenü links im mittleren Arbeitsbereich (`.admin-workspace`).
- **Kamera-Überwachung (`modules/cams.py`):** Frei definierbare Abteilungs-Gruppen, Live-View-Page mit Abteilungsfiltern und Vollbild-Umschaltung.
- **Erweiterte Benutzerverwaltung:** Formular zum Anlegen neuer Benutzer inkl. Checkboxen für erlaubte Menüs und Chat-Gruppen.

## Version 8.0
- **Mini-Cloud & Euro-Office Integration (`modules/cloud.py`):** Ordnerverwaltung, granulare Zugriffsrechte, externe Freigabelinks und gemeinsames Live-Bearbeiten von Word-, Excel- und PowerPoint-Dateien.
- **Rep-Mix Paletten-Fix:** Zuverlässiges Abschließen und Wiederöffnen von Paletten durch Administratoren.

## Version 1.0 – 7.0
- **Kernmodule:** Retouren-Erfassung mit Multi-Foto-Upload & PRIO-Sortierung, Serien-Rechnungsbau (300er Tagesziel), Rep-Mix Paletten-Workflow, Stempeluhr-Arbeitszeiterfassung, 1:1- & Gruppen-Chat (inkl. Matrix-Bridge) sowie NetBIOS/WSDD-Integration.
