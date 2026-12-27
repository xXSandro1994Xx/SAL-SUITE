import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL muss gesetzt sein. Starte SAL Music über Docker Compose.")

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
