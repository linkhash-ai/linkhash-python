"""A policy's holds with payments running at once. To decide a payment, a policy takes its amount off what's left and
copies its counts, at once, under a lock it holds for nothing else; its rules or its engine decide from the copy,
outside the lock, and any answer but allow gives the amount back. A payment's end swaps its hold for what its receipt
counts. Offline, on x402 (a stub seller; the SDK signs locally)."""

import asyncio
import contextvars
import threading
from decimal import Decimal

import pytest
from support.values import present

from linkhash.provo import (
    NO_POLICY,
    ApprovalRequired,
    Decision,
    LocalSigner,
    PolicyBlocked,
    RecordSigner,
    payment,
    policy,
)
from linkhash.provo.spec.verdicts import deciding

SIGNER = LocalSigner(bytes(range(32)))
WAIT = 5  # seconds a payment waits for the other one before the test calls it stuck behind the lock


def session(*levels, signer: RecordSigner = SIGNER):
    """A sync x402 client, attached under levels (policies, outermost first: the innermost decides first), or under
    none: a throwaway payer signs locally, and the stub seller settles."""
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo.rails.x402 import attach

    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    return attach(signer, client, policy=list(reversed(levels)) or NO_POLICY)


def pay(url, key, *levels, signer: RecordSigner = SIGNER):
    """One payment in its own block, through a client attached under levels (policies, outermost first); a refusal is
    on the Payment."""
    s = session(*levels, signer=signer)
    try:
        with payment(agent_name="research-agent", idempotency_key=key, prev_hash=None) as p:
            s.get(url)
    except (PolicyBlocked, ApprovalRequired) as e:  # the error carries the block, once it's left it
        refused = present(e.payment)
        refused.error = e
        return refused
    return p


def elsewhere(url, key, done, *levels):
    """The same payment in a thread of its own, from an empty context (no block is open there), through a client of
    its own attached under the same levels; done[key] gets it."""

    def run():
        done[key] = pay(url, key, *levels)

    t = threading.Thread(target=contextvars.Context().run, args=(run,))
    t.start()
    return t


class Answers:
    """An engine that gives these answers in turn, and says when it has given one."""

    def __init__(self, *answers):
        self.answers, self.given = list(answers), threading.Event()

    def decide(self, request):
        answer = self.answers.pop(0)
        self.given.set()
        return answer


def test_a_payment_is_decided_while_another_s_engine_is_still_deciding(seller):
    """An engine decides outside its policy's lock, from a copy of the counts taken as its payment's amount was set
    aside: a second payment is decided meanwhile, and sees the first one's amount held. Under the old lock, the second
    waited for the first's engine to answer."""
    seen, done, others = {}, {}, []
    second = threading.Event()

    class Remote:  # an engine that takes a while to answer, as a remote one may
        def decide(self, request):
            seen[request.idempotency_key] = request.held
            if request.idempotency_key == "k1":
                others.append(elsewhere(seller.url, "k2", done, limits))
                seen["k2 decided meanwhile"] = second.wait(WAIT)
            else:
                second.set()
            return Decision("allow")

    limits = policy(policy_id="remote", decider=Remote())
    first = pay(seller.url, "k1", limits)
    others[0].join(WAIT)
    assert seen["k2 decided meanwhile"] is True
    assert seen["k1"] == {} and seen["k2"] == {"USDC": Decimal("0.01")}  # the first's amount, set aside
    assert first.receipt is not None
    assert first.receipt.status == done["k2"].receipt.status == "settled" and seller.paid == 2
    assert limits.spent == {"USDC": "0.02"} and limits.held == {}


