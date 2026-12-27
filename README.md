<p align="center">
<img src="https://github.com/xXSandro1994Xx/SAL-SUITE/blob/main/assets/sal%20suite%20logo.jpeg?raw=true" width="300" height="300" alt="Logo" />

# SAL Suite v2.0.0 (Open-Source Self-Hosted Release)
<img src="https://github.com/xXSandro1994Xx/SAL-SUITE/blob/main/assets/sal%20suite%20banner.jpeg?raw=true" width="1200" height="500" alt="Banner" />
</p>

Die Idee hinter der **SAL Suite** war von Anfang an einfach: eine zusammenhängende, selbst gehostete Plattform-Anwendung für verschiedene Lebens- und Arbeitsbereiche unter einem Dach – statt vieler isolierter Insellösungen. Mit zentralem **SAL Backend**, eigenständigem **SAL Artist Studio**, **Single Sign-On (SAL SSO)**, Video-/Livestreaming, Musik-Plattform, Echtzeit-Chat, Cloud, Fotogalerie, sozialem Netzwerk und integriertem **RDP-Remote-Desktop-Modul** ist sie komplett über **Docker Compose** vorkonfiguriert, föderationsfähig und mobil-optimiert.

> **Version & Dokumentation:** `v2.0.0` ([VERSION](VERSION)) · [CHANGELOG.md](CHANGELOG.md) · [ROADMAP.md](ROADMAP.md) · [LICENSE](LICENSE) · [.env.example](.env.example) · [docker-compose.yml](docker-compose.yml)

---

## Enthaltene Plattformen & Module (inkl. RDP)

