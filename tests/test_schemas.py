import uuid

import pytest
from pydantic import ValidationError

from app.domains.workflows.schemas import (
    WebhookPayload,
    WorkflowCreate,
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
        steps=[WorkflowStepCreate(name="Étape", target_url="https://example.com/hook")],
    )
    assert workflow.is_active is True


def test_workflow_create_rejects_empty_steps():
    with pytest.raises(ValidationError):
        WorkflowCreate(name="Sync CRM", steps=[])


def test_workflow_step_create_rejects_invalid_url():
    with pytest.raises(ValidationError):
        WorkflowStepCreate(name="Étape", target_url="not-a-url")


def test_workflow_response_reads_orm_attributes():
    class FakeOrmStep:
        id = uuid.uuid4()
        name = "Créer client Stripe"
        target_url = "https://example.com/hook"
        position = 0

    class FakeOrmWorkflow:
        id = uuid.uuid4()
        name = "Test Workflow"
        is_active = True
        steps = [FakeOrmStep()]

    response = WorkflowResponse.model_validate(FakeOrmWorkflow())
    assert response.name == "Test Workflow"
    assert response.is_active is True
    assert response.steps[0].name == "Créer client Stripe"
    assert response.steps[0].target_url == "https://example.com/hook"
