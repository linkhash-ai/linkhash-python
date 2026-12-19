"""A receipt a policy service decided, checked against the service's key history as its /v1/jwks publishes it: through
verify(policy_service_keys=…), and from the shell with --policy-service-key and the JWKS saved to a file. The service's
key replaced after the decision: the receipt still checks. The key retired before the token was issued, or leaked: it
doesn't. A plain key checks as before; a file not a JWKS is said so. The decision token is signed here with the
service's key (support.service_signatures): no service is stood up."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from cryptography.hazmat.primitives import serialization
from eth_account import Account
from linkhash.core import fingerprint_of
from linkhash.core.engine_key_history import engine_key_history
from support.service_signatures import PolicyService, jwk
from support.values import present
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import LocalSigner, payment, policy, verify
from linkhash.provo.cli import main
from linkhash.provo.rails.x402 import X402Checks, attach
from linkhash.provo.spec.countersignatures import issued_at
from linkhash.provo.spec.verify import Report

SIGNER = LocalSigner(bytes(range(32)))


@pytest.fixture
def engine():
    return PolicyService(SIGNER)


@pytest.fixture
def decided(seller, engine):
    """(the service's policy for this agent, one payment's receipt it decided, when its token was issued)."""
    limits = policy(policy_id="trip-42", decider=engine)
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    session = attach(SIGNER, client, policy=[limits])
    with payment(agent_name="briefing-agent", idempotency_key="k1", prev_hash=None) as p:
        session.get(seller.url)
    r = present(p.receipt).to_dict()
    [issued] = {at for at in (issued_at(d) for d in r["verdict"]["decisions"]) if at is not None}
    return limits, r, issued


def jwks(engine: PolicyService, **times: datetime) -> dict:
    """The service's decision key as its /v1/jwks publishes it: retired (or leaked) at the times given, active with
    none."""
    said = {name: at.isoformat().replace("+00:00", "Z") for name, at in times.items()}
    return {"keys": [jwk(engine.public_key(), **({"status": "retired", **said} if times else {"status": "active"}))]}


def checks(r: dict, issuers) -> Report:
    return verify([r], [SIGNER.public_key()], checks=[X402Checks()], policy_service_keys=issuers)


def test_a_receipt_checks_against_the_engine_s_history_after_its_key_is_replaced(decided, engine):
    """The service replaced its key after the decision: its JWKS gives the old one retired, and the receipt's token,
    issued before, still checks. Catches the history refusing a retired key's earlier tokens."""
    _, r, _ = decided
    assert checks(r, engine_key_history(engine.jwks())).ok
    old = fingerprint_of(engine.public_key())
    engine.replace_key()
    keys = engine_key_history(engine.jwks())
    retired = keys.of(old)
    assert len(keys) == 2 and retired is not None and retired.retired_at is not None and retired.leaked_from is None
    assert checks(r, keys).ok


def test_a_receipt_whose_engine_key_was_retired_before_its_token_or_leaked_fails(decided, engine):
    """A token by a key retired before it was issued fails, as does one by a key that leaked, even with leakedFrom
    after its iat (the iat is the key holder's word); the same key given plain checks, as before."""
    _, r, issued = decided
    old_engine_key = engine.public_key()
    retired_before = checks(r, jwks(engine, retiredAt=issued - timedelta(seconds=1)))
    assert not retired_before.ok and "issued after the engine's key that signed it was retired" in str(
        retired_before.error
    )
    later = issued + timedelta(hours=1)
    leaked = checks(r, jwks(engine, retiredAt=later, leakedFrom=later))
    assert not leaked.ok and "leaked: none of its tokens count" in str(leaked.error)
    assert checks(r, jwks(engine, retiredAt=later)).ok and checks(r, [old_engine_key]).ok
    engine.replace_key(leaked_from=datetime.now(UTC))  # what the service itself then publishes
    leaked_now = checks(r, engine_key_history(engine.jwks()))
    assert not leaked_now.ok and "leaked: none of its tokens count" in str(leaked_now.error)


def _run(argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue() + err.getvalue()


def test_provo_verify_takes_the_engine_s_jwks_as_a_file(decided, engine, tmp_path):
    """--policy-service-key takes the engine's /v1/jwks saved as it is, held to its history; a PEM key as before; a
    file that is neither is refused with exit 2."""
    _, r, issued = decided
    receipts, agent, pem = tmp_path / "receipts.jsonl", tmp_path / "agent.pub", tmp_path / "engine.pub"
    receipts.write_text(json.dumps(r) + "\n")
    agent.write_bytes(
        SIGNER.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    pem.write_bytes(
        engine.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    base = ["verify", str(receipts), "--receipt-signer-key", str(agent), "--policy-service-key"]

    def saved(name: str, content: object) -> str:
        (tmp_path / name).write_text(content if isinstance(content, str) else json.dumps(content))
        return str(tmp_path / name)

    assert _run([*base, saved("active.json", jwks(engine))])[0] == 0
    assert _run([*base, str(pem)])[0] == 0
    code, out = _run([*base, saved("leaked.json", jwks(engine, retiredAt=issued, leakedFrom=issued))])
    assert code == 1 and "leaked: none of its tokens count" in out
    code, out = _run([*base, saved("broken.json", {"keys": [{"kid": "x", "x": "AAAA", "use": "decisions"}]})])
    assert code == 2 and "not an engine's /v1/jwks" in out
