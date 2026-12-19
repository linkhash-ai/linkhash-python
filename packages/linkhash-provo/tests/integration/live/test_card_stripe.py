"""Live: real Stripe Issuing in test mode. Provo sets an existing virtual card's limit for
each purchase (cards.use), Stripe's test helpers play the merchant (authorize, capture), and each ending becomes
the right receipt: captured at the block's end, authorized then captured and
resolved, declined over the card's limit, and never charged. All four are
linked into one chain, verified at the end. Test mode moves no money.

Needs a Stripe test-mode secret key with Issuing enabled (Dashboard, test
mode), and a funded test Issuing balance. Like the other live sets, it runs
only with PROVO_LIVE_TESTNET=1; the key is read from the file
$PROVO_STRIPE_TEST_KEY_FILE names (or $PROVO_STRIPE_TEST_KEY, the key itself):

    PROVO_LIVE_TESTNET=1 PROVO_STRIPE_TEST_KEY_FILE=... \\
    uv run --group rails pytest tests/integration/live/test_card_stripe.py -v -s

It uses what the account already has, never new cardholders or cards by default (a test account
limits both: Stripe pauses issuing after too many cards, and declines a brand-new cardholder's first
charges while it checks it). The cardholder: $PROVO_STRIPE_CARDHOLDER, else the one the example app
remembered next to the key file (<key file>.cardholders.json), else an active one in the account. The
card: $PROVO_STRIPE_CARD, else a virtual card that cardholder already has. With none, the test skips;
PROVO_STRIPE_CREATE=1 lets it make what's missing.

Issuing (cards.issue) is checked too, with a card of its own that it cancels: at most one card a run, and none
while the account has made 20 or more cards in the last 7 days, read from Stripe. Stripe's standard Issuing
program makes 25 cards a week, so the guard leaves 5 for the example app and hand testing.

Every amount is as small as Stripe takes (0.50 USD, its minimum charge): Stripe's standard Issuing program caps a card
at 500 USD a day, above any limit set on it, and this one card is shared by every run, and by the example app.
"""

import json
import os
import time
from pathlib import Path

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run against Stripe test mode", allow_module_level=True)
KEY = os.environ.get("PROVO_STRIPE_TEST_KEY", "").strip()
KEY_FILE = os.environ.get("PROVO_STRIPE_TEST_KEY_FILE")
if not KEY and KEY_FILE and Path(KEY_FILE).expanduser().is_file():
    KEY = Path(KEY_FILE).expanduser().read_text().strip()
if not KEY:
    pytest.skip("set PROVO_STRIPE_TEST_KEY_FILE to a file holding a Stripe test key", allow_module_level=True)
if not KEY.startswith(("sk_test_", "rk_test_")):
    pytest.exit("the Stripe key must be a test-mode key (sk_test_... or rk_test_...), never a live one", 3)

from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, Money, payment, verify  # noqa: E402
from linkhash.provo.rails.card.stripe import CardChecks, attach, money_back, resolve  # noqa: E402

SEED = os.urandom(32)
LIMIT = Money("1.00", "USD")  # the card's limit for each purchase


@pytest.fixture(scope="module")
def sc():
    return stripe.StripeClient(KEY)


CREATE = os.environ.get("PROVO_STRIPE_CREATE") == "1"


@pytest.fixture(scope="module")
def cardholder(sc):
    """One the account already has (see the module's docstring); a new one only with PROVO_STRIPE_CREATE=1."""
    if os.environ.get("PROVO_STRIPE_CARDHOLDER"):
        return os.environ["PROVO_STRIPE_CARDHOLDER"]
    memo = Path(KEY_FILE).expanduser().with_name(Path(KEY_FILE).name + ".cardholders.json") if KEY_FILE else None
    if memo is not None and memo.is_file():
        saved = [v for v in json.loads(memo.read_text()).values() if str(v).startswith("ich_")]
        if saved:
            return saved[0]
    found = sc.v1.issuing.cardholders.list(params={"status": "active", "limit": 100}).data
    if found:
        return next((h.id for h in found if (h.name or "").startswith("Provo")), found[0].id)
    if not CREATE:
        pytest.skip("no Issuing cardholder in the account: set PROVO_STRIPE_CARDHOLDER, or PROVO_STRIPE_CREATE=1")
    h = sc.v1.issuing.cardholders.create(
        params={
            "type": "individual",
            "name": "Provo Test Agent",
            "email": "provo-test@example.com",
            "phone_number": "+12025550123",  # fictional; Stripe wants one for 3-D Secure
            # test mode: the test cardholder accepts Stripe's card terms (the team agreed)
            "individual": {
                "first_name": "Provo",
                "last_name": "Agent",
                "card_issuing": {"user_terms_acceptance": {"date": int(time.time()), "ip": "127.0.0.1"}},
            },
            "billing": {
                "address": {
                    "line1": "1 Test St",
                    "city": "San Francisco",
                    "state": "CA",
                    "postal_code": "94111",
                    "country": "US",
                }
            },
        }
    )
    return h.id


