"""Verdicts (PRF §3.8): every decision about a payment, the one answer they combine to, and what verify refuses."""

import pytest
from support.values import present

from linkhash.provo.spec.verdicts import combine, deciding, decision, policy_ids, problem


def d(kind, mode="local", pid=None):
    return decision(kind, [] if kind == "allow" else [f"{kind} by {pid}"], policy_id=pid, policy_mode=mode)


def test_one_answer_from_every_decision():
    assert combine([]) is None and combine(None) is None  # nothing decided: the verdict is null
    assert present(combine([d("allow"), d("allow", pid="trip")]))["kind"] == "allow"
    assert present(combine([d("allow"), d("ask", pid="org"), d("allow")]))["kind"] == "ask"
    assert present(combine([d("ask", pid="trip"), d("deny", pid="org")]))["kind"] == "deny"  # a deny wins over an ask
    assert (
        present(combine([d("deny", "shadow", "org"), d("allow")]))["kind"] == "allow"
    )  # shadow is kept, never counted
    assert present(combine([d("deny", "enforce", "org")]))["kind"] == "deny"


def test_the_decision_that_answered():
    allow, shadow, deny, ask = d("allow"), d("deny", "shadow", "try"), d("deny", pid="org"), d("ask", pid="trip")
    assert deciding(combine([allow, shadow, ask, deny])) == deny  # a deny first, then an ask, never a shadow
    assert deciding(combine([allow, ask])) == ask and deciding(combine([allow, shadow])) is None
    assert deciding(None) is None


def test_a_decision_s_own_rules():
    with pytest.raises(ValueError):
        decision("maybe")
    with pytest.raises(ValueError):
        decision("allow", policy_mode="audit")
    assert decision("deny", token="a.b.c")["decisionToken"] == "a.b.c"  # a service signs its refusals too
    one = decision("allow", policy_id="trip-42", policy_version=1)
    assert one["decisionId"].startswith("dec_") and one["decisionId"] != decision("allow")["decisionId"]
    assert set(one) == {"kind", "decisionId", "policyId", "policyMode", "policyVersion", "reasons", "decisionToken"}


def test_which_policies_decided_a_receipt():
    r = {"verdict": combine([d("allow"), d("allow", pid="trip"), d("deny", pid="org")])}
    assert policy_ids(r) == {"trip", "org"}  # a rail's own controls have no policy id
    assert policy_ids({"verdict": None}) == set() and policy_ids({"verdict": {"decisions": "x"}}) == set()


@pytest.mark.parametrize(
    "verdict, why",
    [
        ({"kind": "allow"}, "malformed verdict"),
        ({"kind": "allow", "decisions": []}, "non-empty list"),
        ({"kind": "allow", "decisions": [{"kind": "allow"}]}, "malformed decision"),
        ({"kind": "allow", "decisions": [{**d("allow"), "kind": "maybe"}]}, "isn't one PRF"),
        ({"kind": "allow", "decisions": [{**d("allow"), "decisionId": ""}]}, "decisionId"),
        ({"kind": "allow", "decisions": [{**d("allow"), "policyId": 7}]}, "policyId"),
        ({"kind": "deny", "decisions": [{**d("deny"), "reasons": "no"}]}, "reasons"),
        ({"kind": "deny", "decisions": [{**d("deny"), "decisionToken": 7}]}, "a decision token is a string"),
        ({"kind": "allow", "decisions": [d("deny", pid="org")]}, "combine to 'deny'"),
        ({"kind": "deny", "decisions": [d("allow"), d("deny", "shadow", "org")]}, "combine to 'allow'"),
        ({"kind": "allow", "decisions": [d("allow")], "reasons": []}, "nothing else"),  # the old, flat shape
    ],
)
def test_what_verify_refuses_in_a_verdict(verdict, why):
    assert why in problem(verdict)
    assert problem(None) is None and problem(combine([d("allow"), d("ask", pid="org")])) is None
