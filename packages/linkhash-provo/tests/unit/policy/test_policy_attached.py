"""A policy given where a client is attached or rails are set up (attach(policy=…), setup(policy=…)), offline,
on x402 (a stub seller; the SDK signs locally): it is asked for by name, NO_POLICY said outright pays with none, and no
call takes one; its limits are checked before signing, a list decides in the order given, amounts are held while
payments run and counted from the policy's own receipts, your own engine stands in place of the rules, and what was
decided is readable where the wallet signs."""

import asyncio
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.values import present
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash import provo
from linkhash.provo import (
    NO_POLICY,
    ApprovalRequired,
    Decision,
    LocalSigner,
    PolicyBlocked,
    payment,
    policy,
    seal,
    verify,
)
from linkhash.provo.rails.x402 import X402Checks, attach, quote
from linkhash.provo.spec.tokens import intent_hash, issue, read
from linkhash.provo.spec.verdicts import deciding

SIGNER = LocalSigner(bytes(range(32)))
ID_RULE = "policy_id is a non-empty string of at most 256 characters"
NET = "eip155:84532"  # the stub seller's network
GIVE_ONE = (
    "(policy=…): what provo.policy() returned, or a list of them in the order they decide; "
    "to pay with no policy, say so: policy=provo.NO_POLICY"
)


def wallet_client(wallet=EthAccountSigner):
    """The x402 SDK's sync client, a throwaway payer's key registered: not attached yet."""
    client = x402ClientSync()
    register_exact_evm_client(client, wallet(Account.create()))
    return client


def session(limits, wallet=EthAccountSigner):
    """A client attached with limits: a policy, a list of them in the order they decide, or NO_POLICY."""
    return attach(SIGNER, wallet_client(wallet), policy=limits)


def pay(s, url, key, prev=None):
    """One payment in its own block; a refusal is on the Payment (p.error), its receipt set either way."""
    try:
        with payment(agent_name="research-agent", idempotency_key=key, prev_hash=prev) as p:
            s.get(url)
    except (PolicyBlocked, ApprovalRequired) as e:  # the error carries the block, once it's left it
        refused = present(e.payment)
        refused.error = e
        return refused
    return p


def async_session(limits):
    """The x402 SDK's async client, attached with limits, a throwaway payer's key registered."""
    client = x402Client()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    return attach(SIGNER, client, policy=limits)


async def pay_async(s, url, key):
    """pay(), through an async client."""
    try:
        with payment(agent_name="research-agent", idempotency_key=key, prev_hash=None) as p:
            await s.get(url)
    except (PolicyBlocked, ApprovalRequired) as e:  # the error carries the block, once it's left it
        refused = present(e.payment)
        refused.error = e
        return refused
    return p


def ok(*receipts):
    report = verify([r.to_dict() for r in receipts], [SIGNER.public_key()], checks=[X402Checks()])
    assert report.ok, report.error
    return report


def test_a_payment_within_the_policy_carries_its_decision_and_token(seller):
    limits = policy(policy_id="research", max_per_tx={"USDC": "0.05"}, merchant_allowlist=["127.0.0.1"])
    p = pay(session(limits), seller.url, "k1")
    assert limits.spent == {"USDC": "0.01"} and limits.held == {}  # counted once it ended, held no longer
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and seller.paid == 1 and r["verdict"]["kind"] == "allow"
    controls, mine = r["verdict"]["decisions"]  # the rail's own controls first, then the policy
    assert controls["policyId"] is None and controls["decisionToken"] is None
    assert (mine["policyId"], mine["policyMode"], mine["policyVersion"]) == ("research", "local", 1)
    _, claims, _, _ = read(mine["decisionToken"])
    assert claims["iss"] == SIGNER.fingerprint and claims["intentHash"] == intent_hash(r["intent"], r["offer"])
    assert claims["decisionId"] == mine["decisionId"] and claims["policyId"] == "research"
    ok(p.receipt)  # the token checks against the receipt


