# app/domains/tasks/tasks.py
import httpx

from app.domains.tasks.integrations import build_request
from app.domains.workflows.execution_tracking import (
    record_step_failure,
    record_step_start,
    record_step_success,
)
from app.workers.celery_app import celery_app


def _safe_json(response: httpx.Response) -> dict:
    """Le service tiers appelé par une étape n'est pas garanti de répondre en JSON."""
    try:
        return response.json()
    except ValueError:
        return {"status_code": response.status_code}


@celery_app.task(
    bind=True,
    max_retries=5,
    default_retry_delay=2,
    autoretry_for=(httpx.RequestError,),
    retry_backoff=True,
    retry_backoff_max=60
)
def execute_workflow_step_task(
    self,
    context: dict,
    workflow_id: str,
    execution_id: str,
    step_name: str,
    target_url: str,
    integration_type: str,
    config: dict,
    step_execution_id: str,
    is_last_step: bool,
) -> dict:
    """Exécute une étape du workflow via son connecteur (integrations.build_request),
    fusionne le résultat dans le contexte.

    Une étape = une tâche Celery distincte : si elle échoue, seule cette étape est
    retentée (retry/backoff individuel), pas les étapes précédentes déjà exécutées
    avec succès dans la chaîne. Le statut de chaque tentative est tracé en base
    (WorkflowStepExecution) via execution_tracking, pour que l'historique survive
    même si personne ne regarde les logs au moment où ça se passe.
    """
    record_step_start(step_execution_id, execution_id)
    try:
        url, body, headers = build_request(
            integration_type, target_url, config, workflow_id, step_name, context
        )
        with httpx.Client(timeout=5.0) as client:
            response = client.post(url, json=body, headers=headers)
            response.raise_for_status()
        result = _safe_json(response)
    except Exception as exc:
        record_step_failure(step_execution_id, execution_id, str(exc))
        raise

    record_step_success(step_execution_id, execution_id, result, is_last_step)
    return {**context, step_name: result}