@pytest.fixture(scope="module")
def card_id(sc, cardholder):
    """A virtual card the cardholder already has; a new one only with PROVO_STRIPE_CREATE=1."""
    if os.environ.get("PROVO_STRIPE_CARD"):
        return os.environ["PROVO_STRIPE_CARD"]
    found = sc.v1.issuing.cards.list(params={"cardholder": cardholder, "limit": 100}).data
    existing = next((c.id for c in found if c.type == "virtual" and c.status in ("active", "inactive")), None)
    if existing:
        return existing
    if not CREATE:
        pytest.skip("the cardholder has no card: set PROVO_STRIPE_CARD, or PROVO_STRIPE_CREATE=1")
    fa = financial_account(sc)
    return sc.v1.issuing.cards.create(
        params={
            "cardholder": cardholder,
            "currency": "usd",
            "type": "virtual",
            "status": "active",
            **({"financial_account_v2": fa} if fa else {}),
        },
        options={"idempotency_key": f"provo-live-card-{os.urandom(4).hex()}"},
    ).id


def financial_account(sc) -> str | None:
    """The account's open financial account, which its cards spend from (Stripe's rule for newer accounts: without
    it, Stripe refuses to create a card), or None for an account with an Issuing balance instead."""
    return next((f.id for f in sc.v2.money_management.financial_accounts.list().data if f.status == "open"), None)


WEEKLY_CARDS, KEPT_FREE = 25, 5  # Stripe's standard Issuing program: 25 new cards a week; 5 left for the app and you


def cards_made_this_week(sc) -> int:
    """How many cards the account made in the last 7 days, read from Stripe (canceled ones too: each was made)."""
    since, made, after = int(time.time()) - 7 * 24 * 3600, 0, None
    while True:
        page = sc.v1.issuing.cards.list(
            params={"created": {"gte": since}, "limit": 100, **({"starting_after": after} if after else {})}
        )
        made += len(page.data)
        if not page.has_more:
            return made
        after = page.data[-1].id


def merchant_charges(sc, card_id, minor, capture=True):
    """What the merchant does with the card: authorize, and maybe capture."""
    auth = sc.v1.test_helpers.issuing.authorizations.create(
        params={
            "card": card_id,
            "amount": minor,
            "merchant_data": {"name": "Example Air", "category": "airlines_air_carriers"},
        }
    )
    if capture and auth.approved:
        sc.v1.test_helpers.issuing.authorizations.capture(auth.id)
    return auth


def test_card_purchases_on_stripe_test_mode(sc, card_id, cardholder):
    signer = LocalSigner(SEED)
    # Provo sets the existing card's limit for each purchase (cards.use): it writes, so attach names the cardholder
    cards = attach(signer, sc, policy=NO_POLICY, issuing=True, cardholder=cardholder)
    chain, prev = [], None

    def block(key, charge, keep_open=False):
        nonlocal prev
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p:
            card = cards.use(card_id, LIMIT, merchant="Example Air", keep_open=keep_open)
            charge(card)
        assert p.receipt is not None
        chain.append(p.receipt.to_dict())
        prev = p.receipt.receipt_hash
        return p.receipt

    run = os.urandom(4).hex()
    captured = block(f"live-{run}-captured", lambda c: merchant_charges(sc, c.id, 100))
    assert captured is not None
    assert captured.status == "settled", captured.to_dict()["outcome"]
    assert captured.to_dict()["amountSettled"] == {"amount": "1", "currency": "USD"}

    held = {}
    pending = block(f"live-{run}-held", lambda c: held.update(auth=merchant_charges(sc, c.id, 50, capture=False)))
    assert pending is not None
    assert pending.status == "pending", pending.to_dict()["outcome"]
    sc.v1.test_helpers.issuing.authorizations.capture(held["auth"].id)
    done = resolve(pending, prev_hash=prev, signer=signer, stripe_client=sc)
    assert done is not None and done.status == "settled"
    chain.append(done.to_dict())
    prev = done.receipt_hash

    declined = block(f"live-{run}-over", lambda c: merchant_charges(sc, c.id, 150))  # over the card's 1.00
    assert declined is not None
    assert declined.to_dict()["outcome"]["error"]["code"] == "limit_exceeded", declined.to_dict()["outcome"]

    unused = block(f"live-{run}-unused", lambda c: None)
    assert unused is not None
    assert unused.status == "cancelled"

    report = verify(chain, [signer.public_key()], checks=[CardChecks()])
    assert report.ok and report.count == 5 and report.chains == 1, report
    for r in chain:
        print(r["outcome"]["status"], r["railReference"], r["railDetail"].get("cardId"))


