"""Payment channels named by id: pay(..., channel="new") opens one, x402's batch settlement
or
an MPP session, and its id pays through it again from another Rails that shares nothing with the first but the store
of channels (as another process, or another node of a cluster, would), by voucher alone, while it is open and holds
enough. Past what its deposit set aside, or once closed, a payment through it is refused before anything is signed. A
seller that names another channel, claims more than it was signed for, or refuses to close gets nothing more by it.
Offline: the stand-in sellers and chains."""

import asyncio
import threading

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")

from support.mpp_session import CHAIN, PATH_USD, SessionSeller, TempoNode
from support.mpp_session import KEY as TEMPO_KEY
from support.values import present
from support.x402_batch import KEY as EVM_KEY
from support.x402_batch import NET, BatchNode, BatchSeller

from linkhash import provo
from linkhash.provo import NO_POLICY, ChannelRefused, LocalSigner, MemoryChannels, verify
from linkhash.provo.rails import mpp, x402

SIGNER = LocalSigner(bytes(range(32)))


def d(r) -> dict:
    return r if isinstance(r, dict) else r.to_dict()


def head(saved):
    return d(saved[-1])["receiptHash"] if saved else None


def steps(receipts, action: str) -> list[tuple]:
    out = []
    for r in map(d, receipts):
        amount = r["amountSettled"] or r["intent"]["maxMoney"] or {}
        out.append((r["outcome"]["status"], r["railDetail"].get(action), amount.get("amount")))
    return out


class Strings(MemoryChannels):
    """A store as processes would share one: records as text only, nothing of a Rails' own in it."""

    def put(self, channel_id: str, record: str) -> None:
        assert isinstance(record, str)
        super().put(channel_id, record)


@pytest.fixture()
def x402_seller(monkeypatch):
    monkeypatch.setenv("EVM_PAYER", EVM_KEY)
    node = BatchNode()
    seller = BatchSeller(node)  # 0.01 USDC a request; the SDK deposits five requests' worth
    yield node, seller
    seller.close()
    node.close()


def x402_rails(store):
    network = {"network": NET, "payer_key": {"env": "EVM_PAYER"}, "batch_settlement": {}}
    return provo.setup(
        {"agent": {"name": "route-agent"}, "x402": {"networks": [network]}},
        policy=NO_POLICY,
        signer=SIGNER,
        channels=store,
    )


def test_an_x402_channel_is_continued_by_its_id_from_another_rails_until_its_deposit_is_spent(x402_seller):
    node, seller = x402_seller
    store = Strings()
    opened = provo.pay(seller.url, rails=x402_rails(store), channel="new", idempotency_key="k-0", prev_hash=None)
    channel = opened.channel
    assert channel and channel.startswith("0x") and opened.ok
    saved = list(opened.receipts)
    assert steps(saved, "channelAction") == [("escrowed", "deposit", "0.05"), ("pending", "voucher", "0.01")]

    for i in range(1, 5):  # each payment from a Rails of its own: only the store is shared
        p = provo.pay(
            seller.url, rails=x402_rails(store), channel=channel, idempotency_key=f"k-{i}", prev_hash=head(saved)
        )
        assert p.ok and p.channel == channel and p.rail == "x402"
        saved += p.receipts
    rs = list(map(d, saved))
    assert [r["railDetail"]["cumulativeAmount"] for r in rs[1:]] == ["10000", "20000", "30000", "40000", "50000"]
    assert {r["railDetail"]["channelId"] for r in rs} == {channel}
    assert [r["railDetail"]["channelAction"] for r in rs[2:]] == ["voucher"] * 4  # never topped up
    assert seller.channels[channel]["charged"] == 50000

    with pytest.raises(ChannelRefused, match="holds too little") as spent:  # its deposit is spent: refused, unsigned
        provo.pay(seller.url, rails=x402_rails(store), channel=channel, idempotency_key="k-5", prev_hash=head(saved))
    refused = spent.value.payment
    assert refused is not None and d(refused.receipt)["outcome"]["status"] == "failed"
    assert "0 left of its deposit, 10000 asked" in d(refused.receipt)["outcome"]["error"]["message"]
    assert seller.channels[channel]["charged"] == 50000 and spent.value.channel == channel
    assert verify([*rs, d(refused.receipt)], [SIGNER.public_key()], checks=[x402.X402Checks()]).ok


