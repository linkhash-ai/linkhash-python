"""Payments under policy(url=…), offline, on x402 (a stub seller; the SDK signs locally) with a stand-in policy
engine served on this machine: the engine alone decides, its signed approval is on the receipt and checks with its
key, limits written beside the URL are refused, a payment it asks a person about is paid once they approve, and
an engine that can't answer refuses."""

import threading
import time

import pytest

from linkhash.provo.services import RemotePolicy

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from linkhash.core.decision_tokens import read
from support.policy_engine_stand_in import WALLET, PolicyEngine
from support.values import present
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import (
    NO_POLICY,
    ApprovalRequired,
    LocalSigner,
    PolicyBlocked,
    PolicyUnavailable,
    payment,
    policy,
    verify,
)
from linkhash.provo.rails.x402 import X402Checks, attach, quote
from linkhash.provo.spec.verdicts import deciding

SIGNER = LocalSigner(bytes(range(32)))


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=SIGNER)
    yield e
    e.close()


def session(*levels):
    """An x402 client attached under levels (policies, outermost first: the innermost decides first), or none."""
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    return attach(SIGNER, client, policy=list(reversed(levels)) or NO_POLICY)


def pay(url, key, *levels, prev=None):
    """One payment in its own block, through a client attached under levels; a refusal is on the Payment."""
    s = session(*levels)
    try:
        with payment(agent_name="briefing-agent", idempotency_key=key, prev_hash=prev) as p:
            s.get(url)
    except (PolicyBlocked, ApprovalRequired) as e:  # the error carries the block, once it's left it
        refused = present(e.payment)
        refused.error = e
        return refused
    return p


def the_engine_s(engine, tmp_path, **given):
    """The engine's policy for this agent, enrolled with a fresh token and a key file of its own."""
    settings = {
        "enrollment_token": engine.token(),
        "instance_key": tmp_path / "instance.json",
        "instrument": "research-wallet",
    }
    return policy(url=engine.url, **{**settings, **given})


def decided(p) -> dict:
    """The policy's decision on a payment's receipt: the last one made (the rail's own controls come first)."""
    return present(p.receipt).to_dict()["verdict"]["decisions"][-1]


def test_the_engine_s_approval_is_on_the_receipt_and_checks_with_the_engine_s_key(seller, engine, tmp_path):
    """The receipt names the engine's policy and keeps the engine's own decision and signed token, which verify
    checks against the engine's public key, and misses without it. Catches a receipt that records the engine's
    approval under the caller's name for it, which no verifier could then match to the token."""
    limits = the_engine_s(engine, tmp_path)
    p = pay(seller.url, "k1", limits)
    r = present(p.receipt).to_dict()
    mine = decided(p)
    (asked,) = engine.evaluated
    assert r["outcome"]["status"] == "settled" and seller.paid == 1
    # The intent and offer as the receipt carries them.
    assert (asked["action"]["intent"], asked["action"]["offer"]) == (r["intent"], r["offer"])
    assert (asked["action"]["rail"], asked["idempotencyKey"], asked["dryRun"], asked["capability"]) == (
        "x402",
        "k1",
        False,
        "research-wallet",
    )
    assert {k: v for k, v in mine.items() if k != "decisionToken"} == {
        "kind": "allow",
        "decisionId": engine.approved[0][0],  # the engine's own, and counted there once
        "policyId": "acme/research",
        "policyMode": "enforce",
        "policyVersion": 3,
        "reasons": [],
    }
    _, claims, _, _ = read(mine["decisionToken"])
    assert claims["instanceFp"] == engine_of(limits).instance.fingerprint and claims["agentFp"] == SIGNER.fingerprint
    assert verify([r], [SIGNER.public_key()], checks=[X402Checks()], policy_service_keys=[engine.public_key()]).ok
    without = verify([r], [SIGNER.public_key()], checks=[X402Checks()])
    assert not without.ok and "no policy service key given (policy_service_keys)" in present(without.error)
    among_receipt_keys = verify([r], [SIGNER.public_key(), engine.public_key()], checks=[X402Checks()])
    assert not among_receipt_keys.ok  # an engine's key among the receipt keys doesn't make it an issuer
    assert engine.approved == [(mine["decisionId"], "0.01", "USDC")] and limits.spent == {"USDC": "0.01"}