def test_over_a_limit_nothing_is_signed(seller):
    seller.price = "200000"  # 0.20 USDC: under the SDK's own $1 cap, over the policy's
    s = session(policy(policy_id="research", max_per_tx={"USDC": "0.10"}))
    with (
        pytest.raises(PolicyBlocked, match="per_tx_cap") as e,
        payment(agent_name="research-agent", idempotency_key="k1", prev_hash=None),
    ):
        s.get(seller.url)
    assert e.value.payment is not None
    assert e.value.payment.receipt is not None
    r = e.value.payment.receipt.to_dict()
    assert seller.paid == 0 and r["outcome"]["status"] == "policy_blocked" and r["verdict"]["kind"] == "deny"
    stopped = deciding(r["verdict"])
    assert stopped is not None
    assert stopped["policyId"] == "research" and r["outcome"]["decisionId"] == stopped["decisionId"]
    assert stopped["reasons"] == ["per_tx_cap"] and stopped["decisionToken"] is None
    assert r["intent"]["maxMoney"] == {"amount": "0.2", "currency": "USDC"}  # what it refused
    assert r["railDetail"]["refusedBy"] == "provo_policy"
    ok(e.value.payment.receipt)


def test_the_budget_counts_its_own_payments_across_runs(seller):
    saved = []

    def buy(key, policy_id="trip"):
        prev = saved[-1].receipt_hash if saved else None
        limits = policy(policy_id=policy_id, budget={"USDC": "0.025"}, receipts=saved)  # a new one, as a new run's
        p = pay(session(limits), seller.url, key, prev)
        saved.append(p.receipt)
        return p

    assert [present(buy(k).receipt).status for k in ("a", "b", "c")] == ["settled", "settled", "policy_blocked"]
    assert present(deciding(saved[-1].to_dict()["verdict"]))["reasons"] == ["budget", "remaining:0.005"]
    assert (
        present(buy("d", policy_id="other").receipt).status == "settled"
    )  # another policy counts none of trip's payments
    assert seller.paid == 3
    ok(*saved)


@pytest.mark.parametrize(
    "limit, status, paid",
    [("budget", "policy_blocked", 0), ("max_per_day", "settled", 1)],
)
def test_yesterday_s_payment_counts_toward_the_budget_and_not_today_s_cap(seller, limit, status, paid):
    """0.01 paid yesterday, 0.01 asked for today, under 0.015: over a budget, within a daily cap. Catches a budget
    that comes back every midnight, and a daily cap that never does."""
    old = present(pay(session(policy(policy_id="trip", max_per_tx={"USDC": "1"})), seller.url, "old").receipt).to_dict()
    old["timestamps"]["createdAt"] = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    seller.paid = 0
    rule: dict[str, Any] = {limit: {"USDC": "0.015"}}
    limits = policy(policy_id="trip", receipts=[old], **rule)
    p = pay(session(limits), seller.url, "new")
    assert present(p.receipt).status == status and seller.paid == paid


def test_policies_in_a_list_decide_in_the_order_given(seller):
    org = policy(policy_id="org", budget={"USDC": "0.015"}, receipts=[])
    task = policy(policy_id="task", max_per_tx={"USDC": "0.05"})
    s = session([task, org])  # the task decides first, then the org
    first = pay(s, seller.url, "k1")
    assert first.receipt is not None
    second = pay(s, seller.url, "k2", first.receipt.receipt_hash)  # the task allows it; the org can't afford it
    assert second.receipt is not None
    one, two = first.receipt.to_dict(), second.receipt.to_dict()
    assert [(x["policyId"], x["kind"]) for x in one["verdict"]["decisions"]] == [
        (None, "allow"),
        ("task", "allow"),
        ("org", "allow"),
    ]
    assert all(x["decisionToken"] for x in one["verdict"]["decisions"][1:])  # each policy that allowed signs its own
    assert [(x["policyId"], x["kind"]) for x in two["verdict"]["decisions"]] == [
        (None, "allow"),
        ("task", "allow"),
        ("org", "deny"),
    ]
    assert two["outcome"]["decisionId"] == two["verdict"]["decisions"][2]["decisionId"]  # the org's refusal
    assert isinstance(second.error, PolicyBlocked) and "policy org" in str(second.error)
    assert task.held == {} and org.held == {} and seller.paid == 1  # the task's hold came back when the org refused
    assert org.spent == task.spent == {"USDC": "0.01"}
    ok(first.receipt, second.receipt)


def test_payments_running_at_once_can_t_overspend_together(seller):
    limits = policy(policy_id="burst", budget={"USDC": "0.03"}, receipts=[])
    http = async_session(limits)

    async def go():
        done = await asyncio.gather(
            *(pay_async(http, seller.url, f"k{i}") for i in range(6))
        )  # each holds 0.01 while it runs
        return done, limits.spent, limits.held

    done, spent, held = asyncio.run(go())
    assert sorted(present(p.receipt).status for p in done) == ["policy_blocked"] * 3 + ["settled"] * 3
    assert seller.paid == 3 and spent == {"USDC": "0.03"} and held == {}


