#!/usr/bin/env python3
"""CLI-Backfill-Skript für bestehende SAL-Videos-Benutzer: weist allen Konten eine eindeutige Mail-Adresse zu.

Verwendung (im Container oder lokal):
    python scripts/backfill_user_mail.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import database
from modules.user_mail import backfill_user_mail_addresses, ensure_user_mail_tables, get_user_mail_config


def main() -> int:
    with database() as db:
        ensure_user_mail_tables(db)
        cfg = get_user_mail_config(db)
        created = backfill_user_mail_addresses(db)
        total = int(db.execute("SELECT COUNT(*) FROM user_mail_addresses").fetchone()[0])
    print(f"[SAL Videos Mail Backfill] Domain={cfg['domain']} | Neu zugewiesen={created} | Gesamt={total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
