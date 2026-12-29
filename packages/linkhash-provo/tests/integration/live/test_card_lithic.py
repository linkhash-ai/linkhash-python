"""Live: Lithic's sandbox. Its simulations play the merchant (authorize, clear, void, refund), and each
ending becomes the right receipt: cleared for less than authorized, declined over the card's limit,
authorized then cleared and resolved, voided and resolved, never charged, and a refund looked up and matched to its
purchase. All are linked into one chain, verified at the end. The sandbox moves no money.

Runs only with PROVO_LIVE_TESTNET=1, with the sandbox API key in the file $PROVO_LITHIC_SANDBOX_KEY_FILE
names; the client always talks to the sandbox (environment="sandbox"):

    PROVO_LIVE_TESTNET=1 PROVO_LITHIC_SANDBOX_KEY_FILE=... \
        uv run --group rails pytest tests/integration/live/test_card_lithic.py -v -s

It reuses an open card the account already has (memo "provo-test", or $PROVO_LITHIC_CARD) for the purchases;
PROVO_LITHIC_CREATE=1 lets it make that card when there's none. It also checks that cards.issue() is idempotent,
every run, with a card of its own that it closes, and that Lithic's documented merchant lock (a conditional rule
declining every merchant but one) counts as a lock once promoted, with two cards and a rule of its own that it
removes, and that a card list moves on when Lithic declines the locked card at another merchant: Lithic's sandbox
caps no number of cards (Stripe's program makes 25 a week, so its issuing test counts the week's cards first).
"""

import os
import time
from pathlib import Path

import pytest

lithic = pytest.importorskip("lithic", reason="install with: uv run --group rails ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run against Lithic's sandbox", allow_module_level=True)
KEY_FILE = os.environ.get("PROVO_LITHIC_SANDBOX_KEY_FILE") or ""
if not (KEY_FILE and Path(KEY_FILE).expanduser().is_file()):
    pytest.skip("set PROVO_LITHIC_SANDBOX_KEY_FILE to a file holding a Lithic sandbox key", allow_module_level=True)

from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, Money, payment, verify  # noqa: E402
from linkhash.provo.rails.card import CardChecks, most_locked  # noqa: E402
from linkhash.provo.rails.card.lithic import attach, money_back, resolve  # noqa: E402

SIGNER = LocalSigner(os.urandom(32))
CREATE = os.environ.get("PROVO_LITHIC_CREATE") == "1"
CHAIN: list[dict] = []
MERCHANT = "Provo Live Air"


@pytest.fixture(scope="module")
def lc():
    return lithic.Lithic(api_key=Path(KEY_FILE).expanduser().read_text().strip(), environment="sandbox")


@pytest.fixture(scope="module")
def card(lc):
    """An open card to reuse; one is made only with PROVO_LITHIC_CREATE=1."""
    if os.environ.get("PROVO_LITHIC_CARD"):
        found = lc.cards.retrieve(os.environ["PROVO_LITHIC_CARD"])
    else:
        # every page: each run closes cards of its own, so the one to reuse is soon past the first
        found = next((c for c in lc.cards.list(state="OPEN", page_size=100) if c.memo == "provo-test"), None)
    if found is None:
        if not CREATE:
            pytest.skip("no open card with memo provo-test: set PROVO_LITHIC_CARD, or PROVO_LITHIC_CREATE=1")
        found = lc.cards.create(type="VIRTUAL", memo="provo-test", spend_limit=2000, spend_limit_duration="TRANSACTION")
    if found.spend_limit != 2000 or found.spend_limit_duration != "TRANSACTION":  # the test's limit: 20.00 a purchase
        found = lc.cards.update(found.token, spend_limit=2000, spend_limit_duration="TRANSACTION")
    return lc.cards.retrieve(found.token)  # with its number, for the simulations


def _buy(lc, card, does, key):
    cards = attach(SIGNER, lc, policy=NO_POLICY)
    with payment(
        agent_name="live-lithic",
        idempotency_key=f"{key}-{os.urandom(3).hex()}",
        prev_hash=CHAIN[-1]["receiptHash"] if CHAIN else None,
    ) as p:
        cards.paying_with(card.token, merchant=MERCHANT)
        does()
    assert p.receipt is not None
    CHAIN.append(p.receipt.to_dict())
    return CHAIN[-1]


def _auth(lc, card, amount):
    return lc.transactions.simulate_authorization(amount=amount, descriptor=MERCHANT, pan=card.pan, mcc="3000")


def _until(fn, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = fn()
        if got is not None:
            return got
        time.sleep(2)
    raise AssertionError("Lithic never told")


def _clear(lc, token, amount=None):
    """The merchant clears, and waits until Lithic shows it (a moment later), as a card network's clearing
    is done before the merchant's checkout ends; a clearing still in flight is covered by resolve, below. Lithic's
    sandbox can answer 404 for an authorization made a moment before: it's asked again."""

    def cleared():
        try:
            lc.transactions.simulate_clearing(token=token, **({"amount": amount} if amount is not None else {}))
        except lithic.NotFoundError:  # not listed yet
            return None
        return True

    _until(cleared, seconds=20)
    _until(lambda: True if lc.transactions.retrieve(token).status == "SETTLED" else None)


def test_live_cleared_for_less_than_authorized(lc, card):
    r = _buy(lc, card, lambda: _clear(lc, _auth(lc, card, 1000).token, 800), "clear")
    assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "8", "currency": "USD"}
    assert r["intent"]["maxMoney"] == {"amount": "20", "currency": "USD"} and r["railDetail"]["issuer"] == "lithic"


def test_live_declined_over_the_cards_limit(lc, card):
    r = _buy(lc, card, lambda: _auth(lc, card, 5000), "decline")
    assert r["outcome"]["status"] == "failed" and r["outcome"]["error"]["code"] == "limit_exceeded"
    assert r["railDetail"]["declineReason"] == "USER_TRANSACTION_LIMIT"


def test_live_authorized_then_cleared_is_resolved(lc, card):
    r = _buy(lc, card, lambda: _auth(lc, card, 500), "later")
    assert r["outcome"]["status"] == "pending"
    lc.transactions.simulate_clearing(token=r["railDetail"]["authorizationId"])
    d = _until(lambda: resolve(r, prev_hash=CHAIN[-1]["receiptHash"], signer=SIGNER, lithic_client=lc)).to_dict()
    CHAIN.append(d)
    assert d["outcome"]["status"] == "settled" and d["railDetail"]["resolvesReceiptId"] == r["receiptId"]


def test_live_voided_is_resolved_as_failed(lc, card):
    r = _buy(lc, card, lambda: _auth(lc, card, 300), "void")
    lc.transactions.simulate_void(token=r["railDetail"]["authorizationId"], type="AUTHORIZATION_REVERSAL")
    # the sandbox shows a void late (20 seconds to a few minutes)
    resolved = _until(lambda: resolve(r, prev_hash=CHAIN[-1]["receiptHash"], signer=SIGNER, lithic_client=lc), 240)
    d = resolved.to_dict()
    CHAIN.append(d)
    assert d["outcome"]["status"] == "failed" and d["outcome"]["stage"] == "settle"


def test_live_never_charged(lc, card):
    assert _buy(lc, card, lambda: None, "none")["outcome"]["status"] == "cancelled"


def test_live_a_refund_is_matched_to_its_purchase(lc, card):
    # the newest purchase at this merchant: a refund after a later purchase there would count for that one
    bought = [r for r in CHAIN if r["outcome"]["status"] == "settled"][-1]
    lc.transactions.simulate_return(amount=300, descriptor=MERCHANT, pan=card.pan)
    found = _until(
        lambda: [m for m in money_back(bought, receipts=CHAIN, lithic_client=lc) if m.kind == "refund"] or None
    )
    assert [(present(m.amount)["amount"], m.final) for m in found] == [("3", True)]  # read-only: the chain is unchanged