# ---- where a policy is given: asked for by name at attach() and setup(), and nowhere else -------------------


def rails_with(**given):
    """setup() for the stub seller's network, a throwaway payer's key, and whatever else is given."""
    config = {"agent": {"name": "research-agent"}, "x402": {"networks": [{"network": NET}]}}
    return provo.setup(config, signer=SIGNER, x402_signers={NET: EthAccountSigner(Account.create())}, **given)


def test_a_client_can_t_be_attached_nor_rails_set_up_with_the_policy_left_out(seller):
    """policy= is asked for by name: leaving it out is a TypeError where the client is attached or the rails are set
    up, never a payment nobody checked. Catches a default that pays with no policy."""
    client = wallet_client()
    with pytest.raises(TypeError, match="missing 1 required keyword-only argument: 'policy'"):
        attach(SIGNER, client)  # pyright: ignore[reportCallIssue]  (left out: the point)
    with pytest.raises(TypeError, match="missing 1 required keyword-only argument: 'policy'"):
        rails_with()
    assert seller.paid == 0


@pytest.mark.parametrize("given", [None, [], (), "research", object()], ids=["None", "[]", "()", "a name", "an object"])
def test_what_isn_t_a_policy_is_refused_naming_no_policy(given):
    """Anything but a policy, a list of them or NO_POLICY is a TypeError that says how to pay with none: None and an
    empty list never mean "no policy", which only NO_POLICY says."""
    with pytest.raises(TypeError, match=f"^{re.escape('x402.attach' + GIVE_ONE)}$"):
        session(given)
    with pytest.raises(TypeError, match=f"^{re.escape('setup' + GIVE_ONE)}$"):
        rails_with(policy=given)


def test_a_list_with_something_that_isn_t_a_policy_is_refused():
    limits = policy(policy_id="research", max_per_tx={"USDC": "0.05"})
    for given in ([limits, None], [limits, NO_POLICY], [NO_POLICY]):  # NO_POLICY is said alone, never in a list
        with pytest.raises(TypeError, match=f"^{re.escape('x402.attach' + GIVE_ONE)}$"):
            session(given)


def test_no_policy_said_outright_pays_with_none(seller):
    """policy=NO_POLICY: the payment is made, decided by the rail's own controls alone."""
    p = pay(session(NO_POLICY), seller.url, "k1")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and seller.paid == 1
    assert [x["policyId"] for x in r["verdict"]["decisions"]] == [None]  # the rail's own controls, and no policy
    ok(p.receipt)


def test_the_same_policy_twice_in_a_list_is_refused(seller):
    """One policy given twice would hold and count each payment twice: refused where it is given, and the client is
    left as it was, to attach with the policy once."""
    limits = policy(policy_id="once", budget={"USDC": "0.05"}, receipts=[])
    client = wallet_client()
    with pytest.raises(TypeError, match=f"^{re.escape('x402.attach(policy=…): the same policy twice')}$"):
        attach(SIGNER, client, policy=[limits, limits])
    with pytest.raises(TypeError, match=f"^{re.escape('setup(policy=…): the same policy twice')}$"):
        rails_with(policy=[limits, limits])
    p = pay(attach(SIGNER, client, policy=limits), seller.url, "k1")  # the refused attach attached nothing
    decided_by = [d["policyId"] for d in present(p.receipt).to_dict()["verdict"]["decisions"]]
    assert present(p.receipt).status == "settled" and decided_by == [None, "once"]
    assert limits.spent == {"USDC": "0.01"} and limits.held == {}  # held and counted once


def test_two_policies_with_one_id_may_both_be_given(seller):
    """The same policy twice means the same object: two policies that share an id are two policies, and both decide."""
    a = policy(policy_id="team", max_per_tx={"USDC": "0.05"})
    b = policy(policy_id="team", max_per_tx={"USDC": "0.02"})
    p = pay(session([a, b]), seller.url, "k1")
    decided_by = [d["policyId"] for d in present(p.receipt).to_dict()["verdict"]["decisions"]]
    assert present(p.receipt).status == "settled" and decided_by == [None, "team", "team"]