| Modul | Beschreibung & Reifegrad | Standard-Pfad (NetBIOS / ohne Subdomains) | Reservierte Subdomain (bei echter Domain) | Dokumentation, Changelog & Roadmap |
| :--- | :--- | :--- | :--- | :--- |
| **SAL Agency** | Zentrales Backend (Benutzer-, Plattform-, Künstlerverwaltung, Kalender, Passwortmanager, Notizen, Aufgaben) | `/` | `agency.<domain>` | [Changelog](app/CHANGELOG.md) · [Roadmap](app/roadmap.md) · [Doku (.docx)](app/DOKUMENTATION_SAL_Agency_und_SSO.docx) |
| **SAL SSO** | Zentrales Single Sign-On Portal für alle verknüpften Dienste | `/sso` | `sso.<domain>` | [Changelog](app/CHANGELOG.md) · [Roadmap](app/roadmap.md) · [Doku (.docx)](app/DOKUMENTATION_SAL_Agency_und_SSO.docx) |
| **SAL Videos** | Video-Hosting-, Channel- & Livestream-Plattform (inkl. MediaMTX & Restreamer), ressourcenschonende Speicheroptimierung & modulübergreifende Dateiverknüpfung statt doppelter Speicherung — **bereits weit fortgeschritten** | `/SALVideos/` | `videos.<domain>` | [Changelog](SAL%20Video/CHANGELOG.md) · [Roadmap](SAL%20Video/ROADMAP.md) · [Doku (.docx)](SAL%20Video/DOKUMENTATION_SAL_Videos.docx) |
| **SAL Music** | Musik-Streaming-, Release- & Artist-Plattform — **muss noch einiges optimiert werden** | `/SALMUSIC/` | `music.<domain>` | [Changelog](SAL%20Music/CHANGELOG.md) · [Roadmap](SAL%20Music/ROADMAP.md) · [Doku (.docx)](SAL%20Music/DOKUMENTATION_SAL_Music.docx) |
| **SAL Chat** | Echtzeit-Chat-Plattform (Gruppen, Direktnachrichten, Medien) | `/SALChat/` | `chat.<domain>` | [Changelog](SAL%20Chat/CHANGELOG.md) · [Roadmap](SAL%20Chat/ROADMAP.md) · [Doku (.docx)](SAL%20Chat/DOKUMENTATION_SAL_Chat.docx) |
| **SAL Cloud** | Cloud-Frontend für Endnutzer (Dateien, Freigaben, CalDAV/CardDAV) — **steht noch weit am Anfang der Entwicklung** | `/SALCloud/` oder `/Cloud/` | `cloud.<domain>` | [Changelog](SAL%20Cloud/CHANGELOG.md) · [Roadmap](SAL%20Cloud/ROADMAP.md) · [Doku (.docx)](SAL%20Cloud/DOKUMENTATION_SAL_Cloud.docx) |
| **SAL Pictures** | Foto- & Galerie-Plattform (SAL Photos) | `/SALPhotos/` oder `/SALPictures/` | `photos.<domain>` | [Changelog](SAL%20Pictures/CHANGELOG.md) · [Roadmap](SAL%20Pictures/ROADMAP.md) · [Doku (.docx)](SAL%20Pictures/DOKUMENTATION_SAL_Pictures.docx) |
| **SAL Social** | Soziales Netzwerk mit Profilen, Gruppen & Fanpages | `/SALSocial/` | `social.<domain>` | [Changelog](SAL%20Social/CHANGELOG.md) · [Roadmap](SAL%20Social/ROADMAP.md) · [Doku (.docx)](SAL%20Social/DOKUMENTATION_SAL_Social.docx) |
| **SAL Backend** | Eigenständige Admin-Zentrale (Docker-Steuerung, Benutzer anlegen/bearbeiten/verknüpfen, Channel-/Artist-/Label-/Fanpage-Verknüpfung, Roadmap & Changelog, SSO-Zwang, Branding/SEO, Föderation, Lizenz- & Wartungsmodus, SAL Chat) | `/SALBackend/` | `backend.<domain>` | [README](SAL%20Backend/README.md) · [Changelog](SAL%20Backend/CHANGELOG.md) · [Roadmap](SAL%20Backend/ROADMAP.md) |
| **SAL Artist** | Eigenständiges Künstler- & Label-Portal (Künstler-Websites inkl. eigener Domains, Shop, News Pro, Kummerkasten, Forum, Galerie, Musik-Releases inkl. recordJet-Export, Video-Verwaltung, recordJet-Style Streaming-Statistiken, SAL Chat) | `/Artist/` oder `/SALArtist/` | `artist.<domain>` | [README](SAL%20Artist/README.md) · [Changelog](SAL%20Artist/CHANGELOG.md) · [Roadmap](SAL%20Artist/ROADMAP.md) |
| **SAL GitHub** | Eigener selbst gehosteter Git-Server (PostgreSQL, Git Smart-HTTP `clone`/`pull`/`push`, Code-Browser, Commits, Issues, SAL SSO & automatische/1-Klick GitHub.com-Spiegelung) | `/GIT/` oder `/SALGit/` | `git.<domain>` | [README](SAL%20GitHub/README.md) · [Changelog](SAL%20GitHub/CHANGELOG.md) · [Roadmap](SAL%20GitHub/ROADMAP.md) |
| **SAL RDP** | Remote-Desktop-Modul für Fernzugriff auf verwaltete Systeme / Sessions | `/SALRDP/` | `rdp.<domain>` | integriert in [SAL Agency](app/DOKUMENTATION_SAL_Agency_und_SSO.docx) |

---

## Architektur-Highlights & Entwicklungsstand (v2.0.0)

