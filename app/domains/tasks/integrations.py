"""Construit la requête HTTP propre à chaque connecteur (cf. IntegrationType).

Un connecteur = une fonction (target_url, config, workflow_id, step_name, context)
-> (url, json_body, headers). execute_workflow_step_task n'a pas besoin de savoir
ce qui distingue Slack de Stripe : il appelle build_request() puis fait le POST.
"""

from collections.abc import Callable

from app.domains.workflows.models import IntegrationType

_RequestParts = tuple[str, dict, dict]
_Builder = Callable[[str, dict, str, str, dict], _RequestParts]


def _build_webhook_request(
    target_url: str, config: dict, workflow_id: str, step_name: str, context: dict
) -> _RequestParts:
    """Connecteur générique : POST brut, comportement historique avant le catalogue."""
    body = {"workflow_id": workflow_id, "step": step_name, "context": context}
    return target_url, body, {}


def _build_slack_request(
    target_url: str, config: dict, workflow_id: str, step_name: str, context: dict
) -> _RequestParts:
    """Slack Incoming Webhooks attendent {"channel": ..., "text": ...}, pas le contexte brut."""
    channel = config.get("channel", "#general")
    body = {"channel": channel, "text": f"[{step_name}] {context}"}
    return target_url, body, {}


def _build_stripe_request(
    target_url: str, config: dict, workflow_id: str, step_name: str, context: dict
) -> _RequestParts:
    """L'API Stripe attend un Bearer token et sait quelle opération exécuter."""
    body = {"operation": config["operation"], "workflow_id": workflow_id, "context": context}
    headers = {"Authorization": f"Bearer {config.get('api_key', 'sk_test_demo_key')}"}
    return target_url, body, headers


_BUILDERS: dict[IntegrationType, _Builder] = {
    IntegrationType.WEBHOOK: _build_webhook_request,
    IntegrationType.SLACK: _build_slack_request,
    IntegrationType.STRIPE: _build_stripe_request,
}


def build_request(
    integration_type: str, target_url: str, config: dict, workflow_id: str, step_name: str, context: dict
) -> _RequestParts:
    """Retourne (url, json_body, headers) prêts à passer à httpx."""
    builder = _BUILDERS[IntegrationType(integration_type)]
    return builder(target_url, config, workflow_id, step_name, context)
