import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_list_workflows_requires_api_key(async_client):
    """async_client est utilisé uniquement pour activer les overrides DB/Redis sur `app`."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client_without_key:
        response = await client_without_key.get("/api/v1/workflows")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_list_workflows_rejects_wrong_api_key(async_client):
    response = await async_client.get("/api/v1/workflows", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_list_workflows_accepts_correct_api_key(async_client):
    response = await async_client.get("/api/v1/workflows")
    assert response.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_trigger_workflow_requires_api_key(async_client, mock_execute_step_task, create_test_workflow):
    workflow = await create_test_workflow(name="Secured")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client_without_key:
        response = await client_without_key.post(
            f"/api/v1/workflows/{workflow.id}/trigger",
            json={"event_type": "test", "data": {}},
        )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    mock_execute_step_task.apply_async.assert_not_called()
