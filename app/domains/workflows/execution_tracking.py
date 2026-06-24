"""Écriture synchrone du statut d'exécution, appelée depuis les tasks Celery (sync).

Séparé du reste de execution_tracking/services (async, côté API) car le worker
Celery n'a pas de boucle asyncio : il utilise SyncSessionLocal (app.core.database_sync),
pas AsyncSessionLocal.
"""

from datetime import datetime, timezone
from typing import TypeVar
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.database_sync import SyncSessionLocal
from app.domains.workflows.models import ExecutionStatus, WorkflowExecution, WorkflowStepExecution

T = TypeVar("T")


def _get_or_raise(session: Session, model: type[T], row_id: UUID) -> T:
    """services.trigger_workflow crée toujours ces lignes (et commit) avant de
    dispatcher la chain : si elles sont introuvables ici, c'est une incohérence
    de données, pas un cas attendu à absorber silencieusement."""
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


def record_step_success(step_execution_id: str, execution_id: str, result: dict, is_last_step: bool) -> None:
    with SyncSessionLocal() as session:
        step = _get_or_raise(session, WorkflowStepExecution, UUID(step_execution_id))
        step.status = ExecutionStatus.SUCCEEDED
        step.result = result
        step.finished_at = datetime.now(timezone.utc)

        if is_last_step:
            execution = _get_or_raise(session, WorkflowExecution, UUID(execution_id))
            execution.status = ExecutionStatus.SUCCEEDED

        session.commit()


def record_step_failure(step_execution_id: str, execution_id: str, error: str) -> None:
    with SyncSessionLocal() as session:
        step = _get_or_raise(session, WorkflowStepExecution, UUID(step_execution_id))
        step.status = ExecutionStatus.FAILED
        step.error = error
        step.finished_at = datetime.now(timezone.utc)

        execution = _get_or_raise(session, WorkflowExecution, UUID(execution_id))
        execution.status = ExecutionStatus.FAILED

        session.commit()