def test_no_call_takes_a_policy(seller):
    """pay(), apay(), quote() and aquote() take no policy: the one the rails were set up or attached with decides,
    so no call can leave it out or swap it. Catches a policy= that is accepted and ignored."""
    limits = policy(policy_id="research", max_per_tx={"USDC": "0.05"})
    s = session(limits)
    said = "unexpected keyword argument 'policy'"
    given: dict = {"policy": limits}  # what each call no longer takes
    with pytest.raises(TypeError, match=said):
        provo.pay(seller.url, rails=[s], idempotency_key="k1", prev_hash=None, **given)
    with pytest.raises(TypeError, match=said):
        provo.apay(seller.url, rails=[s], idempotency_key="k1", prev_hash=None, **given)  # pyright: ignore[reportUnusedCoroutine]
    with pytest.raises(TypeError, match=said):
        provo.quote(seller.url, rails=[s], **given)
    with pytest.raises(TypeError, match=said):
        provo.aquote(seller.url, rails=[s], **given)  # pyright: ignore[reportUnusedCoroutine]
    assert seller.paid == 0 and limits.spent == {} and limits.held == {}


def test_a_policy_is_no_block_to_open():
    """A policy is given, never opened: with limits: is a TypeError, so no payment can be made around one."""
    limits = policy(policy_id="research", max_per_tx={"USDC": "0.05"})
    assert not hasattr(limits, "__enter__") and not hasattr(limits, "__exit__")
    with pytest.raises(TypeError, match="context manager"), limits:  # pyright: ignore[reportGeneralTypeIssues]
        pass


def test_rails_say_the_policies_they_were_set_up_with():
    org = policy(policy_id="org", budget={"USDC": "1"}, receipts=[])
    task = policy(policy_id="task", max_per_tx={"USDC": "0.05"})
    assert rails_with(policy=task).policies == (task,)
    assert rails_with(policy=[task, org]).policies == (task, org)  # in the order they decide
    assert rails_with(policy=NO_POLICY).policies == ()


def test_a_payment_through_rails_is_decided_by_the_policy_they_were_set_up_with(seller):
    """pay() takes no policy: the one given to setup() decides, allows and counts what it pays, and refuses what is
    over its limit before anything is signed."""
    limits = policy(policy_id="research", max_per_tx={"USDC": "0.05"}, budget={"USDC": "1"}, receipts=[])
    rails = rails_with(policy=limits)
    p = provo.pay(seller.url, rails=rails, idempotency_key="k1", prev_hash=None)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and [x["policyId"] for x in r["verdict"]["decisions"]] == [
        None,
        "research",
    ]
    assert limits.spent == {"USDC": "0.01"} and limits.held == {} and seller.paid == 1
    seller.price = "200000"  # 0.20 USDC: over the policy's cap
    with pytest.raises(PolicyBlocked, match="per_tx_cap") as e:
        provo.pay(seller.url, rails=rails, idempotency_key="k2", prev_hash=p.receipt.receipt_hash)
    refused = present(present(e.value.payment).receipt)
    assert refused.status == "policy_blocked" and seller.paid == 1 and limits.spent == {"USDC": "0.01"}
    ok(p.receipt, refused)


def test_a_policy_decides_only_through_what_it_was_given_to(seller):
    """A policy is no setting of the process: a client attached with another, or with none, is never decided by it."""
    strict = policy(policy_id="strict", max_per_tx={"USDC": "0.001"})  # refuses the seller's 0.01
    refused = pay(session(strict), seller.url, "k1")
    free = pay(session(NO_POLICY), seller.url, "k2")
    assert present(refused.receipt).status == "policy_blocked" and present(free.receipt).status == "settled"
    assert [d["policyId"] for d in present(free.receipt).to_dict()["verdict"]["decisions"]] == [None]
    assert seller.paid == 1


def test_the_day_s_payments_all_count_toward_the_daily_cap(seller):
    """Each of today's payments counts toward max_per_day: the third is refused once the first two leave less than
    its amount."""
    limits = policy(policy_id="day", max_per_day={"USDC": "0.025"}, receipts=[])
    paid = [pay(session(limits), seller.url, k) for k in ("k1", "k2", "k3")]  # each through a client of its own
    assert [present(p.receipt).status for p in paid] == ["settled", "settled", "policy_blocked"]
    assert present(deciding(present(paid[2].receipt).to_dict()["verdict"]))["reasons"] == [
        "daily_cap",
        "remaining:0.005",
    ]
    assert limits.spent == {"USDC": "0.02"} and limits.left == {"USDC": "0.005"} and seller.paid == 2


