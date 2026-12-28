#!/usr/bin/env python3
"""Migriert eine bestehende SAL AI SQLite-Datenbank (data/music.db) vollständig nach PostgreSQL.

Verwendung:
    DATABASE_URL=postgresql://sal_ai:geheim@127.0.0.1:5432/sal_ai python scripts/migrate_sqlite_to_postgres.py
    python scripts/migrate_sqlite_to_postgres.py --sqlite data/music.db --postgres postgresql://...
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser(description="SAL AI: SQLite -> PostgreSQL Migration")
    parser.add_argument("--sqlite", default=str(ROOT / "data" / "music.db"), help="Pfad zur SQLite-Datei")
    parser.add_argument("--postgres", default=os.environ.get("DATABASE_URL", ""), help="PostgreSQL DATABASE_URL")
    args = parser.parse_args()

    sqlite_path = Path(args.sqlite)
    if not sqlite_path.is_file():
        raise SystemExit(f"SQLite-Datenbank nicht gefunden: {sqlite_path}")
    if not args.postgres or not args.postgres.startswith(("postgresql://", "postgres://")):
        raise SystemExit("Bitte eine gültige PostgreSQL-URL über --postgres oder DATABASE_URL angeben.")

    os.environ["DATABASE_URL"] = args.postgres

    # Schema in PostgreSQL vollständig initialisieren
    from app import accounts, artist_ai, auth, daw, db, external_api, intelligence, news, sal_sso, sharing, studio_media, video_studio

    auth.init()
    auth.init_account_ids()
    sal_sso.init()
    db.init()
    accounts.init()
    external_api.init()
    sharing.init()
    studio_media.init()
    daw.init()
    artist_ai.init()
    video_studio.init()
    intelligence.init()
    news.init()

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row

    # Reihenfolge respektiert Fremdschlüssel
    preferred_order = [
        "users", "profiles", "sessions", "api_keys", "admin_config", "settings",
        "folders", "songs", "song_covers", "song_shares", "public_shares", "share_comments",
        "studio_folders", "studio_media", "news_posts", "news_articles",
        "daw_projects", "daw_recordings", "daw_analyses",
        "artist_training_songs", "artist_style_profiles", "voice_profiles",
        "artist_image_refs", "artist_visual_profiles",
        "video_settings", "video_projects", "video_scenes", "video_media", "video_jobs",
        "llm_settings", "chat_folders", "chat_conversations", "chat_messages", "chat_attachments", "ai_memories",
        "coding_projects",
    ]
    existing_sqlite = {
        r["name"]
        for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    }
    ordered = [t for t in preferred_order if t in existing_sqlite] + [
        t for t in sorted(existing_sqlite) if t not in preferred_order
    ]

    total_rows = 0
    for table in ordered:
        pg_cols = db.table_columns(table)
        if not pg_cols:
            print(f"  [übersprungen] Tabelle '{table}' existiert nicht in PostgreSQL.")
            continue
        rows = src.execute(f"SELECT * FROM {table}").fetchall()
        if not rows:
            print(f"  [leer]         {table}: 0 Zeilen")
            continue
        cols = [k for k in rows[0].keys() if k in pg_cols]
        col_list = ", ".join(cols)
        placeholders = ", ".join(["?"] * len(cols))
        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"
        migrated = 0
        with db.transaction() as con:
            for row in rows:
                vals = tuple(row[c] for c in cols)
                migrated += con.execute(sql, vals).rowcount
        total_rows += migrated
        print(f"  [ok]           {table}: {migrated}/{len(rows)} Zeilen übernommen")

    src.close()
    print(f"\nFertig! Insgesamt {total_rows} Datensätze nach PostgreSQL migriert.")


if __name__ == "__main__":
    main()
