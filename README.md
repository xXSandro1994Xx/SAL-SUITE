# SAL AI Studio V2 (Ubuntu 22.04 / 24.04 LXC Edition)

Saubere, schlanke Ubuntu-LXC-Edition der **SAL AI Suite** ohne Altlasten (Python 3.12, FastAPI, Vanilla SPA, PostgreSQL 16, CUDA GPU-Beschleunigung & Externe REST-API v1).

## Enthalten
- **Text / Chat & Coding KI** (Gemini-ähnlicher multimodaler Streaming-Chat, Langzeitgedächtnis, Ollama / DeepSeek V4.1 Flash / Qwen3 + Magnitude NVMe/SSD-Offload)
- **Bild-KI** (FLUX.2 Klein 4B / SDXL / OpenAI, inkl. Training auf deine ChatGPT-Vorlagen & eigenes Aussehen aus Profildaten)
- **Musik-Generierung & KI-Remix** (ACE-Step 1.5, KI-Songtexte, Künstler-Stil-Training auf eigene Songs, Eigene-Stimme-Analyse, SAL Music SSO & direkter Album-Export)
- **Musik-Aufnahme-Studio (DAW)** (Mehrspur-Editor, GPU-Stemtrennung `onnxruntime-gpu`, GPU-Audio-DSP für Auto-Tune/EQ/Echo/Hall/Mastering, komplette Dateiverwaltung für Aufnahmen & Projekte)
- **Video-KI Studio** (Wan 2.1, LTX-Video, SDXL, Vegas-Editor, Musikvideo-Storyboard, NVMe-SSD-Offloading)
- **Externe REST-API v1 (`/api/v1/*`)** mit API-Keys für SAL Agency, SAL Music, SAL Video, SAL Chat & SAL Social

---

## Schnellstart auf Ubuntu LXC (Proxmox)

### 1. Optional: GPU auf dem Proxmox-Host an den LXC durchreichen
```bash
chmod +x setup-ubuntu-lxc.sh
./setup-ubuntu-lxc.sh --gpu-only
```
*(Erkennt den Proxmox-Host automatisch, trägt die NVIDIA-Passthrough-Zeilen in `/etc/pve/lxc/<CTID>.conf` ein und nennt den Reboot-Befehl.)*

### 2. Im Ubuntu 22.04 / 24.04 LXC komplett einrichten
```bash
chmod +x setup-ubuntu-lxc.sh sal-ai-ctl.sh
./setup-ubuntu-lxc.sh
```
Der Assistent richtet nacheinander ein:
1. **GPU & CUDA Check** (installiert im LXC nur passende Userland-Pakete ohne Kernelmodul)
2. **PostgreSQL 16** (nativ, ohne `su`-Expiry-Fehler, inkl. `.env`)
3. **Python 3.12 (`uv`) + FastAPI** + erstes Admin-Konto
4. **KI-Runtimes & Modelle** (Ollama Chat/Coding, ACE-Step 1.5 CUDA mit `$ORIGIN`-RPATH, FLUX.2 + DAW GPU, Video-KI)
5. **systemd-Autostart** (`sal-ai-studio.service`)

---

## Dienst-Steuerung (`sal-ai-ctl.sh`)
```bash
./sal-ai-ctl.sh start            # Alle Dienste starten + GPU/RAM/SSD-Dashboard
./sal-ai-ctl.sh stop             # Alle Dienste stoppen
./sal-ai-ctl.sh restart          # Alle Dienste neu starten
./sal-ai-ctl.sh status           # Live-Status aller Dienste, Ports, GPU, RAM & NVMe
./sal-ai-ctl.sh logs             # Letzte Log-Zeilen (FastAPI, ACE-Step, Ollama)
./sal-ai-ctl.sh setup-postgres   # PostgreSQL neu einrichten & SQLite migrieren
./sal-ai-ctl.sh gpu-check        # GPU-Passthrough-Diagnose
./sal-ai-ctl.sh create-api-key "SAL Agency"  # Neuen API-Key für einen Dienst erzeugen
```

---

## Externe REST-API v1 (`/api/v1/*`) für andere SAL-Dienste

API-Schlüssel können im Browser unter **Profil → 🔑 Externe API-Anbindung** oder per CLI (`./sal-ai-ctl.sh create-api-key "SAL Chat"`) erstellt werden.  
Swagger-Dokumentation: `http://<LXC-IP>:8765/docs`

### Beispiel: OpenAI-kompatibler Chat-Aufruf
```bash
curl -X POST http://<LXC-IP>:8765/api/v1/chat/completions \
  -H "Authorization: Bearer sal_ai_DEIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Schreibe einen kurzen Intro-Text für SAL Music."}]}'
```

### Beispiel: Musik-Generierung starten & abfragen
```bash
curl -X POST http://<LXC-IP>:8765/api/v1/music/generate \
  -H "Authorization: Bearer sal_ai_DEIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"title":"Nachtfahrt","style":"modern german pop, punchy beat","vocal_language":"de","use_artist_profile":true}'
```
