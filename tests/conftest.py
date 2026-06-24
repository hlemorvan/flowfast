import os

os.environ.setdefault("API_KEY", "test-api-key")

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from fakeredis import aioredis as fakeredis_aioredis
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.redis import get_redis
from app.domains.workflows.models import Workflow, WorkflowStep
from app.main import app

# Moteur SQLite asynchrone en mémoire, recréé pour chaque test pour garantir l'isolation
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

@pytest_asyncio.fixture
async def db_engine():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()

@pytest_asyncio.fixture
async def db_session(db_engine) -> AsyncGenerator[AsyncSession, None]:
    """Fournit une session DB vierge et isolée pour chaque test."""
    async_session = async_sessionmaker(bind=db_engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        yield session
        await session.rollback() # Annule les modifications pour le test suivant

@pytest_asyncio.fixture
async def redis_client() -> AsyncGenerator[fakeredis_aioredis.FakeRedis, None]:
    """Client Redis en mémoire (fakeredis) pour ne dépendre d'aucun service externe en test."""
    client = fakeredis_aioredis.FakeRedis(decode_responses=True)
    yield client
    await client.aclose()

@pytest_asyncio.fixture
async def async_client(db_session, redis_client) -> AsyncGenerator[AsyncClient, None]:
    """Injecte la session DB et le client Redis de test dans les dépendances de FastAPI."""
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_redis] = lambda: redis_client
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-API-Key": settings.API_KEY},
    ) as client:
        yield client
    app.dependency_overrides.clear()

@pytest.fixture
def mock_celery_chain(mocker):
    """Mock du constructeur Celery `chain` pour ne jamais toucher un vrai broker Redis."""
    mock_chain = mocker.patch("app.domains.workflows.services.chain")
    mock_chain.return_value.apply_async.return_value.id = "mocked-task-id"
    return mock_chain

@pytest_asyncio.fixture
async def create_test_workflow(db_session):
    """Fixture d'aide pour générer rapidement un workflow (et ses étapes) en base."""
    async def _create(
        name: str,
        is_active: bool = True,
        steps: list[tuple[str, str]] | None = None,
    ) -> Workflow:
        steps = steps or [("Étape unique", "https://example.com/webhook")]
        wf = Workflow(name=name, is_active=is_active)
        for position, (step_name, target_url) in enumerate(steps):
            wf.steps.append(WorkflowStep(name=step_name, target_url=target_url, position=position))
        db_session.add(wf)
        await db_session.flush()
        return wf
    return _create