def test_limits_written_beside_the_address_are_refused(seller, engine, tmp_path):
    """A cap written on the same policy() as the URL is refused before anything is paid, so no limit can seem to
    decide beside the engine. Catches two authorities ruling one policy, or one of them dropped without a word."""
    with pytest.raises(TypeError, match=r"^policy\(\): policy_id=, max_per_tx=, merchant_allowlist= don't apply"):
        the_engine_s(
            engine, tmp_path, policy_id="mine", max_per_tx={"USDC": "0.001"}, merchant_allowlist=["nobody.example"]
        )
    assert seller.paid == 0 and engine.evaluated == []


def test_limits_of_your_own_are_kept_as_a_second_policy(seller, engine, tmp_path):
    """Your own policy and the engine's, both around the payment: each decides, yours first, and the engine isn't
    asked about what yours refused. Catches the engine's policy being the only one that can be given."""
    theirs = the_engine_s(engine, tmp_path)
    mine = policy(policy_id="mine", max_per_tx={"USDC": "0.001"})
    p = pay(seller.url, "k1", theirs, mine)  # innermost first: mine
    assert type(p.error) is PolicyBlocked and seller.paid == 0 and engine.evaluated == []
    assert (decided(p)["policyId"], decided(p)["reasons"]) == ("mine", ["per_tx_cap"])
    roomy = policy(policy_id="mine", max_per_tx={"USDC": "1"})
    both = pay(seller.url, "k2", theirs, roomy)
    assert present(both.receipt).status == "settled"
    assert [d["policyId"] for d in present(both.receipt).to_dict()["verdict"]["decisions"]] == [
        None,
        "mine",
        "acme/research",
    ]


def test_what_the_engine_refuses_is_never_signed(seller, engine, tmp_path):
    """Catches a refusal by the engine that is logged and paid all the same."""
    engine.limit = "0.001"
    p = pay(seller.url, "k1", the_engine_s(engine, tmp_path))
    assert type(p.error) is PolicyBlocked and seller.paid == 0 and present(p.receipt).status == "policy_blocked"
    mine = present(deciding(present(p.receipt).to_dict()["verdict"]))
    assert (mine["kind"], mine["reasons"], mine["policyId"], mine["policyMode"]) == (
        "deny",
        ["per_payment_cap"],
        "acme/research",
        "enforce",
    )
    assert read(mine["decisionToken"])[1]["kind"] == "deny" and engine.approved == []  # the engine's signed refusal


def test_a_payment_the_engine_asks_about_is_paid_once_a_person_approves(seller, engine, tmp_path):
    """Answered "ask", the agent learns the answer from its policy and pays again under the same key: the engine
    decides it as approved. Catches an agent left with no way to know a person has answered."""
    engine.ask_over = "0.001"
    limits = the_engine_s(engine, tmp_path)
    p = pay(seller.url, "k1", limits)
    assert type(p.error) is ApprovalRequired and seller.paid == 0
    assert limits.asked(p.error)["state"] == "waiting" == limits.asked(p)["state"]
    assert limits.wait_for_answer(p.error, timeout=0.2) == "waiting"  # nobody has: the time ran out

    began = time.monotonic()
    threading.Timer(0.3, engine.answer).start()  # a person approves, a moment later
    assert limits.wait_for_answer(p.error, timeout=20) == "approved"
    assert time.monotonic() - began < 10  # told as they answered, not when the time was up

    again = pay(seller.url, "k1", limits, prev=present(p.receipt).receipt_hash)
    assert present(again.receipt).status == "settled" and seller.paid == 1 and decided(again)["kind"] == "allow"
    assert limits.asked(p.error)["state"] == "used"
    chain = [present(p.receipt).to_dict(), present(again.receipt).to_dict()]  # asked, then paid: one key, one chain
    assert verify(chain, [SIGNER.public_key()], checks=[X402Checks()], policy_service_keys=[engine.public_key()]).ok


def test_a_payment_a_person_refused_stays_refused(seller, engine, tmp_path):
    """Catches a refusal by a person that the agent can get round by asking again."""
    engine.ask_over = "0.001"
    limits = the_engine_s(engine, tmp_path)
    p = pay(seller.url, "k1", limits)
    assert type(p.error) is ApprovalRequired
    engine.answer(approve=False)
    assert limits.wait_for_answer(p.error, timeout=5) == "refused"
    again = pay(seller.url, "k1", limits, prev=present(p.receipt).receipt_hash)
    assert type(again.error) is PolicyBlocked and seller.paid == 0
    assert present(deciding(present(again.receipt).to_dict()["verdict"]))["reasons"] == ["approval_refused"]


