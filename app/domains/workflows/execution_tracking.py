"""Lecture/écriture synchrone côté worker Celery (sync), via app.core.database_sync.

Séparé du reste de services.py (async, côté API) car le worker Celery n'a pas de boucle
asyncio : il utilise SyncSessionLocal, pas AsyncSessionLocal.
"""

from datetime import datetime, timezone
from typing import TypeVar
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database_sync import SyncSessionLocal
from app.domains.workflows.models import (
    ExecutionStatus,
    WorkflowEdge,
    WorkflowExecution,
    WorkflowStep,
    WorkflowStepExecution,
)

T = TypeVar("T")


def _get_or_raise(session: Session, model: type[T], row_id: UUID) -> T:
    """services.trigger_workflow crée toujours ces lignes (et commit) avant de
    dispatcher la première tâche : si elles sont introuvables ici, c'est une
    incohérence de données, pas un cas attendu à absorber silencieusement."""
    row = session.get(model, row_id)
    if row is None:
        raise LookupError(f"{model.__name__} {row_id} introuvable")
    return row


def record_step_start(step_execution_id: str, execution_id: str) -> None:
    with SyncSessionLocal() as session:
        step = _get_or_raise(session, WorkflowStepExecution, UUID(step_execution_id))
        step.status = ExecutionStatus.RUNNING
        step.started_at = datetime.now(timezone.utc)

        execution = _get_or_raise(session, WorkflowExecution, UUID(execution_id))
        if execution.status == ExecutionStatus.PENDING:
            execution.status = ExecutionStatus.RUNNING

        session.commit()


def get_outgoing_edges(session: Session, workflow_id: UUID, from_step_id: UUID) -> list[WorkflowEdge]:
    result = session.execute(
        select(WorkflowEdge).where(
            WorkflowEdge.workflow_id == workflow_id, WorkflowEdge.from_step_id == from_step_id
        )
    )
    return list(result.scalars().all())


def get_step(session: Session, step_id: UUID) -> WorkflowStep:
    return _get_or_raise(session, WorkflowStep, step_id)


def get_step_execution_for_step(session: Session, execution_id: UUID, step_id: UUID) -> WorkflowStepExecution:
    result = session.execute(
        select(WorkflowStepExecution).where(
            WorkflowStepExecution.execution_id == execution_id, WorkflowStepExecution.step_id == step_id
        )
    )
    return result.scalar_one()


def finalize_execution(session: Session, execution_id: UUID) -> None:
    """Appelée quand plus aucune tâche n'est en vol pour cette exécution (compteur Redis
    à 0) : les étapes jamais atteintes restent PENDING pour toujours sinon - on les
    marque SKIPPED, et on calcule le statut global (FAILED si une étape a échoué)."""
    pending_steps = session.execute(
        select(WorkflowStepExecution).where(
            WorkflowStepExecution.execution_id == execution_id,
            WorkflowStepExecution.status == ExecutionStatus.PENDING,
        )
    ).scalars().all()
    for step in pending_steps:
        step.status = ExecutionStatus.SKIPPED

    any_failed = session.execute(
        select(WorkflowStepExecution.id).where(
            WorkflowStepExecution.execution_id == execution_id,
            WorkflowStepExecution.status == ExecutionStatus.FAILED,
        )
    ).first()

    execution = _get_or_raise(session, WorkflowExecution, execution_id)
    execution.status = ExecutionStatus.FAILED if any_failed else ExecutionStatus.SUCCEEDED
