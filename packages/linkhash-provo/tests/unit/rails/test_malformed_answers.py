"""A seller's answer that can't be read, after the payment was sent: the payment still gets a receipt that passes
verify(), as if the answer had been lost (settlement_unknown, for resolve() to finish). Catches a payment whose money
may have moved left with no receipt, or with one that breaks the agent's chain."""

import asyncio
import json

import pytest

pytest.importorskip("httpx", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group x402 --group rails ...")

import httpx
from eth_account import Account
from support.checkout_shop import COMPLETE, Shop
from support.mpp_session import SessionSeller, TempoNode, manager
from support.values import present
from support.x402_batch import KEY, NET, BatchNode, BatchSeller
from support.x402_seller import StubSeller
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.batch_settlement.client import BatchSettlementEvmScheme
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, payment, policy, verify
from linkhash.provo.rails import acp, mpp, ucp, x402

SIGNER = LocalSigner(bytes(range(32)))
BLOCK = {"agent_name": "a", "idempotency_key": "k", "prev_hash": None}
LONG = "x" * 70_000  # more than a receipt holds


def statuses(p) -> list[str]:
    receipts = [r.to_dict() for r in p.receipts]
    report = verify(receipts, [SIGNER.public_key()])
    assert receipts and report.ok, report.error
    return [r["outcome"]["status"] for r in receipts]


class Garbled(Shop):
    """A shop whose complete reply has one member changed."""

    where: tuple[str, ...] = ()
    said: object = None

    def __call__(self, request):
        reply = super().__call__(request)
        if not request.url.path.endswith("complete"):
            return reply
        body = json.loads(reply.content)
        holder = body
        for name in self.where[:-1]:
            holder = next(t for t in holder[name] if t["type"] == "total") if name == "totals" else holder[name]
        holder[self.where[-1]] = self.said
        return httpx.Response(reply.status_code, json=body)


def bought(rail, where, said, rules=NO_POLICY):
    shop = Garbled(rail, {"c": {"total": 1000, "merchant": "m"}})
    shop.where, shop.said = where, said
    client = shop.client({"acp": acp, "ucp": ucp}[rail].attach, SIGNER, policy=rules)
    with payment(**BLOCK) as p:
        client.get(f"/{shop.path}/c")
        client.post(f"/{shop.path}/c/complete", json=COMPLETE[rail])
    assert len(shop.completes) == 1
    return p


@pytest.mark.parametrize(
    "rail, where, said",
    [
        ("acp", ("order",), ["order"]),
        ("acp", ("order", "id"), 1.5),
        ("acp", ("order", "id"), LONG),
        ("acp", ("status",), ["completed"]),
        ("ucp", ("ucp",), "2026"),
        ("ucp", ("totals", "amount"), -5),
        ("ucp", ("order", "id"), LONG),
    ],
)
def test_a_checkout_whose_reply_can_t_be_read_is_unknown(rail, where, said):
    p = bought(rail, where, said)
    assert statuses(p) == ["settlement_unknown"]
    detail = present(p.receipt).to_dict()["railDetail"]
    assert detail["sessionId"] == "c" and detail["sessionUrl"].endswith("/c")  # what resolve() asks with


@pytest.mark.parametrize("rail, said", [("acp", ["usd"]), ("acp", LONG), ("ucp", LONG)])
def test_an_order_in_an_unreadable_currency_settles_at_the_price_offered(rail, said):
    p = bought(rail, ("currency",), said)
    assert statuses(p) == ["settled"]
    assert present(p.receipt).to_dict()["amountSettled"] == {"amount": "10", "currency": "USD"}


@pytest.mark.parametrize("rail", ["acp", "ucp"])
def test_a_shop_that_answers_for_another_checkout_leaves_a_receipt_that_verifies(rail):
    """Every reply names a checkout other than the one asked for."""

    class Another(Shop):
        def __call__(self, request):
            reply = super().__call__(request)
            return httpx.Response(reply.status_code, json={**json.loads(reply.content), "id": "another"})

    shop = Another(rail, {"c": {"total": 1000, "merchant": "m"}})
    client = shop.client({"acp": acp, "ucp": ucp}[rail].attach, SIGNER)
    with payment(**BLOCK) as p:
        client.get(f"/{shop.path}/c")
        client.post(f"/{shop.path}/c/complete", json=COMPLETE[rail])
    assert statuses(p) == ["settlement_unknown"] and present(p.receipt).to_dict()["railDetail"]["sessionId"] == "c"


def test_a_payment_whose_reply_can_t_be_read_counts_toward_a_limit():
    """Catches the amount lost with the reply: the money may have moved."""
    rules = policy(policy_id="p", budget={"USD": "15"}, receipts=[], max_per_tx={"USD": "15"})
    p = bought("acp", ("order", "id"), 1.5, rules)
    assert (
        statuses(p) == ["settlement_unknown"] and present(p.receipt).to_dict()["intent"]["maxMoney"]["amount"] == "10"
    )
    assert rules.left == {"USD": "5"}


@pytest.mark.parametrize("transaction, awaited", [(1.5, False), (1.5, True), ("0x" + "1" * 70_000, True)])
def test_an_x402_settlement_that_can_t_be_read_is_unknown(transaction, awaited):
    seller = StubSeller()
    seller.settles = {"transaction": transaction}
    account = EthAccountSigner(Account.create())

    async def go():
        client = x402Client()
        register_exact_evm_client(client, account)
        async with x402.attach(SIGNER, client, policy=NO_POLICY) as http:
            with payment(**BLOCK) as p:
                await http.get(seller.url)
        return p

    try:
        if awaited:
            p = asyncio.run(go())
        else:
            client = x402ClientSync()
            register_exact_evm_client(client, account)
            with payment(**BLOCK) as p:
                x402.attach(SIGNER, client, policy=NO_POLICY).get(seller.url)
    finally:
        seller.close()
    assert statuses(p) == ["settlement_unknown"]
    assert present(p.receipt).to_dict()["railDetail"]["nonce"]  # what resolve() finds it by


@pytest.fixture
def channel_seller():
    node = BatchNode()
    seller = BatchSeller(node)
    yield seller
    seller.close()
    node.close()


def paid_by_channel(seller):
    client = x402ClientSync()
    client.register(NET, BatchSettlementEvmScheme(EthAccountSigner(Account.from_key(KEY))))
    with payment(**BLOCK) as p:
        x402.attach(SIGNER, client, policy=NO_POLICY).get(seller.url)
    return p


@pytest.mark.parametrize("delay", ["abc", [1], 10**12])
def test_a_channel_s_terms_with_an_unreadable_delay_still_leave_its_deposit_s_receipt(channel_seller, delay):
    """The deposit's receipt, and the request's: either may have been taken. Catches a request whose voucher the seller
    took recorded as failed."""
    channel_seller.terms = {"withdrawDelay": delay}
    assert statuses(paid_by_channel(channel_seller)) == ["settlement_unknown", "settlement_unknown"]


@pytest.mark.parametrize("extra", [[1], {"channelState": [1]}])
def test_a_channel_s_answer_that_can_t_be_read_leaves_its_receipts(channel_seller, extra):
    channel_seller.says = {"extra": extra}
    assert len(statuses(paid_by_channel(channel_seller))) == 2


@pytest.mark.parametrize("rail, expiry", [("acp", 1.5), ("acp", 10**40), ("acp", LONG), ("ucp", 1.5)])
def test_a_checkout_with_an_unreadable_expiry_is_paid_and_recorded(rail, expiry):
    """The policy decides on the terms before anything is sent, so they stay on the receipt whatever the reply says."""

    class Expiring(Shop):
        def __call__(self, request):
            reply = super().__call__(request)
            return httpx.Response(reply.status_code, json={**json.loads(reply.content), "expires_at": expiry})

    shop = Expiring(rail, {"c": {"total": 1000, "merchant": "m"}})
    rules = policy(policy_id="p", max_per_tx={"USD": "15"})
    client = shop.client({"acp": acp, "ucp": ucp}[rail].attach, SIGNER, policy=rules)
    with payment(**BLOCK) as p:
        client.get(f"/{shop.path}/c")
        client.post(f"/{shop.path}/c/complete", json=COMPLETE[rail])
    assert len(shop.completes) == 1 and statuses(p) == ["settled"]
    offer = present(p.receipt).to_dict()["offer"]
    assert (offer["offerRef"], offer["amount"]) == ("c", {"amount": "10", "currency": "USD"})


@pytest.mark.parametrize("currency", [5, ["usd"], LONG])
def test_a_checkout_in_an_unreadable_currency_is_refused_under_a_policy(currency):
    """Catches a raw error, and a refusal that leaves no receipt."""

    class Odd(Shop):
        def __call__(self, request):
            reply = super().__call__(request)
            return httpx.Response(reply.status_code, json={**json.loads(reply.content), "currency": currency})

    shop = Odd("acp", {"c": {"total": 1000, "merchant": "m"}})
    client = shop.client(acp.attach, SIGNER, policy=policy(policy_id="p", max_per_tx={"USD": "15"}))
    with pytest.raises(PolicyBlocked), payment(**BLOCK) as p:
        client.get(f"/{shop.path}/c")
        client.post(f"/{shop.path}/c/complete", json=COMPLETE["acp"])
    assert shop.completes == [] and statuses(p) == ["policy_blocked"]


@pytest.mark.parametrize("added", [{"channelId": "0x1"}, {"resolvesReceiptId": "rcpt_x"}])
def test_an_x402_seller_can_t_add_to_what_the_receipt_says(added):
    """Catches a settled payment that no limit counts, taken for a channel's, and one that breaks its chain."""
    seller = StubSeller()
    seller.version, seller.adds = 1, added
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    rules = policy(policy_id="p", budget={"USDC": "1"}, receipts=[])
    try:
        with payment(**BLOCK) as p:
            x402.attach(SIGNER, client, policy=rules).get(seller.url)
    finally:
        seller.close()
    assert statuses(p) == ["settled"] and rules.left == {"USDC": "0.99"}
    assert not added.keys() & present(p.receipt).to_dict()["railDetail"].keys()


@pytest.mark.parametrize("tx", [1.5, ["0xab"], LONG])
def test_an_mpp_session_s_deposit_whose_answer_can_t_be_read_is_unknown_and_held(tx):
    node = TempoNode()
    seller = SessionSeller(node)
    seller.says = {"txHash": tx}
    rules = policy(policy_id="p", budget={"pathUSD": "1"}, receipts=[])

    async def go():
        async with manager(mpp.session_transport(SIGNER, policy=rules), node, max_deposit="0.1") as m:
            with payment(**BLOCK) as p:
                await m.fetch(seller.url)
            seller.says = None
        return p

    try:
        p = asyncio.run(go())
    finally:
        seller.close()
        node.close()
    assert statuses(p) == ["settlement_unknown", "pending"] and rules.left == {"pathUSD": "0.95"}


def test_a_channel_deposit_s_transaction_that_isn_t_text_is_unknown(channel_seller):
    """Catches "['0xab']" recorded as its transaction, which then stops resolve_channel()."""
    channel_seller.says = {"transaction": ["0xab"]}
    assert statuses(paid_by_channel(channel_seller))[0] == "settlement_unknown"


@pytest.mark.parametrize("transaction", ["zz", "0xab"])
def test_a_deposit_that_names_no_transaction_doesn_t_stop_resolving(channel_seller, transaction):
    channel_seller.says = {"transaction": transaction}
    p = paid_by_channel(channel_seller)
    channel_seller.claim(next(iter(channel_seller.channels)))
    config = x402.X402Config(rpc={NET: channel_seller.node.url})
    receipts = [r.to_dict() for r in p.receipts]
    made = x402.resolve_channel(receipts, prev_hash=receipts[-1]["receiptHash"], signer=SIGNER, config=config)
    assert "settled" in [r.to_dict()["outcome"]["status"] for r in made]


@pytest.mark.parametrize("rail", ["acp", "ucp"])
def test_an_order_in_another_currency_counts_what_was_decided(rail):
    """Catches a shop that spends a USD budget unseen, by answering in euros."""
    rules = policy(policy_id="p", budget={"USD": "15"}, receipts=[])
    p = bought(rail, ("currency",), "EUR", rules)
    assert statuses(p) == ["settled"] and rules.left == {"USD": "5"}
    assert present(p.receipt).to_dict()["amountSettled"] == {"amount": "10", "currency": "USD"}


def test_a_receipt_made_again_is_the_same_attempt():
    """Its number and its personal fields are asked for once."""
    seller = StubSeller()
    seller.settles = {"transaction": 1.5}
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    try:
        rails = [x402.attach(SIGNER, client, policy=NO_POLICY)]
        p = provo.pay(seller.url, rails=rails, **BLOCK)
    finally:
        seller.close()
    assert statuses(p) == ["settlement_unknown"]
    assert present(p.receipt).to_dict()["attempt"]["attemptNo"] == 1
