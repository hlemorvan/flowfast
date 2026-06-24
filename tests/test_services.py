from datetime import datetime, timedelta, timezone

import pytest

from app.domains.workflows import services
from app.domains.workflows.models import ExecutionStatus, WorkflowExecution
from app.domains.workflows.schemas import WorkflowCreate, WorkflowStepCreate


@pytest.mark.asyncio
async def test_get_workflow_invalid_uuid_returns_none(db_session):
    """Un identifiant qui n'est pas un UUID valide ne doit jamais atteindre la DB."""
    result = await services.get_workflow(db_session, "not-a-uuid")
    assert result is None


@pytest.mark.asyncio
async def test_get_workflow_not_found_returns_none(db_session):
    result = await services.get_workflow(db_session, "00000000-0000-0000-0000-000000000000")
    assert result is None


@pytest.mark.asyncio
async def test_get_workflow_found(db_session, create_test_workflow):
    workflow = await create_test_workflow(name="Found")
    result = await services.get_workflow(db_session, str(workflow.id))
    assert result.id == workflow.id


@pytest.mark.asyncio
async def test_create_workflow_persists_steps_in_order(db_session):
    workflow = await services.create_workflow(
        db_session,
        WorkflowCreate(
            name="Onboarding SaaS",
            steps=[
                WorkflowStepCreate(name="Créer client Stripe", target_url="https://stripe.example/customers"),
                WorkflowStepCreate(name="Notifier Slack", target_url="https://slack.example/webhook"),
            ],
        ),
    )

    assert workflow.id is not None
    assert workflow.is_active is True
    assert [s.name for s in workflow.steps] == ["Créer client Stripe", "Notifier Slack"]
    assert [s.position for s in workflow.steps] == [0, 1]


@pytest.mark.asyncio
async def test_list_workflows_returns_created_workflows(db_session, create_test_workflow):
    await create_test_workflow(name="A")
    await create_test_workflow(name="B")

    workflows = await services.list_workflows(db_session)

    assert {w.name for w in workflows} == {"A", "B"}


@pytest.mark.asyncio
async def test_trigger_workflow_dispatches_chain(
    db_session, create_test_workflow, mock_celery_chain, redis_client
):
    workflow = await create_test_workflow(name="Active")
    mock_celery_chain.return_value.apply_async.return_value.id = "task-123"

    task_id = await services.trigger_workflow(db_session, str(workflow.id), {"event_type": "x"}, redis_client)

    assert task_id == "task-123"
    mock_celery_chain.assert_called_once()
    mock_celery_chain.return_value.apply_async.assert_called_once()


@pytest.mark.asyncio
async def test_trigger_workflow_raises_not_found(db_session, mock_celery_chain, redis_client):
    with pytest.raises(services.WorkflowNotFoundError):
        await services.trigger_workflow(
            db_session, "00000000-0000-0000-0000-000000000000", {}, redis_client
        )
    mock_celery_chain.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_workflow_raises_inactive(
    db_session, create_test_workflow, mock_celery_chain, redis_client
):
    workflow = await create_test_workflow(name="Disabled", is_active=False)
    with pytest.raises(services.WorkflowInactiveError):
        await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)
    mock_celery_chain.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_workflow_raises_when_no_steps(
    db_session, create_test_workflow, mock_celery_chain, redis_client
):
    workflow = await create_test_workflow(name="VideDeSteps")
    workflow.steps.clear()
    await db_session.flush()

    with pytest.raises(services.WorkflowHasNoStepsError):
        await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)
    mock_celery_chain.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_workflow_replay_with_same_idempotency_key_does_not_redispatch(
    db_session, create_test_workflow, mock_celery_chain, redis_client
):
    workflow = await create_test_workflow(name="Idempotent")
    mock_celery_chain.return_value.apply_async.return_value.id = "task-first"

    first_task_id = await services.trigger_workflow(
        db_session, str(workflow.id), {"event_type": "x"}, redis_client, idempotency_key="key-1"
    )
    second_task_id = await services.trigger_workflow(
        db_session, str(workflow.id), {"event_type": "x"}, redis_client, idempotency_key="key-1"
    )

    assert first_task_id == "task-first"
    assert second_task_id == "task-first"
    mock_celery_chain.assert_called_once()


@pytest.mark.asyncio
async def test_trigger_workflow_without_idempotency_key_dispatches_each_time(
    db_session, create_test_workflow, mock_celery_chain, redis_client
):
    workflow = await create_test_workflow(name="NonIdempotent")

    await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)
    await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)

    assert mock_celery_chain.call_count == 2


@pytest.mark.asyncio
async def test_trigger_workflow_creates_execution_and_step_execution_rows(
    db_session, create_test_workflow, mock_celery_chain, redis_client
):
    """trigger_workflow doit créer l'historique (PENDING) avant même de dispatcher la
    chain : c'est ce qui permet au worker de le retrouver, même en mode eager."""
    workflow = await create_test_workflow(
        name="Traced",
        steps=[("Stripe", "https://stripe.example"), ("Slack", "https://slack.example")],
    )
    mock_celery_chain.return_value.apply_async.return_value.id = "task-traced"

    task_id = await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)

    executions = await services.list_executions(db_session, str(workflow.id))
    assert len(executions) == 1
    execution = executions[0]
    assert execution.task_id == task_id
    assert [se.name for se in execution.step_executions] == ["Stripe", "Slack"]
    assert all(se.status == ExecutionStatus.PENDING for se in execution.step_executions)


@pytest.mark.asyncio
async def test_list_executions_orders_most_recent_first(db_session, create_test_workflow):
    """created_at est généré côté DB (résolution à la seconde sur SQLite) : on le fixe
    explicitement ici plutôt que de dispatcher deux exécutions coup sur coup, pour ne
    pas dépendre d'un tri ambigu en cas d'égalité de timestamp."""
    workflow = await create_test_workflow(name="Repeated")
    now = datetime.now(timezone.utc)
    older = WorkflowExecution(
        workflow_id=workflow.id, task_id="task-older", created_at=now - timedelta(minutes=5)
    )
    newer = WorkflowExecution(workflow_id=workflow.id, task_id="task-newer", created_at=now)
    db_session.add_all([older, newer])
    await db_session.flush()

    executions = await services.list_executions(db_session, str(workflow.id))

    assert [e.task_id for e in executions] == ["task-newer", "task-older"]
