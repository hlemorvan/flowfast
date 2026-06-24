from app.domains.workflows.graph import compute_root_steps, edge_matches


def test_edge_matches_always_regardless_of_outcome():
    assert edge_matches({"on": "always"}, "success", {"x": 1}) is True
    assert edge_matches({"on": "always"}, "failure", None) is True


def test_edge_matches_success_only_on_success():
    assert edge_matches({"on": "success"}, "success", {}) is True
    assert edge_matches({"on": "success"}, "failure", None) is False


def test_edge_matches_failure_only_on_failure():
    assert edge_matches({"on": "failure"}, "failure", None) is True
    assert edge_matches({"on": "failure"}, "success", {}) is False


def test_edge_matches_result_compares_field_value():
    condition = {"on": "result", "field": "status", "equals": "approved"}
    assert edge_matches(condition, "success", {"status": "approved"}) is True
    assert edge_matches(condition, "success", {"status": "rejected"}) is False


def test_edge_matches_result_never_matches_on_failure():
    """Une étape en échec n'a pas de result exploitable (juste une erreur)."""
    condition = {"on": "result", "field": "status", "equals": "approved"}
    assert edge_matches(condition, "failure", None) is False


def test_edge_matches_result_handles_non_dict_result():
    condition = {"on": "result", "field": "status", "equals": "approved"}
    assert edge_matches(condition, "success", None) is False


def test_edge_matches_unknown_on_value_never_matches():
    assert edge_matches({"on": "something-else"}, "success", {}) is False


class _FakeStep:
    def __init__(self, step_id):
        self.id = step_id


class _FakeEdge:
    def __init__(self, to_step_id):
        self.to_step_id = to_step_id


def test_compute_root_steps_excludes_steps_with_incoming_edges():
    a, b, c = _FakeStep("a"), _FakeStep("b"), _FakeStep("c")
    edges = [_FakeEdge("b")]  # a -> b ; c n'a pas de parent non plus

    roots = compute_root_steps([a, b, c], edges)

    assert {s.id for s in roots} == {"a", "c"}


def test_compute_root_steps_supports_multiple_parallel_roots():
    a, b = _FakeStep("a"), _FakeStep("b")

    roots = compute_root_steps([a, b], edges=[])

    assert {s.id for s in roots} == {"a", "b"}


def test_compute_root_steps_empty_when_every_step_has_a_parent():
    """Un cycle pur (a -> b -> a) n'a aucune racine - rejeté plus tôt par la validation
    des schémas (cf. test_schemas.py), mais la fonction elle-même doit rester correcte."""
    a, b = _FakeStep("a"), _FakeStep("b")
    edges = [_FakeEdge("b"), _FakeEdge("a")]

    assert compute_root_steps([a, b], edges) == []
