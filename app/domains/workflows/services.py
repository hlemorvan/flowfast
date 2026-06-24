from uuid import UUID

from celery import chain
from celery.canvas import Signature
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.domains.tasks.tasks import execute_workflow_step_task
from app.domains.workflows.models import (
    Workflow,
    WorkflowExecution,
    WorkflowStep,
    WorkflowStepExecution,
)
from app.domains.workflows.schemas import WorkflowCreate

IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60


class WorkflowNotFoundError(Exception):
    """Levée quand aucun workflow ne correspond à l'identifiant fourni."""


class WorkflowInactiveError(Exception):
    """Levée quand le workflow existe mais est désactivé (is_active=False)."""


class WorkflowHasNoStepsError(Exception):
    """Levée quand un workflow n'a aucune étape à exécuter."""


async def create_workflow(db: AsyncSession, data: WorkflowCreate) -> Workflow:
    """Crée et persiste un nouveau workflow et ses étapes, dans l'ordre fourni."""
    workflow = Workflow(name=data.name, is_active=data.is_active)
    for position, step in enumerate(data.steps):
        workflow.steps.append(
            WorkflowStep(
                name=step.name,
                target_url=str(step.target_url),
                position=position,
                integration_type=step.integration_type,
                config=step.config,
            )
        )
    db.add(workflow)
    await db.flush()
    return workflow


async def list_workflows(db: AsyncSession) -> list[Workflow]:
    """Liste l'ensemble des workflows enregistrés."""
    result = await db.execute(select(Workflow).order_by(Workflow.name))
    return list(result.scalars().all())


async def get_workflow(db: AsyncSession, workflow_id: str) -> Workflow | None:
    """Récupère un workflow par son identifiant.

    Retourne None si workflow_id n'est pas un UUID valide ou si aucun
    workflow ne correspond en base.
    """
    try:
        # Validation du format UUID avant de requêter la DB
        uuid_obj = UUID(workflow_id)
    except ValueError:
        return None

    result = await db.execute(select(Workflow).where(Workflow.id == uuid_obj))
    return result.scalar_one_or_none()


def _build_step_chain(
    workflow_id: str,
    execution_id: str,
    steps: list[WorkflowStep],
    step_execution_ids: list[UUID],
    initial_context: dict,
) -> Signature:
    """Construit (sans rien dispatcher) la Celery chain exécutant les étapes dans l'ordre.

    La première étape reçoit explicitement initial_context ; pour les suivantes, c'est
    Celery qui préfixe automatiquement le résultat de l'étape précédente comme premier
    argument (sémantique standard d'une chain). execution_id et step_execution_ids
    permettent à chaque tâche de tracer son propre statut en base.
    """
    last_index = len(steps) - 1
    first_step = steps[0]
    signatures = [
        execute_workflow_step_task.s(
            initial_context,
            workflow_id,
            execution_id,
            first_step.name,
            first_step.target_url,
            first_step.integration_type.value,
            first_step.config,
            str(step_execution_ids[0]),
            last_index == 0,
        )
    ]
    for index in range(1, len(steps)):
        step = steps[index]
        signatures.append(
            execute_workflow_step_task.s(
                workflow_id,
                execution_id,
                step.name,
                step.target_url,
                step.integration_type.value,
                step.config,
                str(step_execution_ids[index]),
                index == last_index,
            )
        )
    return chain(*signatures)


async def trigger_workflow(
    db: AsyncSession,
    workflow_id: str,
    payload: dict,
    redis_client: Redis,
    idempotency_key: str | None = None,
) -> str:
    """Valide l'existence et l'état du workflow, puis déclenche ses étapes via Celery.

    Les étapes sont exécutées en séquence (Celery chain) : chaque étape est une tâche
    distincte, avec son propre retry/backoff, et reçoit le contexte accumulé par les
    étapes précédentes.

    Si idempotency_key est fourni, un replay avec la même clé renvoie l'identifiant
    de la chaîne déjà créée au lieu de redéclencher l'exécution (déduplication via Redis).

    Raises:
        WorkflowNotFoundError: si aucun workflow ne correspond à workflow_id.
        WorkflowInactiveError: si le workflow existe mais est désactivé (is_active=False).
        WorkflowHasNoStepsError: si le workflow n'a aucune étape configurée.

    Returns:
        L'identifiant de la tâche (dernière étape de la chaîne), ou réutilisé en cas de replay.
    """
    workflow = await get_workflow(db, workflow_id)
    if not workflow:
        raise WorkflowNotFoundError(workflow_id)
    if not workflow.is_active:
        raise WorkflowInactiveError(workflow_id)
    if not workflow.steps:
        raise WorkflowHasNoStepsError(workflow_id)

    redis_key = None
    if idempotency_key:
        redis_key = f"idempotency:{workflow_id}:{idempotency_key}"
        claimed = await redis_client.set(redis_key, "pending", nx=True, ex=IDEMPOTENCY_TTL_SECONDS)
        if not claimed:
            existing_task_id = await redis_client.get(redis_key)
            if existing_task_id and existing_task_id != "pending":
                return existing_task_id

    execution = WorkflowExecution(workflow_id=workflow.id, task_id="pending")
    db.add(execution)
    await db.flush()

    step_executions = [
        WorkflowStepExecution(
            execution_id=execution.id, step_id=step.id, name=step.name, position=step.position
        )
        for step in workflow.steps
    ]
    db.add_all(step_executions)
    await db.flush()

    # Commit avant de dispatcher : le worker Celery écrit son statut via une connexion
    # DB synchrone séparée (app.core.database_sync) et doit déjà voir ces lignes -
    # y compris en mode task_always_eager, où la chain s'exécute *avant* qu'on revienne
    # de cette fonction.
    await db.commit()

    step_chain = _build_step_chain(
        workflow_id, str(execution.id), workflow.steps, [se.id for se in step_executions], payload
    )
    async_result = step_chain.apply_async()

    execution.task_id = async_result.id
    await db.commit()

    if redis_key:
        await redis_client.set(redis_key, async_result.id, ex=IDEMPOTENCY_TTL_SECONDS)

    return async_result.id


async def list_executions(db: AsyncSession, workflow_id: str) -> list[WorkflowExecution]:
    """Liste les exécutions d'un workflow, les plus récentes d'abord."""
    result = await db.execute(
        select(WorkflowExecution)
        .where(WorkflowExecution.workflow_id == UUID(workflow_id))
        .order_by(WorkflowExecution.created_at.desc())
    )
    return list(result.scalars().all())
