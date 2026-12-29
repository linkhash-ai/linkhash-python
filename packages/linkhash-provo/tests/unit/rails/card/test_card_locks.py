"""Cards by their locks: of several cards that may pay (provo.card([...])), the most locked one that's active pays,
by what its issuer says it's locked to: a merchant first, then single use, then a spending limit, then the sooner
expiry, then merchant categories or countries; the order given breaks a tie. A card that isn't locked to a merchant
is still handed over, with a warning in the log, as are a card's own details sent to a merchant's provider. Offline,
against in-memory issuers."""

import logging

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.lithic_sandbox import FakeLithic  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, Money, QuoteStatus, policy  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402
from linkhash.provo.rails.card import lithic as card_lithic  # noqa: E402
from linkhash.provo.rails.card import most_locked  # noqa: E402
from linkhash.provo.rails.card import stripe as card_stripe  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
URL = "https://air.example/checkout"


def block(key):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


@pytest.fixture
def lithic():
    return FakeLithic()


def paid_with(lithic, cards, given, key="k"):
    """The card the merchant was handed, of the cards given (provo.card([...])), and the payment's status."""
    handed = []

    def charge(token):
        handed.append(token)
        pan = lithic.cards.retrieve(token).pan
        lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=pan, mcc="3000")

    p = provo.pay(URL, rails=[cards], options=provo.card([c.token for c in given], charge=charge), **block(key))
    assert p.receipt is not None
    assert p.receipt.status == "pending"  # authorized, not cleared: the card the merchant was handed charged
    return handed[0]


def test_of_several_cards_the_most_locked_pays_by_its_locks_in_their_order(lithic):
    """Catches a card chosen by anything but its locks, in their order of importance (merchant, single use, the
    lowest limit, expiry, categories or countries), or a tie not left to the order given."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    plain = lambda **kw: lithic.own_card(limit_minor=2000, **kw)  # noqa: E731
    single, locked = plain(kind="SINGLE_USE"), plain(kind="MERCHANT_LOCKED")
    assert paid_with(lithic, cards, [single, locked], "k1") == locked.token  # a merchant before single use
    ruled = plain()
    lithic.rule(ruled)  # a MERCHANT_LOCK rule on it, promoted: what Lithic writes on a MERCHANT_LOCKED card
    assert paid_with(lithic, cards, [single, ruled], "k2") == ruled.token  # locked by a rule counts as much
    limited, unlimited = plain(), lithic.own_card(limit_minor=None)
    assert paid_with(lithic, cards, [limited, single], "k3") == single.token  # single use before a limit alone
    assert paid_with(lithic, cards, [unlimited, limited], "k4") == limited.token  # a limit before none
    later, sooner = plain(expires=(2032, 1)), plain(expires=(2031, 12))
    assert paid_with(lithic, cards, [later, sooner], "k5") == sooner.token  # the sooner expiry
    narrowed = plain(expires=(2032, 1))
    lithic.rule(narrowed, "CONDITIONAL_ACTION")  # declines all but airlines' merchant category
    assert paid_with(lithic, cards, [later, narrowed], "k6") == narrowed.token  # narrowed before not
    one, other = plain(), plain()
    assert paid_with(lithic, cards, [one, other], "k7") == one.token  # equals: the first given
    assert paid_with(lithic, cards, [other, one], "k8") == other.token


def test_the_lowest_limit_goes_first_and_one_below_the_price_is_declined_then_the_next_pays(lithic, caplog):
    """The cards are the caller's: after a merchant lock and single use, the lowest limit goes first, without the
    price asked (a card can't ask it). One whose limit is below the price is declined, on a receipt of its own
    (failed, limit_exceeded), and the log names the next card, which pays: two receipts under the one key, linked.
    Catches a higher limit chosen over a lower one, no limit before one, or a decline that ends the payment while
    another card may pay."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    low, high, unlimited = (lithic.own_card(limit_minor=m) for m in (1500, 5000, None))
    assert paid_with(lithic, cards, [unlimited, high, low], "k1") == low.token
    assert paid_with(lithic, cards, [unlimited, high], "k2") == high.token  # no limit goes last
    below, handed = lithic.own_card(limit_minor=500), []

    def charge(token):  # the merchant asks 10.00 USD
        handed.append(token)
        pan = lithic.cards.retrieve(token).pan
        lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=pan, mcc="3000")

    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        p = provo.pay(URL, rails=[cards], options=provo.card([high.token, below.token], charge=charge), **block("k3"))
    declined, paid = (r.to_dict() for r in p.receipts)
    assert handed == [below.token, high.token]
    assert declined["outcome"]["status"] == "failed" and declined["outcome"]["error"]["code"] == "limit_exceeded"
    assert paid["outcome"]["status"] == "pending" and present(p.receipt).to_dict() == paid
    assert paid["prevReceiptHash"] == declined["receiptHash"]  # one chain
    assert declined["idempotencyKey"] == paid["idempotencyKey"] == "k3"
    assert f"trying card {high.token}" in caplog.text


