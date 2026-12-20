
import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


def utcnow() -> datetime:
    """Single source-of-truth UTC timestamp used by all models."""
    return datetime.now(timezone.utc)

# Default to the SQLite file that sits next to this module, regardless of the
# process working directory (so `uvicorn` from the repo root and `fastapi dev`
# from backend/ both use the same local database). An explicit DATABASE_URL
# still takes precedence for tests or PostgreSQL deployments.
_BACKEND_DIR = Path(__file__).resolve().parent
_DEFAULT_SQLITE_URL = f"sqlite:///{(_BACKEND_DIR / 'portal.db').as_posix()}"
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip() or _DEFAULT_SQLITE_URL

# Normalize PostgreSQL URLs for psycopg (v3)
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

is_sqlite = DATABASE_URL.startswith("sqlite")

_connect_args = (
    {"check_same_thread": False, "timeout": 15}
    if is_sqlite
    else {}
)
engine = create_engine(
    DATABASE_URL,
    connect_args=_connect_args,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
