"""Reproduit le cas d'usage motivant du graphe : onboarding SaaS avec branchement.

Stripe (création client) -> si succès, créer le workspace puis notifier Slack ;
si échec, notifier directement Slack côté échec. Le graphe est exécuté pour de vrai
via le mode `task_always_eager` de Celery (synchrone, sans broker), seuls les appels
HTTP sortants sont mockés.

Le worker écrit/lit via une connexion DB *synchrone* (app.core.database_sync) et un
client Redis *synchrone* (app.core.redis_sync), séparés des équivalents async utilisés
par l'API. Pour que tout se voie depuis ce test, la DB pointe vers un fichier SQLite
partagé (deux ":memory:" ne partageraient rien) et Redis vers un unique FakeServer
partagé entre le client sync et le client async (cf. fakeredis.FakeServer).
"""

import tempfile

import httpx
import pytest
import pytest_asyncio
from fakeredis import FakeRedis, FakeServer
from fakeredis import aioredis as fakeredis_aioredis
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.domains.workflows import services
from app.domains.workflows.models import ExecutionStatus, Workflow, WorkflowEdge, WorkflowStep
from app.workers.celery_app import celery_app


def _step(key: str, name: str, target_url: str, position: int) -> WorkflowStep:
    return WorkflowStep(key=key, name=name, target_url=target_url, position=position)


def _edge(workflow_id, from_step_id, to_step_id, on: str) -> WorkflowEdge:
    return WorkflowEdge(
        workflow_id=workflow_id, from_step_id=from_step_id, to_step_id=to_step_id, condition={"on": on}
    )


@pytest.fixture
def eager_celery():
    """Exécute les tâches Celery de façon synchrone et locale, sans broker (mode eager)."""
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    yield celery_app
    celery_app.conf.task_always_eager = False
    celery_app.conf.task_eager_propagates = False


class SharedFileDb:
    """db: session utilisée pour créer les fixtures de test et appeler trigger_workflow.

    fresh_session() ouvre une session async toute neuve, sans rien en cache - comme le
    ferait une nouvelle requête GET /executions en production (app.core.database.get_db
    crée une AsyncSessionLocal() par requête). C'est volontairement différent de `db` :
    relire via `db` après une écriture faite par le worker (connexion sync séparée)
    renverrait l'objet Python déjà en cache dans l'identity map de `db`, pas la ligne
    réellement à jour - un artefact de test (une seule session pour écrire et relire),
    pas un risque en prod où chaque requête a sa propre session.
    """

    def __init__(self, db: AsyncSession, session_factory: async_sessionmaker) -> None:
        self.db = db
        self._session_factory = session_factory

    def fresh_session(self) -> AsyncSession:
        return self._session_factory()


@pytest_asyncio.fixture
async def shared_file_db(mocker):
    """DB SQLite sur fichier temporaire, partagée entre la session async (API/test) et
    le moteur sync patché (lectures/écritures du worker) : un ":memory:" par moteur ne
    serait pas visible de l'autre côté.
    """
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        async_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp.name}")
        async with async_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        sync_engine = create_engine(f"sqlite:///{tmp.name}")
        sync_session_local = sessionmaker(bind=sync_engine, expire_on_commit=False)
        # Deux modules différents font chacun `from ... import SyncSessionLocal` : un
        # patch sur app.core.database_sync ne les atteindrait pas, il faut patcher
        # chaque binding local séparément.
        mocker.patch("app.domains.workflows.execution_tracking.SyncSessionLocal", sync_session_local)
        mocker.patch("app.domains.tasks.orchestration.SyncSessionLocal", sync_session_local)

        async_session_local = async_sessionmaker(
            bind=async_engine, class_=AsyncSession, expire_on_commit=False
        )
        async with async_session_local() as session:
            yield SharedFileDb(session, async_session_local)

        await async_engine.dispose()
        sync_engine.dispose()


@pytest_asyncio.fixture
async def shared_redis(mocker):
    """Même principe que shared_file_db, pour Redis : le compteur de tâches en vol et
    les claims de dédup sont écrits par le worker (client sync) et lus/initialisés par
    l'API (client async) - un FakeServer partagé fait que les deux voient les mêmes données.
    """
    server = FakeServer()
    sync_client = FakeRedis(server=server, decode_responses=True)
    async_client = fakeredis_aioredis.FakeRedis(server=server, decode_responses=True)
    mocker.patch("app.domains.tasks.orchestration.sync_redis_client", sync_client)
    yield async_client
    await async_client.aclose()