def test_a_card_locked_to_another_merchant_is_declined_and_the_next_card_pays(lithic):
    """A MERCHANT_LOCKED card counts as locked, so it goes first; one Lithic already locked to another merchant is
    declined with nothing moved (failed, counterparty_rejected: Lithic's MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE),
    and the next card in the list pays. Catches a lock decline that ends the payment while another card may pay."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    locked, other = lithic.own_card(limit_minor=2000, kind="MERCHANT_LOCKED"), lithic.own_card(limit_minor=2000)
    handed = []

    def charge(token):  # Lithic declines the locked card: the merchant that charged it first was another
        handed.append(token)
        lithic.declines = ("DECLINED", ["MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE"]) if token == locked.token else None
        pan = lithic.cards.retrieve(token).pan
        lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=pan, mcc="3000")

    p = provo.pay(URL, rails=[cards], options=provo.card([other.token, locked.token], charge=charge), **block("k1"))
    declined, paid = (r.to_dict() for r in p.receipts)
    assert handed == [locked.token, other.token]
    assert declined["outcome"]["status"] == "failed"
    assert declined["outcome"]["error"]["code"] == "counterparty_rejected"
    assert paid["outcome"]["status"] == "pending"


def declining(*conditions):
    """A conditional auth rule's parameters: decline an authorization that matches every condition."""
    return {
        "action": "DECLINE",
        "conditions": [dict(zip(("attribute", "operation", "value"), c, strict=True)) for c in conditions],
    }


@pytest.mark.parametrize(
    "conditions, locks",
    [
        # Lithic's documented lock: decline every merchant but those named, by their ID or their descriptor
        ([("MERCHANT_ID", "IS_NOT_ONE_OF", ["ACQ-1"])], True),
        ([("DESCRIPTOR", "IS_NOT_ONE_OF", ["Example Air"])], True),
        # a rule declines only what matches all its conditions: with another, other merchants pass under it
        ([("MERCHANT_ID", "IS_NOT_ONE_OF", ["ACQ-1"]), ("TRANSACTION_AMOUNT", "IS_GREATER_THAN", 5000)], False),
        ([("MERCHANT_ID", "IS_ONE_OF", ["ACQ-9"])], False),  # it blocks a merchant: every other one pays
        ([("MERCHANT_ID", "IS_NOT_ONE_OF", [])], False),  # it names no merchant to pay
    ],
)
def test_a_rule_declining_every_merchant_but_some_locks_the_card(lithic, caplog, conditions, locks):
    """A card under Lithic's documented lock goes before a lower limit, with no warning; a rule that lets another
    merchant through doesn't lock it. Catches the documented lock read as narrowing the card only (after its
    limit, and with the warning), or a rule that lets other merchants through read as a lock."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    low, ruled = lithic.own_card(limit_minor=1500), lithic.own_card(limit_minor=2000)
    lithic.rule(ruled, "CONDITIONAL_ACTION", parameters=declining(*conditions))
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        handed = paid_with(lithic, cards, [low, ruled])  # charged at Example Air (ACQ-1)
    assert handed == (ruled.token if locks else low.token)
    warned = [r.getMessage() for r in caplog.records if "isn't locked to a merchant" in r.getMessage()]
    assert bool(warned) != locks


def test_a_card_its_rule_keeps_to_another_merchant_is_declined_and_the_next_card_pays(lithic):
    """Lithic declines a card under its documented lock at a merchant the rule doesn't name, as AUTH_RULE: a merchant
    rule's decline (failed, counterparty_rejected), with nothing moved, and the list's next card pays. Catches it told
    as an amount cap, or a decline that ends the list while another card may pay."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    locked, other = lithic.own_card(limit_minor=2000), lithic.own_card(limit_minor=2000)
    lithic.rule(locked, "CONDITIONAL_ACTION", parameters=declining(("MERCHANT_ID", "IS_NOT_ONE_OF", ["HOTEL-4417"])))
    handed = []

    def charge(token):  # an airline, not the hotel the rule names
        handed.append(token)
        pan = lithic.cards.retrieve(token).pan
        lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=pan, mcc="3000")

    p = provo.pay(URL, rails=[cards], options=provo.card([other.token, locked.token], charge=charge), **block("k1"))
    declined, paid = (r.to_dict() for r in p.receipts)
    assert handed == [locked.token, other.token]
    assert (declined["railDetail"]["declineReason"], declined["outcome"]["error"]["code"]) == (
        "AUTH_RULE",
        "counterparty_rejected",
    )
    assert paid["outcome"]["status"] == "pending" and paid["prevReceiptHash"] == declined["receiptHash"]