@pytest.mark.parametrize(
    "answer, status",
    [
        (Decision("deny", ("over_quota",)), "policy_blocked"),
        (Decision("ask", ("approve it",)), "pending"),
        (Decision("deny", ("would_block",), policy_mode="shadow"), "settled"),  # recorded, never decides: it pays
        (Decision("allow", policy_mode="shadow"), "settled"),
    ],
    ids=["deny", "ask", "shadow deny", "shadow allow"],
)
def test_any_answer_but_allow_gives_the_amount_back(seller, answer, status):
    """The amount is set aside as the engine is asked, so the engine sees it held (reading what its policy counts from
    inside the decision, with no deadlock), and a refusal, an ask or a shadow answer gives it back: a hold left behind
    would shrink the policy for good. Before, nothing was set aside until the engine allowed."""
    seen = []

    class Reading:
        def decide(self, request):
            seen.append((limits.spent, limits.held, limits.left))
            return answer

    limits = policy(policy_id="reads", decider=Reading())
    p = pay(seller.url, "k1", limits)
    assert seen == [({}, {"USDC": "0.01"}, None)]
    assert p.receipt is not None
    assert p.receipt.status == status and limits.held == {}


@pytest.mark.parametrize(
    "mode, status, spent, left",
    [
        ("ok", "settled", {"USDC": "0.01"}, "0.04"),
        ("fail", "failed", {}, "0.05"),  # nothing moved: all of it comes back
        ("lost", "settlement_unknown", {"USDC": "0.01"}, "0.04"),  # it may have moved: counted at its most
    ],
)
def test_a_payment_s_end_swaps_its_hold_for_what_its_receipt_counts(seller, mode, status, spent, left):
    """Once its block ends, a payment holds nothing and what its receipt counts is spent: a failed payment gives all
    of its hold back, and one whose result is unknown keeps its most until something resolves it."""
    seller.mode = mode
    limits = policy(policy_id="ends", budget={"USDC": "0.05"}, receipts=[])
    p = pay(seller.url, "k1", limits)
    assert p.receipt is not None
    assert p.receipt.status == status
    assert (limits.spent, limits.held, limits.left) == (spent, {}, {"USDC": left})


def test_a_payment_that_ends_while_another_is_decided_is_counted_once(seller):
    """A decision's copy of the counts is taken whole, as its amount is set aside: a payment that ends while the engine
    decides is held in the copy, then counted once it ends, never missed and never counted twice. Under the old lock,
    its end waited for the decision."""
    seller.gate = threading.Barrier(2, timeout=WAIT)  # the first's paid request waits here, decided and held
    seen, done, firsts = {}, {}, []
    decided = threading.Event()

    class Watching:
        def decide(self, request):
            if request.idempotency_key == "k1":
                decided.set()
                return Decision("allow")
            seen["copy"] = (request.spent, request.held)
            seller.gate.wait()  # the first's request goes on now: it settles, and its block ends
            seller.gate = None
            firsts[0].join(WAIT)
            seen["k1 ended meanwhile"] = not firsts[0].is_alive()
            seen["held then"] = limits.held  # this payment's own amount, set aside: the ending kept it
            return Decision("allow")

    limits = policy(policy_id="ends", decider=Watching())
    firsts.append(elsewhere(seller.url, "k1", done, limits))
    assert decided.wait(WAIT)
    second = pay(seller.url, "k2", limits)
    firsts[0].join(WAIT)
    assert seen["k1 ended meanwhile"] is True
    assert seen["copy"] == ({}, {"USDC": Decimal("0.01")})  # the first, held then
    assert seen["held then"] == {"USDC": "0.01"}
    assert second.receipt is not None
    assert done["k1"].receipt.status == second.receipt.status == "settled" and seller.paid == 2
    assert limits.spent == {"USDC": "0.02"} and limits.held == {}


@pytest.mark.parametrize(
    "second, reasons, version",
    [
        (Decision("allow"), ["a payment with this idempotency key is already running"], 1),
        (Decision("deny", ("over_quota",)), ["over_quota"], None),  # the engine's own refusal says why
    ],
    ids=["allowed", "refused"],
)
def test_a_payment_whose_key_is_already_running_is_refused_and_takes_nothing(seller, second, reasons, version):
    """Two payments with one idempotency key at once: the second is refused before anything is signed (for its key,
    unless the engine refused it already, and then for the engine's reasons), and the first's hold stays whole, since
    a refusal gives back only what its own decision took."""
    seller.gate = threading.Barrier(2, timeout=WAIT)  # the first's paid request waits here
    engine, done = Answers(Decision("allow"), second), {}
    limits = policy(policy_id="once", decider=engine)
    first = elsewhere(seller.url, "k1", done, limits)
    assert engine.given.wait(WAIT)
    again = pay(seller.url, "k1", limits)
    held = limits.held  # while the first still runs
    seller.gate.wait()
    first.join(WAIT)
    assert again.receipt is not None
    refused = deciding(again.receipt.to_dict()["verdict"])
    assert isinstance(again.error, PolicyBlocked)
    assert refused is not None
    assert (refused["reasons"], refused["policyVersion"]) == (reasons, version)
    assert held == {"USDC": "0.01"}
    assert done["k1"].receipt.status == "settled" and seller.paid == 1
    assert limits.spent == {"USDC": "0.01"} and limits.held == {}


def test_a_shadow_answer_never_refuses_even_with_its_key_running(seller):
    """A shadow answer is recorded and never decides: the payment goes on even while one with its key runs, and
    nothing is set aside for it. Only an answer that's enforced refuses a running key."""
    seller.gate = threading.Barrier(2, timeout=WAIT)  # both paid requests meet here, then both go on
    engine, done = Answers(Decision("allow"), Decision("allow", policy_mode="shadow")), {}
    limits = policy(policy_id="trial", decider=engine)
    first = elsewhere(seller.url, "k1", done, limits)
    assert engine.given.wait(WAIT)
    again = pay(seller.url, "k1", limits)
    first.join(WAIT)
    assert again.receipt is not None
    assert again.error is None and done["k1"].receipt.status == again.receipt.status == "settled"
    assert seller.paid == 2 and limits.held == {}


def test_payments_running_at_once_count_toward_the_daily_cap(seller):
    """A payment still running counts toward max_per_day as it does toward the budget: a second payment is refused
    while the first holds the day's last room, and left says there is none. Catches either one forgetting what runs."""
    seller.gate = threading.Barrier(2, timeout=WAIT)  # the first's paid request waits here, decided and held
    signal, done = Answers(Decision("allow")), {}
    daily = policy(policy_id="daily", max_per_day={"USDC": "0.01"}, receipts=[])
    first = elsewhere(seller.url, "k1", done, policy(policy_id="signal", decider=signal), daily)  # daily decides first
    assert signal.given.wait(WAIT)  # so daily holds the first's amount by now
    second = pay(seller.url, "k2", daily)
    while_running = (daily.spent, daily.held, daily.left)
    seller.gate.wait()
    first.join(WAIT)
    assert second.receipt is not None
    assert present(deciding(second.receipt.to_dict()["verdict"]))["reasons"] == ["daily_cap", "remaining:0"]
    assert while_running == ({}, {"USDC": "0.01"}, {"USDC": "0"})
    assert done["k1"].receipt.status == "settled" and seller.paid == 1
    assert (daily.spent, daily.held, daily.left) == ({"USDC": "0.01"}, {}, {"USDC": "0"})


class FailsOnce:
    """The agent's key, failing its first signature (the decision token's), as a remote signer may while it's down."""

    kind = SIGNER.kind
    fingerprint = SIGNER.fingerprint

    def __init__(self):
        self.failed = False

    def public_key(self):
        return SIGNER.public_key()

    def sign(self, message):
        if not self.failed:
            self.failed = True
            raise RuntimeError("the signer is down")
        return SIGNER.sign(message)


def test_a_decision_token_that_can_t_be_issued_refuses_and_gives_the_amount_back(seller):
    """An allow whose decision token the agent's key can't sign is refused before anything is signed, saying why,
    and its amount goes back: the receipt, signed once the key is back, names that refusal."""
    limits = policy(policy_id="signed", budget={"USDC": "0.05"}, receipts=[])
    p = pay(seller.url, "k1", limits, signer=FailsOnce())
    assert p.receipt is not None
    r = p.receipt.to_dict()
    refused = deciding(r["verdict"])
    assert isinstance(p.error, PolicyBlocked) and seller.paid == 0
    assert refused is not None
    assert (refused["kind"], refused["reasons"]) == ("deny", ["decision_token_failed: RuntimeError"])
    assert (refused["policyId"], refused["policyVersion"], refused["decisionToken"]) == ("signed", 1, None)
    assert r["outcome"]["decisionId"] == refused["decisionId"]
    assert (limits.held, limits.left) == ({}, {"USDC": "0.05"})


def test_a_refusal_for_its_token_keeps_the_engine_s_own_decision_id(seller):
    """A local engine that names its decision keeps that name on the refusal, when the token can't be issued."""
    limits = policy(policy_id="signed", decider=Answers(Decision("allow", decision_id="dec_local_1")))
    p = pay(seller.url, "k1", limits, signer=FailsOnce())
    assert p.receipt is not None
    refused = deciding(p.receipt.to_dict()["verdict"])
    assert refused is not None
    assert (refused["decisionId"], refused["reasons"]) == ("dec_local_1", ["decision_token_failed: RuntimeError"])
    assert limits.held == {}


class Stopped(BaseException):
    """What stops a decision midway, as Ctrl-C (KeyboardInterrupt) or a stopping process (SystemExit) does."""


def test_a_decision_stopped_midway_leaves_nothing_held(seller):
    """A payment whose engine is stopped while it decides gives back what each policy set aside for it, the stopped
    one's own and the one that allowed it first: a hold left behind would shrink a policy for good and refuse that
    idempotency key from then on. Catches the policy that had allowed it keeping its hold."""

    class Stops:
        def decide(self, request):
            raise Stopped

    budget = policy(policy_id="budget", budget={"USDC": "0.05"}, receipts=[])
    stops = policy(policy_id="stops", decider=Stops())
    s = session(stops, budget)  # budget decides first: it allows, then stops is stopped
    with pytest.raises(Stopped), payment(agent_name="research-agent", idempotency_key="k1", prev_hash=None):
        s.get(seller.url)
    assert (budget.held, stops.held, seller.paid) == ({}, {}, 0)
    again = pay(seller.url, "k1", budget)  # the same key pays again
    assert again.receipt is not None
    assert again.receipt.status == "settled" and budget.left == {"USDC": "0.04"}


def test_a_payment_canceled_while_its_engine_decides_leaves_nothing_held(seller):
    """The same on an event loop: the task is canceled while its engine is awaited, and both the policy that had
    allowed the payment and the one deciding give the amount back. Catches either keeping its hold."""
    from eth_account import Account
    from x402 import x402Client
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo.rails.x402 import attach

    async def canceled():
        asked, held = asyncio.Event(), []

        class Waits:
            def decide(self, request):
                raise AssertionError("an event loop awaits adecide()")

            async def adecide(self, request):
                held.append((budget.held, waits.held))
                asked.set()
                await asyncio.Event().wait()  # never answers

        budget = policy(policy_id="budget", budget={"USDC": "0.05"}, receipts=[])
        waits = policy(policy_id="waits", decider=Waits())
        client = x402Client()
        register_exact_evm_client(client, EthAccountSigner(Account.create()))
        http = attach(SIGNER, client, policy=[budget, waits])

        async def paying():
            with payment(agent_name="research-agent", idempotency_key="k1", prev_hash=None):
                await http.get(seller.url)

        task = asyncio.create_task(paying())
        await asyncio.wait_for(asked.wait(), WAIT)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return held, budget, waits

    held, budget, waits = asyncio.run(canceled())
    assert held == [({"USDC": "0.01"}, {"USDC": "0.01"})]  # while it was deciding
    assert (budget.held, waits.held, seller.paid) == ({}, {}, 0)
