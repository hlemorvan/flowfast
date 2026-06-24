"""Dashboard HTML minimal (server-rendered, sans JS framework) : lister/créer des
workflows, les déclencher, consulter leur historique d'exécution.

Volontairement séparé de app.domains.workflows.routes (l'API JSON) : pas
d'authentification ici (verify_api_key ne s'applique qu'à /api/v1), ce dashboard
n'est donc pas destiné à être exposé publiquement en l'état - c'est une vitrine de
démo, pas un panneau d'administration en prod.
"""

import json
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis
from app.domains.workflows import services
from app.domains.workflows.schemas import WebhookPayload, WorkflowCreate, WorkflowStepCreate

router = APIRouter(prefix="/ui", tags=["UI"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/workflows")
async def ui_list_workflows(request: Request, db: AsyncSession = Depends(get_db)):
    workflows = await services.list_workflows(db)
    return templates.TemplateResponse(
        request, "workflows_list.html", {"workflows": workflows, "error": request.query_params.get("error")}
    )


@router.post("/workflows")
async def ui_create_workflow(
    db: AsyncSession = Depends(get_db),
    name: str = Form(...),
    step_name: list[str] = Form([]),
    step_target_url: list[str] = Form([]),
    step_integration_type: list[str] = Form([]),
    step_config: list[str] = Form([]),
):
    try:
        steps = [
            WorkflowStepCreate.model_validate(
                {
                    # Le formulaire ne permet pas de définir des edges/conditions
                    # personnalisées (juste une chaîne linéaire) : la key n'a donc pas
                    # besoin d'être saisie par l'utilisateur, un identifiant positionnel
                    # suffit.
                    "key": f"step_{index}",
                    "name": s_name,
                    "target_url": s_url,
                    "integration_type": s_type,
                    "config": json.loads(s_config) if s_config.strip() else {},
                }
            )
            for index, (s_name, s_url, s_type, s_config) in enumerate(
                zip(step_name, step_target_url, step_integration_type, step_config, strict=False)
            )
            if s_name.strip() and s_url.strip()
        ]
        workflow_data = WorkflowCreate.model_validate({"name": name, "steps": steps})
    except (ValidationError, json.JSONDecodeError) as exc:
        return RedirectResponse(f"/ui/workflows?error={quote(str(exc))}", status_code=303)

    workflow = await services.create_workflow(db, workflow_data)
    await db.commit()
    return RedirectResponse(f"/ui/workflows/{workflow.id}", status_code=303)


@router.get("/workflows/{workflow_id}")
async def ui_workflow_detail(request: Request, workflow_id: str, db: AsyncSession = Depends(get_db)):
    workflow = await services.get_workflow(db, workflow_id)
    if not workflow:
        return RedirectResponse("/ui/workflows?error=Workflow+non+trouv%C3%A9", status_code=303)
    executions = await services.list_executions(db, workflow_id)
    return templates.TemplateResponse(
        request,
        "workflow_detail.html",
        {"workflow": workflow, "executions": executions, "error": request.query_params.get("error")},
    )


@router.post("/workflows/{workflow_id}/trigger")
async def ui_trigger_workflow(
    workflow_id: str,
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
    event_type: str = Form(...),
    data: str = Form("{}"),
):
    try:
        payload = WebhookPayload(event_type=event_type, data=json.loads(data) if data.strip() else {})
    except (ValidationError, json.JSONDecodeError) as exc:
        return RedirectResponse(f"/ui/workflows/{workflow_id}?error={quote(str(exc))}", status_code=303)

    try:
        await services.trigger_workflow(db, workflow_id, payload.model_dump(), redis_client)
    except (
        services.WorkflowNotFoundError,
        services.WorkflowInactiveError,
        services.WorkflowHasNoStepsError,
    ) as exc:
        return RedirectResponse(f"/ui/workflows/{workflow_id}?error={quote(str(exc))}", status_code=303)

    return RedirectResponse(f"/ui/workflows/{workflow_id}", status_code=303)
