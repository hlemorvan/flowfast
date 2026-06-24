import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Text, UniqueConstraint, Uuid
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.core.database import Base


class ExecutionStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    # Une étape jamais atteinte parce que la branche empruntée ne passait pas par elle
    # (cf. WorkflowEdge/condition) - ne s'applique qu'aux WorkflowStepExecution, jamais
    # à une WorkflowExecution dans son ensemble.
    SKIPPED = "skipped"


class IntegrationType(str, enum.Enum):
    """Connecteur utilisé pour exécuter l'étape - détermine comment la requête HTTP
    est construite (cf. app.domains.tasks.integrations)."""

    WEBHOOK = "webhook"
    SLACK = "slack"
    STRIPE = "stripe"


class Workflow(Base):
    __tablename__ = "workflows"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True)

    # selectin : les étapes sont toujours chargées avec le workflow (pas de lazy-load
    # implicite, interdit par défaut en async SQLAlchemy).
    steps: Mapped[list["WorkflowStep"]] = relationship(
        back_populates="workflow",
        order_by="WorkflowStep.position",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    edges: Mapped[list["WorkflowEdge"]] = relationship(
        back_populates="workflow",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class WorkflowStep(Base):
    __tablename__ = "workflow_steps"
    __table_args__ = (
        UniqueConstraint("workflow_id", "key", name="uq_workflow_steps_workflow_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id"), nullable=False)
    # Identifiant stable référencé par les WorkflowEdge (from_step/to_step) - le graphe
    # n'a pas d'ordre linéaire intrinsèque, donc "position" ne peut plus jouer ce rôle.
    key: Mapped[str] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(nullable=False)
    # URL appelée par le worker lors de l'exécution de cette étape
    target_url: Mapped[str] = mapped_column(nullable=False)
    # Ordre d'affichage uniquement (création) - n'a plus d'incidence sur l'exécution,
    # qui suit les arêtes du graphe à partir des étapes racines.
    position: Mapped[int] = mapped_column(nullable=False)
    integration_type: Mapped[IntegrationType] = mapped_column(
        SAEnum(IntegrationType, native_enum=False, length=20),
        default=IntegrationType.WEBHOOK,
        nullable=False,
    )
    # Paramètres propres au connecteur (ex: {"channel": "#alerts"} pour Slack,
    # {"operation": "create_customer"} pour Stripe) - validés à la création selon
    # integration_type, cf. app.domains.workflows.schemas.
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    workflow: Mapped["Workflow"] = relationship(back_populates="steps")


class WorkflowEdge(Base):
    """Arête du graphe d'exécution : depuis from_step, va vers to_step si condition matche.

    condition est un petit DSL stocké en JSON, cf. app.domains.workflows.schemas.EdgeCondition :
    {"on": "success"|"failure"|"always"} ou {"on": "result", "field": "...", "equals": ...}.
    """

    __tablename__ = "workflow_edges"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id"), nullable=False)
    from_step_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_steps.id"), nullable=False)
    to_step_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_steps.id"), nullable=False)
    condition: Mapped[dict] = mapped_column(JSON, nullable=False)

    workflow: Mapped["Workflow"] = relationship(back_populates="edges")
    from_step: Mapped["WorkflowStep"] = relationship(foreign_keys=[from_step_id], lazy="selectin")
    to_step: Mapped["WorkflowStep"] = relationship(foreign_keys=[to_step_id], lazy="selectin")


class WorkflowExecution(Base):
    """Une exécution = un déclenchement de workflow.

    Pas de task_id Celery unique : le graphe peut démarrer plusieurs étapes racines en
    parallèle et en dispatcher d'autres dynamiquement, donc il n'y a plus "une" tâche
    terminale qui représenterait toute l'exécution. L'identifiant public est `id`.
    """

    __tablename__ = "workflow_executions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id"), nullable=False)
    status: Mapped[ExecutionStatus] = mapped_column(
        SAEnum(ExecutionStatus, native_enum=False, length=20),
        default=ExecutionStatus.PENDING,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    step_executions: Mapped[list["WorkflowStepExecution"]] = relationship(
        back_populates="execution",
        order_by="WorkflowStepExecution.position",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class WorkflowStepExecution(Base):
    """Trace l'exécution d'une étape donnée (statut, résultat, erreur) pour une WorkflowExecution."""

    __tablename__ = "workflow_step_executions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    execution_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_executions.id"), nullable=False)
    step_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_steps.id"), nullable=False)
    # Dénormalisé : on garde la clé/le nom/la position au moment de l'exécution, pour ne
    # pas dépendre d'une étape qui pourrait être modifiée/supprimée plus tard.
    key: Mapped[str] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(nullable=False)
    position: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[ExecutionStatus] = mapped_column(
        SAEnum(ExecutionStatus, native_enum=False, length=20),
        default=ExecutionStatus.PENDING,
        nullable=False,
    )
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    execution: Mapped["WorkflowExecution"] = relationship(back_populates="step_executions")
