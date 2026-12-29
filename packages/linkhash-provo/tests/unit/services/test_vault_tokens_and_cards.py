"""A Stripe token and a card a vault issues, asked for through vault(url=…): the token never lasts past the engine's
approval, whichever checkout it pays, and a vault that says more of a card or a charge than this library reads is
read all the same. Against the stand-in engine and a stand-in vault, over HTTP."""

import hashlib
import math
import time
from datetime import datetime

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")

from linkhash.core.decision_tokens import read as read_token  # noqa: E402
from support.acp_merchant import BASE as ACP_BASE  # noqa: E402
from support.acp_merchant import Merchant  # noqa: E402
from support.payments_vault import PaymentsVault  # noqa: E402
from support.policy_engine_stand_in import PolicyEngine  # noqa: E402
from support.stripe_tokens import HANDLER, SELLER  # noqa: E402
from support.ucp_business import BASE as UCP_BASE  # noqa: E402
from support.ucp_business import UCP_AGENT, Business, instrument  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import LocalSigner, Money, NotSent, payment, policy, vault  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402
from linkhash.provo.rails.card import Cards, money_back_with  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
CARD = {
    "id": "ic_1",
    "last4": "4242",
    "exp_month": 12,
    "exp_year": 2030,
    "active": True,
    "state": "active",
    "currency": "usd",
    "limit_minor": 1200,
    "single_use": True,
}
CHARGE = {
    "id": "iauth_1",
    "created": 1,
    "approved": True,
    "state": "closed",
    "issuer_status": "closed",
    "captured_minor": 1200,
    "capture_ids": ["ipi_1"],
    "currency": "usd",
}


class Issuing(PaymentsVault):
    """A vault that issues Stripe tokens and cards. more: what it says of a card and a charge besides."""

    more: dict = {}

    def address(self, instrument, kind, network):
        return {"issuer": "stripe", "holder": "ich_1"}

    def sign_for(self, body):
        digest = hashlib.sha256(repr(body).encode()).hexdigest()
        return {"token": "spt_1", "card": {**CARD, **self.more}, "number": "4242", "cvc": "123"}, digest

    def signed_here(self, body):
        return hashlib.sha256(repr(body).encode()).hexdigest()

    def _read(self, body, claims) -> tuple[int, dict]:
        self.read.append(body)
        said = {"card": {**CARD, **self.more}, "charges": [{**CHARGE, **self.more}], "refunds": [["re_1", 500]]}
        return 200, {**said, "disputes": []}


@pytest.fixture
def issuing():
    v = Issuing()
    yield v
    v.close()


@pytest.fixture
def limits(tmp_path):
    rails = {"corp": {"rails": ["ucp", "acp", "card"], "reference": None}}
    e = PolicyEngine(receipt_key=SIGNER, instruments=rails)
    yield policy(url=e.url, enrollment_token=e.token(), instance_key=tmp_path / "instance.json", instrument="corp")
    e.close()


@pytest.mark.parametrize("rail", ["acp", "ucp"])
def test_a_token_issued_through_a_vault_ends_with_the_approval(rail, issuing, limits):
    """The engine's allow says until when (validUntil: 5 minutes here); the token's own lifetime is 15 minutes unless
    you say. Catches a token still good after its approval isn't. Stripe takes whole minutes: at most one more."""
    keys = vault(url=issuing.url, policy=limits, instrument="corp").stripe_tokens()
    if rail == "acp":
        http = acp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(Merchant())), policy=limits)
        step = acp.issue_shared_payment_token(http, key=keys, payment_method="pm_1", merchant=SELLER)
        to, option = ACP_BASE, provo.acp(cart={"items": []}, credential=step)
    else:
        business = Business()
        business.handlers = {"com.stripe.payments": [HANDLER]}
        client = httpx.Client(headers=UCP_AGENT, transport=httpx.MockTransport(business))
        http = ucp.attach(SIGNER, client, policy=limits)
        step = ucp.issue_shared_payment_token(http, key=keys, payment_method="pm_1")
        cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}
        to, option = UCP_BASE, provo.ucp(cart=cart, credential=step)
    p = provo.pay(to, rails=[http], options=option, agent_name="a", idempotency_key="k", prev_hash=None)
    assert present(p.receipt).status == "settled", present(p.receipt).to_dict()["outcome"]
    (asked,) = issuing.authorized
    until = read_token(asked["token"])[1]["validUntil"]
    assert asked["fields"]["usage_limits"]["expires_at"] <= math.ceil(until / 60) * 60
    assert issuing.checked[0]["fields"] == asked["fields"]  # what it checks is what it issued
    detail = present(p.receipt).to_dict()["railDetail"]
    written = detail["allowanceExpiresAt" if rail == "acp" else "tokenExpiresAt"]  # what the token has
    assert datetime.fromisoformat(written).timestamp() == asked["fields"]["usage_limits"]["expires_at"]


