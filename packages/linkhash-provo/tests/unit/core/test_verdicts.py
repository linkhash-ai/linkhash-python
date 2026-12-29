"""Verdicts (PRF §3.8): every decision about a payment, the one answer they combine to, and what verify refuses."""

import pytest
from support.receipts import whole
from support.values import present

from linkhash.provo import LocalSigner, Outcome, seal, verify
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
        ({"kind": "allow", "decisions": [{**d("allow"), "policyMode": "audit"}]}, "isn't one PRF"),
        ({"kind": "allow", "decisions": [{**d("allow"), "vaultCountersignature": "ok"}]}, "vaultCountersignature is"),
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
    assert why in str(problem(verdict))
    assert problem(None) is None and problem(combine([d("allow"), d("ask", pid="org")])) is None


KEY = LocalSigner(bytes(range(32)))
DENIED = decision("deny", ["over budget"], decision_id="dec_1", policy_id="org")
ASKED = decision("ask", ["over 1.00"], decision_id="dec_1", policy_id="org")
SETTLED = {"status": "settled"}
NAMES_ANOTHER = "a policy_blocked receipt's verdict denies it, and its outcome names that decision (decisionId)"
NOT_WAITING = "its verdict asked for approval: the outcome is pending (human_approval), naming that decision"


def blocked(decision_id: str) -> dict:
    return Outcome.policy_blocked(decision_id=decision_id).to_dict()


def waiting(decision_id: str, reason: str = "human_approval") -> dict:
    return {"status": "pending", "pendingReason": reason, "decisionId": decision_id}


def checked(decided: dict | None, outcome: dict):
    """verify() on one receipt, signed by its agent, that holds this decision and this outcome."""
    body = whole(
        {
            "receiptId": "rcpt_1",
            "agent": {"name": "a", "keyFingerprint": KEY.fingerprint, "signer": "local"},
            "verdict": combine([decided]) if decided else None,
            "outcome": outcome,
        }
    )
    return verify([seal(body, None, KEY)], [KEY.public_key()])


@pytest.mark.parametrize(
    "decided, outcome, why",
    [
        (DENIED, SETTLED, "its verdict denied the payment, but its outcome is settled"),
        (DENIED, {"status": "settlement_unknown"}, "but its outcome is settlement_unknown"),
        (ASKED, SETTLED, NOT_WAITING),  # paid without the approval it asked for
        (ASKED, waiting("dec_1", "counterparty"), NOT_WAITING),
        (ASKED, waiting("dec_2"), NOT_WAITING),
        (None, blocked("dec_1"), NAMES_ANOTHER),
        (d("allow"), blocked("dec_1"), NAMES_ANOTHER),
        (DENIED, blocked("dec_2"), NAMES_ANOTHER),
    ],
)
def test_a_verdict_and_an_outcome_that_contradict_each_other_don_t_verify(decided, outcome, why):
    """Catches a payment made though a policy denied it, or before a person approved it, and a refusal no decision
    on the receipt made."""
    report = checked(decided, outcome)
    assert not report.ok and why in str(report.error)


def test_a_verdict_and_the_outcome_it_led_to_verify():
    for decided, outcome in ((DENIED, blocked("dec_1")), (ASKED, waiting("dec_1")), (d("allow"), SETTLED)):
        report = checked(decided, outcome)
        assert report.ok, report.error
