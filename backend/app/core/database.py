import os
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from app.core.config import get_settings


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for all PostgreSQL models."""


settings = get_settings()
engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _normalize_pg_url(raw: str) -> str:
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    return raw


def ensure_cloud_schema_migrated() -> bool:
    """Safely upgrade PostgreSQL to Alembic head once on cloud cold start."""
    alembic_dir = Path(__file__).resolve().parents[2] / "alembic"
    if not alembic_dir.exists():
        return False

    raw_url = os.environ.get("POSTGRES_URL_NON_POOLING") or get_settings().database_url
    db_url = _normalize_pg_url(raw_url)
    cfg = Config()
    cfg.set_main_option("script_location", str(alembic_dir))
    cfg.set_main_option("sqlalchemy.url", db_url)

    script = ScriptDirectory.from_config(cfg)
    expected_heads = set(script.get_heads())
    if not expected_heads:
        return False

    direct_engine = create_engine(db_url, poolclass=NullPool, future=True)
    migrated = False
    try:
        with direct_engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(8842101)"))
            try:
                current_heads = set(MigrationContext.configure(conn).get_current_heads())
                if current_heads != expected_heads:
                    command.upgrade(cfg, "head")
                    migrated = True
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(8842101)"))
                conn.commit()
    finally:
        direct_engine.dispose()

    from app.services.brand_config import BrandConfigService

    with SessionLocal() as db:
        BrandConfigService().seed_pilot_brands(db)

    return migrated


def get_db() -> Generator[Session, None, None]:
    """Yield a transactional database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
