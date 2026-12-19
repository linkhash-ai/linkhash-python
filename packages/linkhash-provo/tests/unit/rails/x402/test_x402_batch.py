"""x402's batch settlement, offline: the SDK's own client (BatchSettlementEvmScheme) pays through attach(), against
a seller speaking the scheme and a stand-in EVM node with the contract's events. A receipt for each money
movement: the deposit (escrowed) and each paid request (pending, with its voucher) in their payment() blocks; each
claim from escrow (settled) and what comes back (released) from the chain, when resolve_channel() is called. A
policy decides the deposit, at what it moves, before it's sent; X402Checks catches what the receipts show."""

import logging
from decimal import Decimal

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.values import present
from support.x402_batch import KEY, NET, BatchNode, BatchSeller
from x402 import x402ClientSync
from x402.mechanisms.evm.batch_settlement.client import BatchSettlementEvmScheme
from x402.mechanisms.evm.batch_settlement.constants import BATCH_SETTLEMENT_ADDRESS  # the SDK's escrow
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, payment, policy, seal, verify
from linkhash.provo.rails.x402 import X402Checks, X402Config, attach, resolve_channel

SIGNER = LocalSigner(bytes(range(32)))


@pytest.fixture
def shop():
    node = BatchNode()
    seller = BatchSeller(node)  # 0.01 USDC a request
    yield node, seller, paying_under(NO_POLICY)
    seller.close()
    node.close()


def paying_under(policy):
    """A client of its own for the payer's channel, attached with the policy its payments are decided by."""
    client = x402ClientSync()
    client.register(NET, BatchSettlementEvmScheme(EthAccountSigner(Account.from_key(KEY))))
    return attach(SIGNER, client, policy=policy)


def d(r) -> dict:
    return r if isinstance(r, dict) else r.to_dict()


def head(saved):
    return d(saved[-1])["receiptHash"] if saved else None


def buy(session, url, saved, key, *, raises=None) -> list:
    """One paid request in its own block; its receipts, appended to saved."""
    p = None
    try:
        with payment(agent_name="route-agent", idempotency_key=key, prev_hash=head(saved)) as p:
            session.get(url)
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
        out.append((r["outcome"]["status"], r["railDetail"].get("channelAction"), amount.get("amount")))
    return out


def resolve(saved, node):
    return resolve_channel(saved, prev_hash=head(saved), signer=SIGNER, config=X402Config(rpc={NET: node.url}))


def _channel(shop, requests=3) -> list[dict]:
    _, seller, session = shop
    saved: list = []
    for i in range(requests):
        buy(session, seller.url, saved, f"route-{i}")
    return list(map(d, saved))


def test_a_node_that_names_no_latest_block_reads_as_unreachable(shop, caplog):
    """A node that answers eth_blockNumber with null can't say where the chain is: resolve_channel skips the channel and
    logs why, as for a node it can't reach. Catches a TypeError raised instead, which stops every other channel too."""
    node, _, _ = shop
    saved = _channel(shop, requests=1)
    node.no_latest_block = True
    with caplog.at_level(logging.WARNING):
        assert resolve(saved, node) == []
    assert "named no latest block" in caplog.text


def test_a_channel_from_deposit_to_refund(shop):
    node, seller, _ = shop
    saved = _channel(shop)
    assert summary(saved) == [
        ("escrowed", "deposit", "0.05"),  # the deposit the scheme sized: 5 requests' worth
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
    ]
    cid = saved[0]["railDetail"]["channelId"]
    assert resolve(saved, node) == []  # nothing has happened on-chain since
    seller.claim(cid)
    saved += map(d, resolve(saved, node))
    seller.refund(cid)
    saved += map(d, resolve(saved, node))
    assert summary(saved[4:]) == [("settled", "claim", "0.03"), ("released", "refund", "0.02")]
    settled, released = saved[4], saved[5]
    assert settled["railDetail"]["resolvesReceiptId"] == saved[3]["receiptId"]  # the last request it covers
    assert settled["railDetail"]["settledTotal"] == "30000" and settled["railReference"].startswith("0x")
    assert released["outcome"]["finalityClass"] == "irreversible"
    assert resolve(saved, node) == []  # recorded once
    report = verify(saved, [SIGNER.public_key()], checks=[X402Checks()])
    assert report.ok, report.error


def test_the_block_s_two_receipts_link_and_carry_the_evidence(shop):
    node, seller, session = shop
    saved: list = []
    deposit, request = map(d, buy(session, seller.url, saved, "route-0"))
    assert request["prevReceiptHash"] == deposit["receiptHash"]
    dd, rd = deposit["railDetail"], request["railDetail"]
    assert deposit["railReference"] == node.logs[0]["transactionHash"] == dd["txHash"]
    assert (
        dd["channelAction"] == "deposit"
        and dd["amountAtomic"] == "50000"
        and dd["escrow"] == str(BATCH_SETTLEMENT_ADDRESS)
    )
    assert (
        rd["channelAction"] == "voucher" and rd["cumulativeAmount"] == "10000" and rd["acceptedCumulative"] == "10000"
    )
    assert rd["channelId"] == dd["channelId"] and rd["payerAuthorizer"] == Account.from_key(KEY).address
    assert request["outcome"]["pendingReason"] == "counterparty"
    assert deposit["verdict"] is None or deposit["verdict"]["kind"] == "allow"
    nxt = list(map(d, buy(session, seller.url, saved, "route-1")))
    assert [r["railDetail"]["channelAction"] for r in nxt] == ["voucher"]  # a voucher alone: one receipt
    assert nxt[0]["railDetail"]["cumulativeAmount"] == "20000"


def test_a_deposit_the_budget_refuses_is_never_sent(shop):
    node, seller, _ = shop
    saved: list = []
    session = paying_under(policy(policy_id="trip", budget={"USDC": "0.02"}, receipts=[]))
    buy(session, seller.url, saved, "route-0", raises=PolicyBlocked)
    (r,) = map(d, saved)
    assert r["outcome"]["status"] == "policy_blocked" and r["intent"]["maxMoney"]["amount"] == "0.05"
    assert node.logs == [] and seller.channels == {}  # nothing moved, nothing reached the seller


def test_a_policy_counts_the_deposit_once_and_gives_the_release_back(shop):
    node, seller, _ = shop
    saved: list = []
    session = paying_under(policy(policy_id="trip", budget={"USDC": "1"}, receipts=[]))  # one client: one channel
    for i in range(3):
        buy(session, seller.url, saved, f"route-{i}")
    cid = d(saved[0])["railDetail"]["channelId"]
    seller.claim(cid)
    seller.refund(cid)
    saved += resolve(saved, node)
    limits = policy(policy_id="trip", budget={"USDC": "1"}, receipts=[d(r) for r in saved])
    assert limits.spent == {"USDC": "0.03"}  # 0.05 escrowed, 0.02 back: what the seller got


def test_a_lost_reply_after_a_deposit_is_found_on_chain(shop):
    node, seller, session = shop
    seller.mode = "lost"
    saved: list = []
    buy(session, seller.url, saved, "route-0", raises=Exception)
    assert [s[0] for s in summary(saved)] == ["settlement_unknown", "settlement_unknown"]
    found = list(map(d, resolve(saved, node)))
    assert summary(found) == [("escrowed", "deposit", "0.05")]
    assert found[0]["railDetail"]["resolvesReceiptId"] == d(saved[0])["receiptId"]


def test_a_deposit_pending_at_the_facilitator_stays_open_and_is_found_on_chain(shop):
    """settlement_pending, naming the deposit's transaction: it may land, so neither receipt is final."""
    node, seller, session = shop
    seller.mode = "pending"
    saved: list = []
    buy(session, seller.url, saved, "route-0", raises=Exception)
    deposit = d(saved[0])
    assert [s[0] for s in summary(saved)] == ["settlement_unknown", "settlement_unknown"]
    assert deposit["railReference"] == node.logs[0]["transactionHash"]
    found = list(map(d, resolve(saved, node)))
    assert summary(found) == [("escrowed", "deposit", "0.05")]


def test_the_seller_refusing_the_deposit_took_its_voucher_too(shop):
    node, seller, session = shop
    seller.mode = "refuse"
    saved: list = []
    buy(session, seller.url, saved, "route-0", raises=Exception)
    (r,) = map(d, saved)
    assert r["outcome"]["status"] == "failed" and r["railDetail"]["channelAction"] == "deposit"
    assert node.logs == []


def _resign(r: dict, prev, **changes) -> dict:
    body = {k: v for k, v in r.items() if k not in ("receiptHash", "signature", "prevReceiptHash")}
    for path, value in changes.items():
        where = body
        *parents, last = path.split("__")
        for p in parents:
            where = where[p]
        where[last] = value
    return seal(body, prev, SIGNER)


def _relink_after(before: dict, rest: list[dict]) -> list[dict]:
    out = []
    for r in rest:
        out.append(_resign(r, (out[-1] if out else before)["receiptHash"]))
    return out


def test_checks_catch_a_voucher_its_signer_didn_t_sign(shop):
    rs = _channel(shop)
    request = next(i for i, r in enumerate(rs) if r["railDetail"].get("channelAction") == "voucher")
    rs[request] = _resign(rs[request], rs[request - 1]["receiptHash"], railDetail__cumulativeAmount="90000")
    rs[request + 1 :] = _relink_after(rs[request], rs[request + 1 :])
    report = verify(rs, [SIGNER.public_key()], checks=[X402Checks()])
    assert report.error is not None
    assert not report.ok and "isn't signed by its channel's payer authorizer" in report.error


def test_checks_catch_a_release_of_more_than_was_escrowed(shop):
    node, seller, _ = shop
    rs = _channel(shop)
    cid = rs[0]["railDetail"]["channelId"]
    seller.claim(cid)
    seller.refund(cid)
    rs += map(d, resolve(rs, node))
    released = rs[-1]
    assert released["outcome"]["status"] == "released"
    more = Decimal(released["amountSettled"]["amount"]) + 1
    rs[-1] = _resign(released, rs[-2]["receiptHash"], amountSettled={**released["amountSettled"], "amount": str(more)})
    report = verify(rs, [SIGNER.public_key()], checks=[X402Checks()])
    assert report.error is not None
    assert not report.ok and "more than its deposits" in report.error


def test_a_channel_paid_through_provo_pay(shop):
    """provo.pay through the batch-settlement client: each request in its own call, the same receipts as blocks of
    your own (the deposit with the first, then a voucher each), and what the escrow did read the same way."""
    from linkhash import provo

    node, seller, session = shop
    saved: list = []
    for i in range(3):
        p = provo.pay(
            seller.url, rails=[session], agent_name="route-agent", idempotency_key=f"route-{i}", prev_hash=head(saved)
        )
        saved += map(d, p.receipts)
    assert summary(saved) == [
        ("escrowed", "deposit", "0.05"),
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
        ("pending", "voucher", "0.01"),
    ]
    cid = saved[0]["railDetail"]["channelId"]
    seller.claim(cid)
    saved += map(d, resolve(saved, node))
    seller.refund(cid)
    saved += map(d, resolve(saved, node))
    assert summary(saved[4:]) == [("settled", "claim", "0.03"), ("released", "refund", "0.02")]
    assert verify(saved, [SIGNER.public_key()], checks=[X402Checks()]).ok
