"""A policy service's decision carries its token once its keys are given (PRF §3.8). The agent writes the receipt, so
"the service allowed this" with no token is its word alone: with issuers given, such a decision fails, unless the
checker names its policy as one known not to sign (unsigned_policies), whose decisions are then counted as unsigned
(Report.unsigned), never taken as the service's. With no issuers, nothing changes."""

import io
import json
from contextlib import redirect_stdout

import pytest
from cryptography.hazmat.primitives import serialization
from support.receipts import whole
from support.service_signatures import service_token

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.cli import main
from linkhash.provo.spec.verdicts import combine, decision

AGENT = LocalSigner(bytes(range(32)))
ENGINE = LocalSigner(bytes(range(5, 37)))
KEYS, ISSUERS = [AGENT.public_key()], [ENGINE.public_key()]
INTENT = {"to": {"url": "https://s.example/x"}, "maxMoney": {"amount": "1", "currency": "USDC"}}


def decided(*decisions: dict, signed: bool = False) -> dict:
    """A settled receipt with these decisions; each of a policy service's carries the engine's token when signed."""
    body = whole(
        {
            "receiptId": "rcpt_1",
            "idempotencyKey": "k-1",
            "agent": {"name": "a", "keyFingerprint": AGENT.fingerprint},
            "intent": INTENT,
            "verdict": combine(decisions),
            "outcome": {"status": "settled"},
            "timestamps": {"createdAt": "2027-01-15T08:00:00.000Z", "railSubmittedAt": "2027-01-15T08:00:01.000Z"},
        }
    )
    for d in body["verdict"]["decisions"]:
        if signed and d["policyMode"] != "local":
            d["decisionToken"] = service_token(ENGINE, d, body, issued_at=1_800_000_000)
    return seal(body, None, AGENT)


ENFORCED = decision("allow", policy_id="corp-policy", policy_mode="enforce", policy_version=7)
SHADOW = decision("deny", policy_id="trial-policy", policy_mode="shadow", policy_version=1)
LOCAL = decision("allow", policy_id="mine", policy_mode="local", policy_version=1)


@pytest.mark.parametrize("unsigned", [ENFORCED, SHADOW])
def test_with_issuers_a_policy_service_s_decision_with_no_token_fails(unsigned):
    """Catches the agent's word passing for the service's: an enforce (or shadow) decision naming its policy, no
    token, and the engine's key given."""
    found = verify([decided(unsigned, LOCAL)], KEYS, policy_service_keys=ISSUERS)
    assert not found.ok and f"a decision by policy {unsigned['policyId']!r} says a policy service made it" in str(
        found.error
    )
    assert verify(
        [decided(unsigned, LOCAL, signed=True)], KEYS, policy_service_keys=ISSUERS
    ).ok  # with its token, it holds


def test_a_policy_known_not_to_sign_passes_and_is_counted_as_unsigned():
    found = verify([decided(ENFORCED, LOCAL)], KEYS, policy_service_keys=ISSUERS, unsigned_policies=["corp-policy"])
    assert found.ok and found.unsigned == {"corp-policy": 1}, found.error
    other = verify([decided(ENFORCED, SHADOW)], KEYS, policy_service_keys=ISSUERS, unsigned_policies=["corp-policy"])
    assert not other.ok and "'trial-policy'" in str(other.error)  # only the policies named
    signed = verify(
        [decided(ENFORCED, signed=True)], KEYS, policy_service_keys=ISSUERS, unsigned_policies=["corp-policy"]
    )
    assert signed.ok and signed.unsigned == {}  # a token, when there is one, is checked as always
    with pytest.raises(ValueError, match="collection of policy ids"):
        verify([decided(ENFORCED)], KEYS, policy_service_keys=ISSUERS, unsigned_policies="corp-policy")


def test_with_no_issuers_nothing_changes_and_unsigned_decisions_are_counted():
    found = verify([decided(ENFORCED, SHADOW, LOCAL)], KEYS)
    assert found.ok and found.unsigned == {"corp-policy": 1, "trial-policy": 1}, found.error


def test_provo_verify_takes_the_policies_known_not_to_sign(tmp_path):
    receipts, agent, engine = tmp_path / "r.jsonl", tmp_path / "agent.pub", tmp_path / "engine.pub"
    receipts.write_text(json.dumps(decided(ENFORCED)) + "\n")
    for path, key in ((agent, AGENT), (engine, ENGINE)):
        path.write_bytes(
            key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
    base = ["verify", str(receipts), "--receipt-signer-key", str(agent), "--policy-service-key", str(engine)]
    rc, out = _run(base)
    assert rc == 1 and "says a policy service made it, but carries no decision token" in out
    rc, out = _run([*base, "--unsigned-policy", "corp-policy"])
    assert rc == 0, out
    assert "unsigned: 1 receipt carries a decision of policy corp-policy with no token" in out


def _run(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        rc = main(argv)
    return rc, out.getvalue()
