"""Reproduit le cas d'usage motivant du multi-étapes : onboarding SaaS.

Stripe (création client) -> DB interne (création workspace) -> Slack (notification),
chaque étape recevant le contexte accumulé par les étapes précédentes. La chaîne est
exécutée pour de vrai via le mode `task_always_eager` de Celery (synchrone, sans broker),
seuls les appels HTTP sortants sont mockés.

Le worker écrit son statut d'exécution (WorkflowExecution/WorkflowStepExecution) via une
connexion DB *synchrone* séparée (app.core.database_sync) de celle de l'API (asynchrone).
Pour que les deux se voient dans ce test, elles pointent vers le même fichier SQLite
temporaire plutôt que vers deux ":memory:" indépendants (qui ne partagent rien entre eux).
"""

import tempfile

import httpx
import pytest
import pytest_asyncio
from fakeredis import aioredis as fakeredis_aioredis
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.domains.workflows import services
from app.domains.workflows.models import ExecutionStatus, IntegrationType, Workflow, WorkflowStep
from app.workers.celery_app import celery_app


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
    le moteur sync patché (écritures du worker) : un ":memory:" par moteur ne serait
    pas visible de l'autre côté.
    """
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        async_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp.name}")
        async with async_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        sync_engine = create_engine(f"sqlite:///{tmp.name}")
        sync_session_local = sessionmaker(bind=sync_engine, expire_on_commit=False)
        mocker.patch("app.domains.workflows.execution_tracking.SyncSessionLocal", sync_session_local)

        async_session_local = async_sessionmaker(
            bind=async_engine, class_=AsyncSession, expire_on_commit=False
        )
        async with async_session_local() as session:
            yield SharedFileDb(session, async_session_local)

        await async_engine.dispose()
        sync_engine.dispose()


@pytest_asyncio.fixture
async def redis_client():
    client = fakeredis_aioredis.FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


@pytest.mark.asyncio
async def test_onboarding_saas_workflow_chains_steps_and_persists_execution_history(
    mocker, eager_celery, shared_file_db, redis_client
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
    workflow.steps = [
        WorkflowStep(name="Créer client Stripe", target_url="https://stripe.example/customers", position=0),
        WorkflowStep(name="Créer workspace", target_url="https://internal.example/workspaces", position=1),
        WorkflowStep(name="Notifier Slack", target_url="https://slack.example/webhook", position=2),
    ]
    db.add(workflow)
    await db.flush()
    await db.commit()
    workflow_id = str(workflow.id)

    task_id = await services.trigger_workflow(
        db, workflow_id, {"event_type": "user_signup"}, redis_client
    )

    # Session neuve pour relire : comme une vraie requête GET /executions le ferait,
    # sans rien en cache de l'écriture faite par le worker via sa propre connexion.
    async with shared_file_db.fresh_session() as read_session:
        executions = await services.list_executions(read_session, workflow_id)
    assert len(executions) == 1
    execution = executions[0]
    assert execution.task_id == task_id
    assert execution.status == ExecutionStatus.SUCCEEDED

    steps_by_name = {se.name: se for se in execution.step_executions}
    assert steps_by_name["Créer client Stripe"].status == ExecutionStatus.SUCCEEDED
    assert steps_by_name["Créer client Stripe"].result == {"customer_id": "cus_123"}
    assert steps_by_name["Créer workspace"].status == ExecutionStatus.SUCCEEDED
    assert steps_by_name["Créer workspace"].result == {"workspace_id": "wks_456"}
    assert steps_by_name["Notifier Slack"].status == ExecutionStatus.SUCCEEDED
    assert steps_by_name["Notifier Slack"].result == {"ok": True}
    assert all(se.started_at is not None and se.finished_at is not None for se in execution.step_executions)

    # Les 3 appels ont bien eu lieu, dans l'ordre des positions des étapes
    called_urls = [call.args[0] for call in mock_client_instance.post.call_args_list]
    assert called_urls == [
        "https://stripe.example/customers",
        "https://internal.example/workspaces",
        "https://slack.example/webhook",
    ]


@pytest.mark.asyncio
async def test_onboarding_saas_workflow_marks_execution_failed_on_step_error(
    mocker, eager_celery, shared_file_db, redis_client
):
    """Si une étape échoue définitivement (retries épuisés), l'exécution est marquée FAILED
    et les étapes suivantes ne sont jamais lancées (chain Celery, pas une suite de tâches indépendantes)."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 500
    mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "Server Error", request=mocker.MagicMock(), response=mock_response
    )
    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance
    mocker.patch("httpx.Client", return_value=mock_client_instance)
    # httpx.HTTPStatusError n'est pas dans autoretry_for (httpx.RequestError) : elle se
    # propage immédiatement, sans retry, comme le ferait une vraie erreur 500 définitive.

    db = shared_file_db.db
    workflow = Workflow(name="Onboarding cassé")
    workflow.steps = [
        WorkflowStep(name="Créer client Stripe", target_url="https://stripe.example/customers", position=0),
        WorkflowStep(name="Notifier Slack", target_url="https://slack.example/webhook", position=1),
    ]
    db.add(workflow)
    await db.flush()
    await db.commit()
    workflow_id = str(workflow.id)

    with pytest.raises(httpx.HTTPStatusError):
        await services.trigger_workflow(db, workflow_id, {"event_type": "user_signup"}, redis_client)

    async with shared_file_db.fresh_session() as read_session:
        executions = await services.list_executions(read_session, workflow_id)
    execution = executions[0]
    assert execution.status == ExecutionStatus.FAILED

    steps_by_name = {se.name: se for se in execution.step_executions}
    assert steps_by_name["Créer client Stripe"].status == ExecutionStatus.FAILED
    assert steps_by_name["Créer client Stripe"].error
    # La chain s'arrête à la première erreur : l'étape suivante n'a jamais démarré
    assert steps_by_name["Notifier Slack"].status == ExecutionStatus.PENDING

    called_urls = [call.args[0] for call in mock_client_instance.post.call_args_list]
    assert called_urls == ["https://stripe.example/customers"]


def test_build_step_chain_preserves_step_order():
    """La construction de la chain (sans exécution) place les étapes dans l'ordre attendu."""
    steps = [
        WorkflowStep(
            name="Stripe", target_url="https://a", position=0,
            integration_type=IntegrationType.STRIPE, config={"operation": "create_customer"},
        ),
        WorkflowStep(
            name="DB interne", target_url="https://b", position=1,
            integration_type=IntegrationType.WEBHOOK, config={},
        ),
        WorkflowStep(
            name="Slack", target_url="https://c", position=2,
            integration_type=IntegrationType.SLACK, config={"channel": "#general"},
        ),
    ]
    step_execution_ids = ["se-0", "se-1", "se-2"]

    result = services._build_step_chain(
        "wf-1", "exec-1", steps, step_execution_ids, {"event_type": "user_signup"}
    )

    assert len(result.tasks) == 3
    assert result.tasks[0].args == (
        {"event_type": "user_signup"}, "wf-1", "exec-1", "Stripe", "https://a",
        "stripe", {"operation": "create_customer"}, "se-0", False,
    )
    assert result.tasks[1].args == (
        "wf-1", "exec-1", "DB interne", "https://b", "webhook", {}, "se-1", False
    )
    assert result.tasks[2].args == (
        "wf-1", "exec-1", "Slack", "https://c", "slack", {"channel": "#general"}, "se-2", True
    )
