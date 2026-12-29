"""Decision tokens (PRF §3.8): issued with the agent's key in local mode, and
checked against their issuer's key and their receipt: the same decision, the same agent, the same intent and offer,
a payment submitted before they expired."""

import copy

import pytest
from linkhash.core.canonical import canonicalize
from linkhash.core.decision_tokens import HEADER, b64
from linkhash.core.engine_key_history import EngineKeyHistory, engine_key_history
from linkhash.core.times import rfc3339
from support.values import present

from linkhash.provo import LocalSigner, RecordSigner
from linkhash.provo.spec.tokens import (
    CLAIMS,
    CLOCK_SKEW_SECONDS,
    TOKEN_SECONDS,
    DecisionTokenFailed,
    check,
    intent_hash,
    issue,
    read,
)
from linkhash.provo.spec.verdicts import decision

SIGNER = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))
KEYS = {SIGNER.fingerprint: SIGNER.public_key(), OTHER.fingerprint: OTHER.public_key()}
NOW = 1_800_000_000
INTENT = {
    "to": {"url": "https://api.example.com/data"},
    "maxMoney": {"amount": "0.08", "currency": "USDC"},
    "purposeHash": None,
    "mandateRef": None,
    "mandate": None,
}
OFFER = {
    "amount": {"amount": "0.08", "currency": "USDC"},
    "rail": "x402",
    "offerRef": "req_1",
    "expires": None,
    "network": "eip155:84532",
    "payTo": "0x1111111111111111111111111111111111111111",
}


def token(signer: RecordSigner = SIGNER, **over):
    args = {"decision_id": "dec_1", "policy_id": "trip-42", "policy_version": 1, "intent": INTENT, "offer": OFFER}
    return issue(signer, **{**args, **over}, now=NOW)


def receipt(submitted: int | None = NOW + 1, agent=SIGNER):
    return {
        "agent": {"keyFingerprint": agent.fingerprint},
        "intent": copy.deepcopy(INTENT),
        "offer": copy.deepcopy(OFFER),
        "timestamps": {"railSubmittedAt": None if submitted is None else rfc3339(_at(submitted))},
    }


def _at(seconds):
    from datetime import UTC, datetime

    return datetime.fromtimestamp(seconds, UTC)


DECISION = decision("allow", decision_id="dec_1", policy_id="trip-42", policy_version=1)


def test_a_token_names_its_decision_and_binds_its_payment():
    t = token()
    header, claims, _, _ = read(t)
    assert header == {"alg": "EdDSA", "typ": "JWT"} and set(claims) == set(CLAIMS)
    assert claims["iss"] == claims["agentFp"] == SIGNER.fingerprint  # local mode: the agent issues its own
    assert claims["exp"] == claims["iat"] + TOKEN_SECONDS == NOW + 60 and claims["kind"] == "allow"
    assert claims["intentHash"] == intent_hash(INTENT, OFFER) and claims["policyId"] == "trip-42"
    assert len(claims["jti"]) == 32 and read(token())[1]["jti"] != claims["jti"]  # one use: a new nonce each time
    assert check(t, keys=KEYS, receipt=receipt(), decision=DECISION) is None
    assert check(t, keys=KEYS, receipt=receipt(submitted=None), decision=DECISION) is None  # never sent: no expiry


def _edited(path, value):
    r = receipt()
    target = r
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return r


@pytest.mark.parametrize(
    "receipt_, decision_, why",
    [
        (receipt(), {**DECISION, "decisionId": "dec_2"}, "decisionId"),
        (receipt(), {**DECISION, "kind": "deny"}, "the decision token's kind isn't its decision's"),
        (receipt(), {**DECISION, "policyId": "org"}, "policyId"),
        (receipt(), {**DECISION, "policyVersion": 2}, "policyVer"),
        (receipt(agent=OTHER), DECISION, "the receipt's own key"),  # local: another agent's token
        (_edited(("intent", "maxMoney", "amount"), "8.00"), DECISION, "intentHash"),  # a bigger payment
        (_edited(("offer", "payTo"), "0x000000000000000000000000000000000000dead"), DECISION, "intentHash"),
        (receipt(submitted=NOW + 60 + CLOCK_SKEW_SECONDS + 1), DECISION, "after its decision token expired"),
    ],
)
def test_what_a_token_check_catches(receipt_, decision_, why):
    assert why in str(check(token(), keys=KEYS, receipt=receipt_, decision=decision_))


@pytest.mark.parametrize("refused", ["deny", "ask"])
def test_a_refusal_s_token_doesn_t_stand_for_an_approval(refused):
    """A policy service signs its refusals too. Catches one put beside a decision written as "allow"."""
    issuers = {ENGINE.fingerprint: ENGINE.public_key()}
    found = check(signed_by(ENGINE, kind=refused), keys=KEYS, issuers=issuers, receipt=receipt(), decision=ENFORCED)
    assert found == "the decision token's kind isn't its decision's"


