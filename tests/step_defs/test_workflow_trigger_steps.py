"""Step definitions pytest-bdd pour tests/features/workflow_trigger.feature.

pytest-bdd (8.x) n'awaite pas les steps `async def` : chaque scénario isole donc
tout son travail asynchrone (DB, Redis, client HTTP) dans un unique `asyncio.run()`
au moment du step "When". Les steps "Given"/"Then" ne font que lire/écrire l'état
partagé (`world`), à l'image du World object de Cucumber.
"""

import asyncio

import pytest
from fakeredis import aioredis as fakeredis_aioredis
from httpx import ASGITransport, AsyncClient
from pytest_bdd import given, parsers, scenarios, then, when
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.redis import get_redis
from app.domains.workflows.models import Workflow, WorkflowStep
from app.main import app

scenarios("../features/workflow_trigger.feature")


@pytest.fixture
def world() -> dict:
    """État partagé entre les steps d'un même scénario (pattern World de Cucumber)."""
    return {"api_key_provided": True}


@given("une clé API valide est fournie")
def given_valid_api_key(world):
    world["api_key_provided"] = True


@given("aucune clé API n'est fournie")
def given_missing_api_key(world):
    world["api_key_provided"] = False


@given(parsers.parse('un workflow actif nommé "{name}"'))
def given_active_workflow(world, name):
    world["workflow_name"] = name
    world["workflow_is_active"] = True


@given(parsers.parse('un workflow désactivé nommé "{name}"'))
def given_inactive_workflow(world, name):
    world["workflow_name"] = name
    world["workflow_is_active"] = False


async def _trigger_via_http(world: dict, event_type: str):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    redis_client = fakeredis_aioredis.FakeRedis(decode_responses=True)

    try:
        async with session_maker() as session:
            workflow = Workflow(
                name=world["workflow_name"],
                is_active=world["workflow_is_active"],
            )
            workflow.steps.append(
                WorkflowStep(
                    key="step_0", name="Étape unique", target_url="https://example.com/hook", position=0
                )
            )
            session.add(workflow)
            await session.flush()

            app.dependency_overrides[get_db] = lambda: session
            app.dependency_overrides[get_redis] = lambda: redis_client

            headers = {"X-API-Key": settings.API_KEY} if world["api_key_provided"] else {}
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
                return await client.post(
                    f"/api/v1/workflows/{workflow.id}/trigger",
                    json={"event_type": event_type, "data": {}},
                )
    finally:
        app.dependency_overrides.clear()
        await redis_client.aclose()
        await engine.dispose()


@when(parsers.parse('je déclenche ce workflow avec l\'événement "{event_type}"'))
def when_trigger_workflow(world, event_type, mocker):
    mock_task = mocker.patch("app.domains.workflows.services.execute_workflow_step_task")

    world["response"] = asyncio.run(_trigger_via_http(world, event_type))
    world["mock_execute_step_task"] = mock_task


@then(parsers.parse("la réponse a le statut {status_code:d}"))
def then_status_code(world, status_code):
    assert world["response"].status_code == status_code


@then("une tâche Celery est déclenchée")
def then_celery_called(world):
    world["mock_execute_step_task"].apply_async.assert_called_once()


@then("aucune tâche Celery n'est déclenchée")
def then_celery_not_called(world):
    world["mock_execute_step_task"].apply_async.assert_not_called()
