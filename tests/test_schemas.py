import uuid

import pytest
from pydantic import ValidationError

from app.domains.workflows.models import IntegrationType
from app.domains.workflows.schemas import (
    WebhookPayload,
    WorkflowCreate,
    WorkflowEdgeCreate,
    WorkflowResponse,
    WorkflowStepCreate,
)


def test_webhook_payload_defaults_data_to_empty_dict():
    payload = WebhookPayload(event_type="user_signup")
    assert payload.data == {}


def test_webhook_payload_rejects_too_short_event_type():
    with pytest.raises(ValidationError):
        WebhookPayload(event_type="a")


def test_webhook_payload_rejects_missing_event_type():
    with pytest.raises(ValidationError):
        WebhookPayload(data={"foo": "bar"})


def test_workflow_create_defaults_is_active_to_true():
    workflow = WorkflowCreate(
        name="Sync CRM",
        steps=[WorkflowStepCreate(key="a", name="Étape", target_url="https://example.com/hook")],
    )
    assert workflow.is_active is True


def test_workflow_create_rejects_empty_steps():
    with pytest.raises(ValidationError):
        WorkflowCreate(name="Sync CRM", steps=[])


def test_workflow_step_create_rejects_invalid_url():
    with pytest.raises(ValidationError):
        WorkflowStepCreate(key="a", name="Étape", target_url="not-a-url")


def test_workflow_response_reads_orm_attributes():
    class FakeOrmStep:
        id = uuid.uuid4()
        key = "charge"
        name = "Créer client Stripe"
        target_url = "https://example.com/hook"
        position = 0
        integration_type = IntegrationType.WEBHOOK
        config: dict = {}

    class FakeOrmWorkflow:
        id = uuid.uuid4()
        name = "Test Workflow"
        is_active = True
        steps = [FakeOrmStep()]
        edges: list = []

    response = WorkflowResponse.model_validate(FakeOrmWorkflow())
    assert response.name == "Test Workflow"
    assert response.is_active is True
    assert response.steps[0].name == "Créer client Stripe"
    assert response.steps[0].target_url == "https://example.com/hook"


def test_workflow_step_create_defaults_to_webhook_integration():
    step = WorkflowStepCreate(key="a", name="Étape", target_url="https://example.com/hook")
    assert step.integration_type == IntegrationType.WEBHOOK
    assert step.config == {}


def test_workflow_step_create_accepts_valid_slack_config():
    step = WorkflowStepCreate(
        key="notify",
        name="Notifier Slack",
        target_url="https://hooks.slack.example/x",
        integration_type=IntegrationType.SLACK,
        config={"channel": "#alerts"},
    )
    assert step.config == {"channel": "#alerts"}


def test_workflow_step_create_rejects_stripe_config_without_operation():
    with pytest.raises(ValidationError):
        WorkflowStepCreate(
            key="charge",
            name="Créer client Stripe",
            target_url="https://api.stripe.com/v1/customers",
            integration_type=IntegrationType.STRIPE,
            config={},
        )


def test_workflow_step_create_rejects_unknown_config_keys_for_integration_type():
    with pytest.raises(ValidationError):
        WorkflowStepCreate(
            key="a",
            name="Étape",
            target_url="https://example.com/hook",
            integration_type=IntegrationType.WEBHOOK,
            config={"unexpected": "value"},
        )


def _step(key: str) -> WorkflowStepCreate:
    return WorkflowStepCreate(key=key, name=f"Étape {key}", target_url="https://example.com/hook")


def test_workflow_create_auto_links_steps_linearly_when_no_edges_given():
    workflow = WorkflowCreate(name="Linéaire", steps=[_step("a"), _step("b"), _step("c")])

    assert [(e.from_step, e.to_step, e.condition.on.value) for e in workflow.edges] == [
        ("a", "b", "always"),
        ("b", "c", "always"),
    ]


def test_workflow_create_keeps_explicit_edges_as_given():
    workflow = WorkflowCreate(
        name="Branché",
        steps=[_step("charge"), _step("ok"), _step("ko")],
        edges=[
            WorkflowEdgeCreate(from_step="charge", to_step="ok", condition={"on": "success"}),
            WorkflowEdgeCreate(from_step="charge", to_step="ko", condition={"on": "failure"}),
        ],
    )

    assert len(workflow.edges) == 2


def test_workflow_create_rejects_duplicate_step_keys():
    with pytest.raises(ValidationError, match="uniques"):
        WorkflowCreate(name="Dup", steps=[_step("a"), _step("a")])


def test_workflow_create_rejects_edge_referencing_unknown_step():
    with pytest.raises(ValidationError, match="from_step"):
        WorkflowCreate(
            name="Bad edge",
            steps=[_step("a"), _step("b")],
            edges=[WorkflowEdgeCreate(from_step="ghost", to_step="b", condition={"on": "always"})],
        )


def test_workflow_create_rejects_cycles():
    with pytest.raises(ValidationError, match="cycle"):
        WorkflowCreate(
            name="Cycle",
            steps=[_step("a"), _step("b")],
            edges=[
                WorkflowEdgeCreate(from_step="a", to_step="b", condition={"on": "always"}),
                WorkflowEdgeCreate(from_step="b", to_step="a", condition={"on": "always"}),
            ],
        )


def test_edge_condition_rejects_field_without_on_result():
    with pytest.raises(ValidationError):
        WorkflowEdgeCreate(from_step="a", to_step="b", condition={"on": "success", "field": "status"})


def test_edge_condition_rejects_on_result_without_field():
    with pytest.raises(ValidationError):
        WorkflowEdgeCreate(from_step="a", to_step="b", condition={"on": "result"})


def test_edge_condition_accepts_result_with_field_and_equals():
    edge = WorkflowEdgeCreate(
        from_step="a", to_step="b", condition={"on": "result", "field": "status", "equals": "approved"}
    )
    assert edge.condition.field == "status"
    assert edge.condition.equals == "approved"
