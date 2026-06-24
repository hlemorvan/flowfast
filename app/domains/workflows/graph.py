"""Logique pure du graphe d'exécution (aucun I/O) : évaluation des conditions d'edge
et calcul des étapes racines. Séparé de services.py/tasks.py pour rester testable sans
DB/Redis/Celery.
"""

from app.domains.workflows.models import WorkflowEdge, WorkflowStep


def edge_matches(condition: dict, outcome: str, result: dict | None) -> bool:
    """outcome est "success" ou "failure". result est le résultat JSON de l'étape
    (None si elle a échoué - une étape en échec n'a qu'une erreur, pas un résultat
    exploitable pour une condition "result")."""
    on = condition.get("on")
    if on == "always":
        return True
    if on == "success":
        return outcome == "success"
    if on == "failure":
        return outcome == "failure"
    if on == "result":
        return (
            outcome == "success"
            and isinstance(result, dict)
            and result.get(condition.get("field")) == condition.get("equals")
        )
    return False


def compute_root_steps(steps: list[WorkflowStep], edges: list[WorkflowEdge]) -> list[WorkflowStep]:
    """Les racines sont les étapes sans aucune edge entrante - point(s) de départ du graphe."""
    steps_with_incoming = {edge.to_step_id for edge in edges}
    return [step for step in steps if step.id not in steps_with_incoming]