def test_a_token_signed_as_another_algorithm_s_or_expired_before_it_was_issued_is_refused():
    """The issuer's own signature is over both. Catches a header's alg unread (a token says EdDSA, or isn't one), and
    a token whose times run backwards."""
    for alg in ("none", "HS256", "ES256", None):
        other = signed_by(SIGNER, header={**HEADER, "alg": alg})
        found = check(other, keys=KEYS, receipt=receipt(), decision=DECISION)
        assert found == "a decision token is signed with EdDSA", alg
    backwards = signed_by(SIGNER, exp=NOW - 1)
    found = check(backwards, keys=KEYS, receipt=receipt(submitted=None), decision=DECISION)
    assert found == "the decision token's iat and exp aren't times"


def test_a_payment_submitted_within_the_clock_skew_after_expiry_still_checks():
    """PRF §3.8: expiry is checked with ±10 s of skew (the issuer's clock against the
    agent's). Submitted 10 s after exp: it holds; 11 s after: it doesn't. Catches no skew, or more than 10 s."""
    assert CLOCK_SKEW_SECONDS == 10
    for late in (1, CLOCK_SKEW_SECONDS):
        assert check(token(), keys=KEYS, receipt=receipt(submitted=NOW + 60 + late), decision=DECISION) is None
    late = check(token(), keys=KEYS, receipt=receipt(submitted=NOW + 71), decision=DECISION)
    assert "more than 10 s after" in present(late)


def test_a_token_from_another_key_or_tampered_with():
    wrong_key = {OTHER.fingerprint: SIGNER.public_key()}  # its issuer's name, someone else's key
    assert "signature" in present(check(token(OTHER), keys=wrong_key, receipt=receipt(agent=OTHER), decision=DECISION))
    assert "no public key given" in present(
        check(token(OTHER), keys={}, receipt=receipt(agent=OTHER), decision=DECISION)
    )
    assert "the receipt's own key" in present(check(token(OTHER), keys=KEYS, receipt=receipt(), decision=DECISION))
    head, body, sig = token().split(".")
    forged = token(policy_id="org").split(".")[1]  # another token's claims under this one's signature
    assert "signature" in present(check(f"{head}.{forged}.{sig}", keys=KEYS, receipt=receipt(), decision=DECISION))
    for garbage in ("", "a.b", "x.y.z", None, 7, f"{head}.{body}.!!"):
        assert "unreadable" in present(check(garbage, keys=KEYS, receipt=receipt(), decision=DECISION))


ENGINE = LocalSigner(bytes(range(2, 34)))  # a policy service's key
ENFORCED = decision("allow", decision_id="dec_1", policy_id="trip-42", policy_version=1, policy_mode="enforce")


def signed_by(issuer: RecordSigner, header: dict = HEADER, **claimed) -> str:
    """A token for the agent's payment that `issuer` really signed, with this header and these claims changed."""
    claims = {**read(token())[1], "iss": issuer.fingerprint, **claimed}
    signing_input = f"{b64(canonicalize(header))}.{b64(canonicalize(claims))}".encode("ascii")
    return f"{signing_input.decode('ascii')}.{b64(issuer.sign(signing_input))}"


def issued_by(issuer: RecordSigner) -> str:
    """A token for the agent's payment, as a policy service issues one: iss its key, agentFp the agent's."""
    return signed_by(issuer)


def test_a_policy_service_s_decision_is_checked_against_the_issuers_given_alone():
    issuers = {ENGINE.fingerprint: ENGINE.public_key()}
    theirs = issued_by(ENGINE)
    assert check(theirs, keys=KEYS, issuers=issuers, receipt=receipt(), decision=ENFORCED) is None
    among_keys = check(theirs, keys={**KEYS, **issuers}, receipt=receipt(), decision=ENFORCED)  # not given as an issuer
    assert "no policy service key given (policy_service_keys)" in present(among_keys)
    own = token()  # the agent's own key, on what says it is a policy service's decision
    assert "no policy service key given (policy_service_keys)" in present(
        check(own, keys=KEYS, issuers=issuers, receipt=receipt(), decision=ENFORCED)
    )
    assert "the receipt's own key" in present(
        check(theirs, keys=KEYS, issuers=issuers, receipt=receipt(), decision=DECISION)
    )
    for_another = check(theirs, keys=KEYS, issuers=issuers, receipt=receipt(agent=OTHER), decision=ENFORCED)
    assert "agentFp" in present(for_another)  # the service's token for one agent, on another's receipt


def test_a_broken_signer_issues_nothing():
    class Broken:
        kind, fingerprint = "remote", SIGNER.fingerprint

        def public_key(self):
            return SIGNER.public_key()

        def sign(self, message):
            return b"\0" * 64

    with pytest.raises(DecisionTokenFailed):
        token(Broken())


