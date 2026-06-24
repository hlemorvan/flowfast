from fastapi import APIRouter, Depends, Header, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis
from app.core.security import verify_api_key
from app.domains.workflows import schemas, services

router = APIRouter(
    prefix="/workflows",
    tags=["Workflows"],
    dependencies=[Depends(verify_api_key)],
)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=schemas.WorkflowResponse)
async def create_workflow(
    payload: schemas.WorkflowCreate,
    db: AsyncSession = Depends(get_db),
):
    """Crée un nouveau workflow."""
    return await services.create_workflow(db, payload)


@router.get("", response_model=list[schemas.WorkflowResponse])
async def list_workflows(db: AsyncSession = Depends(get_db)):
    """Liste tous les workflows enregistrés."""
    return await services.list_workflows(db)


@router.get("/{workflow_id}", response_model=schemas.WorkflowResponse)
async def get_workflow(workflow_id: str, db: AsyncSession = Depends(get_db)):
    """Récupère un workflow par son identifiant."""
    workflow = await services.get_workflow(db, workflow_id)
    if not workflow:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow non trouvé")
    return workflow


@router.get("/{workflow_id}/executions", response_model=list[schemas.WorkflowExecutionResponse])
async def list_executions(workflow_id: str, db: AsyncSession = Depends(get_db)):
    """Liste l'historique d'exécution d'un workflow (la plus récente d'abord)."""
    workflow = await services.get_workflow(db, workflow_id)
    if not workflow:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow non trouvé")
    return await services.list_executions(db, workflow_id)


@router.post("/{workflow_id}/trigger", status_code=status.HTTP_202_ACCEPTED)
async def trigger_workflow(
    workflow_id: str,
    payload: schemas.WebhookPayload,
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Déclenche l'exécution asynchrone du graphe d'étapes d'un workflow.

    Répond immédiatement 202 Accepted avec l'identifiant de l'exécution (à consulter via
    GET .../executions). Retourne 404 si le workflow n'existe pas, 409 s'il est désactivé
    ou n'a aucune étape racine. Un en-tête Idempotency-Key permet de rejouer la même
    requête sans redéclencher l'exécution (le même execution_id est alors renvoyé).
    """
    try:
        execution_id = await services.trigger_workflow(
            db, workflow_id, payload.model_dump(), redis_client, idempotency_key
        )
    except services.WorkflowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow non trouvé") from exc
    except services.WorkflowInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Workflow désactivé") from exc
    except services.WorkflowHasNoStepsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Workflow sans étape configurée"
        ) from exc

    return {"status": "En cours de traitement", "execution_id": execution_id}
