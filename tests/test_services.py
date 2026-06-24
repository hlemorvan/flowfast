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
                WorkflowStepCreate(
                    key="charge", name="Créer client Stripe", target_url="https://stripe.example/customers"
                ),
                WorkflowStepCreate(key="notify", name="Notifier Slack", target_url="https://slack.example/webhook"),
            ],
        ),
    )

    assert workflow.id is not None
    assert workflow.is_active is True
    assert [s.name for s in workflow.steps] == ["Créer client Stripe", "Notifier Slack"]
    assert [s.position for s in workflow.steps] == [0, 1]
    assert len(workflow.edges) == 1
    assert workflow.edges[0].condition == {"on": "always"}


@pytest.mark.asyncio
async def test_create_workflow_persists_explicit_edges(db_session):
    workflow = await services.create_workflow(
        db_session,
        WorkflowCreate(
            name="Branché",
            steps=[
                WorkflowStepCreate(key="charge", name="Charger la carte", target_url="https://stripe.example"),
                WorkflowStepCreate(key="ok", name="Notifier succès", target_url="https://a.example"),
                WorkflowStepCreate(key="ko", name="Notifier échec", target_url="https://b.example"),
            ],
            edges=[
                {"from_step": "charge", "to_step": "ok", "condition": {"on": "success"}},
                {"from_step": "charge", "to_step": "ko", "condition": {"on": "failure"}},
            ],
        ),
    )

    assert len(workflow.edges) == 2
    by_target = {workflow.steps[i].id: workflow.steps[i].key for i in range(len(workflow.steps))}
    edges_by_condition = {e.condition["on"]: by_target[e.to_step_id] for e in workflow.edges}
    assert edges_by_condition == {"success": "ok", "failure": "ko"}


@pytest.mark.asyncio
async def test_list_workflows_returns_created_workflows(db_session, create_test_workflow):
    await create_test_workflow(name="A")
    await create_test_workflow(name="B")

    workflows = await services.list_workflows(db_session)

    assert {w.name for w in workflows} == {"A", "B"}


@pytest.mark.asyncio
async def test_trigger_workflow_dispatches_root_step(
    db_session, create_test_workflow, mock_execute_step_task, redis_client
):
    workflow = await create_test_workflow(name="Active")

    execution_id = await services.trigger_workflow(
        db_session, str(workflow.id), {"event_type": "x"}, redis_client
    )

    assert execution_id
    mock_execute_step_task.apply_async.assert_called_once()


@pytest.mark.asyncio
async def test_trigger_workflow_raises_not_found(db_session, mock_execute_step_task, redis_client):
    with pytest.raises(services.WorkflowNotFoundError):
        await services.trigger_workflow(
            db_session, "00000000-0000-0000-0000-000000000000", {}, redis_client
        )
    mock_execute_step_task.apply_async.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_workflow_raises_inactive(
    db_session, create_test_workflow, mock_execute_step_task, redis_client
):
    workflow = await create_test_workflow(name="Disabled", is_active=False)
    with pytest.raises(services.WorkflowInactiveError):
        await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)
    mock_execute_step_task.apply_async.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_workflow_raises_when_no_steps(
    db_session, create_test_workflow, mock_execute_step_task, redis_client
):
    workflow = await create_test_workflow(name="VideDeSteps")
    workflow.steps.clear()
    await db_session.flush()

    with pytest.raises(services.WorkflowHasNoStepsError):
        await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)
    mock_execute_step_task.apply_async.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_workflow_replay_with_same_idempotency_key_does_not_redispatch(
    db_session, create_test_workflow, mock_execute_step_task, redis_client
):
    workflow = await create_test_workflow(name="Idempotent")

    first_execution_id = await services.trigger_workflow(
        db_session, str(workflow.id), {"event_type": "x"}, redis_client, idempotency_key="key-1"
    )
    second_execution_id = await services.trigger_workflow(
        db_session, str(workflow.id), {"event_type": "x"}, redis_client, idempotency_key="key-1"
    )

    assert first_execution_id == second_execution_id
    mock_execute_step_task.apply_async.assert_called_once()


@pytest.mark.asyncio
async def test_trigger_workflow_without_idempotency_key_dispatches_each_time(
    db_session, create_test_workflow, mock_execute_step_task, redis_client
):
    workflow = await create_test_workflow(name="NonIdempotent")

    await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)
    await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)

    assert mock_execute_step_task.apply_async.call_count == 2


@pytest.mark.asyncio
async def test_trigger_workflow_creates_execution_and_step_execution_rows(
    db_session, create_test_workflow, mock_execute_step_task, redis_client
):
    """trigger_workflow doit créer l'historique (PENDING) avant même de dispatcher
    l'étape racine : c'est ce qui permet au worker de la retrouver, même en mode eager."""
    workflow = await create_test_workflow(
        name="Traced",
        steps=[("Stripe", "https://stripe.example"), ("Slack", "https://slack.example")],
    )

    execution_id = await services.trigger_workflow(db_session, str(workflow.id), {}, redis_client)

    executions = await services.list_executions(db_session, str(workflow.id))
    assert len(executions) == 1
    execution = executions[0]
    assert str(execution.id) == execution_id
    assert [se.name for se in execution.step_executions] == ["Stripe", "Slack"]
    assert all(se.status == ExecutionStatus.PENDING for se in execution.step_executions)


@pytest.mark.asyncio
async def test_list_executions_orders_most_recent_first(db_session, create_test_workflow):
    """created_at est généré côté DB (résolution à la seconde sur SQLite) : on le fixe
    explicitement ici plutôt que de dispatcher deux exécutions coup sur coup, pour ne
    pas dépendre d'un tri ambigu en cas d'égalité de timestamp."""
    workflow = await create_test_workflow(name="Repeated")
    now = datetime.now(timezone.utc)
    older = WorkflowExecution(workflow_id=workflow.id, created_at=now - timedelta(minutes=5))
    newer = WorkflowExecution(workflow_id=workflow.id, created_at=now)
    db_session.add_all([older, newer])
    await db_session.flush()

    executions = await services.list_executions(db_session, str(workflow.id))

    assert [e.id for e in executions] == [newer.id, older.id]
