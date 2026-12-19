"""What dates a vault's countersignature made with a key that later leaked, or was retired (PRF §2.1, §3.8): a policy
service's decision token, checked against the services' keys given (issuers). The agent's own word dates nothing: a
local decision's token is signed with the agent's key, so whoever holds that key and the leaked vault key could
backdate one and countersign a payment that never was. Such a countersignature isn't counted, and the report says why;
the receipt still holds, as the countersignature could be removed anyway. A vault key given twice is refused."""

import io
import json
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from linkhash.core.canonical import canonicalize, sha256_hex_prefixed
from linkhash.core.times import rfc3339
from support.receipts import whole
from support.service_signatures import service_token

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.cli import main
from linkhash.provo.spec import tokens
from linkhash.provo.spec.verdicts import combine, decision

AGENT = LocalSigner(bytes(range(32)))
ENGINE = LocalSigner(bytes(range(5, 37)))
VAULT = LocalSigner(bytes(range(9, 41)))
NOW = datetime(2026, 12, 1, tzinfo=UTC)
LEAKED_FROM = NOW - timedelta(days=10)
BEFORE, AFTER = LEAKED_FROM - timedelta(days=1), LEAKED_FROM + timedelta(days=1)
OFFER = {
    "amount": {"amount": "1", "currency": "USDC"},
    "rail": "x402",
    "offerRef": "r1",
    "expires": None,
    "network": "eip155:84532",
    "payTo": "0xabc",
}
LEAKED = {  # the vault's key history: its one key retired, and taken from LEAKED_FROM on
    "keys": [
        {
            "key": VAULT.public_key().public_bytes_raw().hex(),
            "installedAt": rfc3339(NOW - timedelta(days=100)),
            "retiredAt": rfc3339(NOW - timedelta(days=5)),
            "leakedFrom": rfc3339(LEAKED_FROM),
        }
    ]
}


def signed_by_the_vault(statement: dict) -> dict:
    """statement, as the vault's key signs it."""
    statement = {"v": "vault-countersignature/1", "by": "vault-1", "keyFingerprint": VAULT.fingerprint, **statement}
    signature = VAULT.sign(sha256_hex_prefixed(canonicalize(statement)).encode())
    return {"statement": statement, "signature": "ed25519:" + signature.hex()}


def paid(mode: str, decided: datetime, *, approved: bool = False) -> dict:
    """A settled payment whose one decision (local: the agent's own token; enforce: the engine's) was issued at
    decided, countersigned settled by the vault's key; and approved on its decision too, when asked."""
    d = decision("allow", policy_id="p", policy_mode=mode, policy_version=1)
    body = whole(
        {
            "receiptId": "rcpt_1",
            "idempotencyKey": "k-1",
            "agent": {"name": "a", "keyFingerprint": AGENT.fingerprint},
            "intent": {"to": {"url": "https://s.example/x"}, "maxMoney": {"amount": "1", "currency": "USDC"}},
            "offer": OFFER,
            "verdict": combine([d]),
            "outcome": {"status": "settled"},
            "timestamps": {"createdAt": rfc3339(decided), "railSubmittedAt": rfc3339(decided + timedelta(seconds=1))},
        }
    )
    [d] = body["verdict"]["decisions"]
    at = int(decided.timestamp())
    if mode == "local":
        d["decisionToken"] = tokens.issue(
            AGENT,
            decision_id=d["decisionId"],
            policy_id="p",
            policy_version=1,
            intent=body["intent"],
            offer=OFFER,
            now=at,
        )
    else:
        d["decisionToken"] = service_token(ENGINE, d, body, issued_at=at)
    if approved:
        action = tokens.intent_hash(body["intent"], OFFER)
        d["vaultCountersignature"] = signed_by_the_vault(
            {"type": "vault.approved", "decisionId": d["decisionId"], "actionHash": action}
        )
    r = seal(body, None, AGENT)
    r["countersignatures"] = [signed_by_the_vault({"type": "vault.settled", "receiptHash": r["receiptHash"]})]
    return r


WHY = "the vault's key that signed it leaked, and nothing but the agent dates it before then"