def test_an_engine_that_can_t_answer_pays_nothing_and_the_same_key_pays_once_it_can(seller, engine, tmp_path):
    """Made while the engine was down, the payment isn't made and nothing is decided (POV §7.2): nothing is signed,
    the receipt is failed, policy_unavailable, retry_later, and no decision of the policy's is in its verdict (only the
    rail's own controls'); once the engine answers, the same
    policy object pays under the same idempotency key, under the engine's own name. Catches a payment let through,
    an outage recorded as a policy's refusal (an agent then asks a person instead of retrying), or a policy that
    stays broken, when the engine was away."""
    engine.down = True
    limits = the_engine_s(engine, tmp_path)
    p = pay(seller.url, "k1", limits)
    assert type(p.error) is PolicyUnavailable and isinstance(p.error, PolicyBlocked) and seller.paid == 0
    r = present(p.receipt).to_dict()
    assert (r["outcome"]["status"], r["outcome"]["stage"]) == ("failed", "validate")
    assert [d["policyId"] for d in r["verdict"]["decisions"]] == [None]  # the rail's own controls' alone
    assert (r["outcome"]["error"]["code"], r["outcome"]["error"]["retryAction"]) == (
        "policy_unavailable",
        "retry_later",
    )
    assert "same idempotency key" in r["outcome"]["error"]["message"] and limits.held == {}
    engine.down = False
    again = pay(seller.url, "k1", limits, prev=present(p.receipt).receipt_hash)
    assert present(again.receipt).status == "settled" and decided(again)["policyId"] == "acme/research"
    assert (
        seller.paid == 1
        and verify(
            [r, present(again.receipt).to_dict()],
            [SIGNER.public_key()],
            checks=[X402Checks()],
            policy_service_keys=[engine.public_key()],
        ).ok
    )


def test_a_verdict_nobody_can_check_pays_nothing(seller, engine, tmp_path):
    """An answer signed with a key the engine doesn't publish is no approval. Catches a verdict from something
    between the agent and its engine being paid on."""
    limits = the_engine_s(engine, tmp_path)
    engine.forged = True
    p = pay(seller.url, "k1", limits)
    assert type(p.error) is PolicyBlocked and seller.paid == 0
    assert present(deciding(present(p.receipt).to_dict()["verdict"]))["reasons"] == ["engine_error: PolicyServiceError"]


def test_what_pays_is_named_for_each_rail(seller, engine, tmp_path):
    """One instrument for each rail the agent pays on: the engine is told the one for this payment's rail, and a
    rail with none named is refused here, unasked. Catches a card's instrument sent for a wallet's payment."""
    by_rail = the_engine_s(engine, tmp_path, instrument={"x402": dict(WALLET), "card": "team-card"})
    assert present(pay(seller.url, "k1", by_rail).receipt).status == "settled"
    assert engine.evaluated[0]["capability"] == WALLET
    cards_only = policy(url=engine.url, instance_key=tmp_path / "instance.json", instrument={"card": "team-card"})
    p = pay(seller.url, "k2", cards_only)
    assert type(p.error) is PolicyBlocked and len(engine.evaluated) == 1
    assert present(deciding(present(p.receipt).to_dict()["verdict"]))["reasons"] == ["engine_error: IntegrationError"]


def test_a_quote_is_put_to_the_engine_as_a_quote(seller, engine, tmp_path):
    """The engine decides a quote and counts nothing for it; the quote carries no token to pay with. Catches a
    quote using up an approval, or the room the payment after it needs."""
    q = quote(session(the_engine_s(engine, tmp_path)), seller.url)
    assert q.allowed and [a["dryRun"] for a in engine.evaluated] == [True] and engine.approved == []
    mine = present(q.verdict)["decisions"][-1]
    assert (mine["policyId"], mine["policyMode"], mine["decisionToken"]) == ("acme/research", "enforce", None)


def engine_of(limits):
    """The engine's client of a policy made with the engine's address."""
    assert isinstance(limits, RemotePolicy)
    return limits.engine