def test_a_vault_that_says_more_of_a_card_than_this_library_reads_is_still_read(issuing, limits):
    """A newer vault's answer. Catches a card already issued lost to a TypeError about a member this library doesn't
    know."""
    issuing.more = {"wallet": "none"}
    cards = Cards(SIGNER, vault(url=issuing.url, policy=limits, instrument="corp").card_issuer(), policy=limits)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        card = cards.issue(Money("12", "USD"), merchant="Example Air", url="https://air.example")
        assert (card.id, card.number) == ("ic_1", "4242")
    r = present(p.receipt).to_dict()
    assert r["outcome"]["status"] == "settled" and r["amountSettled"]["amount"] == "12"


def _bought(cards, issue) -> dict:
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        issue(cards)
    return present(p.receipt).to_dict()


def _issue(cards):
    return cards.issue(Money("12", "USD"), merchant="Example Air", url="https://air.example")


def test_a_card_is_asked_for_at_the_purchase_s_amount_and_checked_before_it_is_used(issuing, limits):
    """The stand-in answers the same card whatever it is asked for. Catches a card asked for at another amount, and one
    given to the agent that the vault never checked, or refused."""
    cards = Cards(SIGNER, vault(url=issuing.url, policy=limits, instrument="corp").card_issuer(), policy=limits)
    _bought(cards, _issue)
    [asked], [checked] = issuing.authorized, issuing.checked
    assert asked["card"] == checked["card"] == {"minor": 1200, "currency": "usd", "categories": None}
    assert checked["reference"] == "ic_1"
    issuing.checks = "refused"
    with pytest.raises(NotSent), payment(agent_name="a", idempotency_key="k-2", prev_hash=None):
        _issue(cards)


def test_a_later_purchase_on_a_card_names_the_card_to_the_vault(issuing, limits):
    """use(): the instrument is one card, opened for each purchase. Catches the vault left to mint another card."""
    cards = Cards(SIGNER, vault(url=issuing.url, policy=limits, instrument="corp").card_issuer(), policy=limits)
    _bought(cards, _issue)
    with payment(agent_name="a", idempotency_key="k-2", prev_hash=None):
        cards.use("ic_1", Money("7", "USD"), merchant="Example Air", url="https://air.example")
    for asked in (issuing.authorized, issuing.checked):
        assert [body.get("predefined") for body in asked] == [None, "ic_1"] and asked[-1]["card"]["minor"] == 700


class OneCard(Issuing):
    """A vault whose instrument is one card, used before by another process. It reads the card only under an approval
    it opened the card for. charges: the card's, oldest first; unread: it can't read them."""

    unread = False

    def __init__(self):
        super().__init__()
        self.charges = [{**CHARGE, "id": "iauth_0", "created": time.time(), "captured_minor": 900}]

    def _read(self, body, claims) -> tuple[int, dict]:
        self.read.append(body)
        if self.unread or body["token"] not in [asked["token"] for asked in self.authorized]:
            return 404, {"error": "this vault made nothing for this approval"}
        return 200, {"charges": self.charges, "closed": True}


@pytest.fixture
def one_card(limits):
    v = OneCard()
    yield v, Cards(SIGNER, vault(url=v.url, policy=limits, instrument="corp").card_issuer(), policy=limits)
    v.close()


def test_a_new_process_starts_with_the_vault_s_one_card(one_card):
    """Catches a card no new process can use, its charges asked for before anything approved it; and a charge made
    before this purchase counted as its own."""
    keys, cards = one_card
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.use("ic_1", Money("7", "USD"), merchant="Example Air", url="https://air.example")
        keys.charges.append({**CHARGE, "id": "iauth_9", "created": time.time(), "captured_minor": 700})
    r = present(p.receipt).to_dict()
    assert (r["outcome"]["status"], r["amountSettled"]["amount"]) == ("settled", "7")
    assert r["railDetail"]["authorizationIds"] == "iauth_9"


def test_the_vault_s_one_card_is_closed_when_its_charges_can_t_be_read(one_card):
    """Its charges are read once it is open. Catches a card left open for a purchase that was then refused."""
    keys, cards = one_card
    keys.unread = True
    with (
        pytest.raises(RuntimeError, match="couldn't read card ic_1's charges"),
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        cards.use("ic_1", Money("7", "USD"), merchant="Example Air", url="https://air.example")
    assert [body["read"] for body in keys.read] == ["charges", "close"]
    r = present(p.receipt).to_dict()
    assert r["outcome"]["status"] == "failed" and r["amountSettled"] is None


def test_a_card_s_number_is_handed_over_once(issuing, limits):
    """Catches the number and CVC kept in memory, for whatever asks next, after the checkout has them."""
    issuer = vault(url=issuing.url, policy=limits, instrument="corp").card_issuer()
    cards = Cards(SIGNER, issuer, policy=limits)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None):
        assert _issue(cards).number == "4242"
        assert issuer.reveal("ic_1") == (None, None)


def test_a_card_s_refund_is_read_through_the_vault(issuing, limits):
    """Catches money that came back never seen: the vault not asked, or its answer dropped."""
    issuer = vault(url=issuing.url, policy=limits, instrument="corp").card_issuer()
    settled = _bought(Cards(SIGNER, issuer, policy=limits), _issue)
    [back] = money_back_with(issuer, settled, [settled])
    assert (back.kind, back.reference, present(back.amount)["amount"]) == ("refund", "re_1", "5")
