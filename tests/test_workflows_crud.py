import pytest
from fastapi import status


@pytest.mark.asyncio
async def test_create_workflow_returns_201_with_created_payload(async_client):
    response = await async_client.post(
        "/api/v1/workflows",
        json={
            "name": "Onboarding SaaS",
            "steps": [
                {"key": "charge", "name": "Créer client Stripe", "target_url": "https://stripe.example/customers"},
                {"key": "notify", "name": "Notifier Slack", "target_url": "https://slack.example/webhook"},
            ],
        },
    )

    assert response.status_code == status.HTTP_201_CREATED
    body = response.json()
    assert body["name"] == "Onboarding SaaS"
    assert body["is_active"] is True
    assert "id" in body
    assert [s["name"] for s in body["steps"]] == ["Créer client Stripe", "Notifier Slack"]
    assert [s["position"] for s in body["steps"]] == [0, 1]
    # Pas d'edges fournies : reliées linéairement (comportement historique de la chain)
    assert [(e["from_step"], e["to_step"], e["condition"]) for e in body["edges"]] == [
        ("charge", "notify", {"on": "always"})
    ]


@pytest.mark.asyncio
async def test_create_workflow_rejects_invalid_step_url(async_client):
    response = await async_client.post(
        "/api/v1/workflows",
        json={"name": "Sync CRM", "steps": [{"key": "a", "name": "Étape", "target_url": "not-a-url"}]},
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_create_workflow_rejects_empty_steps_list(async_client):
    response = await async_client.post(
        "/api/v1/workflows",
        json={"name": "Sync CRM", "steps": []},
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.asyncio
async def test_list_workflows_returns_created_workflows(async_client, create_test_workflow):
    await create_test_workflow(name="A")
    await create_test_workflow(name="B")

    response = await async_client.get("/api/v1/workflows")

    assert response.status_code == status.HTTP_200_OK
    names = {w["name"] for w in response.json()}
    assert names == {"A", "B"}


@pytest.mark.asyncio
async def test_get_workflow_returns_404_when_not_found(async_client):
    fake_uuid = "00000000-0000-0000-0000-000000000000"
    response = await async_client.get(f"/api/v1/workflows/{fake_uuid}")
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.asyncio
async def test_get_workflow_returns_workflow_with_its_steps(async_client, create_test_workflow):
    workflow = await create_test_workflow(
        name="Found Me",
        steps=[("Étape A", "https://a.example"), ("Étape B", "https://b.example")],
    )
    response = await async_client.get(f"/api/v1/workflows/{workflow.id}")
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["name"] == "Found Me"
    assert [s["name"] for s in body["steps"]] == ["Étape A", "Étape B"]


@pytest.mark.asyncio
async def test_list_executions_returns_404_when_workflow_not_found(async_client):
    fake_uuid = "00000000-0000-0000-0000-000000000000"
    response = await async_client.get(f"/api/v1/workflows/{fake_uuid}/executions")
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.asyncio
async def test_list_executions_returns_history_after_trigger(
    async_client, create_test_workflow, mock_execute_step_task
):
    workflow = await create_test_workflow(
        name="Traced via API",
        steps=[("Stripe", "https://stripe.example"), ("Slack", "https://slack.example")],
    )

    trigger_response = await async_client.post(
        f"/api/v1/workflows/{workflow.id}/trigger",
        json={"event_type": "user_signup", "data": {}},
    )
    assert trigger_response.status_code == status.HTTP_202_ACCEPTED
    execution_id = trigger_response.json()["execution_id"]

    response = await async_client.get(f"/api/v1/workflows/{workflow.id}/executions")

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == execution_id
    assert body[0]["status"] == "pending"
    assert [se["name"] for se in body[0]["step_executions"]] == ["Stripe", "Slack"]
