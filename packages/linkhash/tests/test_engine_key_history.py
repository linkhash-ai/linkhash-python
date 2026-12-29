"""A policy engine's decision keys with their history, read from its /v1/jwks as it publishes them, and the rule a
decision token is held to (engine_keys.py): an active key's token counts; a retired key's only when it was issued
before the retirement and lasts no longer than a decision token may (300 s); a leaked key's never, whatever its iat. A
plain key has no history and counts for any, as it always did. What isn't a history is refused."""

import base64
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from linkhash.core.engine_key_history import engine_key_history, issuer_keys
from linkhash.core.engine_keys import LONGEST_SECONDS, EngineKey
from linkhash.core.signing import fingerprint_of

OLD, LEAKED, NOW = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
RETIRED_AT = datetime(2026, 12, 1, 12, 0, 30, tzinfo=UTC)
T = int(RETIRED_AT.timestamp())  # the retirement, in seconds since 1970


def jwk(key: Ed25519PrivateKey, **more) -> dict:
    """One key as the engine's /v1/jwks publishes it."""
    public = key.public_key()
    x = base64.urlsafe_b64encode(public.public_bytes_raw()).rstrip(b"=").decode()
    return {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": fingerprint_of(public), "use": "decisions", **more}


def published() -> dict:
    """The engine's keys: one retired, one that leaked, the active one, and an instances key (another use)."""
    return {
        "keys": [
            jwk(OLD, status="retired", retiredAt="2026-12-01T12:00:30Z"),
            jwk(LEAKED, status="retired", retiredAt="2026-12-02T00:00:00Z", leakedFrom="2026-12-01T18:00:00Z"),
            jwk(NOW, status="active"),
            {**jwk(Ed25519PrivateKey.generate(), status="active"), "use": "instances"},
        ]
    }


def kid(key: Ed25519PrivateKey) -> str:
    return fingerprint_of(key.public_key())


def test_the_history_is_read_as_the_engine_publishes_it_with_only_its_decision_keys():
    history = engine_key_history(published())
    assert list(history) == [kid(OLD), kid(LEAKED), kid(NOW)]  # oldest first, the instances key left out
    assert history[kid(NOW)] == NOW.public_key()  # {kid: public key}, as plain keys are given
    old, leaked, now = history.history
    assert old.retired_at == RETIRED_AT and old.leaked_from is None and not old.active
    assert leaked.leaked_from == datetime(2026, 12, 1, 18, tzinfo=UTC) and now.active
    assert not EngineKey(kid(LEAKED), LEAKED.public_key(), leaked_from=RETIRED_AT).active  # leaked, not yet retired
    assert history.of(kid(OLD)) == old and history.of("ed25519:nobody") is None and history.of(7) is None
    no_status = {k: v for k, v in jwk(NOW).items() if k != "status"}  # an engine from before keys were replaced
    assert engine_key_history([no_status]).history[0].active  # the list alone also reads


def test_a_key_that_names_no_use_checks_no_token():
    no_use = {k: v for k, v in jwk(NOW).items() if k != "use"}  # it may be any of the engine's keys: none counts
    assert engine_key_history({"keys": [no_use]}).history == ()
    assert list(engine_key_history({"keys": [no_use, jwk(OLD, status="active")]})) == [kid(OLD)]


def test_an_active_key_s_token_counts_whenever_it_was_issued():
    now = engine_key_history(published()).of(kid(NOW))
    assert now is not None and now.refuses_token(T + 10**6, T + 10**6 + 60) is None


def test_a_retired_key_s_token_counts_only_issued_before_its_retirement_and_within_the_longest_lifetime():
    old = EngineKey(kid(OLD), OLD.public_key(), retired_at=RETIRED_AT)
    assert LONGEST_SECONDS == 300
    assert old.refuses_token(T - 1, T - 1 + 300) is None  # the longest a token may last, issued a second before
    assert old.refuses_token(T, T + 60) == (
        "the decision token was issued after the engine's key that signed it was retired"
    )
    assert "was issued after" in str(old.refuses_token(T + 3600, T + 3660))
    assert "lasts longer than 300 s" in str(old.refuses_token(T - 1, T + 300))  # a second longer than that
    # a thief's backdated token that lasts long enough to be used after the retirement
    assert old.refuses_token(T - 10, T + 10**6) == (
        "the decision token lasts longer than 300 s, and the engine's key that signed it was retired"
    )
    assert old.refuses_token("yesterday", T) == "the decision token's iat and exp aren't times"
    assert old.refuses_token(True, T) == "the decision token's iat and exp aren't times"


def test_a_leaked_key_s_token_never_counts_even_one_dated_before_the_leak():
    leaked = engine_key_history(published()).of(kid(LEAKED))
    assert leaked is not None
    long_before = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp())
    assert leaked.refuses_token(long_before, long_before + 60) == (
        "the engine's key that signed the decision token leaked: none of its tokens count"
    )


