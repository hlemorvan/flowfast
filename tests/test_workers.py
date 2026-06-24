import httpx
import pytest

from app.domains.tasks.tasks import execute_workflow_step_task


def test_execute_workflow_step_task_merges_response_into_context(mocker):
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
        step_name="Créer client Stripe",
        target_url="https://stripe.example/customers",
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
    )


def test_execute_workflow_step_task_falls_back_when_response_is_not_json(mocker):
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
        context={}, workflow_id="some-uuid", step_name="Notifier Slack", target_url="https://slack.example"
    )

    assert result == {"Notifier Slack": {"status_code": 204}}


def test_execute_workflow_step_task_propagates_http_error(mocker):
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
            context={}, workflow_id="some-uuid", step_name="Étape", target_url="https://example.com/hook"
        )
