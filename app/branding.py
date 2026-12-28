"""Zentrale Branding- und Pfad-Konfiguration für SAL AI.

Alle UI-Titel, Assets und Abwärtskompatibilitäts-Pfade werden hier gebündelt,
damit bestehende Installationen (data/music.db, data/songs/) ohne Datenverlust
weiterlaufen und Branding-Werte per Umgebungsvariable überschrieben werden können.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

APP_NAME: str = os.environ.get("SAL_AI_APP_NAME", "SAL AI Studio").strip() or "SAL AI Studio"
SHORT_NAME: str = os.environ.get("SAL_AI_SHORT_NAME", APP_NAME).strip() or APP_NAME
TAGLINE: str = os.environ.get(
    "SAL_AI_TAGLINE",
    "Lokale KI-Suite für Chat, Musik, Studio-DAW, Bild-KI & Video",
).strip()
ICON_URL: str = os.environ.get("SAL_AI_ICON_URL", "/static/sal-icon.png").strip() or "/static/sal-icon.png"
ASSETS_DIR: Path = Path(os.environ.get("SAL_AI_ASSETS_DIR", str(ROOT / "assets"))).expanduser()
ICON_FILE: Path = ROOT / "static" / "sal-icon.png"


def resolve_data_dir() -> Path:
    """Datenverzeichnis auflösen (Standard: <repo>/data, voll abwärtskompatibel)."""
    override = os.environ.get("SAL_AI_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return ROOT / "data"


def resolve_db_path(data_dir: Path | None = None) -> Path:
    """SQLite-Datenbankpfad mit sicherer Migrations-/Alias-Logik.

    Priorität:
    1. Explizite Env-Variable SAL_AI_DB_PATH
    2. Bestehende Legacy-Datenbank data/music.db (damit Songs, Accounts & Settings erhalten bleiben)
    3. Optional vorhandene data/sal-ai.db
    4. Standardmäßig data/music.db für maximale Kompatibilität mit bestehenden Skripten/Backups
    """
    explicit = os.environ.get("SAL_AI_DB_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    base = data_dir or resolve_data_dir()
    legacy = base / "music.db"
    modern = base / "sal-ai.db"
    if modern.exists():
        return modern
    if legacy.exists():
        return legacy
    return modern


def resolve_songs_dir(data_dir: Path | None = None) -> Path:
    """Standard-Song-Ordner (abwärtskompatibel zu data/songs)."""
    override = os.environ.get("SAL_AI_SONGS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return (data_dir or resolve_data_dir()) / "songs"


def branding_payload() -> dict:
    """Öffentliche Branding-Metadaten für Login- und Hauptoberfläche."""
    return {
        "app_name": APP_NAME,
        "short_name": SHORT_NAME,
        "tagline": TAGLINE,
        "icon_url": ICON_URL,
        "assets_available": ASSETS_DIR.is_dir(),
        "icon_available": ICON_FILE.is_file(),
    }