def test_whom_it_pays_and_in_what(seller):
    listed = policy(policy_id="p", merchant_allowlist=["api.example.com"])
    elsewhere = pay(session(listed), seller.url, "k1")  # the stub seller answers at 127.0.0.1
    dollars = policy(policy_id="p", max_per_tx={"USD": "1"})
    other_money = pay(session(dollars), seller.url, "k2")  # USDC isn't USD: nothing is converted
    assert elsewhere.receipt is not None
    assert present(deciding(elsewhere.receipt.to_dict()["verdict"]))["reasons"] == ["merchant_not_in_allowlist"]
    assert other_money.receipt is not None
    assert present(deciding(other_money.receipt.to_dict()["verdict"]))["reasons"] == ["currency_mismatch"]
    assert seller.paid == 0


def test_limits_say_what_is_spent_and_left(seller):
    limits = policy(policy_id="trip", budget={"USDC": "0.05"}, max_per_day={"USDC": "0.03"}, receipts=[])
    assert limits.left == {"USDC": "0.03"}  # the least of the budget's and the day's
    pay(session(limits), seller.url, "k1")
    assert limits.spent == {"USDC": "0.01"} and limits.left == {"USDC": "0.02"}


def test_a_quote_is_decided_but_holds_and_signs_nothing(seller):
    limits = policy(policy_id="research", max_per_tx={"USDC": "0.05"})
    yes = quote(session(limits), seller.url)
    seller.price = "200000"
    no = quote(session(limits), seller.url)
    assert yes.allowed and [x["policyId"] for x in present(yes.verdict)["decisions"]] == [None, "research"]
    assert yes.verdict is not None
    assert yes.verdict["decisions"][-1]["decisionToken"] is None  # a quote pays nothing: no token
    assert not no.allowed and present(deciding(no.verdict))["reasons"] == ["per_tx_cap"]
    assert limits.held == {} and limits.spent == {} and seller.paid == 0


def test_an_engine_is_told_when_it_decides_a_quote(seller):
    """A quote asks each policy too, but signs, holds and pays nothing: an engine with side effects (an approval
    used once) must be able to tell it from the payment that follows."""
    engine = Engine("allow")
    limits = policy(policy_id="acme", decider=engine)
    quote(session(limits), seller.url)
    pay(session(limits), seller.url, "k1")
    assert [r.quote for r in engine.seen] == [True, False]


# ---- your own engine --------------------------------------------------------------------------------------


class Engine:
    """An engine of your own: answer is a Decision, a kind, or a function of the request."""

    def __init__(self, answer):
        self.answer, self.seen, self.recorded = answer, [], []

    def decide(self, request) -> Any:
        self.seen.append(request)
        if callable(self.answer):
            return self.answer(request)
        return (
            Decision(self.answer) if isinstance(self.answer, str) and self.answer in ("allow", "deny") else self.answer
        )

    def record(self, receipts):
        self.recorded.append(receipts)


def test_your_own_engine_decides(seller):
    engine = Engine(Decision("allow", policy_version="v7", policy_mode="enforce", decision_id="dec_service_1"))
    p = pay(session(policy(policy_id="acme/spend", decider=engine)), seller.url, "k1")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["verdict"]["decisions"][-1] == {
        "kind": "allow",
        "decisionId": "dec_service_1",  # the service's own
        "policyId": "acme/spend",
        "policyMode": "enforce",
        "policyVersion": "v7",
        "reasons": [],
        "decisionToken": None,  # a service issues its own; the library issues one only in local mode
    }
    (asked,) = engine.seen
    assert asked.intent == r["intent"] and asked.offer == r["offer"]  # what the receipt carries
    assert (asked.policy_id, asked.rail, asked.idempotency_key, asked.agent) == (
        "acme/spend",
        "x402",
        "k1",
        "research-agent",
    )
    assert asked.quote is False  # a payment
    assert engine.recorded[0][0]["receiptId"] == r["receiptId"]  # each block's receipts, after it ends
    ok(p.receipt)


def _boom(request):
    raise RuntimeError("the engine is down")


def paid_async(limits, url, key):
    return asyncio.run(pay_async(async_session(limits), url, key))


