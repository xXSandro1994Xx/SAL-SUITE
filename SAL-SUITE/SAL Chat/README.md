# SAL Chat (Python / FastAPI + WebRTC SPA)

Moderner, zentraler Echtzeit-Chat- und Audio-/Video-Call-Dienst der **SAL Unternehmensgruppe**, nahtlos vernetzt mit **SAL Operation Suite (SAL Agency)**, **SAL Videos**, **SAL Music** und **SAL Social**.

## Highlights
- **Modernes, aufgeräumtes Single-Page-Design (Light & Dark Mode):**
  - **0 Seiten-Neuladen:** Anmeldung, Registrierung, Suite-SSO, Profil-/Kanalwechsel, Nachrichten, Reaktionen, Antworten, Threads, Gruppenverwaltung und Administration laufen zu 100 % per WebSocket (`/ws`) und AJAX (`/api/*`).
  - **Direktes Inline-Bearbeiten:** Eigene Nachrichten (`✏️`), Gruppennamen & -beschreibungen, Ordner/Spaces sowie das eigene Profil (`@Handle`, Titel, Bio, Links, Avatar & Banner) direkt an Ort und Stelle bearbeiten.
  - **Übersichtliche Nachrichten-Darstellung:** Automatische 5-Minuten-Gruppierung aufeinanderfolgender Nachrichten und dezente Hover-Aktionsleiste statt dauerhaft sichtbarer Button-Leisten.
- **Audio-Calls & Video-Chats (Einzel- & Gruppenchats):**
  - WebRTC Audio- und Video-Anrufe in **1:1-Direktchats** sowie **Mehrparteien-Gruppenchats** (adaptives Video-Grid + Klick-Spotlight).
  - Echtzeit-Anruf-Popup mit WebAudio-Klingelton (`📞 Mit Audio annehmen`, `🎥 Mit Video annehmen`, `✕ Ablehnen`) sowie Beitritts-Banner für laufende Gruppenanrufe.
  - Mikrofon-Mute, Kamera-Umschaltung (auch während eines laufenden Audio-Calls), Bildschirmfreigabe (`Screen Share`), Live-Gerätewechsel und **schwebende Mini-Call-Leiste** zum Weiterchatten während des Gesprächs.
  - Optionaler eigener TURN-Server direkt in der Inline-Verwaltung (`⚙ Verwaltung → Allgemein & TURN`) hinterlegbar.
- **Plattformübergreifende Vernetzung:**
  - **SAL Suite SSO:** `/api/auth/suite-start` & `/agency/chat-identity`.
  - **Multi-Identity-Switcher:** Runder Schnellwechsler oben rechts für verknüpfte **SAL Music Artists**, **SAL Videos Channels** und **SAL Social Fanpages**.
  - **Interne Plattform-Client-API:** `POST /internal/client/{video|music|social}/{contacts|history|send}` (Port `8000` mit Netzwerk-Alias `sal-chat-python` sowie Port `80` als `sal-chat`).

## Start im SAL-Agency Hauptstack
Im Hauptordner `SAL-Agency`:
```bash
docker compose up -d --build suite sal-chat sal-social
```
Bestehende PostgreSQL-Daten im Volume `sal-chat_chat-data` werden beim Start automatisch und verlustfrei migriert.

## Tests lokal ausführen
```powershell
& "SAL Video\.venv\Scripts\python.exe" -m unittest discover -s "SAL Chat\tests" -v
```