def test_plain_keys_have_no_history_and_count_for_any_token():
    for given in ([OLD.public_key()], [[OLD.public_key(), NOW.public_key()]], {kid(OLD): OLD.public_key()}):
        history = issuer_keys(given)
        assert history[kid(OLD)] == OLD.public_key()
        assert history.refuses_token(kid(OLD), T + 10**6, T + 10**7) is None
    assert issuer_keys(None) == {} and issuer_keys(()) == {}
    assert issuer_keys({"label": OLD.public_key()}).of("label") == EngineKey("label", OLD.public_key())


def test_issuers_take_a_history_its_jwks_or_engine_keys_beside_plain_keys():
    history = engine_key_history(published())
    assert issuer_keys(history) is history
    from_jwks = issuer_keys(published())
    assert from_jwks.history == history.history
    other = Ed25519PrivateKey.generate()
    mixed = issuer_keys([published(), other.public_key(), EngineKey("ed25519:named", other.public_key())])
    assert list(mixed) == [kid(OLD), kid(LEAKED), kid(NOW), kid(other), "ed25519:named"]
    assert mixed.refuses_token(kid(LEAKED), T - 10, T + 50) is not None  # the history held, given among plain keys
    assert mixed.refuses_token("ed25519:not-given", T, T + 1) is None  # no key: refused where its key is looked for


@pytest.mark.parametrize(
    "given",
    [
        [OLD.public_key(), OLD.public_key()],  # twice
        [published(), NOW.public_key()],  # the active key given again, plain
        ["not a key"],
        {"keys": [7]},
    ],
)
def test_issuers_that_aren_t_keys_or_give_one_twice_are_refused(given):
    with pytest.raises(ValueError, match="issuer|key history"):
        issuer_keys(given)


@pytest.mark.parametrize(
    "given",
    [
        "not a history",
        {"keys": "none"},
        {"keys": [7]},
        {"keys": [{**jwk(OLD), "kid": kid(NOW)}]},  # under another key's fingerprint
        {"keys": [{**jwk(OLD), "x": "AAAA"}]},  # not an Ed25519 public key
        {"keys": [{**jwk(OLD), "x": None}]},
        {"keys": [jwk(OLD, status="revoked")]},
        {"keys": [jwk(OLD, status="retired")]},  # retired, and not saying when
        {"keys": [jwk(OLD, status="retired", retiredAt="yesterday")]},
        {"keys": [jwk(OLD, status="retired", retiredAt="2026-12-01T12:00:30Z", leakedFrom=7)]},
    ],
)
def test_what_isn_t_an_engine_s_key_history_is_refused(given):
    with pytest.raises(ValueError, match="key history"):
        engine_key_history(given)


@pytest.mark.parametrize(
    "given",
    [
        {"keys": [{**jwk(NOW), "use": "instances"}]},  # an engine's JWKS with no decision key
        {"keys": []},
        [{"keys": [{**jwk(NOW), "use": "instances"}]}],
        [[]],
    ],
)
def test_issuers_given_that_hold_no_decision_key_are_refused_not_taken_as_none(given):
    """Catches the policy service check silently off: with no issuer, a decision that says a policy service made it
    but carries no token passes, and the checker who gave the issuers believes they were checked against."""
    with pytest.raises(ValueError, match="the issuers given hold no decision key"):
        issuer_keys(given)