@pytest.mark.parametrize(
    "paid", [lambda limits, url, key: pay(session(limits), url, key), paid_async], ids=["sync", "async"]
)
@pytest.mark.parametrize(
    "answer, reason",
    [
        (Decision("deny", ("over_quota",)), "over_quota"),
        (_boom, "engine_error: RuntimeError"),  # failing closed
        ("yes", "engine_answer_invalid"),
        (Decision("deny", token=7), "engine_answer_invalid"),  # pyright: ignore[reportArgumentType]  (a token is a string)
        (Decision("allow", decision_id=""), "engine_answer_invalid"),  # an id, if given, isn't empty
        (Decision("allow", policy_id=" "), "engine_answer_invalid"),  # nor is the policy it names
        (Decision("allow", policy_mode="shadwo"), "engine_answer_invalid"),  # pyright: ignore[reportArgumentType]  (no such mode)
    ],
)
def test_an_engine_that_says_no_or_fails_refuses(seller, answer, reason, paid):
    """Catches an engine that crashes, or answers what isn't a Decision, letting the payment through, from a sync
    client or an async one."""
    p = paid(policy(policy_id="acme", decider=Engine(answer)), seller.url, "k1")
    assert type(p.error) is PolicyBlocked  # a policy's refusal: never read as the user's mandate's
    assert p.receipt is not None
    assert p.receipt.status == "policy_blocked" and seller.paid == 0
    assert present(deciding(p.receipt.to_dict()["verdict"]))["reasons"] == [reason]


def test_a_policy_service_s_own_token_is_kept(seller):
    """A policy service's allow carries its own decision token, which the receipt keeps as it is: the library issues
    one only in local mode."""
    service = Decision("allow", policy_mode="enforce", decision_id="dec_service_2", token="service.token.sig")
    p = pay(session(policy(policy_id="acme/spend", decider=Engine(service))), seller.url, "k1")
    assert p.receipt is not None
    mine = p.receipt.to_dict()["verdict"]["decisions"][-1]
    assert p.receipt.status == "settled"
    assert (mine["decisionId"], mine["decisionToken"]) == ("dec_service_2", "service.token.sig")


def test_a_decision_is_recorded_under_the_policy_its_engine_names(seller):
    """A policy service names its own policy (PRF §3.8): the decision, and the token the library issues for a local
    allow, carry that name in place of the one policy() was given, so verify matches them. A policy counts the
    receipts that name its own id, so this one is the service's to count. Catches an engine's policy recorded
    under the caller's name for it, which no verifier could match to the service's token."""
    engine = Engine(Decision("allow", policy_version=7, policy_id="acme/research"))
    limits = policy(policy_id="mine", decider=engine)
    p = pay(session(limits), seller.url, "k1")
    assert p.receipt is not None
    mine = p.receipt.to_dict()["verdict"]["decisions"][-1]
    assert (mine["policyId"], mine["policyMode"], mine["policyVersion"]) == ("acme/research", "local", 7)
    assert read(mine["decisionToken"])[1]["policyId"] == "acme/research"
    assert engine.seen[0].policy_id == "mine"  # what the engine was asked as
    assert limits.spent == {}  # not this policy's to count
    ok(p.receipt)


def test_an_engine_hears_only_of_blocks_that_made_receipts(seller):
    """record() gets each block's receipts after it ends: a block that paid nothing made none, and isn't reported."""
    engine = Engine("allow")
    s = session(policy(policy_id="acme", decider=engine))
    with payment(agent_name="a", idempotency_key="k1", prev_hash=None):
        pass  # nothing asked of the client attached with the engine's policy
    assert engine.recorded == [] and engine.seen == []
    p = pay(s, seller.url, "k2")
    assert [[r["receiptId"] for r in block] for block in engine.recorded] == [[present(p.receipt).receipt_id]]


def test_an_engine_whose_record_fails_doesn_t_undo_the_payment(seller):
    """The payment was made: its engine failing to record it is logged, not raised. Catches the caller getting an
    error in place of its receipt, and perhaps paying again."""

    class Forgetful(Engine):
        def record(self, receipts):
            raise RuntimeError("the engine's disk is full")

    limits = policy(policy_id="acme", decider=Forgetful("allow"))
    p = pay(session(limits), seller.url, "k1")
    assert present(p.receipt).status == "settled" and seller.paid == 1
    assert limits.spent == {"USDC": "0.01"} and limits.held == {}


