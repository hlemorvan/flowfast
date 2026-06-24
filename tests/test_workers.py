import httpx
import pytest

from app.domains.tasks.tasks import execute_workflow_step_task


@pytest.fixture(autouse=True)
def mocks(mocker):
    """Ces tests vérifient la logique HTTP/connecteur de la tâche, pas la persistance ni
    l'avancée du graphe (couvertes par tests/test_services.py et
    tests/test_onboarding_saas_workflow.py)."""
    return {
        "start": mocker.patch("app.domains.tasks.tasks.record_step_start"),
        "advance": mocker.patch("app.domains.tasks.tasks.advance_workflow", return_value=[]),
    }


def test_execute_workflow_step_task_merges_response_into_context(mocker, mocks):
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
        step_id="step-uuid",
        step_name="Créer client Stripe",
        target_url="https://stripe.example/customers",
        integration_type="webhook",
        config={},
        step_execution_id="step-exec-uuid",
    )

    assert result == {
        "step": "Créer client Stripe",
        "outcome": "success",
        "result": {"customer_id": "cus_123"},
        "error": None,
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
    mocks["start"].assert_called_once_with("step-exec-uuid", "exec-uuid")
    mocks["advance"].assert_called_once_with(
        "exec-uuid",
        "some-uuid",
        "step-uuid",
        "Créer client Stripe",
        {"event_type": "user_signup"},
        "success",
        {"customer_id": "cus_123"},
        None,
    )


def test_execute_workflow_step_task_falls_back_when_response_is_not_json(mocker, mocks):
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
        step_id="step-uuid",
        step_name="Notifier Slack",
        target_url="https://slack.example",
        integration_type="webhook",
        config={},
        step_execution_id="step-exec-uuid",
    )

    assert result["outcome"] == "success"
    assert result["result"] == {"status_code": 204}


def test_execute_workflow_step_task_takes_failure_branch_on_http_error(mocker, mocks):
    """Une erreur HTTP définitive (4xx/5xx, pas dans RETRYABLE_EXCEPTIONS) ne fait plus
    planter toute l'exécution : l'étape est marquée FAILED et la branche "failure"/"always"
    est prise, sans exception levée hors de la tâche."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 500
    mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "Server Error", request=mocker.MagicMock(), response=mock_response
    )

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance

    mocker.patch("httpx.Client", return_value=mock_client_instance)

    result = execute_workflow_step_task.run(
        context={},
        workflow_id="some-uuid",
        execution_id="exec-uuid",
        step_id="step-uuid",
        step_name="Étape",
        target_url="https://example.com/hook",
        integration_type="webhook",
        config={},
        step_execution_id="step-exec-uuid",
    )

    assert result["outcome"] == "failure"
    assert "Server Error" in result["error"]
    mocks["advance"].assert_called_once_with(
        "exec-uuid", "some-uuid", "step-uuid", "Étape", {}, "failure", None, result["error"]
    )


def test_execute_workflow_step_task_retries_request_errors_within_budget(mocker, mocks):
    """Une erreur réseau transitoire (RequestError) avec du budget de retry restant doit
    déclencher self.retry() plutôt que de prendre directement la branche d'échec."""
    mocker.patch("httpx.Client", side_effect=httpx.ConnectError("connection refused"))
    retry_spy = mocker.patch.object(
        execute_workflow_step_task, "retry", side_effect=Exception("retry called")
    )

    with pytest.raises(Exception, match="retry called"):
        execute_workflow_step_task.run(
            context={},
            workflow_id="some-uuid",
            execution_id="exec-uuid",
            step_id="step-uuid",
            step_name="Étape",
            target_url="https://example.com/hook",
            integration_type="webhook",
            config={},
            step_execution_id="step-exec-uuid",
        )

    retry_spy.assert_called_once()
    mocks["advance"].assert_not_called()


def test_execute_workflow_step_task_dispatches_to_slack_connector(mocker, mocks):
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
        step_id="step-uuid",
        step_name="Notifier Slack",
        target_url="https://hooks.slack.example/T000/B000/xxx",
        integration_type="slack",
        config={"channel": "#onboarding"},
        step_execution_id="step-exec-uuid",
    )

    mock_client_instance.post.assert_called_once_with(
        "https://hooks.slack.example/T000/B000/xxx",
        json={"channel": "#onboarding", "text": "[Notifier Slack] {'event_type': 'user_signup'}"},
        headers={},
    )


def test_execute_workflow_step_task_dispatches_returned_advance_to_celery(mocker, mocks):
    """Les StepDispatch renvoyées par advance_workflow doivent être réellement
    dispatchées (apply_async), pas juste calculées."""
    from app.domains.tasks.orchestration import StepDispatch

    mock_response = mocker.MagicMock()
    mock_response.status_code = 200
    mock_response.raise_for_status = mocker.MagicMock()
    mock_response.json.return_value = {"ok": True}
    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.return_value = mock_response
    mock_client_instance.__enter__.return_value = mock_client_instance
    mocker.patch("httpx.Client", return_value=mock_client_instance)

    mocks["advance"].return_value = [
        StepDispatch(
            context={"a": 1},
            step_id="next-step-uuid",
            step_name="Next",
            target_url="https://next.example",
            integration_type="webhook",
            config={},
            step_execution_id="next-step-exec-uuid",
        )
    ]
    apply_async_spy = mocker.patch.object(execute_workflow_step_task, "apply_async")

    execute_workflow_step_task.run(
        context={},
        workflow_id="wf-1",
        execution_id="exec-uuid",
        step_id="step-uuid",
        step_name="Étape",
        target_url="https://example.com/hook",
        integration_type="webhook",
        config={},
        step_execution_id="step-exec-uuid",
    )

    apply_async_spy.assert_called_once_with(
        args=[
            {"a": 1},
            "wf-1",
            "exec-uuid",
            "next-step-uuid",
            "Next",
            "https://next.example",
            "webhook",
            {},
            "next-step-exec-uuid",
        ]
    )
