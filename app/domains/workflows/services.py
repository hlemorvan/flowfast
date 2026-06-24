from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.domains.tasks.tasks import execute_workflow_step_task
from app.domains.workflows.graph import compute_root_steps
from app.domains.workflows.models import (
    Workflow,
    WorkflowEdge,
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
    """Levée quand un workflow n'a aucune étape à exécuter (ou aucune étape racine)."""


async def create_workflow(db: AsyncSession, data: WorkflowCreate) -> Workflow:
    """Crée et persiste un nouveau workflow, ses étapes et les edges du graphe."""
    workflow = Workflow(name=data.name, is_active=data.is_active)
    # edges n'est jamais touché avant le flush ci-dessous (contrairement à steps, déjà
    # peuplé par les .append() qui suivent) : sans cette init, le premier accès à
    # workflow.edges *après* le flush déclencherait un lazy-load synchrone - interdit
    # en async SQLAlchemy (cf. commentaire équivalent sur Workflow.steps).
    workflow.edges = []
    for position, step in enumerate(data.steps):
        workflow.steps.append(
            WorkflowStep(
                key=step.key,
                name=step.name,
                target_url=str(step.target_url),
                position=position,
                integration_type=step.integration_type,
                config=step.config,
            )
        )
    db.add(workflow)
    await db.flush()  # nécessaire pour obtenir les id des steps (référencés par les edges)

    steps_by_key = {step.key: step for step in workflow.steps}
    for edge in data.edges:
        workflow.edges.append(
            WorkflowEdge(
                workflow_id=workflow.id,
                from_step_id=steps_by_key[edge.from_step].id,
                to_step_id=steps_by_key[edge.to_step].id,
                condition=edge.condition.model_dump(exclude_none=True),
            )
        )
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


async def trigger_workflow(
    db: AsyncSession,
    workflow_id: str,
    payload: dict,
    redis_client: Redis,
    idempotency_key: str | None = None,
) -> str:
    """Valide l'existence et l'état du workflow, puis déclenche son graphe d'étapes.

    Contrairement à l'ancienne Celery chain linéaire, il n'y a pas une seule tâche
    terminale : les étapes racines (sans edge entrante) démarrent en parallèle, et
    chaque étape dispatche elle-même la suite selon ses edges sortantes et leur
    condition (cf. app.domains.tasks.tasks / app.domains.tasks.orchestration).

    Si idempotency_key est fourni, un replay avec la même clé renvoie l'identifiant
    de l'exécution déjà créée au lieu de la redéclencher (déduplication via Redis).

    Raises:
        WorkflowNotFoundError: si aucun workflow ne correspond à workflow_id.
        WorkflowInactiveError: si le workflow existe mais est désactivé (is_active=False).
        WorkflowHasNoStepsError: si le workflow n'a aucune étape, ou aucune étape racine.

    Returns:
        L'identifiant de l'exécution (WorkflowExecution.id), ou réutilisé en cas de replay.
    """
    workflow = await get_workflow(db, workflow_id)
    if not workflow:
        raise WorkflowNotFoundError(workflow_id)
    if not workflow.is_active:
        raise WorkflowInactiveError(workflow_id)
    if not workflow.steps:
        raise WorkflowHasNoStepsError(workflow_id)

    roots = compute_root_steps(workflow.steps, workflow.edges)
    if not roots:
        raise WorkflowHasNoStepsError(workflow_id)

    redis_key = None
    if idempotency_key:
        redis_key = f"idempotency:{workflow_id}:{idempotency_key}"
        claimed = await redis_client.set(redis_key, "pending", nx=True, ex=IDEMPOTENCY_TTL_SECONDS)
        if not claimed:
            existing_execution_id = await redis_client.get(redis_key)
            if existing_execution_id and existing_execution_id != "pending":
                return existing_execution_id

    execution = WorkflowExecution(workflow_id=workflow.id)
    db.add(execution)
    await db.flush()

    step_executions = {
        step.id: WorkflowStepExecution(
            execution_id=execution.id, step_id=step.id, key=step.key, name=step.name, position=step.position
        )
        for step in workflow.steps
    }
    db.add_all(step_executions.values())
    await db.flush()

    # Commit avant de dispatcher : le worker Celery écrit/lit via une connexion DB
    # synchrone séparée (app.core.database_sync) et doit déjà voir ces lignes - y
    # compris en mode task_always_eager, où la première étape s'exécute (et avance le
    # graphe) *avant* qu'on revienne de cette fonction.
    await db.commit()

    execution_id = str(execution.id)
    await redis_client.set(f"flowfast:exec:{execution_id}:pending", len(roots), ex=IDEMPOTENCY_TTL_SECONDS)

    for root in roots:
        execute_workflow_step_task.apply_async(
            args=[
                payload,
                workflow_id,
                execution_id,
                str(root.id),
                root.name,
                root.target_url,
                root.integration_type.value,
                root.config,
                str(step_executions[root.id].id),
            ]
        )

    if redis_key:
        await redis_client.set(redis_key, execution_id, ex=IDEMPOTENCY_TTL_SECONDS)

    return execution_id


async def list_executions(db: AsyncSession, workflow_id: str) -> list[WorkflowExecution]:
    """Liste les exécutions d'un workflow, les plus récentes d'abord."""
    result = await db.execute(
        select(WorkflowExecution)
        .where(WorkflowExecution.workflow_id == UUID(workflow_id))
        .order_by(WorkflowExecution.created_at.desc())
    )
    return list(result.scalars().all())
