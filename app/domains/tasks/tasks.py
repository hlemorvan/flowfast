# app/domains/tasks/tasks.py
import httpx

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
    self, context: dict, workflow_id: str, step_name: str, target_url: str
) -> dict:
    """Exécute une étape du workflow : POST vers target_url, fusionne le résultat dans le contexte.

    Une étape = une tâche Celery distincte : si elle échoue, seule cette étape est
    retentée (retry/backoff individuel), pas les étapes précédentes déjà exécutées
    avec succès dans la chaîne.
    """
    with httpx.Client(timeout=5.0) as client:
        response = client.post(
            target_url, json={"workflow_id": workflow_id, "step": step_name, "context": context}
        )
        response.raise_for_status()

    return {**context, step_name: _safe_json(response)}
