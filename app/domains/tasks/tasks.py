# app/domains/tasks/tasks.py
import httpx
from celery.utils.time import get_exponential_backoff_interval

from app.domains.tasks.integrations import build_request
from app.domains.tasks.orchestration import advance_workflow
from app.domains.workflows.execution_tracking import record_step_start
from app.workers.celery_app import celery_app

RETRYABLE_EXCEPTIONS = (httpx.RequestError,)
RETRY_BACKOFF_FACTOR = 1
RETRY_BACKOFF_MAX = 60


def _safe_json(response: httpx.Response) -> dict:
    """Le service tiers appelé par une étape n'est pas garanti de répondre en JSON."""
    try:
        return response.json()
    except ValueError:
        return {"status_code": response.status_code}


@celery_app.task(bind=True, max_retries=5)
def execute_workflow_step_task(
    self,
    context: dict,
    workflow_id: str,
    execution_id: str,
    step_id: str,
    step_name: str,
    target_url: str,
    integration_type: str,
    config: dict,
    step_execution_id: str,
) -> dict:
    """Exécute une étape via son connecteur (integrations.build_request), puis avance le
    graphe : contrairement à l'ancienne Celery chain (statique, linéaire), l'étape suivante
    n'est pas connue avant l'exécution - elle dépend du résultat (cf. WorkflowEdge/condition).
    advance_workflow() décide donc et réserve (Redis) les étapes suivantes après coup, et
    cette même tâche les dispatche elle-même : pas de canvas Celery préconstruit possible
    pour un graphe dynamique.

    Une erreur réseau transitoire (httpx.RequestError) est retentée avec backoff
    exponentiel, comme avant. Une fois le budget de tentatives épuisé - ou pour toute
    autre erreur définitive (ex: 4xx/5xx) - l'étape est marquée FAILED et la branche
    "on: failure"/"on: always" est prise, sans faire planter le reste du graphe : un
    échec géré (ex: "si le paiement échoue, notifier le support") est un chemin normal,
    pas une exception.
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
    except RETRYABLE_EXCEPTIONS as exc:
        if self.request.retries < self.max_retries:
            countdown = get_exponential_backoff_interval(
                factor=RETRY_BACKOFF_FACTOR,
                retries=self.request.retries,
                maximum=RETRY_BACKOFF_MAX,
                full_jitter=True,
            )
            raise self.retry(exc=exc, countdown=countdown) from exc
        return _finish_and_advance(execution_id, workflow_id, step_id, step_name, context, error=str(exc))
    except Exception as exc:
        return _finish_and_advance(execution_id, workflow_id, step_id, step_name, context, error=str(exc))

    return _finish_and_advance(execution_id, workflow_id, step_id, step_name, context, result=result)


def _finish_and_advance(
    execution_id: str,
    workflow_id: str,
    step_id: str,
    step_name: str,
    context: dict,
    result: dict | None = None,
    error: str | None = None,
) -> dict:
    outcome = "success" if error is None else "failure"
    dispatches = advance_workflow(
        execution_id, workflow_id, step_id, step_name, context, outcome, result, error
    )
    for dispatch in dispatches:
        execute_workflow_step_task.apply_async(
            args=[
                dispatch.context,
                workflow_id,
                execution_id,
                dispatch.step_id,
                dispatch.step_name,
                dispatch.target_url,
                dispatch.integration_type,
                dispatch.config,
                dispatch.step_execution_id,
            ]
        )
    return {"step": step_name, "outcome": outcome, "result": result, "error": error}