def test_a_closed_x402_channel_pays_nothing_more_and_the_rest_comes_back(x402_seller):
    node, seller = x402_seller
    store = Strings()
    opened = provo.pay(seller.url, rails=x402_rails(store), channel="new", idempotency_key="k-0", prev_hash=None)
    saved = list(opened.receipts)
    saved += provo.pay(
        seller.url, rails=x402_rails(store), channel=opened.channel, idempotency_key="k-1", prev_hash=head(saved)
    ).receipts

    x402_rails(store).close_channel(present(opened.channel))  # from yet another: the seller's cooperative refund
    with pytest.raises(ChannelRefused, match="is closed") as closed:
        provo.pay(seller.url, rails=x402_rails(store), channel=opened.channel, idempotency_key="k-2", prev_hash=None)
    assert closed.value.payment is None and seller.channels[opened.channel]["charged"] == 20000
    with pytest.raises(ChannelRefused, match="closed already"):
        x402_rails(store).close_channel(present(opened.channel))

    config = x402.X402Config(rpc={NET: node.url})
    back = x402.resolve_channel(saved, prev_hash=head(saved), signer=SIGNER, config=config)
    assert steps(back, "channelAction") == [("settled", "claim", "0.02"), ("released", "refund", "0.03")]


def test_a_named_channel_is_refused_unknown_or_elsewhere_and_a_store_makes_channels_named(x402_seller):
    node, seller = x402_seller
    store = Strings()
    rails = x402_rails(store)
    assert rails.batch_settlement == {} and rails.list_rails()[0].get("channels") == [NET]
    with pytest.raises(ChannelRefused, match="no channel 0xabc here"):
        provo.pay(seller.url, rails=rails, channel="0xabc", idempotency_key="k-0", prev_hash=None)
    opened = provo.pay(seller.url, rails=rails, channel="new", idempotency_key="k-1", prev_hash=None)
    elsewhere = BatchSeller(node)
    try:
        with pytest.raises(ChannelRefused, match=f"pays http://127.0.0.1:{seller.server.server_address[1]}"):
            provo.pay(elsewhere.url, rails=rails, channel=opened.channel, idempotency_key="k-2", prev_hash=None)
    finally:
        elsewhere.close()
    with pytest.raises(ValueError, match='"new", or a channel'):
        provo.pay(seller.url, rails=rails, channel="mine", idempotency_key="k-3", prev_hash=None)
    with pytest.raises(TypeError, match="rails from provo.setup"):
        provo.pay(seller.url, rails=[present(rails.x402)], channel="new", idempotency_key="k-4", prev_hash=None)