- **Zentrale Daten- & Datenbankstruktur (`./SAL DATA/<Anwendungsname>/`):** Alle Nutzerdaten, Uploads, Medien und PostgreSQL-Datenbanken (`./SAL DATA/<Anwendungsname>/DB`) liegen strikt getrennt vom Programmcode. Updates erfolgen verlustfrei durch einfaches Aktualisieren der App-Ordner.
- **Zentrale Versionierung (`VERSION`):** Eine einzige schreibgeschützt gemountete `VERSION`-Datei im Hauptordner (`2.0.0`) steuert die Versionsanzeige im Footer aller Plattformen inkl. SHA-256 Code-Fingerprint & Git-Commit-Prüfung.
- **Instanz-Föderation & Multi-Instanz-Betrieb:** Mehrere SAL-Suite-Instanzen können über `name@instanz-adresse` miteinander chatten sowie Video-Channels und Musik-Kataloge direkt ohne Weiterleitung lokal abspielen.
- **Speicher- & Ressourcenoptimierung:** Gerade bei der Video-Plattform setzen Speicheroptimierungsmodule auf Verknüpfungen (Referenzen/Links) zwischen den Modulen, damit Medien- und Projektdateien nicht doppelt abgelegt werden und Festplatten sowie I/O geschont bleiben.
- **Reifegrad der Module:**
  - **SAL Videos, SAL Backend & SAL Artist** sind bereits weit fortgeschritten.
  - **SAL Music** bietet ein modernes Cover-Grid mit AJAX-Popup-Bearbeitung im Artist Studio und wird weiter optimiert.
  - **SAL Cloud** befindet sich noch in der frühen Entwicklungsphase.

---

## Android-Apps & Windows-Anwendungen (In Entwicklung)

Zusätzlich zur mobil-optimierten Web-Oberfläche befinden sich native Client-Anwendungen für **Android** und **Windows** aktiv in der Entwicklung:

- **Android-Apps (In Entwicklung):** Erste experimentelle Test-Versionen für **SAL Video**, **SAL Music**, **SAL Chat**, **SAL Cloud** und **SAL Remote** sind in Arbeit (u. a. mit SAL SSO-Login, Offline-Medien und mobilem Zugriff).
- **Windows-Anwendungen (In Entwicklung):** Erste Test-Clients für **SAL Cloud** (Desktop-Synchronisation & virtuelles Laufwerk) sowie **SAL Remote** (Fernwartungs-Agent) befinden sich in der frühen Entwicklungsphase.
- **Hinweis:** Die nativen Clients sind derzeit **noch nicht für den Produktiveinsatz gedacht** und werden separat weiterentwickelt, sobald sie stabil sind.

---

## Verwendete Open-Source-Software & Eigenentwicklungen

Die SAL Suite kombiniert bewährte Open-Source-Infrastruktur mit komplett eigenentwickelten Web-Plattformen.

