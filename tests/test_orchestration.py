"""Teste advance_workflow() directement (sync, sans Celery/eager) : c'est la pièce qui
décide quelles étapes suivantes lancer et qui finalise l'exécution. Base SQLite + Redis
fake, tout synchrone - plus simple et plus rapide qu'un aller-retour complet par
test_onboarding_saas_workflow.py pour ces cas précis (fan-out, dédup, finalisation).
"""

import tempfile

import pytest
from fakeredis import FakeRedis, FakeServer
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.domains.tasks.orchestration import advance_workflow
from app.domains.workflows.models import (
    ExecutionStatus,
    Workflow,
    WorkflowEdge,
    WorkflowExecution,
    WorkflowStep,
    WorkflowStepExecution,
)


@pytest.fixture
def sync_db(mocker):
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        engine = create_engine(f"sqlite:///{tmp.name}")
        Base.metadata.create_all(engine)
        session_local = sessionmaker(bind=engine, expire_on_commit=False)
        mocker.patch("app.domains.workflows.execution_tracking.SyncSessionLocal", session_local)
        mocker.patch("app.domains.tasks.orchestration.SyncSessionLocal", session_local)
        yield session_local
        engine.dispose()


@pytest.fixture
def sync_redis(mocker):
    client = FakeRedis(server=FakeServer(), decode_responses=True)
    mocker.patch("app.domains.tasks.orchestration.sync_redis_client", client)
    return client


class GraphBuilder:
    """Construit un workflow + ses step_executions directement via la session sync,
    pour tester advance_workflow() sans passer par trigger_workflow (async/Celery)."""

    def __init__(self, session_local):
        self.session = session_local()
        self.workflow = Workflow(name="Test graph")
        self.workflow.edges = []
        self.session.add(self.workflow)
        self.steps: dict[str, WorkflowStep] = {}
        self.step_executions: dict[str, WorkflowStepExecution] = {}

    def step(self, key: str, target_url: str = "https://example.com") -> "GraphBuilder":
        step = WorkflowStep(key=key, name=key, target_url=target_url, position=len(self.steps))
        self.workflow.steps.append(step)
        self.steps[key] = step
        return self

    def edge(self, from_key: str, to_key: str, condition: dict) -> "GraphBuilder":
        self.session.flush()  # attribue les id (workflow + steps), référencés ci-dessous
        self.workflow.edges.append(
            WorkflowEdge(
                workflow_id=self.workflow.id,
                from_step_id=self.steps[from_key].id,
                to_step_id=self.steps[to_key].id,
                condition=condition,
            )
        )
        return self

    def build(self) -> "GraphBuilder":
        self.session.flush()  # attribue les id des steps, requis par .edge()
        self.execution = WorkflowExecution(workflow_id=self.workflow.id)
        self.session.add(self.execution)
        self.session.flush()
        for key, step in self.steps.items():
            step_execution = WorkflowStepExecution(
                execution_id=self.execution.id, step_id=step.id, key=key, name=key, position=step.position
            )
            self.session.add(step_execution)
            self.step_executions[key] = step_execution
        self.session.flush()
        self.session.commit()
        return self

    def step_execution_id(self, key: str) -> str:
        return str(self.step_executions[key].id)

    def finish(self, key: str, context: dict, outcome: str, result: dict | None, error: str | None = None):
        return advance_workflow(
            str(self.execution.id),
            str(self.workflow.id),
            str(self.steps[key].id),
            key,
            context,
            outcome,
            result,
            error,
        )


@pytest.fixture
def graph(sync_db) -> GraphBuilder:
    return GraphBuilder(sync_db)


def test_advance_workflow_fans_out_to_all_matching_edges(sync_db, sync_redis, graph):
    """Une étape avec 2 edges "always" sortantes doit dispatcher les 2 cibles."""
    graph.step("a").step("b").step("c")
    graph.edge("a", "b", {"on": "always"})
    graph.edge("a", "c", {"on": "always"})
    graph.build()
    sync_redis.set(f"flowfast:exec:{graph.execution.id}:pending", 1)

    dispatches = graph.finish("a", {}, "success", {})

    assert {d.step_id for d in dispatches} == {str(graph.steps["b"].id), str(graph.steps["c"].id)}
    # 1 (compteur initial) - 1 (a termine) + 2 (b et c dispatchées) = 2 en vol
    assert int(sync_redis.get(f"flowfast:exec:{graph.execution.id}:pending")) == 2


