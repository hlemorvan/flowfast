from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from app.domains.workflows.models import ExecutionStatus


class WebhookPayload(BaseModel):
    event_type: str = Field(..., min_length=2, examples=["user_signup"])
    data: dict = Field(default_factory=dict, examples=[{"email": "candidate@recruteur.com"}])


class WorkflowStepCreate(BaseModel):
    name: str = Field(..., min_length=2, examples=["Créer le client Stripe"])
    target_url: HttpUrl = Field(..., examples=["https://api.stripe.com/v1/customers"])


class WorkflowCreate(BaseModel):
    name: str = Field(..., min_length=2, examples=["Onboarding SaaS"])
    is_active: bool = True
    # Exécutées dans l'ordre de la liste (étape 0 d'abord, etc.)
    steps: list[WorkflowStepCreate] = Field(..., min_length=1)


class WorkflowStepResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    target_url: str
    position: int


class WorkflowResponse(BaseModel):
    # Permet à Pydantic de lire les objets ORM SQLAlchemy directement
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    is_active: bool
    steps: list[WorkflowStepResponse]


class WorkflowStepExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    position: int
    status: ExecutionStatus
    result: dict | None
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None


class WorkflowExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    task_id: str
    status: ExecutionStatus
    created_at: datetime
    step_executions: list[WorkflowStepExecutionResponse]