### Eingesetzte Open-Source-Komponenten
| Projekt | Einsatzzweck in der SAL Suite |
| :--- | :--- |
| **[Docker](https://www.docker.com/) & Docker Compose** | Container-Betrieb und zentrale Orchestrierung aller Dienste |
| **[Nginx](https://nginx.org/)** | Integrierter Reverse-Proxy, TLS-Terminierung sowie Pfad- & Subdomain-Routing |
| **[PostgreSQL](https://www.postgresql.org/)** (16 & 17) | Relationale Datenbanken für alle Module |
| **[MediaMTX](https://github.com/bluenviron/mediamtx)** | Medien- & Livestreaming-Server für RTMP, WebRTC (WHIP) und HLS |
| **[datarhei Restreamer](https://github.com/datarhei/restreamer)** | Multistreaming- & Restreaming-Engine für Livestreams |
| **[Radicale](https://radicale.org/)** | CalDAV- & CardDAV-Server für Kalender und Adressbücher (`calendar-service`) |
| **[FFmpeg](https://ffmpeg.org/)** | Video-/Audio-Verarbeitung, Transkodierung und ressourcenschonende Medienkomprimierung |
| **[FastAPI](https://fastapi.tiangolo.com/), [Flask](https://flask.palletsprojects.com/), [SQLAlchemy](https://www.sqlalchemy.org/), [Uvicorn](https://www.uvicorn.org/), [Gunicorn](https://gunicorn.org/)** | Python-Web-Frameworks, ORM und ASGI/WSGI-Server |
| **[faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Pillow](https://python-pillow.org/), PyJWT, bcrypt, Argon2** | Optionale Audio-Transkription, Bild-/Thumbnail-Verarbeitung und sichere Authentifizierung |

### Eigenentwickelte Plattformen (Selbst gehostete Alternativen)
Alle Endnutzer-Plattformen wurden als unabhängige, datenschutzfreundliche Eigenentwicklungen umgesetzt – inspiriert von bekannten Diensten, aber ohne Tracking und unter eigener Kontrolle:

- **SAL Videos** – eigenentwickelte Video- & Livestream-Plattform *(selbst gehostete Alternative zu YouTube / Twitch)*
- **SAL Music** – eigenentwickelte Musik-Streaming- & Artist-Plattform *(selbst gehostete Alternative zu Spotify / SoundCloud)*
- **SAL Social** – eigenentwickeltes soziales Netzwerk mit Profilen, Gruppen & Fanpages *(selbst gehostete Alternative zu Facebook / Instagram)*
- **SAL Chat** – eigenentwickelter Echtzeit-Messenger *(selbst gehostete Alternative zu WhatsApp / Telegram)*
- **SAL Cloud** – eigenentwickeltes Cloud-Dateifrontend *(selbst gehostete Alternative zu Google Drive / OneDrive)*
- **SAL Pictures (SAL Photos)** – eigenentwickelte Web-Fotogalerie *(selbst gehostete Alternative zu Google Fotos)*
- **SAL Agency, SAL SSO & SAL RDP** – eigenentwickeltes zentrales Verwaltungs-Backend mit Single Sign-On, Künstlerverwaltung, Passwortmanager, Notizen, Aufgaben und Fernwartung

---

## Voraussetzungen

- **Docker** (ab 24+) & **Docker Compose v2** (`docker compose`) — werden unter Linux bei Bedarf automatisch durch `./setup.sh` installiert
- Empfohlen: Linux-Server (Ubuntu/Debian) oder Windows mit Docker Desktop, mind. 4 GB RAM

---

## Schnellstart (Herunterladen & Einrichten)

### Linux / macOS
```bash
mkdir -p SAL-SUITE
cd SAL-SUITE
git clone https://github.com/xXSandro1994Xx/SAL-SUITE.git .
chmod +x setup.sh sal-suite.sh start.sh stop.sh status.sh update.sh uninstall.sh
./setup.sh
```

### Windows (PowerShell)
```powershell
mkdir SAL-SUITE
cd SAL-SUITE
git clone https://github.com/xXSandro1994Xx/SAL-SUITE.git .
.\sal-suite.ps1 setup
```

### Verwaltung, Updates & Zurücksetzen
```bash
./start.sh      # Alle Dienste starten
./stop.sh       # Alle Dienste sauber stoppen
./status.sh     # Container-Status, IP, NetBIOS (SAL-SUITE) & URLs anzeigen
./update.sh     # Updates per Git ziehen, neu bauen & ohne Datenverlust neu starten
./uninstall.sh  # Komplette Deinstallation / Werksreset auf den Zustand vor ./setup.sh
```

---

## Über den Autor – Der Kopf hinter dem Projekt

<table>
  <tr>
    <td width="110" valign="top">
      <img src="https://github.com/xXSandro1994Xx/SAL-SUITE/blob/main/assets/SAL.jpeg?raw=true" width="96" alt="Sandro Salvatore" />
    </td>
    <td>
      <h3>Sandro Salvatore</h3>
      <p><strong>IT-Systemelektroniker · Open-Source-Entwickler &amp; Self-Hosting-Enthusiast</strong></p>
      <p>
        Ich bin IT-Systemelektroniker und bastle als Hobby leidenschaftlich gerne an eigenen Server-Strukturen,
        Netzwerken und neuen Software-Lösungen. Mit der <strong>SAL Suite</strong> möchte ich zeigen, dass man
        nicht auf die großen Plattformen von Google, Meta oder Microsoft angewiesen sein muss.
      </p>
      <p>
        Ich bin klar gegen Kommerzialisierung und Datensammelwut im Netz. Mein Ziel ist es, mit dieser
        Open-Source-Software mehr unabhängige, freie und selbst gehostete Alternativen zu schaffen –
        technisch durchdacht, ressourcenschonend und für jeden nachvollziehbar.
      </p>
    </td>
  </tr>
</table>