def engine_history(**times: str) -> EngineKeyHistory:
    """ENGINE's key as an engine's /v1/jwks publishes it, retired (or leaked) at the times given; active with none."""
    x = b64(ENGINE.public_key().public_bytes_raw())
    status = {"status": "retired", **times} if times else {"status": "active"}
    return engine_key_history({"keys": [{"kid": ENGINE.fingerprint, "x": x, "use": "decisions", **status}]})


def issued_by_lasting(issuer: RecordSigner, seconds: int) -> str:
    """A policy service's token that lasts `seconds` (exp - iat), issued at NOW."""
    return signed_by(issuer, exp=NOW + seconds)


def test_a_policy_service_s_key_given_with_its_history_is_held_to_it():
    """The engine's key retired after the token was issued: it checks; at or before, it doesn't; a token by a retired
    key that lasts longer than a decision token may (300 s) doesn't; a leaked key's never, even issued before the leak.
    The same key given plain checks any, as before. Catches a history read and not held to, or held to a local token."""
    theirs, at = issued_by(ENGINE), _at(NOW)

    def checked(issuers, t=theirs, d=ENFORCED, submitted: int | None = NOW + 1):
        return check(t, keys=KEYS, issuers=issuers, receipt=receipt(submitted=submitted), decision=d)

    assert checked(engine_history()) is None
    assert checked(engine_history(retiredAt=rfc3339(_at(NOW + 1)))) is None
    assert "issued after the engine's key that signed it was retired" in present(
        checked(engine_history(retiredAt=rfc3339(at)))
    )
    long = issued_by_lasting(ENGINE, 301)
    assert "lasts longer than 300 s" in present(checked(engine_history(), t=long, submitted=None))  # any key's
    assert "lasts longer than 300 s, and the engine's key that signed it was retired" in present(
        checked(engine_history(retiredAt=rfc3339(_at(NOW + 1))), t=long, submitted=None)
    )
    leaked = engine_history(retiredAt=rfc3339(_at(NOW + 3600)), leakedFrom=rfc3339(_at(NOW + 1800)))
    assert "leaked: none of its tokens count" in present(checked(leaked))
    assert checked({ENGINE.fingerprint: ENGINE.public_key()}) is None  # plain: no history
    assert check(token(), keys=KEYS, issuers=leaked, receipt=receipt(), decision=DECISION) is None  # local: its own key


def test_a_token_lasts_at_most_300_seconds_whoever_issued_it():
    """A token good for years would let its payment wait as long; an engine issues none for more than 300 s. Catches
    the limit held only to a retired key's tokens, or to a local one's 60 s."""
    issuers = {ENGINE.fingerprint: ENGINE.public_key()}

    def checked(t):
        return check(t, keys=KEYS, issuers=issuers, receipt=receipt(submitted=None), decision=ENFORCED)

    assert checked(issued_by_lasting(ENGINE, 300)) is None
    assert present(checked(issued_by_lasting(ENGINE, 301))) == "the decision token lasts longer than 300 s"
    assert present(checked(issued_by_lasting(ENGINE, 10 * 365 * 86400))).startswith("the decision token lasts longer")
    assert check(token(), keys=KEYS, receipt=receipt(), decision=DECISION) is None  # a local one, 60 s


def decided(policy_at: int, submitted: int | None, first: dict, *others: dict) -> dict:
    """A receipt whose verdict holds these decisions, in order, the first made at policy_at."""
    r = receipt(submitted=submitted)
    r["timestamps"]["policyAt"] = rfc3339(_at(policy_at))
    r["verdict"] = {"decisions": [first, *others]}
    return r


def test_a_token_is_issued_before_its_payment_was_submitted_and_the_first_before_its_policy_decided():
    """A token is the record of a decision made before the payment: one issued after it was submitted, or after the
    policies decided, was made to fit a payment already made. Within the clock skew it holds. Catches iat unread."""
    t, skew = token(), CLOCK_SKEW_SECONDS  # issued at NOW
    assert check(t, keys=KEYS, receipt=receipt(submitted=NOW - skew), decision=DECISION) is None
    late = check(t, keys=KEYS, receipt=receipt(submitted=NOW - skew - 1), decision=DECISION)
    assert late == "the decision token was issued after the payment was submitted (more than 10 s after)"
    first = copy.deepcopy(DECISION)
    assert check(t, keys=KEYS, receipt=decided(NOW - skew, NOW + 1, first), decision=first) is None
    after = check(t, keys=KEYS, receipt=decided(NOW - skew - 1, NOW + 1, first), decision=first)
    assert after == "the decision token was issued after its policy decided (more than 10 s after)"
    second = copy.deepcopy(DECISION)  # a later policy decides after policyAt, which is when the first decided
    r = decided(NOW - 30, NOW + 1, decision("allow", decision_id="dec_0"), second)
    assert check(t, keys=KEYS, receipt=r, decision=second) is None
    unreadable = decided(NOW, NOW + 1, first)
    unreadable["timestamps"]["policyAt"] = "yesterday"
    assert check(t, keys=KEYS, receipt=unreadable, decision=first) == "unreadable policyAt"
