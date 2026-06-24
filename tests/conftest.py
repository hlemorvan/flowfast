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
from app.domains.workflows.models import Workflow, WorkflowEdge, WorkflowStep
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
def mock_execute_step_task(mocker):
    """Empêche tout dispatch Celery réel (broker Redis) lors d'un trigger : on vérifie
    juste que apply_async a été appelé (et avec quoi), pas l'exécution réelle de la task."""
    return mocker.patch("app.domains.workflows.services.execute_workflow_step_task")

@pytest_asyncio.fixture
async def create_test_workflow(db_session):
    """Fixture d'aide pour générer rapidement un workflow (et ses étapes) en base.

    Sans edges explicites, relie les steps linéairement (edges "always"), comme le ferait
    WorkflowCreate sans le paramètre edges - pratique pour les tests qui ne testent pas le
    branchement lui-même.
    """
    async def _create(
        name: str,
        is_active: bool = True,
        steps: list[tuple[str, str]] | None = None,
        edges: list[tuple[str, str, dict]] | None = None,
    ) -> Workflow:
        steps = steps or [("Étape unique", "https://example.com/webhook")]
        wf = Workflow(name=name, is_active=is_active)
        # Touché avant le flush, comme steps ci-dessous : sinon le premier accès à
        # wf.edges *après* le flush déclencherait un lazy-load synchrone, interdit en
        # async SQLAlchemy (cf. le même fix dans services.create_workflow).
        wf.edges = []
        for position, (step_name, target_url) in enumerate(steps):
            wf.steps.append(
                WorkflowStep(key=f"step_{position}", name=step_name, target_url=target_url, position=position)
            )
        db_session.add(wf)
        await db_session.flush()

        steps_by_key = {step.key: step for step in wf.steps}
        if edges is not None:
            for from_key, to_key, condition in edges:
                wf.edges.append(
                    WorkflowEdge(
                        workflow_id=wf.id,
                        from_step_id=steps_by_key[from_key].id,
                        to_step_id=steps_by_key[to_key].id,
                        condition=condition,
                    )
                )
        elif len(wf.steps) > 1:
            for a, b in zip(wf.steps, wf.steps[1:], strict=False):
                wf.edges.append(
                    WorkflowEdge(
                        workflow_id=wf.id, from_step_id=a.id, to_step_id=b.id, condition={"on": "always"}
                    )
                )
        await db_session.flush()
        return wf
    return _create