@pytest.mark.parametrize(
    "rules, error, said",
    [
        (
            {"policy_id": "trip", "budget": {"USD": "1"}},
            ValueError,
            "max_per_day and budget count what this policy already spent: pass receipts=, your whole chain ([] for "
            "a new one)",
        ),
        (
            {"policy_id": "trip"},
            ValueError,
            "a policy with no rules allows everything: give max_per_tx, max_per_day, budget or merchant_allowlist "
            "(or decider=)",
        ),
        (
            {"max_per_tx": {"USD": "1"}},
            TypeError,
            "policy_id is required: the id written on each of this policy's decisions, yours to choose",
        ),
        ({"policy_id": " ", "max_per_tx": {"USD": "1"}}, ValueError, ID_RULE),
        ({"policy_id": "x" * 257, "max_per_tx": {"USD": "1"}}, ValueError, ID_RULE),
        (
            {"policy_id": "x", "decider": Engine("allow"), "budget": {"USD": "1"}},
            TypeError,
            "decider= decides on its own: give it the rules, not policy()",
        ),
        ({"policy_id": "x", "decider": object()}, TypeError, "a decider has decide(request) -> Decision"),
        (
            {"policy_id": "x", "max_per_tx": {"USD": "1"}, "instrument": "research-wallet"},
            TypeError,
            "policy(): instrument= doesn't apply with a policy of your own (no url=)",
        ),
    ],
    ids=[
        "no receipts",
        "no rules",
        "no id",
        "blank id",
        "id too long",
        "decider and rules",
        "not a decider",
        "engine settings without url",
    ],
)
def test_what_policy_won_t_make_says_what_to_give(rules, error, said):
    with pytest.raises(error, match=f"^{re.escape(said)}$"):
        policy(**rules)


def test_a_policy_id_may_be_256_characters():
    assert policy(policy_id="x" * 256, max_per_tx={"USD": "1"}).policy_id == "x" * 256


def test_an_engine_that_asks_waits_for_a_person(seller):
    limits = policy(policy_id="acme", decider=Engine(Decision("ask", ("over 0.005: approve it",))))
    p = pay(session(limits), seller.url, "k1")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert isinstance(p.error, ApprovalRequired) and seller.paid == 0
    assert str(p.error) == "policy acme: a person's approval is needed"  # which policy asks
    assert (r["outcome"]["status"], r["outcome"]["pendingReason"]) == ("pending", "human_approval")
    assert r["verdict"]["kind"] == "ask" and r["outcome"]["decisionId"] == present(deciding(r["verdict"]))["decisionId"]
    assert limits.spent == {} and limits.held == {}  # nothing was signed: nothing counts
    ok(p.receipt)


@pytest.mark.parametrize("last", [False, True], ids=["asks first", "asks last"])
def test_one_policy_of_two_that_asks_waits_for_a_person(seller, last):
    """The limits allow the payment and the approvals policy asks: nothing is paid until a person answers, and the
    limits hold nothing meanwhile. Catches an ask lost among other policies' allows, and an amount held for good."""
    limits = policy(policy_id="limits", budget={"USDC": "0.015"}, receipts=[])
    approvals = policy(policy_id="approvals", decider=Engine(Decision("ask", ("approve it",))))
    p = pay(session([limits, approvals] if last else [approvals, limits]), seller.url, "k1")
    r = present(p.receipt).to_dict()
    assert isinstance(p.error, ApprovalRequired) and seller.paid == 0
    assert (r["outcome"]["status"], r["outcome"]["pendingReason"]) == ("pending", "human_approval")
    assert present(deciding(r["verdict"]))["policyId"] == "approvals"
    assert limits.held == {} and limits.left == {"USDC": "0.015"} and approvals.held == {}


def test_a_later_policy_s_refusal_beats_an_ask(seller):
    """Catches the policies after an ask never being heard: a person would be asked to approve what is refused."""
    approvals = policy(policy_id="approvals", decider=Engine(Decision("ask", ("approve it",))))
    limits = policy(policy_id="limits", max_per_tx={"USDC": "0.005"})
    p = pay(session([approvals, limits]), seller.url, "k1")
    r = present(p.receipt).to_dict()
    assert type(p.error) is PolicyBlocked and seller.paid == 0
    assert r["outcome"]["status"] == "policy_blocked"
    assert present(deciding(r["verdict"]))["policyId"] == "limits"


def test_a_shadow_decision_is_kept_but_never_counts(seller):
    trial = policy(policy_id="trial", decider=Engine(Decision("deny", ("would_block",), policy_mode="shadow")))
    p = pay(session(trial), seller.url, "k1")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["verdict"]["kind"] == "allow" and seller.paid == 1
    assert (r["verdict"]["decisions"][-1]["kind"], r["verdict"]["decisions"][-1]["policyMode"]) == ("deny", "shadow")
    ok(p.receipt)


