# SAL Artist – Künstler- & Label-Portal der SAL Suite

**SAL Artist** ist das eigenständige Studio-Portal für Künstlerinnen, Künstler und Musiklabels innerhalb der **SAL Suite**. Statt sich durch das umfangreiche Agentur-Backend zu navigieren, verwalten Künstler hier gebündelt ihr Profil, ihr Label, ihre eigene Künstler-Website sowie ihre **Musik-Releases** und **Video-Releases**.

## Architektur-Prinzip (Keine Doppel-Speicherung)

- **Musik-Releases** liegen ausschließlich auf **SAL Music** und werden direkt über die interne SAL-Music-API gelesen und hochgeladen.
- **Video-Releases** liegen ausschließlich auf **SAL Videos** und werden direkt über die interne SAL-Videos-API verwaltet und hochgeladen.
- **Künstler-Websites** werden zentral verwaltet und per API an **SAL Agency** angebunden.

## Funktionsumfang

- **Künstlerprofil & Label:** Pflege von Künstlername, Label-Name, `@Handle`, Kurzbiografie, ausführlichem Infotext, Land sowie Links zu Website, Social Media und SAL Social Fanpage – direkt synchronisiert mit SAL Music.
- **Künstler-Website:** Konfiguration von Website-Titel, Tagline, Domain/Subdomain, Farbtheme, Biografie und Kontakt-E-Mail.
- **Musik-Releases (via SAL Music API):** Live-Übersicht über Künstler, Alben/Singles und Tracks sowie direkter Audio-Upload zu SAL Music.
- **Video-Releases (via SAL Videos API):** Live-Übersicht über Kanäle und Videos sowie direkter Video-Upload und Titel-/Status-Pflege auf SAL Videos.

## Konfiguration (Umgebungsvariablen)

| Variable | Beschreibung | Standard |
| :--- | :--- | :--- |
| `SAL_SESSION_SECRET` | Geheimer Schlüssel für signierte Studio-Sessions | *(aus `.env`)* |
| `SAL_SUITE_SSO_SECRET` | Gemeinsames SSO-Secret mit SAL Agency | *(aus `.env`)* |
| `SAL_VIDEO_SSO_SECRET` | Internes API-Secret für SAL Videos | *(aus `.env`)* |
| `SAL_MUSIC_API_KEY` | Interner API-Schlüssel für SAL Music | *(aus `.env`)* |
| `SAL_MUSIC_INTERNAL_URL` | Interne API-Adresse von SAL Music | `http://sal-music:8000` |
| `SAL_VIDEO_INTERNAL_URL` | Interne API-Adresse von SAL Videos | `http://sal-videos:8000` |
| `SAL_AGENCY_INTERNAL_URL` | Interne API-Adresse von SAL Agency | `http://suite:8081` |

## Schnellstart (Standalone)

```bash
docker build -t sal-artist .
docker run -d -p 8091:8000 \
  -e SAL_ADMIN_USERNAME=admin \
  -e SAL_INITIAL_ADMIN_PASSWORD=SicheresPasswort123 \
  sal-artist
```