def test_the_agent_s_own_token_dates_nothing_for_a_leaked_vault_key():
    """The case that matters: the agent's key and the leaked vault key, a local token backdated before the leak, and a
    settled countersignature for a payment that never was. Catches the agent's own iat taken as evidence: counted as
    the vault's word, or not listed as uncounted."""
    forged = verify([paid("local", BEFORE)], [AGENT.public_key()], vaults=[LEAKED])
    assert forged.ok and forged.countersigned == 0, forged.error
    assert list(forged.uncounted) == [{"of": "rcpt_1", "type": "vault.settled", "reason": WHY}]
    approved = verify([paid("local", BEFORE, approved=True)], [AGENT.public_key()], vaults=[LEAKED])
    assert approved.ok and approved.countersigned == 0, approved.error
    assert list(approved.uncounted) == [
        {"of": "rcpt_1", "type": "vault.approved", "reason": WHY},
        {"of": "rcpt_1", "type": "vault.settled", "reason": WHY},
    ]


def test_a_routine_retirement_leaves_the_old_key_s_countersignatures_uncounted_not_failed():
    """A vault replaces its key and gives its history: the old key's settled countersignatures on receipts with only
    local decisions have nothing but the agent to date them. Catches an honest chain failed by a routine rotation."""
    retired = {"keys": [{k: v for k, v in LEAKED["keys"][0].items() if k != "leakedFrom"}]}
    found = verify([paid("local", BEFORE)], [AGENT.public_key()], vaults=[retired])
    assert found.ok and found.countersigned == 0, found.error
    assert list(found.uncounted) == [
        {
            "of": "rcpt_1",
            "type": "vault.settled",
            "reason": "the vault's key that signed it was retired, and nothing but the agent dates it before then",
        }
    ]
    plain = verify([paid("local", BEFORE)], [AGENT.public_key()], vaults=[VAULT.public_key()])
    assert plain.ok and plain.countersigned == 1 and list(plain.uncounted) == []  # no history given: counts, as before


def test_an_uncounted_countersignature_must_still_be_the_vault_s():
    """Left uncounted only when the vault's key signed it, over this receipt. Catches a forged countersignature, or one
    by a revoked key, let through as merely uncounted."""
    r = paid("local", BEFORE)
    r["countersignatures"][0]["statement"]["receiptHash"] = "sha256:" + "ee" * 32
    forged = verify([r], [AGENT.public_key()], vaults=[LEAKED])
    assert not forged.ok and list(forged.uncounted) == []
    revoked = {"keys": [{**LEAKED["keys"][0], "revokedAt": LEAKED["keys"][0]["leakedFrom"]}]}
    del revoked["keys"][0]["leakedFrom"]
    refused = verify([paid("local", BEFORE)], [AGENT.public_key()], vaults=[revoked])
    assert not refused.ok and "the vault's key that signed it was revoked" in str(refused.error)


def test_a_policy_service_s_token_checked_against_its_key_dates_it():
    """The engine's token, checked against the engine's key, dates what the vault's key signed before it leaked; one
    issued after the leak doesn't vouch for it."""
    keys, issuers = [AGENT.public_key()], [ENGINE.public_key()]
    before = verify([paid("enforce", BEFORE, approved=True)], keys, policy_service_keys=issuers, vaults=[LEAKED])
    assert before.ok and before.countersigned == 1, before.error
    after = verify([paid("enforce", AFTER)], keys, policy_service_keys=issuers, vaults=[LEAKED])
    assert not after.ok and "dated after the vault's key that signed it leaked" in str(after.error)
    assert list(after.uncounted) == []  # dated, after the leak: refused, not merely uncounted


def test_a_vault_key_given_twice_is_refused():
    """Plain and in its history: whichever came first used to win, so the order given decided whether a leaked key's
    countersignature checked. Catches a duplicate let through."""
    plain = VAULT.public_key().public_bytes_raw().hex()
    for vaults in ([plain, LEAKED], [LEAKED, VAULT.public_key()], [LEAKED, LEAKED], [plain, plain.upper()]):
        with pytest.raises(ValueError, match="given twice"):
            verify([paid("local", BEFORE)], [AGENT.public_key()], vaults=vaults)


