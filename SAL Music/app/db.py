import os
import re

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker


DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL muss gesetzt sein. Starte SAL Music über Docker Compose.")


def _ensure_postgres_database() -> None:
    if not DATABASE_URL.startswith("postgresql"):
        return
    try:
        u = make_url(DATABASE_URL)
        target_db = (u.database or "").strip()
        if not target_db or not re.fullmatch(r"[A-Za-z0-9_]+", target_db):
            return
        for admin_db in ("postgres", "agency"):
            try:
                tmp = create_engine(u.set(database=admin_db), isolation_level="AUTOCOMMIT", pool_pre_ping=True)
                with tmp.connect() as conn:
                    exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": target_db}).scalar()
                    if not exists:
                        conn.execute(text(f'CREATE DATABASE "{target_db}"'))
                tmp.dispose()
                return
            except Exception:
                continue
    except Exception:
        pass


_ensure_postgres_database()

_engine_kwargs = {"pool_pre_ping": True}
if not DATABASE_URL.startswith("sqlite"):
    _engine_kwargs.update({
        "pool_size": int(os.getenv("MUSIC_DB_POOL_SIZE", "20")),
        "max_overflow": int(os.getenv("MUSIC_DB_MAX_OVERFLOW", "40")),
        "pool_timeout": 15,
        "pool_recycle": 1800,
    })
engine = create_engine(DATABASE_URL, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass
