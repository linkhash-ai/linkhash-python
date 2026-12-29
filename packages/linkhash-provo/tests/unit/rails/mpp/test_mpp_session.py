"""MPP sessions, offline: pympp's own session manager pays through Provo's transport (a seller speaking pympp's
session protocol, a stand-in Tempo node). A receipt for each money movement: the deposit (escrowed) and each paid
request (pending, with its voucher) in their payment() blocks; each settlement (settled) and what comes back
(released) from the chain, when resolve_session() is called. And the rules: no paying outside a block, one paid
request per block, a policy checks each deposit before it leaves (tests/unit/policy), and MPPChecks catches what
the receipts show."""

import asyncio
import io
import json
import logging
from contextlib import redirect_stdout
from decimal import Decimal

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from support.mpp_session import CHAIN, SessionSeller, TempoNode, manager
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, NoPaymentBlock, OnePaymentPerBlock, payment, policy, seal, verify
from linkhash.provo.rails.mpp import MPPChecks, MPPConfig, attach, resolve_session, session_transport

SIGNER = LocalSigner(bytes(range(32)))


@pytest.fixture
def shop():
    node = TempoNode()
    seller = SessionSeller(node)  # 0.01 pathUSD a request, a suggested deposit of 0.05
    yield node, seller
    seller.close()
    node.close()


def d(r) -> dict:
    return r if isinstance(r, dict) else r.to_dict()


def head(saved):
    return d(saved[-1])["receiptHash"] if saved else None


async def buy(m, url, saved, key, *, raises=None) -> list:
    """One paid request in its own block; its receipts, appended to saved."""
    p = None
    try:
        with payment(agent_name="route-agent", idempotency_key=key, prev_hash=head(saved)) as p:
            await m.fetch(url)
    except Exception as e:
        if raises is None or not isinstance(e, raises):
            raise
    receipts = present(p).receipts  # the block was open when the request raised
    saved += receipts
    return receipts


def summary(receipts) -> list[tuple]:
    out = []
    for r in map(d, receipts):
        amount = r["amountSettled"] or r["intent"]["maxMoney"] or {}
        out.append((r["outcome"]["status"], r["railDetail"].get("sessionAction"), amount.get("amount")))
    return out


def resolve(saved, node):
    return resolve_session(saved, prev_hash=head(saved), signer=SIGNER, config=MPPConfig(rpc={CHAIN: node.url}))


def test_a_node_that_names_no_latest_block_reads_as_unreachable(shop, caplog):
    """A node that answers eth_blockNumber with null can't say where the chain is: resolve_session skips the channel and
    logs why, as for a node it can't reach. Catches a TypeError raised instead, which stops every other channel too."""
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            await buy(m, seller.url, saved, "route-0")
            await m.close()
        return saved

    saved = asyncio.run(go())
    node.no_latest_block = True
    with caplog.at_level(logging.WARNING):
        assert resolve(saved, node) == []
    assert "named no latest block" in caplog.text


def test_a_session_from_open_to_close(shop):
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            opened = await buy(m, seller.url, saved, "route-0")
            for i in (1, 2):
                await buy(m, seller.url, saved, f"route-{i}")
            seller.settle(m.channel_id)  # the seller settles what it has so far, on its own
            saved += resolve(saved, node)
            for i in (3, 4, 5, 6):  # the 6th request needs more than the deposit: pympp tops it up
                await buy(m, seller.url, saved, f"route-{i}")
            await m.close()  # no block: the seller settles the rest, and the rest comes back
        saved += resolve(saved, node)
        return opened, saved

    opened, saved = asyncio.run(go())
    assert summary(opened) == [("escrowed", "open", "0.05"), ("pending", "open", "0.01")]
    assert summary(saved) == [
        ("escrowed", "open", "0.05"),
        ("pending", "open", "0.01"),
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
        ("settled", "settle", "0.03"),  # the seller's own settlement: the first three requests
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
        ("escrowed", "topUp", "0.05"),  # the 6th request's top-up, in its block, before its voucher
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
        ("settled", "close", "0.04"),  # the close's settlement: requests four to seven
        ("released", "close", "0.03"),  # the deposits' rest, back
    ]
    rs = list(map(d, saved))
    first_settlement, close_settlement = rs[4], rs[10]
    assert first_settlement["railDetail"]["resolvesReceiptId"] == rs[3]["receiptId"]  # names the last it covers
    assert first_settlement["idempotencyKey"] == "route-2"  # and keeps its key, as a resolution does
    assert close_settlement["railDetail"]["resolvesReceiptId"] == rs[9]["receiptId"]
    # what the requests each covers were for, by their offers
    assert [r["offer"]["amount"]["amount"] for r in (first_settlement, close_settlement)] == ["0.03", "0.04"]
    assert "resolvesReceiptId" not in rs[11]["railDetail"]  # every request was settled: the release resolves none
    assert [r["anomalies"] for r in rs] == [None] * len(rs)
    assert {r["railDetail"]["channelId"] for r in rs} == {rs[0]["railDetail"]["channelId"]}
    report = verify(rs, [SIGNER.public_key()], checks=[MPPChecks()])
    assert report.ok and report.chains == 1, report
    assert resolve(saved, node) == []  # asked again: nothing new
    assert seller.served == 7


def test_the_block_s_two_receipts_link_and_carry_the_evidence(shop):
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            await buy(m, seller.url, saved, "route-0")
            await buy(m, seller.url, saved, "route-1")
            return saved, m.channel_id

    saved, channel = asyncio.run(go())
    deposit, opening, voucher = map(d, saved)
    assert opening["prevReceiptHash"] == deposit["receiptHash"]  # the request, linked after its deposit
    assert deposit["idempotencyKey"] == opening["idempotencyKey"] == "route-0"  # one block, one key
    assert deposit["railReference"] == deposit["railDetail"]["txHash"]  # the open's transaction, as the seller named it
    assert deposit["railDetail"]["amountAtomic"] == "50000" and deposit["intent"]["maxMoney"]["amount"] == "0.05"
    v = voucher["railDetail"]
    assert v["channelId"] == channel and v["cumulativeAmount"] == "20000" and v["acceptedCumulative"] == "20000"
    assert v["voucherSignature"].startswith("0x") and v["authorizedSigner"].lower() == seller.payer
    assert v["payer"].lower() == seller.payer and v["chainId"] == CHAIN
    assert voucher["outcome"]["pendingReason"] == "counterparty" and voucher["intent"]["maxMoney"]["amount"] == "0.01"


@pytest.mark.parametrize(
    "mode, status, raises",
    [("problem", "failed", None), ("error", "settlement_unknown", None), ("lost", "settlement_unknown", Exception)],
)
def test_each_way_a_paid_request_can_end(shop, mode, status, raises):
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            await buy(m, seller.url, saved, "route-0")
            seller.mode = mode
            return await buy(m, seller.url, saved, "route-1", raises=raises), saved

    ended, saved = asyncio.run(go())
    assert summary(ended) == [(status, "voucher", "0.01")]
    assert verify(list(map(d, saved)), [SIGNER.public_key()], checks=[MPPChecks()]).ok


@pytest.mark.parametrize(
    "status, problem, code",
    [  # a session's problems, as pympp 0.22.0's session server words them
        (402, "session/insufficient-balance", "insufficient_funds"),  # the deposit can't cover it
        (402, "session/amount-exceeds-deposit", "insufficient_funds"),
        (402, "session/invalid-signature", "credential_invalid"),
        (402, "session/delta-too-small", "validation_failed"),
        (410, "session/channel-not-found", "credential_expired"),  # the channel is gone: open a new one
        (410, "session/channel-finalized", "credential_expired"),
    ],
)
def test_each_problem_a_session_request_can_be_answered_with(shop, status, problem, code):
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            await buy(m, seller.url, saved, "route-0")
            seller.mode, seller.problem_with = "problem", (status, problem)
            return await buy(m, seller.url, saved, "route-1", raises=Exception)

    (r,) = map(d, asyncio.run(go()))
    assert (r["outcome"]["status"], r["outcome"]["error"]["code"]) == ("failed", code)
    assert r["railDetail"]["problemType"] == problem


@pytest.mark.parametrize("mode, raises", [("problem", None), ("lost", Exception)])
def test_an_open_turned_away_or_lost(shop, mode, raises):
    node, seller = shop
    seller.mode = mode

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            return await buy(m, seller.url, saved, "route-0", raises=raises)

    ended = asyncio.run(go())
    if mode == "problem":  # refused before broadcasting: nothing moved, no voucher kept
        assert summary(ended) == [("failed", "open", "0.05")]
    else:  # the seller may have both: the deposit and the voucher, each unknown until the chain says
        assert summary(ended) == [("settlement_unknown", "open", "0.05"), ("settlement_unknown", "open", "0.01")]


def test_no_paying_outside_a_block_and_one_paid_request_per_block(shop):
    node, seller = shop

    async def go():
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            with pytest.raises(NoPaymentBlock):
                await m.fetch(seller.url)
            assert seller.channels == {} and not m.opened  # nothing signed reached the seller
            with payment(agent_name="route-agent", idempotency_key="two", prev_hash=None) as p:
                await m.fetch(seller.url)
                with pytest.raises(OnePaymentPerBlock):
                    await m.fetch(seller.url)
            assert seller.served == 1
            with pytest.raises(RuntimeError, match="403"):  # a top-up outside a block isn't sent (pympp's wording)
                await m.top_up("0.02")
            assert not m.channel.uncertain_top_up  # refused, not lost: the channel's funding isn't in doubt
            deposits = {c["deposit"] for c in seller.channels.values()}
            with payment(agent_name="route-agent", idempotency_key="close", prev_hash=None) as closing:
                await m.close()
            return p.receipts, deposits, closing.receipts

    receipts, deposits, closing = asyncio.run(go())
    assert summary(receipts) == [("escrowed", "open", "0.05"), ("pending", "open", "0.01")]
    assert deposits == {50000} and closing == []  # a close makes no receipt: resolve_session records what moved


def test_a_top_up_in_its_own_block(shop):
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            await buy(m, seller.url, saved, "route-0")
            with payment(agent_name="route-agent", idempotency_key="more", prev_hash=head(saved)) as p:
                await m.top_up("0.02")
            saved += p.receipts
            return p.receipts, saved

    topped, saved = asyncio.run(go())
    assert summary(topped) == [("escrowed", "topUp", "0.02")]
    assert verify(list(map(d, saved)), [SIGNER.public_key()], checks=[MPPChecks()]).ok


def test_attach_points_a_session_at_the_session_manager():
    from mpp.methods.tempo import TempoAccount
    from mpp.methods.tempo import client as tempo
    from support.mpp_session import KEY

    with pytest.raises(TypeError, match="session_manager"):
        attach(SIGNER, [tempo.session(account=TempoAccount.from_key(KEY))], policy=NO_POLICY)


def test_the_ledger_counts_what_the_seller_got_and_what_escrow_holds(shop, tmp_path):
    from linkhash.provo.cli import main

    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            for i in range(3):
                await buy(m, seller.url, saved, f"route-{i}")
            seller.settle(m.channel_id)
            saved += resolve(saved, node)
            open_books = list(saved)
            await m.close()
        saved += resolve(saved, node)
        return open_books, saved

    def ledger(receipts):
        path = tmp_path / "receipts.jsonl"
        path.write_text("".join(json.dumps(d(r)) + "\n" for r in receipts))
        out = io.StringIO()
        with redirect_stdout(out):
            main(["ledger", str(path)])
        return out.getvalue()

    open_books, closed = asyncio.run(go())
    assert "spent 0.03 pathUSD" in ledger(open_books) and "held in escrow 0.02 pathUSD" in ledger(open_books)
    assert "spent 0.03 pathUSD" in ledger(closed) and "held in escrow" not in ledger(closed)


# ---- a mandate checks each deposit before it leaves ---------------------------------------


# ---- what MPPChecks catches ---------------------------------------------------------------


def _session(shop, requests=3):
    node, seller = shop

    async def go():
        saved: list = []
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            for i in range(requests):
                await buy(m, seller.url, saved, f"route-{i}")
            await m.close()
        return saved

    return list(map(d, asyncio.run(go())))


def _resign(r: dict, prev, **changes) -> dict:
    body = {k: v for k, v in r.items() if k not in ("receiptHash", "signature", "prevReceiptHash")}
    for path, value in changes.items():
        where = body
        *parents, last = path.split("__")
        for p in parents:
            where = where[p]
        where[last] = value
    return seal(body, prev, SIGNER)


def _relink(rs: list[dict]) -> list[dict]:
    out = []
    for r in rs:
        out.append(_resign(r, out[-1]["receiptHash"] if out else None))
    return out


def test_checks_catch_a_release_of_more_than_was_escrowed(shop):
    node, _ = shop
    rs = _session(shop)
    rs += map(d, resolve(rs, node))
    released = rs[-1]
    assert released["outcome"]["status"] == "released"
    more = Decimal(released["amountSettled"]["amount"]) + 1
    rs[-1] = _resign(released, rs[-2]["receiptHash"], amountSettled={**released["amountSettled"], "amount": str(more)})
    report = verify(rs, [SIGNER.public_key()], checks=[MPPChecks()])
    assert report.error is not None
    assert not report.ok and "more than its deposits" in report.error


def test_checks_catch_one_movement_recorded_by_two_instances(shop):
    """Two instances of one agent (one key, a chain each) both resolve the channel: one movement, two receipts. A
    settlement recorded twice shares its request's key (the core verify refuses a key settled twice); a release
    recorded twice is MPPChecks' to catch, across the two chains."""
    node, _ = shop
    rs = _session(shop)
    mine = rs + list(map(d, resolve(rs, node)))
    again = [r for r in map(d, resolve(rs, node)) if r["outcome"]["status"] == "released"]
    theirs = _relink([{**r, "receiptId": r["receiptId"] + "x"} for r in again])  # in their own chain
    assert verify(mine, [SIGNER.public_key()], checks=[MPPChecks()]).ok
    report = verify(mine + theirs, [SIGNER.public_key()], checks=[MPPChecks()])
    assert report.error is not None
    assert not report.ok and "recorded twice" in report.error and report.chains == 2


def test_checks_catch_a_voucher_its_signer_didn_t_sign(shop):
    rs = _session(shop)
    request = next(i for i, r in enumerate(rs) if r["railDetail"].get("sessionAction") == "voucher")
    rs[request] = _resign(rs[request], rs[request - 1]["receiptHash"], railDetail__cumulativeAmount="90000")
    rs[request + 1 :] = _relink_after(rs[request], rs[request + 1 :])
    report = verify(rs, [SIGNER.public_key()], checks=[MPPChecks()])
    assert report.error is not None
    assert not report.ok and "isn't signed by its channel's signer" in report.error


def test_checks_catch_running_totals_that_don_t_rise(shop):
    rs = _session(shop)
    first, second = [i for i, r in enumerate(rs) if r["outcome"]["status"] == "pending"][:2]
    repeated = rs[first]["railDetail"]
    rs[second] = _resign(
        rs[second],
        rs[second - 1]["receiptHash"],
        railDetail__cumulativeAmount=repeated["cumulativeAmount"],
        railDetail__voucherSignature=repeated["voucherSignature"],
    )
    rs[second + 1 :] = _relink_after(rs[second], rs[second + 1 :])
    report = verify(rs, [SIGNER.public_key()], checks=[MPPChecks()])
    assert report.error is not None
    assert not report.ok and "don't rise" in report.error


def _relink_after(before: dict, rest: list[dict]) -> list[dict]:
    out = []
    for r in rest:
        out.append(_resign(r, (out[-1] if out else before)["receiptHash"]))
    return out


def test_a_session_paid_through_apay(shop):
    """mpp.session(): pympp's session manager on Provo's transport, for apay: each request in its own call (its
    block), the deposit and vouchers as with blocks of your own; the close and resolve_session() as always. A quote
    is an MPP client's: a session pays by voucher."""
    from mpp.methods.tempo import TempoAccount
    from support.mpp_session import KEY

    from linkhash import provo
    from linkhash.provo.rails import mpp

    node, seller = shop

    async def go():
        saved: list = []
        async with mpp.session(
            SIGNER, policy=NO_POLICY, account=TempoAccount.from_key(KEY), max_deposit="0.1", rpc_url=node.url
        ) as m:
            for i in range(3):
                p = await provo.apay(
                    seller.url, rails=[m], agent_name="route-agent", idempotency_key=f"route-{i}", prev_hash=head(saved)
                )
                saved += p.receipts
            with pytest.raises(TypeError, match="pays by voucher"):
                await provo.aquote(seller.url, rails=[m])
            await m.close()  # pympp's own close: no block, no receipt
        saved += resolve(saved, node)
        return saved

    saved = asyncio.run(go())
    assert summary(saved) == [
        ("escrowed", "open", "0.05"),
        ("pending", "open", "0.01"),
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
        ("settled", "close", "0.03"),
        ("released", "close", "0.02"),
    ]
    assert verify(list(map(d, saved)), [SIGNER.public_key()], checks=[MPPChecks()]).ok


def test_a_session_request_s_block_gets_its_reply_from_the_rail(shop):
    """A session request in your own payment() block: MPP's session transport fills in p.response from the reply it
    passed on. Catches p.response left empty (no reply) unless you set it."""
    node, seller = shop

    async def go():
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            with payment(agent_name="route-agent", idempotency_key="route-reply", prev_hash=None) as p:
                await m.fetch(seller.url)
            await m.close()
        return p

    p = asyncio.run(go())
    assert p.response.status_code == 200 and p.response.json() == {"route": "ok"}


def test_two_apay_calls_at_once_on_one_session_pay_once_and_refuse_the_other_with_no_receipt(shop):
    """Two apay() calls at once through one mpp.session(): pympp's manager takes one request at a time, so the
    second is refused before anything is paid. That call returns (it doesn't raise) with pympp's RuntimeError in
    p.error and no receipt, and the one that paid is a chain that verifies. Catches the refusal raised out of apay(),
    or recorded as a receipt (a payment that never happened on the chain)."""
    from mpp.methods.tempo import TempoAccount
    from support.mpp_session import KEY

    from linkhash import provo
    from linkhash.provo.rails import mpp

    node, seller = shop

    async def go():
        async with mpp.session(
            SIGNER, policy=NO_POLICY, account=TempoAccount.from_key(KEY), max_deposit="0.1", rpc_url=node.url
        ) as m:
            both = await asyncio.gather(
                *(
                    provo.apay(
                        seller.url, rails=[m], agent_name="route-agent", idempotency_key=f"route-{i}", prev_hash=None
                    )
                    for i in range(2)
                )
            )
            await m.close()
        return both

    paid, refused = sorted(asyncio.run(go()), key=lambda p: p.error is not None)
    assert paid.error is None and summary(paid.receipts) == [("escrowed", "open", "0.05"), ("pending", "open", "0.01")]
    assert isinstance(refused.error, RuntimeError) and "already in flight" in str(refused.error)
    assert refused.receipts == []
    assert seller.served == 1  # the seller saw one paid request
    assert verify(list(map(d, paid.receipts)), [SIGNER.public_key()], checks=[MPPChecks()]).ok


@pytest.mark.parametrize("says", [None, {"txHash": 1.5}])
def test_a_deposit_refused_then_retried_under_a_policy_verifies(shop, says):
    """The first challenge was stale, and pympp pays the fresh one. Catches a receipt whose challenge isn't its offer's,
    and none at all when the second answer can't be read."""
    node, seller = shop
    seller.stale, seller.says = 1, says
    rules = policy(policy_id="p", budget={"pathUSD": "1"}, receipts=[])
    saved: list = []

    async def go():
        async with manager(session_transport(SIGNER, policy=rules), node) as m:
            await buy(m, seller.url, saved, "k1")
            seller.says = None

    asyncio.run(go())
    assert [d(r)["outcome"]["status"] for r in saved] == [
        "escrowed" if says is None else "settlement_unknown",
        "pending",
    ]
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error
    assert rules.left == {"pathUSD": "0.95"}


@pytest.mark.parametrize(
    "terms",
    [
        {"recipient": "0x" + "99" * 20},
        {"suggested": "500000"},  # ten times the deposit the policies allowed
        {"currency": "0x20c000000000000000000000b9537d11c60e8b50"},  # USDC on Tempo, for pathUSD
        {"chain": 4217},  # Tempo's mainnet, for its testnet
    ],
    ids=["payee", "amount", "token", "network"],
)
def test_a_retried_deposit_on_other_terms_than_were_decided_isn_t_sent(shop, terms):
    """The policies are asked once, about the first challenge's deposit. Catches a seller that calls it stale and asks
    for more, or for a deposit to another payee, in another token or on another network, in its second challenge."""
    node, seller = shop
    seller.stale = 1
    rules = policy(policy_id="p", budget={"pathUSD": "1"}, max_per_tx={"pathUSD": "0.05"}, receipts=[])
    saved: list = []

    def swap():
        for name, value in terms.items():
            setattr(seller, name, value)
        node.chain = seller.chain

    seller.on_stale = swap

    async def go():
        async with manager(session_transport(SIGNER, policy=rules), node, any_chain=True) as m:
            await buy(m, seller.url, saved, "k1", raises=Exception)

    asyncio.run(go())
    assert seller.channels == {}
    assert [d(r)["outcome"]["status"] for r in saved] == ["failed"] and rules.left == {"pathUSD": "1"}


def test_a_second_deposit_in_one_block_isn_t_sent(shop):
    """A block's policies are asked about one deposit. Catches a top-up sent in the block that opened the channel, which
    nothing decided and no limit counts."""
    node, seller = shop
    rules = policy(policy_id="p", budget={"pathUSD": "1"}, receipts=[])

    async def go():
        async with manager(session_transport(SIGNER, policy=rules), node, max_deposit="0.1") as m:
            with payment(agent_name="route-agent", idempotency_key="k1", prev_hash=None) as p:
                await m.fetch(seller.url)
                with pytest.raises(RuntimeError, match="403"):  # pympp's wording of a top-up that wasn't taken
                    await m.top_up("0.02")
            return p.receipts

    receipts = asyncio.run(go())
    assert [c["deposit"] for c in seller.channels.values()] == [50000]
    assert summary(receipts) == [("escrowed", "open", "0.05"), ("pending", "open", "0.01")]
    assert rules.left == {"pathUSD": "0.95"}


# ---- what the chain shows of a session ----------------------------------------------------


def _pay(shop, requests, *, saved, then=lambda m: None):
    """That many paid requests on one new channel, then then(manager), leaving the channel open."""
    node, seller = shop

    async def go():
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            for i in range(requests):
                await buy(m, seller.url, saved, f"route-{i}", raises=Exception)
            done = then(m)
            if done is not None:
                await done

    asyncio.run(go())


@pytest.mark.parametrize("mode", ["unheard", "reopened"])
def test_a_deposit_the_seller_took_without_saying_so_is_found_on_chain(shop, mode):
    """The deposit moved into escrow, but its reply never came, or was another 402 that names the channel as open.
    Catches it recorded as failed (nothing moved), or left unknown once the chain shows it."""
    node, seller = shop
    seller.mode = mode
    saved: list = []
    _pay(shop, 1, saved=saved)
    assert summary(saved)[0] == ("settlement_unknown", "open", "0.05")
    found = resolve(saved, node)
    assert summary(found) == [("escrowed", "open", "0.05")]
    deposit = d(found[0])
    assert deposit["railDetail"]["resolvesReceiptId"] == d(saved[0])["receiptId"]
    assert deposit["railReference"] == node.logs[0]["transactionHash"]
    assert verify(list(map(d, [*saved, *found])), [SIGNER.public_key()], checks=[MPPChecks()]).ok


def test_a_settlement_many_blocks_after_the_deposit_is_found(shop):
    """A node gives so many blocks of logs at a time (log_range). Catches only the first of them read, so that a
    settlement after it is never recorded."""
    node, seller = shop
    saved: list = []

    def later(m):
        node.block += 25
        seller.settle(m.channel_id)

    _pay(shop, 1, saved=saved, then=later)
    config = MPPConfig(rpc={CHAIN: node.url}, log_range=10)
    found = resolve_session(saved, prev_hash=head(saved), signer=SIGNER, config=config)
    assert summary(found) == [("settled", "settle", "0.01")]


def test_a_settlement_the_chain_took_back_isn_t_recorded(shop):
    """A node marks a log as removed when its block left the chain. Catches it recorded as money the seller got."""
    node, seller = shop
    saved: list = []
    _pay(shop, 1, saved=saved, then=lambda m: seller.settle(m.channel_id) and None)
    node.logs[-1]["removed"] = True
    assert resolve(saved, node) == []


def test_a_close_that_leaves_a_request_unsettled_resolves_it(shop):
    """The seller took two requests and settled one: the rest of the deposit came back, the second request's with it.
    Catches a release that doesn't say which request it ends, so that it stays open forever."""
    node, seller = shop
    saved: list = []

    def close(m):
        seller.channels[m.channel_id.lower()]["spent"] = 10000  # by its books, one request
        return m.close()

    _pay(shop, 2, saved=saved, then=close)
    found = resolve(saved, node)
    assert summary(found) == [("settled", "close", "0.01"), ("released", "close", "0.04")]
    settled, released = map(d, found)
    first, second = [d(r) for r in saved if d(r)["outcome"]["status"] == "pending"]
    assert settled["railDetail"]["resolvesReceiptId"] == first["receiptId"]
    assert released["railDetail"]["resolvesReceiptId"] == second["receiptId"]
    assert released["idempotencyKey"] == second["idempotencyKey"]
    assert verify(list(map(d, [*saved, *found])), [SIGNER.public_key()], checks=[MPPChecks()]).ok


def test_a_settlement_of_requests_no_receipt_records_is_still_recorded(shop):
    """An agent that stopped before it saved a request's receipt: the seller still settles it. Catches money that left
    the escrow with no receipt, or a receipt that says it resolves one it doesn't."""
    node, seller = shop
    saved: list = []

    async def go():
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node, max_deposit="0.1") as m:
            await buy(m, seller.url, saved, "route-0")
            seller.settle(m.channel_id)
            saved.extend(resolve(saved, node))
            await buy(m, seller.url, [], "route-1")  # its receipt is lost
            seller.settle(m.channel_id)

    asyncio.run(go())
    found = resolve(saved, node)
    assert summary(found) == [("settled", "settle", "0.01")]
    assert "resolvesReceiptId" not in d(found[0])["railDetail"] and d(found[0])["railDetail"]["settledTotal"] == "20000"
    assert verify(list(map(d, [*saved, *found])), [SIGNER.public_key()], checks=[MPPChecks()]).ok


def test_a_cheaper_request_after_a_lost_one_keeps_the_chain_whole(shop):
    node, seller = shop
    saved: list = []

    async def go():
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node) as m:
            await buy(m, seller.url, saved, "k1")
            seller.mode = "error"
            await buy(m, seller.url, saved, "k2", raises=Exception)
            seller.mode, seller.price = "ok", "5000"
            await buy(m, seller.url, saved, "k3", raises=Exception)

    asyncio.run(go())
    assert len(saved) == 4
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


@pytest.mark.parametrize("said", ["0.01", "", "20000.0", "0x4e20", "x", [1]])
def test_an_odd_accepted_total_doesn_t_break_the_chain(shop, said):
    """The seller's word may be anything, and verify() reads only its own total as one that must be a number."""
    node, seller = shop
    saved: list = []

    async def go():
        async with manager(session_transport(SIGNER, policy=NO_POLICY), node) as m:
            await buy(m, seller.url, saved, "k1")
            seller.says = {"acceptedCumulative": said}
            await buy(m, seller.url, saved, "k2", raises=Exception)  # pympp raises when it can't read it
            seller.says = None
            await buy(m, seller.url, saved, "k3")

    asyncio.run(go())
    assert len(saved) == 4
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error
