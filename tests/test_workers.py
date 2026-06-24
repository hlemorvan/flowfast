import httpx
import pytest

from app.domains.tasks.tasks import execute_workflow_step_task


@pytest.fixture(autouse=True)
def mock_execution_tracking(mocker):
    """Ces tests vérifient la logique HTTP de la tâche, pas la persistance en base
    (couverte par tests/test_services.py et tests/test_onboarding_saas_workflow.py)."""
    return {
        "start": mocker.patch("app.domains.tasks.tasks.record_step_start"),
        "success": mocker.patch("app.domains.tasks.tasks.record_step_success"),
        "failure": mocker.patch("app.domains.tasks.tasks.record_step_failure"),
    }


def test_execute_workflow_step_task_merges_response_into_context(mocker, mock_execution_tracking):
    """Vérifie que le résultat JSON de l'étape est fusionné dans le contexte transmis."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 200
    mock_response.raise_for_status = mocker.MagicMock()
    mock_response.json.return_value = {"customer_id": "cus_123"}

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance

    mocker.patch("httpx.Client", return_value=mock_client_instance)

    # Exécution de la tâche en direct (sans passer par Redis/Celery)
    result = execute_workflow_step_task.run(
        context={"event_type": "user_signup"},
        workflow_id="some-uuid",
        execution_id="exec-uuid",
        step_name="Créer client Stripe",
        target_url="https://stripe.example/customers",
        integration_type="webhook",
        config={},
        step_execution_id="step-exec-uuid",
        is_last_step=True,
    )

    assert result == {
        "event_type": "user_signup",
        "Créer client Stripe": {"customer_id": "cus_123"},
    }
    mock_client_instance.post.assert_called_once_with(
        "https://stripe.example/customers",
        json={
            "workflow_id": "some-uuid",
            "step": "Créer client Stripe",
            "context": {"event_type": "user_signup"},
        },
        headers={},
    )
    mock_execution_tracking["start"].assert_called_once_with("step-exec-uuid", "exec-uuid")
    mock_execution_tracking["success"].assert_called_once_with(
        "step-exec-uuid", "exec-uuid", {"customer_id": "cus_123"}, True
    )


def test_execute_workflow_step_task_falls_back_when_response_is_not_json(mocker, mock_execution_tracking):
    """Un service tiers qui ne répond pas en JSON ne doit pas faire planter l'étape."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 204
    mock_response.raise_for_status = mocker.MagicMock()
    mock_response.json.side_effect = ValueError("no JSON body")

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance

    mocker.patch("httpx.Client", return_value=mock_client_instance)

    result = execute_workflow_step_task.run(
        context={},
        workflow_id="some-uuid",
        execution_id="exec-uuid",
        step_name="Notifier Slack",
        target_url="https://slack.example",
        integration_type="webhook",
        config={},
        step_execution_id="step-exec-uuid",
        is_last_step=False,
    )

    assert result == {"Notifier Slack": {"status_code": 204}}


def test_execute_workflow_step_task_propagates_http_error(mocker, mock_execution_tracking):
    """Vérifie que les erreurs HTTP (4xx/5xx) sont propagées pour déclencher le retry Celery."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 500
    mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "Server Error", request=mocker.MagicMock(), response=mock_response
    )

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance

    mocker.patch("httpx.Client", return_value=mock_client_instance)

    with pytest.raises(httpx.HTTPStatusError):
        execute_workflow_step_task.run(
            context={},
            workflow_id="some-uuid",
            execution_id="exec-uuid",
            step_name="Étape",
            target_url="https://example.com/hook",
            integration_type="webhook",
            config={},
            step_execution_id="step-exec-uuid",
            is_last_step=False,
        )

    mock_execution_tracking["failure"].assert_called_once()


def test_execute_workflow_step_task_dispatches_to_slack_connector(mocker, mock_execution_tracking):
    """Une étape integration_type=slack doit poster {"channel", "text"}, pas le payload générique."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 200
    mock_response.raise_for_status = mocker.MagicMock()
    mock_response.json.return_value = {"ok": True}

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance
    mocker.patch("httpx.Client", return_value=mock_client_instance)

    execute_workflow_step_task.run(
        context={"event_type": "user_signup"},
        workflow_id="some-uuid",
        execution_id="exec-uuid",
        step_name="Notifier Slack",
        target_url="https://hooks.slack.example/T000/B000/xxx",
        integration_type="slack",
        config={"channel": "#onboarding"},
        step_execution_id="step-exec-uuid",
        is_last_step=True,
    )

    mock_client_instance.post.assert_called_once_with(
        "https://hooks.slack.example/T000/B000/xxx",
        json={"channel": "#onboarding", "text": "[Notifier Slack] {'event_type': 'user_signup'}"},
        headers={},
    )
