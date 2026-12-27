from __future__ import annotations

import secrets
import socket
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"


def random_port() -> int:
    for _ in range(100):
        port = secrets.randbelow(25_000) + 20_000
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise RuntimeError("Kein freier Zufallsport zwischen 20000 und 44999 gefunden.")


def main() -> None:
    if ENV_FILE.exists():
        raise SystemExit(".env existiert bereits. Datei aus Sicherheitsgründen nicht überschrieben.")

    db_password = secrets.token_urlsafe(32)
    admin_password = secrets.token_urlsafe(24)
    session_secret = secrets.token_urlsafe(48)
    env_values = {
        "SAL_MUSIC_PORT": str(random_port()),
        "POSTGRES_DB": "sal_music",
        "POSTGRES_USER": "sal_music",
        "POSTGRES_PASSWORD": db_password,
        "DATABASE_URL": (
            f"postgresql+psycopg://sal_music:{db_password}@db:5432/sal_music"
        ),
        "SESSION_SECRET": session_secret,
        "SAL_ADMIN_USERNAME": "admin",
        "SAL_ADMIN_PASSWORD": admin_password,
        "SITE_NAME": "SAL Music",
        "SITE_FOOTER": "SAL Music – Musik für alle",
        "IMPRESSUM_TEXT": "Bitte Impressumsangaben in der .env-Konfiguration ergänzen.",
        "COOKIE_SECURE": "false",
    }

    ENV_FILE.write_text(
        "".join(f"{key}={value}\n" for key, value in env_values.items()),
        encoding="utf-8",
    )
    print(f".env angelegt. SAL Music wird auf Port {env_values['SAL_MUSIC_PORT']} erreichbar sein.")
    print(f"Admin-Benutzername: {env_values['SAL_ADMIN_USERNAME']}")
    print(f"Generiertes Admin-Passwort: {admin_password}")
    print("Zugangsdaten sicher speichern; .env niemals veröffentlichen.")


if __name__ == "__main__":
    main()