# ---- the seams: a wallet that signs through a vault, and what verify checks ---------------------------------


def test_what_was_decided_is_readable_where_the_wallet_signs(seller):
    seen = []

    class Watching(EthAccountSigner):  # a wallet that would send the payload to a vault, with what was decided
        def sign_typed_data(self, *args, **kwargs):
            seen.append(provo.decided())
            return super().sign_typed_data(*args, **kwargs)

    p = pay(session(policy(policy_id="research", max_per_tx={"USDC": "0.05"}), Watching), seller.url, "k1")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    (now,) = seen
    assert now.verdict["kind"] == "allow" and now.intent == r["intent"] and now.offer == r["offer"]
    assert now.verdict["decisions"][-1]["decisionToken"] == r["verdict"]["decisions"][-1]["decisionToken"]
    assert provo.decided() is None  # outside a block


def test_verify_catches_a_token_that_isn_t_its_receipt_s(seller):
    p = pay(session(policy(policy_id="research", max_per_tx={"USDC": "0.05"})), seller.url, "k1")
    body = {k: v for k, v in present(p.receipt).to_dict().items() if k not in ("receiptHash", "signature")}
    mine = body["verdict"]["decisions"][-1]
    elsewhere = {**body["offer"], "payTo": "0x000000000000000000000000000000000000dEaD"}  # decided for another payee
    mine["decisionToken"] = issue(
        SIGNER,
        decision_id=mine["decisionId"],
        policy_id="research",
        policy_version=1,
        intent=body["intent"],
        offer=elsewhere,
        now=time.time(),
    )
    forged = seal(body, None, SIGNER)  # hashed, linked and signed like a real one: only its token gives it away
    report = verify([forged], [SIGNER.public_key()])
    assert report.error is not None
    assert not report.ok and "intentHash" in report.error


# ---- one policy object, given to more than one client ------------------------------------------------------


def test_a_policy_given_to_two_clients_counts_what_both_pay(seller):
    """policy() makes an object: every client attached with it is decided, held and counted by that one object, so
    two clients can't each spend its budget."""
    limits = policy(policy_id="trip", budget={"USDC": "0.01"}, receipts=[])
    first = pay(session(limits), seller.url, "k1")
    assert first.receipt is not None
    second = pay(session(limits), seller.url, "k2", prev=first.receipt.receipt_hash)
    assert second.receipt is not None
    assert first.receipt.status == "settled" and second.receipt.status == "policy_blocked"
    assert "policy trip: budget" in str(second.error) and seller.paid == 1 and limits.spent == {"USDC": "0.01"}
    ok(first.receipt, second.receipt)


def test_a_client_s_policy_counts_each_payment_it_makes(seller):
    """One client, payment after payment: its policy decides, holds and counts every one."""
    limits = policy(policy_id="trip", budget={"USDC": "0.01"}, receipts=[])
    s = session(limits)
    first = pay(s, seller.url, "k1")
    assert first.receipt is not None
    second = pay(s, seller.url, "k2", prev=first.receipt.receipt_hash)
    assert second.receipt is not None
    assert first.receipt.status == "settled" and second.receipt.status == "policy_blocked"
    assert "policy trip: budget" in str(second.error) and seller.paid == 1 and limits.spent == {"USDC": "0.01"}
    ok(first.receipt, second.receipt)


def test_one_policy_decides_payments_made_in_two_threads_at_once(seller):
    """Each thread pays in its own context, through the one client; both payments are decided by the one policy, and
    a third finds its budget spent."""
    import contextvars
    import threading

    limits = policy(policy_id="pair", budget={"USDC": "0.02"}, receipts=[])
    s = session(limits)
    both = threading.Barrier(2, timeout=10)
    done = {}

    def one(key):
        both.wait()  # both threads are here now
        done[key] = pay(s, seller.url, key)

    threads = [threading.Thread(target=contextvars.copy_context().run, args=(one, k)) for k in ("k1", "k2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(p.receipt.status for p in done.values()) == ["settled", "settled"]
    assert limits.spent == {"USDC": "0.02"} and limits.held == {}
    after = pay(s, seller.url, "k3")  # here, in a third context: the same policy, its budget spent
    assert present(after.receipt).status == "policy_blocked" and seller.paid == 2
    assert present(deciding(present(after.receipt).to_dict()["verdict"]))["reasons"] == ["budget", "remaining:0"]
