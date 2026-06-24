import pytest
from fastapi import status
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_check(async_client: AsyncClient):
    """Vérifie que l'endpoint de supervision fonctionne."""
    response = await async_client.get("/health")
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "healthy"

@pytest.mark.asyncio
async def test_trigger_workflow_success(async_client: AsyncClient, mock_celery_chain, create_test_workflow):
    """Vérifie que l'API accepte une charge utile valide et déclenche la chaîne d'étapes."""
    # 1. On crée un faux workflow en base via notre fixture
    workflow = await create_test_workflow(name="Workflow Webhook Test")

    # 2. On prépare un payload valide selon notre schéma Pydantic
    payload = {
        "event_type": "user_signup",
        "data": {"email": "test@flowfast.io"}
    }

    # 3. On appelle l'API
    response = await async_client.post(
        f"/api/v1/workflows/{workflow.id}/trigger",
        json=payload
    )

    # 4. Assertions : l'API doit répondre immédiatement 202 Accepted
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json()["status"] == "En cours de traitement"
    assert response.json()["task_id"] == "mocked-task-id"

    # On vérifie que la chaîne Celery a bien été construite et dispatchée
    mock_celery_chain.assert_called_once()
    mock_celery_chain.return_value.apply_async.assert_called_once()

@pytest.mark.asyncio
async def test_trigger_workflow_inactive(async_client: AsyncClient, mock_celery_chain, create_test_workflow):
    """Vérifie que l'API refuse de déclencher un workflow désactivé (is_active=False)."""
    workflow = await create_test_workflow(name="Workflow Désactivé", is_active=False)
    payload = {"event_type": "test", "data": {}}

    response = await async_client.post(
        f"/api/v1/workflows/{workflow.id}/trigger",
        json=payload
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == "Workflow désactivé"
    mock_celery_chain.assert_not_called()

@pytest.mark.asyncio
async def test_trigger_workflow_idempotency_key_prevents_duplicate_dispatch(
    async_client: AsyncClient, mock_celery_chain, create_test_workflow
):
    """Un replay avec le même en-tête Idempotency-Key ne doit pas redéclencher Celery."""
    workflow = await create_test_workflow(name="Idempotent API")
    payload = {"event_type": "test", "data": {}}
    mock_celery_chain.return_value.apply_async.return_value.id = "task-abc"
    headers = {"Idempotency-Key": "replay-1"}

    first = await async_client.post(
        f"/api/v1/workflows/{workflow.id}/trigger", json=payload, headers=headers
    )
    second = await async_client.post(
        f"/api/v1/workflows/{workflow.id}/trigger", json=payload, headers=headers
    )

    assert first.json()["task_id"] == second.json()["task_id"] == "task-abc"
    mock_celery_chain.assert_called_once()

@pytest.mark.asyncio
async def test_trigger_workflow_no_steps(
    async_client: AsyncClient, mock_celery_chain, create_test_workflow, db_session
):
    """Vérifie que l'API refuse de déclencher un workflow sans aucune étape configurée."""
    workflow = await create_test_workflow(name="Sans étape")
    workflow.steps.clear()
    await db_session.flush()
    payload = {"event_type": "test", "data": {}}

    response = await async_client.post(
        f"/api/v1/workflows/{workflow.id}/trigger",
        json=payload
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == "Workflow sans étape configurée"
    mock_celery_chain.assert_not_called()

@pytest.mark.asyncio
async def test_trigger_workflow_not_found(async_client: AsyncClient, mock_celery_chain):
    """Vérifie que l'API renvoie une erreur 404 si l'UUID n'existe pas en base."""
    fake_uuid = "00000000-0000-0000-0000-000000000000"
    payload = {"event_type": "test", "data": {}}

    response = await async_client.post(
        f"/api/v1/workflows/{fake_uuid}/trigger",
        json=payload
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "Workflow non trouvé"
    mock_celery_chain.assert_not_called()