def test_a_vault_key_that_isn_t_one_is_refused():
    """A fingerprint, base64 or a number given by mistake used to be taken, and checked nothing: the report said ok,
    with nothing countersigned. Refused as the command line and a key history refuse it."""
    fingerprint = "ed25519:" + VAULT.public_key().public_bytes_raw().hex()
    for given in ("zz", "3b6a", 12345, fingerprint, "g" * 64):
        with pytest.raises(ValueError, match="isn't a vault's identity key"):
            verify([paid("local", BEFORE)], [AGENT.public_key()], vaults=[given])  # pyright: ignore[reportArgumentType]


def test_provo_verify_prints_a_line_for_each_uncounted_countersignature(tmp_path):
    receipts, agent, history = tmp_path / "r.jsonl", tmp_path / "agent.pub", tmp_path / "vault.json"
    receipts.write_text(json.dumps(paid("local", BEFORE)) + "\n")
    agent.write_bytes(
        AGENT.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    history.write_text(json.dumps(LEAKED))
    out = io.StringIO()
    with redirect_stdout(out):
        rc = main(["verify", str(receipts), "--receipt-signer-key", str(agent), "--vault-key", str(history)])
    assert rc == 0, out.getvalue()
    assert f"uncounted: vault.settled countersignature of rcpt_1: {WHY}" in out.getvalue()
    assert "vault:   0 of 1 settled receipts carry its settled countersignature" in out.getvalue()


def _engine_jwks(**status: str) -> dict:
    from support.service_signatures import jwk

    return {"keys": [jwk(ENGINE.public_key(), **(status or {"status": "active"}))]}


def _reissued(r: dict, *, alg: str = "EdDSA", signer: LocalSigner = ENGINE, **claims: object) -> tuple[dict, dict]:
    """r with its decision's token issued again with these claims, signed by signer under header alg."""
    import base64

    from linkhash.core.decision_tokens import b64

    d = r["verdict"]["decisions"][0]
    token = d["decisionToken"]
    payload = token.split(".")[1]
    signed = {**json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))), **claims}
    signing_input = f"{b64(canonicalize({'alg': alg, 'typ': 'JWT'}))}.{b64(canonicalize(signed))}".encode()
    d["decisionToken"] = f"{signing_input.decode()}.{b64(signer.sign(signing_input))}"
    return r, d


@pytest.mark.parametrize(
    ("how", "issuers"),
    [
        ({"alg": "none"}, [ENGINE.public_key()]),
        ({"decisionId": "dec_another"}, [ENGINE.public_key()]),
        ({"intentHash": "sha256:" + "00" * 32}, [ENGINE.public_key()]),
        ({"iat": "1764547200"}, [ENGINE.public_key()]),
        ({"signer": AGENT}, [ENGINE.public_key()]),  # its claims say the engine; the agent's key signed them
        ({}, [AGENT.public_key()]),  # an issuer not given
        ({}, _engine_jwks(status="retired", retiredAt=rfc3339(BEFORE - timedelta(days=1)))),  # issued after retiring
        ({}, _engine_jwks(status="retired", retiredAt=rfc3339(NOW), leakedFrom=rfc3339(BEFORE - timedelta(days=1)))),
    ],
    ids=[
        "wrong-alg",
        "another-decision",
        "another-payment",
        "iat-not-a-number",
        "bad-signature",
        "unknown-issuer",
        "retired-engine-key",
        "leaked-engine-key",
    ],
)
def test_only_a_policy_service_s_good_token_for_this_decision_dates_it(how, issuers):
    """dated_by_a_service() gives the token's iat only for a token signed with EdDSA by a policy service given, for
    this decision and this payment, by a key that still vouches for it. Catches any of these dating a leaked vault
    key's countersignature as if the service had."""
    from linkhash.core.engine_key_history import issuer_keys

    from linkhash.provo.spec.countersignatures import dated_by_a_service

    r = paid("enforce", BEFORE)
    d = r["verdict"]["decisions"][0]
    assert dated_by_a_service(r, d, issuer_keys([ENGINE.public_key()])) == BEFORE
    assert dated_by_a_service(r, d, issuer_keys(_engine_jwks())) == BEFORE
    r, d = _reissued(r, **how)
    assert dated_by_a_service(r, d, issuer_keys(issuers)) is None
    local = paid("local", BEFORE)  # the agent's own token: never a service's date, even under its key as an issuer
    assert dated_by_a_service(local, local["verdict"]["decisions"][0], issuer_keys([AGENT.public_key()])) is None