def test_payments_at_once_through_one_named_channel_each_raise_its_running_total(x402_seller):
    """The store holds the channel while one payment goes through it: payments at once, through Rails of their own,
    sign rising totals, one voucher at a time (the implicit channel's would sign one total twice)."""
    node, seller = x402_seller
    store = Strings()
    opened = provo.pay(seller.url, rails=x402_rails(store), channel="new", idempotency_key="k-0", prev_hash=None)
    made, lock = [], threading.Lock()

    def pay(i):
        p = provo.pay(
            seller.url, rails=x402_rails(store), channel=opened.channel, idempotency_key=f"at-once-{i}", prev_hash=None
        )
        with lock:
            made.append(d(p.receipt)["railDetail"]["cumulativeAmount"])

    threads = [threading.Thread(target=pay, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(made) == ["20000", "30000", "40000"] and seller.channels[opened.channel]["charged"] == 40000


@pytest.fixture()
def mpp_seller(monkeypatch):
    monkeypatch.setenv("TEMPO_PAYER", TEMPO_KEY)
    node = TempoNode()
    seller = SessionSeller(node)  # 0.01 pathUSD a request, a suggested deposit of 0.05
    yield node, seller
    seller.close()
    node.close()


def mpp_rails(store, node):
    method = {
        "chain_id": CHAIN,
        "payer_key": {"env": "TEMPO_PAYER"},
        "token_address": PATH_USD,
        "rpc_url": node.url,
        "session": {"max_deposit": "0.1"},
    }
    return provo.setup(
        {"agent": {"name": "route-agent"}, "mpp": {"tempo": [method]}}, policy=NO_POLICY, signer=SIGNER, channels=store
    )


def test_a_new_mpp_session_opens_on_the_chain_the_seller_takes(mpp_seller):
    """Two Tempo chains set up, and the seller on the second. Catches a session opened on the config's first chain."""
    node, seller = mpp_seller
    main = {"payer_key": {"env": "TEMPO_PAYER"}, "token_address": PATH_USD, "session": {"max_deposit": "0.1"}}
    methods = [{**main, "chain_id": 4217, "rpc_url": node.url}, {**main, "chain_id": CHAIN, "rpc_url": node.url}]
    rails = provo.setup(
        {"agent": {"name": "route-agent"}, "mpp": {"tempo": methods}},
        policy=NO_POLICY,
        signer=SIGNER,
        channels=Strings(),
    )
    p = provo.pay(seller.url, rails=rails, channel="new", idempotency_key="k-0", prev_hash=None)
    assert p.ok and p.channel and d(p.receipt)["offer"]["network"] == f"tempo:{CHAIN}"


def test_an_mpp_session_is_continued_by_its_id_from_another_rails_until_closed_or_spent(mpp_seller):
    node, seller = mpp_seller
    store = Strings()

    async def go():
        opened = await provo.apay(
            seller.url, rails=mpp_rails(store, node), channel="new", idempotency_key="m-0", prev_hash=None
        )
        saved = list(opened.receipts)
        for i in range(1, 5):  # each from a Rails of its own, sharing only the store
            p = await provo.apay(
                seller.url,
                rails=mpp_rails(store, node),
                channel=opened.channel,
                idempotency_key=f"m-{i}",
                prev_hash=head(saved),
            )
            assert p.ok and p.channel == opened.channel and p.rail == "mpp"
            saved += p.receipts
        with pytest.raises(ChannelRefused, match="0 left of its deposit, 10000 asked") as spent:
            await provo.apay(
                seller.url,
                rails=mpp_rails(store, node),
                channel=opened.channel,
                idempotency_key="m-5",
                prev_hash=head(saved),
            )
        return opened.channel, saved, spent.value

    channel, saved, spent = asyncio.run(go())
    assert steps(saved, "sessionAction") == [
        ("escrowed", "open", "0.05"),
        ("pending", "open", "0.01"),
        *[("pending", "voucher", "0.01")] * 4,
    ]
    assert {d(r)["railDetail"]["channelId"].lower() for r in saved} == {channel}
    assert seller.channels[channel]["accepted"] == 50000 and seller.served == 5  # never topped up
    assert spent.payment is not None and d(spent.payment.receipt)["outcome"]["status"] == "failed"
    assert verify(list(map(d, saved)), [SIGNER.public_key()], checks=[mpp.MPPChecks()]).ok


def test_a_closed_mpp_session_pays_nothing_more(mpp_seller):
    node, seller = mpp_seller
    store = Strings()
    opened = provo.pay(seller.url, rails=mpp_rails(store, node), channel="new", idempotency_key="m-0", prev_hash=None)
    saved = list(opened.receipts)
    saved += provo.pay(
        seller.url, rails=mpp_rails(store, node), channel=opened.channel, idempotency_key="m-1", prev_hash=head(saved)
    ).receipts

    mpp_rails(store, node).close_channel(
        present(opened.channel)
    )  # from another: the seller settles, the rest comes back
    assert seller.channels[opened.channel]["closed"] and seller.channels[opened.channel]["settled"] == 20000
    with pytest.raises(ChannelRefused, match="is closed"):
        provo.pay(
            seller.url, rails=mpp_rails(store, node), channel=opened.channel, idempotency_key="m-2", prev_hash=None
        )
    config = mpp.MPPConfig(rpc={CHAIN: node.url})
    back = mpp.resolve_session(saved, prev_hash=head(saved), signer=SIGNER, config=config)
    assert steps(back, "sessionAction") == [("settled", "close", "0.02"), ("released", "close", "0.03")]


def test_a_channel_whose_seller_now_names_another_receiver_signs_nothing(x402_seller, mpp_seller):
    """The seller's terms changed whom they pay, so they name another channel: refused, with nothing signed. Catches a
    voucher signed for, or a deposit made to, a receiver the channel wasn't opened with."""
    _, batch = x402_seller
    node, session = mpp_seller
    store = Strings()
    x, m = x402_rails(store), mpp_rails(store, node)
    opened = provo.pay(batch.url, rails=x, channel="new", idempotency_key="k-0", prev_hash=None)
    batch.receiver = "0x" + "22" * 20
    with pytest.raises(ChannelRefused, match="another channel") as refused:
        provo.pay(batch.url, rails=x, channel=opened.channel, idempotency_key="k-1", prev_hash=None)
    assert d(present(refused.value.payment).receipt)["outcome"]["status"] == "failed"
    assert {c: b["charged"] for c, b in batch.channels.items()} == {opened.channel: 10000}
    opened = provo.pay(session.url, rails=m, channel="new", idempotency_key="m-0", prev_hash=None)
    session.recipient = "0x" + "11" * 20
    with pytest.raises(ChannelRefused, match="another channel") as refused:
        provo.pay(session.url, rails=m, channel=opened.channel, idempotency_key="m-1", prev_hash=None)
    assert d(present(refused.value.payment).receipt)["outcome"]["status"] == "failed"
    assert session.served == 1 and session.channels[opened.channel]["accepted"] == 10000


@pytest.mark.parametrize(("claimed", "signed"), [(50000, 10000), (4000, 4000)], ids=["more", "less"])
def test_an_mpp_session_closes_at_no_more_than_it_signed_for(mpp_seller, claimed, signed):
    """The seller's challenge says what it accepted: a close is signed for that when it's less than the payer signed
    for, and never for more. Catches a seller that takes the whole deposit by claiming it."""
    node, seller = mpp_seller
    rails = mpp_rails(Strings(), node)
    opened = provo.pay(seller.url, rails=rails, channel="new", idempotency_key="m-0", prev_hash=None)  # 10000 of 50000
    seller.claims = claimed
    rails.close_channel(present(opened.channel))
    assert seller.closes == [signed]


def test_a_channel_its_seller_won_t_close_stays_open(x402_seller, mpp_seller):
    """A close the seller refuses is an error, and the channel can still be paid through and closed later. Catches it
    kept as closed, its deposit still in escrow and nothing left to ask for it with."""
    _, batch = x402_seller
    node, session = mpp_seller
    store = Strings()
    x, m = x402_rails(store), mpp_rails(store, node)
    opened = provo.pay(batch.url, rails=x, channel="new", idempotency_key="k-0", prev_hash=None)
    batch.mode = "refuse"
    with pytest.raises(RuntimeError):
        x.close_channel(present(opened.channel))
    batch.mode = "ok"
    assert provo.pay(batch.url, rails=x, channel=opened.channel, idempotency_key="k-1", prev_hash=None).ok
    x.close_channel(present(opened.channel))
    opened = provo.pay(session.url, rails=m, channel="new", idempotency_key="m-0", prev_hash=None)
    session.closes_with = 500
    with pytest.raises(RuntimeError, match="the seller answered 500"):
        m.close_channel(present(opened.channel))
    session.closes_with = 204
    assert provo.pay(session.url, rails=m, channel=opened.channel, idempotency_key="m-1", prev_hash=None).ok
    m.close_channel(present(opened.channel))
    assert session.channels[opened.channel]["settled"] == 20000


@pytest.mark.parametrize("rail", ["x402", "mpp"])
def test_a_channel_closed_while_a_payment_waited_for_it_pays_nothing(x402_seller, mpp_seller, rail):
    """Another process holds the channel and closes it while this payment waits: once it has the channel, the payment
    reads it again and is refused. Catches one that goes by what it read before it waited."""
    node, seller = x402_seller if rail == "x402" else mpp_seller

    def rails(store):
        return x402_rails(store) if rail == "x402" else mpp_rails(store, node)

    class ClosedMeanwhile(Strings):
        closing = False

        def holding(self, channel_id):  # what a payment waits on: the other process closes the channel first
            if self.closing:
                self.closing = False
                rails(self).close_channel(channel_id)
            return super().holding(channel_id)

    store = ClosedMeanwhile()
    opened = provo.pay(seller.url, rails=rails(store), channel="new", idempotency_key="k-0", prev_hash=None)
    store.closing = True
    with pytest.raises(ChannelRefused, match="is closed"):
        provo.pay(seller.url, rails=rails(store), channel=opened.channel, idempotency_key="k-1", prev_hash=None)
    channel = seller.channels[present(opened.channel)]
    assert channel["charged" if rail == "x402" else "accepted"] == 10000