def test_live_issue_is_idempotent(lc):
    """cards.issue twice with one idempotency key gets one card (Lithic's Idempotency-Key header, which its SDK
    doesn't list), which it then closes. Catches Lithic issuing a second card for a repeat."""
    cards, tokens = attach(SIGNER, lc, policy=NO_POLICY, issuing=True), []
    key = f"live-issue-{os.urandom(3).hex()}"
    for _ in range(2):
        with payment(agent_name="live-lithic", idempotency_key=key, prev_hash=CHAIN[-1]["receiptHash"]) as p:
            tokens.append(cards.issue(Money("5.00", "USD"), merchant=MERCHANT).id)
        assert p.receipt is not None
        CHAIN.append(p.receipt.to_dict())
    assert tokens[0] == tokens[1], "Lithic didn't honor the Idempotency-Key: two cards"
    assert cards.cancel(tokens[0])


def test_live_a_merchant_lock_counts_once_promoted_and_declines_elsewhere(lc):
    """Lithic's documented merchant lock, a conditional rule declining every merchant but one (by its ID), on two
    cards of its own (closed after, with the rule deleted). Lithic's rule: a rule is a draft, which locks nothing,
    until it's promoted. As a draft, the cards rank as equals (the first given goes first); promoted, the locked one
    goes first. Charged at a merchant the rule doesn't name, Lithic declines the locked card as AUTH_RULE, with
    nothing moved: a merchant rule's decline (counterparty_rejected), and the list's next card pays. Catches Lithic's
    rules misread on its real API (their shape, a draft read as in force, the card's rules not found, the rule that
    declined not read), or a real decline that ends a list of cards while another may pay."""
    cards = attach(SIGNER, lc, policy=NO_POLICY)
    made = [
        lc.cards.create(type="VIRTUAL", memo="provo-live-lock", spend_limit=500, spend_limit_duration="TRANSACTION")
        for _ in range(2)
    ]
    first, locked = (c.token for c in made)
    rule = None
    try:
        rule = lc.auth_rules.v2.create(
            type="CONDITIONAL_ACTION",
            event_stream="AUTHORIZATION",
            name="provo live test: this merchant only",
            entities={"include": [{"type": "CARD", "token": locked}]},
            parameters={
                "action": "DECLINE",
                "conditions": [{"attribute": "MERCHANT_ID", "operation": "IS_NOT_ONE_OF", "value": ["PROVOLIVEAIR01"]}],
            },
        )
        assert most_locked([(cards, first), (cards, locked)]) == (cards, first)  # a draft locks nothing
        lc.auth_rules.v2.promote(rule.token)
        assert most_locked([(cards, first), (cards, locked)]) == (cards, locked)  # promoted, it does
        handed = []

        def charge(token):  # 2.00 at a merchant the rule doesn't name
            handed.append(token)
            pan = lc.cards.retrieve(token).pan
            lc.transactions.simulate_authorization(
                amount=200,
                descriptor="Provo Live Elsewhere",
                pan=pan,
                mcc="3000",
                merchant_acceptor_id="PROVOELSEWHR01",
            )

        p = provo.pay(
            "https://elsewhere.example/checkout",
            rails=[cards],
            options=provo.card([first, locked], charge=charge),
            agent_name="live-lithic",
            idempotency_key=f"lock-{os.urandom(3).hex()}",
            prev_hash=None,
        )
        declined, paid = (r.to_dict() for r in p.receipts)
        assert handed == [locked, first]  # the locked card first, declined elsewhere; then the other paid
        assert (declined["railDetail"]["declineReason"], declined["outcome"]["error"]["code"]) == (
            "AUTH_RULE",
            "counterparty_rejected",
        )
        assert paid["outcome"]["status"] == "pending" and paid["prevReceiptHash"] == declined["receiptHash"]
    finally:
        if rule is not None:
            lc.auth_rules.v2.delete(rule.token)
        for token in (first, locked):
            lc.cards.update(token, state="CLOSED")


def test_live_the_whole_chain_verifies():
    report = verify(CHAIN, [SIGNER.public_key()], checks=[CardChecks()])
    assert report.ok and report.chains == 1, report
    print(f"\n  Lithic: {len(CHAIN)} receipts verify: {report.statuses}")