def test_a_card_your_policy_refuses_is_its_receipt_and_the_next_card_is_tried(lithic):
    """Your policy decides each card's attempt as it's made, by the most that card can cost (its limit): the locked
    card, over the policy's most per payment, is refused (policy_blocked) and never handed over; the next, within
    it, pays. Catches a refusal that ends a list of cards while another may pay."""
    limits = policy(policy_id="agent", max_per_tx={"USD": "30"})
    cards = card_lithic.attach(SIGNER, lithic, policy=limits)
    locked, small = lithic.own_card(limit_minor=10000), lithic.own_card(limit_minor=2000)
    lithic.rule(locked)  # locked to Example Air: it goes first
    handed = []

    def charge(token):
        handed.append(token)
        pan = lithic.cards.retrieve(token).pan
        lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=pan, mcc="3000")

    p = provo.pay(URL, rails=[cards], options=provo.card([small.token, locked.token], charge=charge), **block("k1"))
    refused, paid = (r.to_dict() for r in p.receipts)
    assert handed == [small.token]  # the locked card was refused before it was handed over
    assert refused["outcome"]["status"] == "policy_blocked" and paid["outcome"]["status"] == "pending"


def test_paying_a_card_quote_tries_each_card_of_its_list_in_turn(lithic):
    """A card can't ask the price, so its quote is unsupported but payable, and pay(q) tries the list's cards as
    pay(to) does: the one below the price is declined, then the next pays. Catches pay(q) paying only the first."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    below, high = lithic.own_card(limit_minor=500), lithic.own_card(limit_minor=5000)
    handed = []

    def charge(token):  # the merchant asks 10.00 USD
        handed.append(token)
        pan = lithic.cards.retrieve(token).pan
        lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=pan, mcc="3000")

    q = provo.quote(URL, rails=[cards], options=provo.card([high.token, below.token], charge=charge))
    assert q.status is QuoteStatus.UNSUPPORTED and q.payable
    p = provo.pay(q, rails=[cards], **block("k1"))
    assert handed == [below.token, high.token]
    assert [r.to_dict()["outcome"]["status"] for r in p.receipts] == ["failed", "pending"]


def test_a_charge_step_that_raises_with_no_answer_ends_the_list_there(lithic, slept):
    """Your charge step raising, with no answer from the merchant, ends the payment there, as it does for options:
    the next card isn't handed over, since it would go to the same merchant. Catches a list that moves on when
    Provo can't tell what the merchant did."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    first, second = lithic.own_card(limit_minor=1500), lithic.own_card(limit_minor=5000)
    handed = []

    def charge(token):
        handed.append(token)
        raise ConnectionError("the merchant didn't answer")

    p = provo.pay(URL, rails=[cards], options=provo.card([second.token, first.token], charge=charge), **block("k1"))
    assert handed == [first.token] and len(p.receipts) == 1 and isinstance(p.error, ConnectionError)


def test_limits_in_two_currencies_aren_t_compared():
    """Provo converts nothing: between cards whose limits are in two currencies, a limit counts only by being there,
    and the next lock, or the order given, decides. Catches 1000 yen read as less than 50 dollars."""
    issuing = FakeIssuing()
    cards = card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    dollars, yen = issuing.own_card(5000), issuing.own_card(1000, currency="jpy")
    assert most_locked([(cards, dollars), (cards, yen)]) == (cards, dollars)
    assert most_locked([(cards, yen), (cards, dollars)]) == (cards, yen)
    cents = issuing.own_card(4000)
    assert most_locked([(cards, dollars), (cards, cents)]) == (cards, cents)  # one currency: the lower