def test_advance_workflow_deduplicates_fan_in_first_wins(sync_db, sync_redis, graph):
    """b et c convergent toutes les deux vers d : seule la première à finir la déclenche."""
    graph.step("a").step("b").step("c").step("d")
    graph.edge("b", "d", {"on": "always"})
    graph.edge("c", "d", {"on": "always"})
    graph.build()
    sync_redis.set(f"flowfast:exec:{graph.execution.id}:pending", 2)  # b et c en vol

    first = graph.finish("b", {}, "success", {})
    second = graph.finish("c", {}, "success", {})

    assert len(first) == 1
    assert first[0].step_id == str(graph.steps["d"].id)
    assert second == []  # d déjà réservée par "b" - pas relancée une 2e fois


def test_advance_workflow_evaluates_result_condition(sync_db, sync_redis, graph):
    graph.step("charge").step("ok").step("ko")
    graph.edge("charge", "ok", {"on": "result", "field": "status", "equals": "approved"})
    graph.edge("charge", "ko", {"on": "result", "field": "status", "equals": "declined"})
    graph.build()
    sync_redis.set(f"flowfast:exec:{graph.execution.id}:pending", 1)

    dispatches = graph.finish("charge", {}, "success", {"status": "declined"})

    assert [d.step_id for d in dispatches] == [str(graph.steps["ko"].id)]


def test_advance_workflow_finalizes_execution_when_counter_reaches_zero(sync_db, sync_redis, graph):
    """Dernière étape, aucune edge ne matche : le compteur tombe à 0, l'exécution est
    finalisée (SUCCEEDED) tout de suite, pas seulement marquée "step terminé"."""
    graph.step("a")
    graph.build()
    sync_redis.set(f"flowfast:exec:{graph.execution.id}:pending", 1)

    dispatches = graph.finish("a", {}, "success", {"ok": True})

    assert dispatches == []
    with sync_db() as session:
        execution = session.get(WorkflowExecution, graph.execution.id)
        assert execution.status == ExecutionStatus.SUCCEEDED


def test_advance_workflow_marks_unreached_steps_as_skipped_on_finalize(sync_db, sync_redis, graph):
    """a échoue sans edge "failure"/"always" vers c : c ne démarre jamais, et doit
    finir SKIPPED (pas PENDING pour toujours) une fois l'exécution finalisée."""
    graph.step("a").step("b").step("c")
    graph.edge("a", "b", {"on": "success"})  # ne matchera pas (a échoue)
    graph.build()
    sync_redis.set(f"flowfast:exec:{graph.execution.id}:pending", 1)

    graph.finish("a", {}, "failure", None, error="boom")

    with sync_db() as session:
        execution = session.get(WorkflowExecution, graph.execution.id)
        assert execution.status == ExecutionStatus.FAILED
        b = session.query(WorkflowStepExecution).filter_by(step_id=graph.steps["b"].id).one()
        c = session.query(WorkflowStepExecution).filter_by(step_id=graph.steps["c"].id).one()
        assert b.status == ExecutionStatus.SKIPPED
        assert c.status == ExecutionStatus.SKIPPED


def test_advance_workflow_merges_result_into_context_for_dispatched_step(sync_db, sync_redis, graph):
    graph.step("a").step("b")
    graph.edge("a", "b", {"on": "always"})
    graph.build()
    sync_redis.set(f"flowfast:exec:{graph.execution.id}:pending", 1)

    dispatches = graph.finish("a", {"event_type": "x"}, "success", {"customer_id": "cus_1"})

    assert dispatches[0].context == {"event_type": "x", "a": {"customer_id": "cus_1"}}
