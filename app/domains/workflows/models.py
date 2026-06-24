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


class WorkflowStep(Base):
    __tablename__ = "workflow_steps"
    __table_args__ = (
        UniqueConstraint("workflow_id", "position", name="uq_workflow_steps_workflow_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id"), nullable=False)
    name: Mapped[str] = mapped_column(nullable=False)
    # URL appelée par le worker lors de l'exécution de cette étape
    target_url: Mapped[str] = mapped_column(nullable=False)
    # Ordre d'exécution dans la chaîne (0 = première étape)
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


class WorkflowExecution(Base):
    """Une exécution = un déclenchement de workflow (un task_id Celery racine)."""

    __tablename__ = "workflow_executions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(nullable=False)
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
    # Dénormalisé : on garde le nom/la position au moment de l'exécution, pour ne pas
    # dépendre d'une étape qui pourrait être modifiée/supprimée plus tard.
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
