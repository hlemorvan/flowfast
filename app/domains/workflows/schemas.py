from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, model_validator

from app.domains.workflows.models import ExecutionStatus, IntegrationType


class WebhookPayload(BaseModel):
    event_type: str = Field(..., min_length=2, examples=["user_signup"])
    data: dict = Field(default_factory=dict, examples=[{"email": "candidate@recruteur.com"}])


class WebhookConfig(BaseModel):
    """Connecteur générique : aucun paramètre, juste un POST du contexte brut."""

    model_config = ConfigDict(extra="forbid")


class SlackConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: str = Field(default="#general", min_length=2, examples=["#onboarding"])


class StripeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["create_customer", "create_charge"] = Field(examples=["create_customer"])
    api_key: str | None = Field(default=None, description="Surcharge la clé Stripe par défaut (démo).")


_CONFIG_SCHEMAS: dict[IntegrationType, type[BaseModel]] = {
    IntegrationType.WEBHOOK: WebhookConfig,
    IntegrationType.SLACK: SlackConfig,
    IntegrationType.STRIPE: StripeConfig,
}


class WorkflowStepCreate(BaseModel):
    name: str = Field(..., min_length=2, examples=["Créer le client Stripe"])
    target_url: HttpUrl = Field(..., examples=["https://api.stripe.com/v1/customers"])
    integration_type: IntegrationType = IntegrationType.WEBHOOK
    # Paramètres propres au connecteur, validés ci-dessous selon integration_type
    # (cf. _CONFIG_SCHEMAS) - une étape Slack sans "channel" est acceptée (valeur par
    # défaut), une étape Stripe sans "operation" est rejetée.
    config: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_config_for_integration_type(self) -> "WorkflowStepCreate":
        schema = _CONFIG_SCHEMAS[self.integration_type]
        try:
            validated = schema.model_validate(self.config)
        except ValidationError as exc:
            raise ValueError(
                f"config invalide pour integration_type={self.integration_type.value} : {exc}"
            ) from exc
        self.config = validated.model_dump()
        return self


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
    integration_type: IntegrationType
    config: dict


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
