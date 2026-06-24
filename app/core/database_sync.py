from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


def _to_sync_url(url: str) -> str:
    """Le worker Celery est synchrone : il a besoin d'un driver DB synchrone,
    pas de aiosqlite/asyncpg utilisés par l'API FastAPI (async)."""
    if url.startswith("postgresql+asyncpg://"):
        return url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    if url.startswith("sqlite+aiosqlite://"):
        return url.replace("sqlite+aiosqlite://", "sqlite://", 1)
    return url


sync_engine = create_engine(_to_sync_url(settings.DATABASE_URL))
SyncSessionLocal: sessionmaker[Session] = sessionmaker(bind=sync_engine, expire_on_commit=False)