@pytest.mark.asyncio
async def test_onboarding_saas_workflow_chains_steps_and_persists_execution_history(
    mocker, eager_celery, shared_file_db, shared_redis
):
    responses_by_url = {
        "https://stripe.example/customers": {"customer_id": "cus_123"},
        "https://internal.example/workspaces": {"workspace_id": "wks_456"},
        "https://slack.example/webhook": {"ok": True},
    }

    def fake_post(url, json, headers=None):
        mock_response = mocker.MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = mocker.MagicMock()
        mock_response.json.return_value = responses_by_url[url]
        return mock_response

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.side_effect = fake_post
    mock_client_instance.__enter__.return_value = mock_client_instance
    mocker.patch("httpx.Client", return_value=mock_client_instance)

    db = shared_file_db.db
    workflow = Workflow(name="Onboarding SaaS")
    workflow.edges = []
    workflow.steps = [
        _step("charge", "Créer client Stripe", "https://stripe.example/customers", 0),
        _step("workspace", "Créer workspace", "https://internal.example/workspaces", 1),
        _step("notify", "Notifier Slack", "https://slack.example/webhook", 2),
    ]
    db.add(workflow)
    await db.flush()
    by_key = {s.key: s for s in workflow.steps}
    workflow.edges = [
        _edge(workflow.id, by_key["charge"].id, by_key["workspace"].id, "always"),
        _edge(workflow.id, by_key["workspace"].id, by_key["notify"].id, "always"),
    ]
    await db.flush()
    await db.commit()
    workflow_id = str(workflow.id)

    execution_id = await services.trigger_workflow(
        db, workflow_id, {"event_type": "user_signup"}, shared_redis
    )

    # Session neuve pour relire : comme une vraie requête GET /executions le ferait,
    # sans rien en cache de l'écriture faite par le worker via sa propre connexion.
    async with shared_file_db.fresh_session() as read_session:
        executions = await services.list_executions(read_session, workflow_id)
    assert len(executions) == 1
    execution = executions[0]
    assert str(execution.id) == execution_id
    assert execution.status == ExecutionStatus.SUCCEEDED

    steps_by_name = {se.name: se for se in execution.step_executions}
    assert steps_by_name["Créer client Stripe"].status == ExecutionStatus.SUCCEEDED
    assert steps_by_name["Créer client Stripe"].result == {"customer_id": "cus_123"}
    assert steps_by_name["Créer workspace"].status == ExecutionStatus.SUCCEEDED
    assert steps_by_name["Créer workspace"].result == {"workspace_id": "wks_456"}
    assert steps_by_name["Notifier Slack"].status == ExecutionStatus.SUCCEEDED
    assert steps_by_name["Notifier Slack"].result == {"ok": True}
    assert all(se.started_at is not None and se.finished_at is not None for se in execution.step_executions)

    # Les 3 appels ont bien eu lieu, dans l'ordre du graphe
    called_urls = [call.args[0] for call in mock_client_instance.post.call_args_list]
    assert called_urls == [
        "https://stripe.example/customers",
        "https://internal.example/workspaces",
        "https://slack.example/webhook",
    ]


@pytest.mark.asyncio
async def test_onboarding_saas_workflow_branches_on_payment_failure(
    mocker, eager_celery, shared_file_db, shared_redis
):
    """Le coeur du branchement : si Stripe échoue, on suit l'edge "failure" (notifier
    l'échec) au lieu de l'edge "success" (créer le workspace) - les deux chemins ne
    s'exécutent jamais en même temps, et le chemin non pris reste SKIPPED."""
    responses_by_url = {
        "https://internal.example/workspaces": {"workspace_id": "wks_456"},
        "https://slack.example/failure": {"ok": True},
    }

    def fake_post(url, json, headers=None):
        if url == "https://stripe.example/customers":
            mock_response = mocker.MagicMock()
            mock_response.status_code = 402
            mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
                "Payment Required", request=mocker.MagicMock(), response=mock_response
            )
            return mock_response
        mock_response = mocker.MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = mocker.MagicMock()
        mock_response.json.return_value = responses_by_url[url]
        return mock_response

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.side_effect = fake_post
    mock_client_instance.__enter__.return_value = mock_client_instance
    mocker.patch("httpx.Client", return_value=mock_client_instance)

    db = shared_file_db.db
    workflow = Workflow(name="Onboarding avec branchement")
    workflow.edges = []
    workflow.steps = [
        _step("charge", "Charger la carte", "https://stripe.example/customers", 0),
        _step("workspace", "Créer workspace", "https://internal.example/workspaces", 1),
        _step("notify_failure", "Notifier échec", "https://slack.example/failure", 2),
    ]
    db.add(workflow)
    await db.flush()
    by_key = {s.key: s for s in workflow.steps}
    workflow.edges = [
        _edge(workflow.id, by_key["charge"].id, by_key["workspace"].id, "success"),
        _edge(workflow.id, by_key["charge"].id, by_key["notify_failure"].id, "failure"),
    ]
    await db.flush()
    await db.commit()
    workflow_id = str(workflow.id)

    await services.trigger_workflow(db, workflow_id, {"event_type": "user_signup"}, shared_redis)

    async with shared_file_db.fresh_session() as read_session:
        executions = await services.list_executions(read_session, workflow_id)
    execution = executions[0]
    assert execution.status == ExecutionStatus.FAILED

    steps_by_name = {se.name: se for se in execution.step_executions}
    assert steps_by_name["Charger la carte"].status == ExecutionStatus.FAILED
    error = steps_by_name["Charger la carte"].error
    assert "402" in error or "Payment Required" in error
    assert steps_by_name["Notifier échec"].status == ExecutionStatus.SUCCEEDED
    # La branche "success" n'a jamais démarré : ni exécutée, ni en attente pour toujours
    assert steps_by_name["Créer workspace"].status == ExecutionStatus.SKIPPED

    called_urls = {call.args[0] for call in mock_client_instance.post.call_args_list}
    assert called_urls == {"https://stripe.example/customers", "https://slack.example/failure"}
