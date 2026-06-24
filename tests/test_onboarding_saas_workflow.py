"""Reproduit le cas d'usage motivant du multi-étapes : onboarding SaaS.

Stripe (création client) -> DB interne (création workspace) -> Slack (notification),
chaque étape recevant le contexte accumulé par les étapes précédentes. La chaîne est
exécutée pour de vrai via le mode `task_always_eager` de Celery (synchrone, sans broker),
seuls les appels HTTP sortants sont mockés.
"""

import pytest

from app.domains.workflows import services
from app.domains.workflows.models import WorkflowStep
from app.workers.celery_app import celery_app


@pytest.fixture
def eager_celery():
    """Exécute les tâches Celery de façon synchrone et locale, sans broker (mode eager)."""
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    yield celery_app
    celery_app.conf.task_always_eager = False
    celery_app.conf.task_eager_propagates = False


def test_onboarding_saas_workflow_chains_steps_and_accumulates_context(mocker, eager_celery):
    responses_by_url = {
        "https://stripe.example/customers": {"customer_id": "cus_123"},
        "https://internal.example/workspaces": {"workspace_id": "wks_456"},
        "https://slack.example/webhook": {"ok": True},
    }

    def fake_post(url, json):
        mock_response = mocker.MagicMock()
        mock_response.status_code = 200
        mock_response.raise_for_status = mocker.MagicMock()
        mock_response.json.return_value = responses_by_url[url]
        return mock_response

    mock_client_instance = mocker.MagicMock()
    mock_client_instance.post.side_effect = fake_post
    mock_client_instance.__enter__.return_value = mock_client_instance
    mocker.patch("httpx.Client", return_value=mock_client_instance)

    steps = [
        WorkflowStep(name="Créer client Stripe", target_url="https://stripe.example/customers", position=0),
        WorkflowStep(name="Créer workspace", target_url="https://internal.example/workspaces", position=1),
        WorkflowStep(name="Notifier Slack", target_url="https://slack.example/webhook", position=2),
    ]

    step_chain = services._build_step_chain("workflow-onboarding", steps, {"event_type": "user_signup"})
    final_context = step_chain.apply_async().get()

    assert final_context == {
        "event_type": "user_signup",
        "Créer client Stripe": {"customer_id": "cus_123"},
        "Créer workspace": {"workspace_id": "wks_456"},
        "Notifier Slack": {"ok": True},
    }

    # Les 3 appels ont bien eu lieu, dans l'ordre des positions des étapes
    called_urls = [call.args[0] for call in mock_client_instance.post.call_args_list]
    assert called_urls == [
        "https://stripe.example/customers",
        "https://internal.example/workspaces",
        "https://slack.example/webhook",
    ]


def test_build_step_chain_preserves_step_order(mocker):
    """La construction de la chain (sans exécution) place les étapes dans l'ordre attendu."""
    steps = [
        WorkflowStep(name="Stripe", target_url="https://a", position=0),
        WorkflowStep(name="DB interne", target_url="https://b", position=1),
        WorkflowStep(name="Slack", target_url="https://c", position=2),
    ]

    result = services._build_step_chain("wf-1", steps, {"event_type": "user_signup"})

    assert len(result.tasks) == 3
    assert result.tasks[0].args == ({"event_type": "user_signup"}, "wf-1", "Stripe", "https://a")
    assert result.tasks[1].args == ("wf-1", "DB interne", "https://b")
    assert result.tasks[2].args == ("wf-1", "Slack", "https://c")