def test_a_draft_or_inactive_rule_locks_nothing_and_an_inactive_card_isn_t_chosen(lithic):
    """Lithic's rule: a new auth rule is a draft, which only shadows, until it's promoted. Catches a draft or an
    inactive rule read as a lock, or a card that can't pay chosen for its locks."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    drafted, paused, single = lithic.own_card(), lithic.own_card(), lithic.own_card(kind="SINGLE_USE")
    lithic.rule(drafted, promoted=False)
    lithic.rule(paused, state="INACTIVE")
    assert paid_with(lithic, cards, [drafted, paused, single], "k1") == single.token
    closed = lithic.own_card(kind="MERCHANT_LOCKED", state="CLOSED")
    assert paid_with(lithic, cards, [closed, drafted], "k2") == drafted.token  # the locked one can't pay
    with pytest.raises(RuntimeError, match=r"none of the cards given is active \(.* is CLOSED, .* is PAUSED\)"):
        provo.pay(
            URL,
            rails=[cards],
            options=provo.card([closed.token, lithic.own_card(state="PAUSED").token], charge=print),
            **block("k3"),
        )


def test_a_card_locked_to_a_merchant_goes_before_a_stripe_card_whichever_is_given_first(lithic):
    """Stripe's rule: Issuing locks no card to a merchant (only a program's real-time authorizations can), so a Lithic
    card under a MERCHANT_LOCK rule goes first, each found at its own issuer. Catches the issuers' cards ranked by
    the order given, or a card looked for at the wrong issuer."""
    issuing = FakeIssuing()
    at_stripe = card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    at_lithic = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    stripe_card, lithic_card = issuing.own_card(5000, single_use=True), lithic.own_card()
    lithic.rule(lithic_card)
    handed = []

    def charge(card):
        handed.append(card)
        if card == lithic_card.token:
            lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=lithic_card.pan)
        else:
            issuing.charge(card)

    p = provo.pay(
        URL,
        rails=[at_stripe, at_lithic],
        options=provo.card([stripe_card, lithic_card.token], charge=charge),
        **block("k"),
    )
    assert p.receipt is not None
    assert handed == [lithic_card.token] and p.receipt.to_dict()["railDetail"]["issuer"] == "lithic"
    assert most_locked([(at_stripe, stripe_card), (at_lithic, lithic_card.token)]) == (at_lithic, lithic_card.token)


def test_stripe_s_single_use_and_its_categories_or_countries_count_as_locks():
    """A Stripe card canceled after one payment (lifecycle_controls) is single use; its categories or merchant
    countries narrow it. Catches Stripe's own controls left unread."""
    issuing = FakeIssuing()
    cards = card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    plain, single = issuing.own_card(5000), issuing.own_card(5000, single_use=True)
    countries = issuing.own_card(5000, controls={"allowed_merchant_countries": ["US"]})
    categories = issuing.own_card(5000, controls={"blocked_categories": ["gambling"]})
    assert most_locked([(cards, plain), (cards, single)]) == (cards, single)
    assert most_locked([(cards, plain), (cards, countries)]) == (cards, countries)
    assert most_locked([(cards, plain), (cards, categories)]) == (cards, categories)
    assert most_locked([(cards, countries), (cards, single)]) == (cards, single)  # single use first
    with pytest.raises(ValueError, match="Stripe Issuing card id"):
        most_locked([(cards, plain), (cards, "card_not_stripe")])


