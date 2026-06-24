"""Avance le graphe d'exécution après qu'une étape a fini (succès ou échec définitif).

Ne dispatche rien elle-même (pas de dépendance vers app.domains.tasks.tasks, pour éviter
un import circulaire avec la Celery task qui appelle ce module) : retourne la liste des
étapes suivantes à lancer, à charge de l'appelant (execute_workflow_step_task) de les
dispatcher réellement via Celery.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from app.core.database_sync import SyncSessionLocal
from app.core.redis_sync import sync_redis_client
from app.domains.workflows import execution_tracking
from app.domains.workflows.graph import edge_matches
from app.domains.workflows.models import ExecutionStatus

CLAIM_TTL_SECONDS = 24 * 60 * 60


@dataclass
class StepDispatch:
    """Tout ce qu'il faut pour dispatcher execute_workflow_step_task pour l'étape suivante."""

    context: dict
    step_id: str
    step_name: str
    target_url: str
    integration_type: str
    config: dict
    step_execution_id: str


def advance_workflow(
    execution_id: str,
    workflow_id: str,
    step_id: str,
    step_name: str,
    context: dict,
    outcome: str,
    result: dict | None,
    error: str | None,
) -> list[StepDispatch]:
    """Enregistre l'issue de l'étape qui vient de finir, détermine les étapes suivantes
    déclenchées par ses edges sortantes, réserve chacune via Redis (un step ne se lance
    qu'une fois par exécution, même s'il a plusieurs parents qui matchent - "OR-join",
    pas d'attente que tous les parents arrivent) et finalise l'exécution si plus aucune
    tâche n'est en vol.
    """
    with SyncSessionLocal() as session:
        step_execution = execution_tracking.get_step_execution_for_step(
            session, UUID(execution_id), UUID(step_id)
        )
        step_execution.finished_at = datetime.now(timezone.utc)
        if outcome == "success":
            step_execution.status = ExecutionStatus.SUCCEEDED
            step_execution.result = result
        else:
            step_execution.status = ExecutionStatus.FAILED
            step_execution.error = error

        new_context = {**context, step_name: (result if outcome == "success" else {"error": error})}

        edges = execution_tracking.get_outgoing_edges(session, UUID(workflow_id), UUID(step_id))
        matching_edges = [edge for edge in edges if edge_matches(edge.condition, outcome, result)]

        dispatches: list[StepDispatch] = []
        for edge in matching_edges:
            claim_key = f"flowfast:exec:{execution_id}:claimed:{edge.to_step_id}"
            claimed = sync_redis_client.set(claim_key, "1", nx=True, ex=CLAIM_TTL_SECONDS)
            if not claimed:
                # Une autre branche a déjà déclenché cette étape (fan-in) : on ne la
                # relance pas une deuxième fois.
                continue

            target_step = execution_tracking.get_step(session, edge.to_step_id)
            target_step_execution = execution_tracking.get_step_execution_for_step(
                session, UUID(execution_id), edge.to_step_id
            )
            dispatches.append(
                StepDispatch(
                    context=new_context,
                    step_id=str(target_step.id),
                    step_name=target_step.name,
                    target_url=target_step.target_url,
                    integration_type=target_step.integration_type.value,
                    config=target_step.config,
                    step_execution_id=str(target_step_execution.id),
                )
            )

        counter_key = f"flowfast:exec:{execution_id}:pending"
        # redis-py partage les annotations entre client sync/async (ResponseT = Awaitable[Any] | Any) :
        # avec ce client sync, incrby() renvoie toujours un int directement, jamais un awaitable.
        remaining = int(sync_redis_client.incrby(counter_key, len(dispatches) - 1))  # type: ignore[arg-type]
        if remaining <= 0:
            execution_tracking.finalize_execution(session, UUID(execution_id))

        session.commit()
        return dispatches
