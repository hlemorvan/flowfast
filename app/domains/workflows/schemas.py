import enum
from datetime import datetime
from typing import Any, Literal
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


_KEY_PATTERN = r"^[a-zA-Z0-9_-]+$"


class WorkflowStepCreate(BaseModel):
    # Identifiant stable de l'étape au sein du workflow, référencé par les edges
    # (from_step/to_step). Unique parmi les steps d'un même WorkflowCreate.
    key: str = Field(..., min_length=1, pattern=_KEY_PATTERN, examples=["charge_card"])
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


class ConditionOn(str, enum.Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    ALWAYS = "always"
    RESULT = "result"


class EdgeCondition(BaseModel):
    """Décide si une edge est suivie après l'exécution de son step source.

    - success/failure : selon l'issue de l'étape source.
    - always : suivie quoi qu'il arrive (équivalent du "trigger_rule=all_done" d'Airflow).
    - result : suivie si result[field] == equals (uniquement évaluable si l'étape a réussi
      - une étape en échec n'a pas de "result" exploitable, seulement une erreur).
    """

    model_config = ConfigDict(extra="forbid")

    on: ConditionOn
    field: str | None = None
    equals: Any | None = None

    @model_validator(mode="after")
    def _validate_result_fields(self) -> "EdgeCondition":
        if self.on == ConditionOn.RESULT:
            if self.field is None:
                raise ValueError('condition on="result" nécessite "field"')
        elif self.field is not None or self.equals is not None:
            raise ValueError(
                f'"field"/"equals" n\'ont de sens que pour on="result", pas on="{self.on.value}"'
            )
        return self


class WorkflowEdgeCreate(BaseModel):
    from_step: str = Field(..., examples=["charge_card"])
    to_step: str = Field(..., examples=["notify_success"])
    condition: EdgeCondition = Field(default_factory=lambda: EdgeCondition(on=ConditionOn.ALWAYS))


class WorkflowCreate(BaseModel):
    name: str = Field(..., min_length=2, examples=["Onboarding SaaS"])
    is_active: bool = True
    steps: list[WorkflowStepCreate] = Field(..., min_length=1)
    # Si omis (ou vide) et qu'il y a plusieurs steps : on relie linéairement les steps
    # dans l'ordre de la liste avec des edges "always" (= comportement de la chain
    # historique, avant l'introduction du graphe). Si fourni, on prend exactement ce
    # qui est donné - aucune edge implicite n'est ajoutée.
    edges: list[WorkflowEdgeCreate] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_graph(self) -> "WorkflowCreate":
        keys = [step.key for step in self.steps]
        if len(set(keys)) != len(keys):
            raise ValueError("les clés (key) des steps doivent être uniques au sein d'un workflow")

        if not self.edges and len(self.steps) > 1:
            self.edges = [
                WorkflowEdgeCreate(from_step=a.key, to_step=b.key)
                for a, b in zip(self.steps, self.steps[1:], strict=False)
            ]

        key_set = set(keys)
        for edge in self.edges:
            if edge.from_step not in key_set:
                raise ValueError(f"edge.from_step={edge.from_step!r} ne correspond à aucun step.key")
            if edge.to_step not in key_set:
                raise ValueError(f"edge.to_step={edge.to_step!r} ne correspond à aucun step.key")

        _reject_cycles(keys, self.edges)
        return self


def _reject_cycles(keys: list[str], edges: list[WorkflowEdgeCreate]) -> None:
    """DFS classique (blanc/gris/noir) : un graphe avec un cycle ne terminerait jamais."""
    adjacency: dict[str, list[str]] = {key: [] for key in keys}
    for edge in edges:
        adjacency[edge.from_step].append(edge.to_step)

    WHITE, GRAY, BLACK = 0, 1, 2
    color = {key: WHITE for key in keys}

    def visit(node: str, path: list[str]) -> None:
        color[node] = GRAY
        for neighbor in adjacency[node]:
            if color[neighbor] == GRAY:
                cycle = " -> ".join([*path, neighbor])
                raise ValueError(f"le graphe contient un cycle : {cycle}")
            if color[neighbor] == WHITE:
                visit(neighbor, [*path, neighbor])
        color[node] = BLACK

    for key in keys:
        if color[key] == WHITE:
            visit(key, [key])


class WorkflowStepResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    key: str
    name: str
    target_url: str
    position: int
    integration_type: IntegrationType
    config: dict


class WorkflowEdgeResponse(BaseModel):
    from_step: str
    to_step: str
    condition: dict

    @model_validator(mode="before")
    @classmethod
    def _from_orm_edge(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return data
        return {"from_step": data.from_step.key, "to_step": data.to_step.key, "condition": data.condition}


class WorkflowResponse(BaseModel):
    # Permet à Pydantic de lire les objets ORM SQLAlchemy directement
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    is_active: bool
    steps: list[WorkflowStepResponse]
    edges: list[WorkflowEdgeResponse]


class WorkflowStepExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    key: str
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
    status: ExecutionStatus
    created_at: datetime
    step_executions: list[WorkflowStepExecutionResponse]