def test_a_card_not_locked_to_a_merchant_is_handed_over_with_a_warning(lithic, caplog):
    """Catches a card that isn't locked to a merchant handed over silently, or a warning for one that is."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    locked, plain = lithic.own_card(), lithic.own_card()
    lithic.rule(locked)
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        paid_with(lithic, cards, [locked], "k1")
        assert not [r for r in caplog.records if "isn't locked to a merchant" in r.getMessage()]
        paid_with(lithic, cards, [plain], "k2")
    (said,) = [r.getMessage() for r in caplog.records if "isn't locked to a merchant" in r.getMessage()]
    assert plain.token in said and "Lithic" in said and "declines every merchant but yours" in said
    assert "then promote it" in said and "https://docs.lithic.com/docs/conditional-action-rules" in said
    issuing = FakeIssuing()
    at_stripe = card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        provo.pay(
            URL, rails=[at_stripe], options=provo.card(issuing.own_card(5000), charge=issuing.charge), **block("k3")
        )
    assert any("Stripe Issuing locks no card to a merchant" in r.getMessage() for r in caplog.records)


def test_a_card_provo_issues_is_handed_over_with_a_warning(caplog):
    """A card Provo issues (cards.issue) is capped, not locked to a merchant. Catches it handed over silently."""
    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = card_stripe.attach(SIGNER, client, policy=NO_POLICY, issuing=True, cardholder="ich_test1")
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        p = provo.pay(
            URL,
            rails=[cards],
            options=provo.card(charge=lambda c: issuing.charge(c.id), limit=Money("20", "USD")),
            **block("k"),
        )
    assert p.receipt is not None
    assert p.receipt.status == "settled" and issuing.creates == 1
    assert any("isn't locked to a merchant" in r.getMessage() for r in caplog.records)


def test_a_card_whose_rules_can_t_be_read_still_pays_taken_as_locked_to_no_merchant(lithic, caplog):
    """The rules only rank a card and say whether it's locked: a read that fails refuses nothing. Catches a payment
    stopped by them, or the failure kept quiet."""
    cards = card_lithic.attach(SIGNER, lithic, policy=NO_POLICY)
    locked, single = lithic.own_card(), lithic.own_card(kind="SINGLE_USE")
    lithic.rule(locked)
    lithic.fails_to_list_rules = RuntimeError("Lithic is down")
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        assert paid_with(lithic, cards, [locked, single], "k") == single.token  # the lock can't be seen
    assert any(
        "couldn't read Lithic card" in r.getMessage() and "Lithic is down" in r.getMessage() for r in caplog.records
    )


def test_a_card_s_own_details_sent_to_a_merchant_s_provider_are_sent_with_a_warning(caplog):
    """ACP's delegate_payment and a UCP handler's tokenizer send what they're given: a card's details can't say
    whether it's locked to a merchant. Catches them sent silently, or a warning for what isn't a card."""
    sent = []

    def provider(request):
        sent.append(request.url.path)
        return httpx.Response(201, json={"id": "vt_1", "credential": {"type": "token", "token": "tok_1"}})

    http = httpx.Client(transport=httpx.MockTransport(provider), base_url="https://psp.example")
    session = {"id": "cs_1", "currency": "usd", "totals": [{"type": "total", "amount": 1000}]}
    card = {"type": "card", "number": "4242424242424242", "exp_month": "12", "exp_year": "2030"}
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        acp.delegate_payment(http, payment_method={"type": "wallet", "token": "w_1"}, merchant_id="m")(session)
        assert not [r for r in caplog.records if "sends a card's details" in r.getMessage()]
        acp.delegate_payment(http, payment_method=card, merchant_id="m")(session)
        ucp.tokenize(http, credential=card)(
            {"id": "chk_1", "currency": "USD", "totals": [{"type": "total", "amount": 1000}]}
        )
    said = [r.getMessage() for r in caplog.records if "sends a card's details" in r.getMessage()]
    assert len(said) == 2 and "acp.delegate_payment" in said[0] and "ucp.tokenize" in said[1]
    assert len(sent) == 3  # sent all the same: the warning refuses nothing


@pytest.mark.parametrize("kind, warned", [("card", 1), ("pan", 1), ("network_token", 0), ("token", 0)])
def test_each_name_ucp_gives_a_card_number_is_warned_of(caplog, kind, warned):
    """UCP's SDK names a card's number "pan" now, and "card" before. Catches a card number sent silently under either;
    a network token or a tokenizer's isn't the card's number."""
    answer = httpx.MockTransport(lambda _: httpx.Response(200, json={"type": "token", "token": "t"}))
    http = httpx.Client(transport=answer, base_url="https://psp.example")
    checkout = {"id": "chk_1", "currency": "USD", "totals": [{"type": "total", "amount": 1000}]}
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        ucp.tokenize(http, credential={"type": kind, "number": "4242424242424242"})(checkout)
    assert len([r for r in caplog.records if "sends a card's details" in r.getMessage()]) == warned
