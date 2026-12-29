"""An agent's key is replaced: its receipts carry on in the same chain under the new key, its anchors with
them, and an approval made just before the change still checks on a receipt sealed just after. A vault's
countersignature that names its key is checked against that key."""

import pytest
from linkhash.core.canonical import canonicalize, sha256_hex_prefixed
from linkhash.core.key_lists import keys_given
from linkhash.core.signing import fingerprint_of
from support.receipts import whole

from linkhash import provo
from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.spec.countersignatures import problem as countersignature_problem
from linkhash.provo.spec.tokens import check, issue

OLD, NEW, OTHER = (LocalSigner(bytes(range(n, n + 32))) for n in (0, 1, 2))
AGENT = [[OLD.public_key(), NEW.public_key()]]


def chain(signers, ids: str = "rcpt_") -> list[dict]:
    rows, prev = [], None
    for i, key in enumerate(signers):
        body = whole(
            {
                "receiptId": f"{ids}{i}",
                "idempotencyKey": f"{ids}k{i}",
                "agent": {"name": "briefing-agent", "keyFingerprint": key.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "outcome": {"status": "settled"},
                "amountSettled": {"amount": "0.01", "currency": "USDC"},
                "timestamps": {"createdAt": f"2026-11-02T10:00:0{i}.000Z"},
            }
        )
        rows.append(seal(body, prev, key))
        prev = rows[-1]["receiptHash"]
    return rows


def test_receipts_carry_on_under_the_new_key_given_the_agent_s_keys_in_order():
    """Catches a key change that breaks the chain, the old key signing after the new, and both keys given apart
    (two agents) passing for one."""
    receipts = chain([OLD, OLD, NEW, NEW])
    found = verify(receipts, AGENT)
    assert found.ok and (found.count, found.chains) == (4, 1)
    assert not verify(receipts, [OLD.public_key(), NEW.public_key()]).ok
    back = verify(chain([OLD, NEW, OLD]), AGENT)
    assert not back.ok and "a key replaced earlier in this chain" in str(back.error)
    assert verify(receipts, AGENT, one_chain_per_key=True).ok


def test_a_window_s_anchor_is_signed_with_the_key_of_its_last_receipt():
    """A window may span a key change: the old key may be gone by then. Catches receipts the old key signed being
    left out of every anchor, and the old key anchoring receipts the new one signed."""
    receipts = chain([OLD, OLD, NEW])
    first = provo.anchor(receipts[:1], OLD)
    spanning = provo.anchor(receipts[1:], NEW, prev=first)  # the old key's last receipt, and the new key's first
    found = verify(receipts, AGENT, anchors=[first, spanning])
    assert found.ok and (found.anchors, found.anchored, found.unanchored) == (2, 3, 0)
    with pytest.raises(ValueError, match="the window's last, wasn't signed with this key"):
        provo.anchor(receipts[1:], OLD, prev=first)


def test_an_approval_made_before_a_key_change_checks_on_a_receipt_sealed_after():
    """A local policy's token names the key it was approved for. Catches a payment approved under the old key and
    sealed under the new one failing; and a token for another agent's key, or a later key's on an earlier receipt,
    passing."""
    intent = {"to": {"url": "https://api.example.com/x"}, "maxMoney": {"amount": "0.08", "currency": "USDC"}}
    offer = {"amount": {"amount": "0.08", "currency": "USDC"}, "rail": "x402", "offerRef": "r", "expires": None}
    made = {"decision_id": "dec_1", "policy_id": "trip", "policy_version": 1, "intent": intent, "offer": offer}
    decision = {"decisionId": "dec_1", "kind": "allow", "policyId": "trip", "policyVersion": 1, "policyMode": "enforce"}

    def receipt(key):
        return {"agent": {"keyFingerprint": key.fingerprint}, "intent": intent, "offer": offer, "timestamps": {}}

    engine = OTHER  # whoever issued it: the token's agentFp is what is checked here
    token = _for(issue(OLD, **made, now=1_800_000_000), engine)
    issuers = {engine.fingerprint: engine.public_key()}
    assert check(token, keys=keys_given(AGENT), issuers=issuers, receipt=receipt(NEW), decision=decision) is None
    apart = keys_given([OLD.public_key(), NEW.public_key()])
    assert "agentFp" in str(check(token, keys=apart, issuers=issuers, receipt=receipt(NEW), decision=decision))
    later = _for(issue(NEW, **made, now=1_800_000_000), engine)
    assert "agentFp" in str(
        check(later, keys=keys_given(AGENT), issuers=issuers, receipt=receipt(OLD), decision=decision)
    )


def _for(token: str, issuer) -> str:
    """The token's claims, issued by issuer in place of the agent's own key (as a policy service's are)."""
    from linkhash.core.decision_tokens import HEADER, b64, read

    claims = {**read(token)[1], "iss": issuer.fingerprint}
    signing_input = f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}".encode("ascii")
    return f"{signing_input.decode('ascii')}.{b64(issuer.sign(signing_input))}"


def test_a_countersignature_that_names_its_key_is_checked_against_that_key():
    """Catches a countersignature tried against every vault given when it says which one signed it, and a vault's
    key the verifier wasn't given passing."""
    vault, another = LocalSigner(bytes(range(5, 37))), LocalSigner(bytes(range(6, 38)))
    hexed = [s.public_key().public_bytes_raw().hex() for s in (vault, another)]
    receipt = {"receiptHash": "sha256:" + "ab" * 32, "verdict": None}

    def settled(signer, names: bool) -> dict:
        statement = {
            "v": "vault-countersignature/1",
            "type": "vault.settled",
            "by": "vault-1",
            "receiptHash": receipt["receiptHash"],
        }
        if names:
            statement["keyFingerprint"] = fingerprint_of(signer.public_key())
        signature = "ed25519:" + signer.sign(sha256_hex_prefixed(canonicalize(statement)).encode()).hex()
        return {"statement": statement, "signature": signature}

    named = {**receipt, "countersignatures": [settled(vault, names=True)]}
    assert countersignature_problem(named, tuple(hexed)) is None
    assert "no vault key given (vaults) for 'ed25519:" in str(countersignature_problem(named, (hexed[1],)))
    unnamed = {**receipt, "countersignatures": [settled(vault, names=False)]}  # made before vaults named their key
    assert countersignature_problem(unnamed, tuple(hexed)) is None
