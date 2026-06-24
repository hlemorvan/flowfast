import pytest

from app.domains.tasks.integrations import build_request


def test_build_request_webhook_posts_raw_context():
    url, body, headers = build_request(
        "webhook", "https://example.com/hook", {}, "wf-1", "Étape", {"a": 1}
    )

    assert url == "https://example.com/hook"
    assert body == {"workflow_id": "wf-1", "step": "Étape", "context": {"a": 1}}
    assert headers == {}


def test_build_request_slack_formats_channel_and_text():
    url, body, headers = build_request(
        "slack", "https://hooks.slack.example/x", {"channel": "#alerts"}, "wf-1", "Notifier", {"a": 1}
    )

    assert url == "https://hooks.slack.example/x"
    assert body == {"channel": "#alerts", "text": "[Notifier] {'a': 1}"}
    assert headers == {}


def test_build_request_slack_defaults_channel_when_not_configured():
    _, body, _ = build_request("slack", "https://hooks.slack.example/x", {}, "wf-1", "Notifier", {})

    assert body["channel"] == "#general"


def test_build_request_stripe_adds_bearer_auth_and_operation():
    url, body, headers = build_request(
        "stripe",
        "https://api.stripe.com/v1/customers",
        {"operation": "create_customer", "api_key": "sk_test_123"},
        "wf-1",
        "Créer client",
        {"email": "a@b.com"},
    )

    assert url == "https://api.stripe.com/v1/customers"
    assert body == {
        "operation": "create_customer",
        "workflow_id": "wf-1",
        "context": {"email": "a@b.com"},
    }
    assert headers == {"Authorization": "Bearer sk_test_123"}


def test_build_request_stripe_falls_back_to_demo_key():
    _, _, headers = build_request(
        "stripe", "https://api.stripe.com/v1/customers", {"operation": "create_customer"}, "wf-1", "S", {}
    )

    assert headers == {"Authorization": "Bearer sk_test_demo_key"}


def test_build_request_unknown_integration_type_raises():
    with pytest.raises(ValueError):
        build_request("carrier-pigeon", "https://example.com", {}, "wf-1", "S", {})
