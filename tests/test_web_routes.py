import pytest
from fastapi import status


@pytest.mark.asyncio
async def test_root_redirects_to_ui_workflows(async_client):
    response = await async_client.get("/", follow_redirects=False)
    assert response.status_code in (status.HTTP_307_TEMPORARY_REDIRECT, status.HTTP_302_FOUND)
    assert response.headers["location"] == "/ui/workflows"


@pytest.mark.asyncio
async def test_ui_list_workflows_renders_existing_workflows(async_client, create_test_workflow):
    await create_test_workflow(name="Dashboard Test")
    response = await async_client.get("/ui/workflows")
    assert response.status_code == status.HTTP_200_OK
    assert "Dashboard Test" in response.text


@pytest.mark.asyncio
async def test_ui_list_workflows_shows_error_banner_from_query_param(async_client):
    response = await async_client.get("/ui/workflows?error=Oups")
    assert "Oups" in response.text


@pytest.mark.asyncio
async def test_ui_create_workflow_redirects_to_detail_page(async_client):
    response = await async_client.post(
        "/ui/workflows",
        data={
            "name": "Créé via UI",
            "step_name": ["Étape A"],
            "step_target_url": ["https://example.com/a"],
            "step_integration_type": ["webhook"],
            "step_config": [""],
        },
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_303_SEE_OTHER
    assert response.headers["location"].startswith("/ui/workflows/")


@pytest.mark.asyncio
async def test_ui_create_workflow_with_slack_and_stripe_steps(async_client):
    response = await async_client.post(
        "/ui/workflows",
        data={
            "name": "Onboarding multi-connecteurs",
            "step_name": ["Stripe", "Slack"],
            "step_target_url": ["https://stripe.example", "https://slack.example"],
            "step_integration_type": ["stripe", "slack"],
            "step_config": ['{"operation": "create_customer"}', '{"channel": "#x"}'],
        },
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_303_SEE_OTHER

    detail = await async_client.get(response.headers["location"])
    assert "stripe" in detail.text
    assert "slack" in detail.text


@pytest.mark.asyncio
async def test_ui_create_workflow_invalid_config_redirects_with_error(async_client):
    response = await async_client.post(
        "/ui/workflows",
        data={
            "name": "Stripe cassé",
            "step_name": ["Stripe"],
            "step_target_url": ["https://stripe.example"],
            "step_integration_type": ["stripe"],
            "step_config": ["{}"],
        },
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_303_SEE_OTHER
    assert response.headers["location"].startswith("/ui/workflows?error=")


@pytest.mark.asyncio
async def test_ui_workflow_detail_shows_steps_and_redirects_when_missing(async_client, create_test_workflow):
    workflow = await create_test_workflow(
        name="Détail UI", steps=[("Étape A", "https://a.example")]
    )
    response = await async_client.get(f"/ui/workflows/{workflow.id}")
    assert response.status_code == status.HTTP_200_OK
    assert "Détail UI" in response.text
    assert "Étape A" in response.text

    missing = await async_client.get(
        "/ui/workflows/00000000-0000-0000-0000-000000000000", follow_redirects=False
    )
    assert missing.status_code == status.HTTP_303_SEE_OTHER
    assert missing.headers["location"].startswith("/ui/workflows?error=")


@pytest.mark.asyncio
async def test_ui_trigger_workflow_redirects_back_to_detail(
    async_client, create_test_workflow, mock_execute_step_task
):
    workflow = await create_test_workflow(name="Déclenché via UI")
    response = await async_client.post(
        f"/ui/workflows/{workflow.id}/trigger",
        data={"event_type": "user_signup", "data": "{}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_303_SEE_OTHER
    assert response.headers["location"] == f"/ui/workflows/{workflow.id}"
    mock_execute_step_task.apply_async.assert_called_once()


@pytest.mark.asyncio
async def test_ui_trigger_inactive_workflow_redirects_with_error(
    async_client, create_test_workflow, mock_execute_step_task
):
    workflow = await create_test_workflow(name="Inactif via UI", is_active=False)
    response = await async_client.post(
        f"/ui/workflows/{workflow.id}/trigger",
        data={"event_type": "user_signup", "data": "{}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_303_SEE_OTHER
    assert response.headers["location"].startswith(f"/ui/workflows/{workflow.id}?error=")
    mock_execute_step_task.apply_async.assert_not_called()


@pytest.mark.asyncio
async def test_ui_trigger_workflow_invalid_json_data_redirects_with_error(
    async_client, create_test_workflow, mock_execute_step_task
):
    workflow = await create_test_workflow(name="Bad payload via UI")
    response = await async_client.post(
        f"/ui/workflows/{workflow.id}/trigger",
        data={"event_type": "user_signup", "data": "{not-json"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_303_SEE_OTHER
    assert response.headers["location"].startswith(f"/ui/workflows/{workflow.id}?error=")
    mock_execute_step_task.apply_async.assert_not_called()