def test_a_card_the_agent_issued_read_only(sc, card_id):
    """The default: the agent manages its own card (one, reused), Provo only reads it. Two purchases on
    it, the first refunded; one chain that verifies."""
    signer = LocalSigner(SEED)
    run = os.urandom(4).hex()
    controls = {"spending_limits": [{"amount": 100, "interval": "per_authorization"}]}  # the agent's own step
    card = sc.v1.issuing.cards.update(card_id, params={"status": "active", "spending_controls": controls})
    cards = attach(signer, sc, policy=NO_POLICY)  # Provo only reads
    chain, prev = [], None
    for n, minor in enumerate((60, 50)):
        with payment(agent_name="trip-agent", idempotency_key=f"live-ro-{run}-{n}", prev_hash=prev) as p:
            most = cards.paying_with(card.id, merchant="Example Air")
            merchant_charges(sc, card.id, minor)
        assert p.receipt is not None
        assert most == {"amount": "1", "currency": "USD"} and p.receipt.status == "settled", p.receipt.to_dict()
        chain.append(p.receipt.to_dict())
        prev = p.receipt.receipt_hash
    assert [r["amountSettled"]["amount"] for r in chain] == ["0.6", "0.5"]  # each block only its own charge
    capture = sc.v1.issuing.authorizations.retrieve(chain[0]["railReference"]).transactions[0]
    sc.v1.test_helpers.issuing.transactions.refund(capture.id, params={"refund_amount": 60})
    back = money_back(chain[0], receipts=chain, stripe_client=sc)  # read-only: no receipt
    assert [(m.kind, present(m.amount)["amount"], m.final) for m in back] == [("refund", "0.6", True)]
    # the card stays open: it's the account's shared test card (canceling it would mean issuing another)
    report = verify(chain, [signer.public_key()], checks=[CardChecks()])
    assert report.ok and report.count == 2, report


def test_live_issue_is_idempotent_and_pays(sc, cardholder):
    """A payment retried with its own key (one per payment, kept across its retries) gets the card the first attempt
    was issued (Stripe's idempotency key, and the card's metadata.provo_idempotency_key): the first attempt isn't
    charged (`cancelled`), the retry is, and settles; the card is then canceled, and the chain verifies (one key,
    settled once). It issues at most one card a run, and none while the account has made 20 cards in 7 days
    (Stripe's standard program makes 25 a week). Catches a retry issuing a second card, or an issued card that
    doesn't pay."""
    made = cards_made_this_week(sc)
    if made >= WEEKLY_CARDS - KEPT_FREE:
        pytest.skip(f"Stripe makes {WEEKLY_CARDS} cards a week: the account made {made} in the last 7 days")
    signer = LocalSigner(SEED)
    # issuing writes: attach names the cardholder, and the financial account its cards spend from
    cards = attach(
        signer, sc, policy=NO_POLICY, issuing=True, cardholder=cardholder, financial_account=financial_account(sc)
    )
    key, ids, chain, prev = f"live-issue-{os.urandom(4).hex()}", [], [], None
    try:
        for n in range(2):
            with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p:
                card = cards.issue(Money("1.00", "USD"), merchant="Example Air", reveal=False)
                ids.append(card.id)
                if n == 1:  # the retry: the merchant charges it
                    merchant_charges(sc, card.id, 50)
            assert p.receipt is not None
            chain.append(p.receipt.to_dict())
            prev = p.receipt.receipt_hash
    finally:
        for card_id in set(ids):  # the card this test made: never the shared one
            assert cards.cancel(card_id)
    assert ids[0] == ids[1], "Stripe issued a second card for a repeat"
    assert cards_made_this_week(sc) == made + 1
    assert chain[0]["outcome"]["status"] == "cancelled", chain[0]  # the first attempt: nobody charged it
    assert chain[1]["outcome"]["status"] == "settled" and chain[1]["amountSettled"]["amount"] == "0.5", chain[1]
    report = verify(chain, [signer.public_key()], checks=[CardChecks()])
    assert report.ok, report
