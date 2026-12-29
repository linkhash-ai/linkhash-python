"""x402's batch settlement, offline: the SDK's own client (BatchSettlementEvmScheme) pays through attach(), against
a seller speaking the scheme and a stand-in EVM node with the contract's events. A receipt for each money
movement: the deposit (escrowed) and each paid request (pending, with its voucher) in their payment() blocks; each
claim from escrow (settled) and what comes back (released) from the chain, when resolve_channel() is called. A
policy decides the deposit, at what it moves, before it's sent; X402Checks catches what the receipts show."""

import json
import logging
import sys
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from eth_account import Account
from support.values import present
from support.x402_batch import KEY, NET, BatchNode, BatchSeller
from x402 import x402ClientSync
from x402.mechanisms.evm.batch_settlement.client import BatchSettlementEvmScheme
from x402.mechanisms.evm.batch_settlement.constants import BATCH_SETTLEMENT_ADDRESS  # the SDK's escrow
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, payment, policy, seal, verify
from linkhash.provo.cli import main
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
    assert settled["offer"]["amount"]["amount"] == "0.03"  # what the three requests were for, by their offers
    assert released["outcome"]["finalityClass"] == "irreversible"
    assert resolve(saved, node) == []  # recorded once
    report = verify(saved, [SIGNER.public_key()], checks=[X402Checks()])
    assert report.ok, report.error


def test_each_claim_s_receipt_says_what_that_claim_moved(shop):
    """A claim's event gives what it moved and the channel's total so far. Catches one read as the other, which from the
    second claim on counts the first again."""
    node, seller, session = shop
    saved: list = []
    for i, requests in enumerate((1, 2)):
        for n in range(requests):
            buy(session, seller.url, saved, f"route-{i}-{n}")
        seller.claim(d(saved[0])["railDetail"]["channelId"])
    found = list(map(d, resolve(saved, node)))
    assert summary(found) == [("settled", "claim", "0.01"), ("settled", "claim", "0.02")]
    assert [r["railDetail"]["settledTotal"] for r in found] == ["10000", "30000"]
    report = verify([*map(d, saved), *found], [SIGNER.public_key()], checks=[X402Checks()])
    assert report.ok, report.error


def test_what_the_payer_withdrew_is_released_and_ends_the_requests_never_claimed(shop):
    """The receiver claimed one request of three, and the payer withdrew the rest. Catches a withdrawal that is never
    recorded, so its money still counts as spent, or that doesn't say it ends the requests nobody claimed."""
    node, seller, _ = shop
    session = paying_under(policy(policy_id="trip", budget={"USDC": "1"}, receipts=[]))
    saved: list = []
    buy(session, seller.url, saved, "route-0")
    cid = d(saved[0])["railDetail"]["channelId"]
    seller.claim(cid)
    for i in (1, 2):
        buy(session, seller.url, saved, f"route-{i}")
    seller.withdrawn(cid)
    found = list(map(d, resolve(saved, node)))
    assert summary(found) == [("settled", "claim", "0.01"), ("released", "withdraw", "0.04")]
    assert found[1]["railDetail"]["resolvesReceiptId"] == d(saved[-1])["receiptId"]
    assert found[1]["idempotencyKey"] == "route-2"
    chain = [*map(d, saved), *found]
    assert verify(chain, [SIGNER.public_key()], checks=[X402Checks()]).ok
    assert policy(policy_id="trip", budget={"USDC": "1"}, receipts=chain).spent == {"USDC": "0.01"}


def test_a_claim_of_requests_no_receipt_records_is_still_recorded(shop):
    """An agent that stopped before it saved a request's receipt: the receiver still claims it. Catches money that left
    the escrow with no receipt, or a receipt that says it resolves one it doesn't."""
    node, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "route-0")
    cid = d(saved[0])["railDetail"]["channelId"]
    seller.claim(cid)
    saved += resolve(saved, node)
    buy(session, seller.url, [], "route-1")  # its receipt is lost
    seller.claim(cid)
    found = list(map(d, resolve(saved, node)))
    assert summary(found) == [("settled", "claim", "0.01")]
    assert "resolvesReceiptId" not in found[0]["railDetail"] and found[0]["railDetail"]["settledTotal"] == "20000"
    assert verify([*map(d, saved), *found], [SIGNER.public_key()], checks=[X402Checks()]).ok


def test_a_claim_the_chain_took_back_isn_t_recorded(shop):
    """A node marks a log as removed when its block left the chain. Catches it recorded as money the receiver got."""
    node, seller, _ = shop
    saved = _channel(shop, requests=1)
    seller.claim(saved[0]["railDetail"]["channelId"])
    node.logs[-1]["removed"] = True
    assert resolve(saved, node) == []


def test_a_request_is_open_until_the_payer_could_take_the_deposit_back(shop):
    """The seller has the channel's withdraw delay (here 900 seconds) to claim a voucher. Catches a receipt that gives
    it another time."""
    _, seller, session = shop
    r = d(buy(session, seller.url, [], "route-0")[1])
    made, ended = (datetime.fromisoformat(r["timestamps"][k]) for k in ("createdAt", "finalAt"))
    until, second = datetime.fromisoformat(r["outcome"]["expiresAt"]), timedelta(seconds=1)  # a receipt may round it
    assert made + timedelta(seconds=900) - second <= until <= ended + timedelta(seconds=900) + second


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


def test_a_voucher_the_seller_refuses_on_an_open_channel_is_failed(shop):
    """Catches a fresh 402 read as the seller taking the voucher: a request recorded as owed, though it never paid."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "route-0")
    seller.mode = "refuse"
    (r,) = map(d, buy(session, seller.url, saved, "route-1", raises=Exception))
    assert (r["outcome"]["status"], r["railDetail"]["channelAction"]) == ("failed", "voucher")
    assert "acceptedCumulative" not in r["railDetail"]


def test_a_deposit_the_seller_took_without_naming_its_transaction_is_unknown_until_the_chain_shows_it(shop):
    """Catches a deposit recorded as escrowed with no transaction to show for it."""
    node, seller, session = shop
    seller.says = {"transaction": ""}
    saved: list = []
    buy(session, seller.url, saved, "route-0")
    assert summary(saved) == [("settlement_unknown", "deposit", "0.05"), ("pending", "voucher", "0.01")]
    assert d(saved[0])["railReference"] is None
    found = list(map(d, resolve(saved, node)))
    assert summary(found) == [("escrowed", "deposit", "0.05")]
    assert found[0]["railReference"] == node.logs[0]["transactionHash"]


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


def test_vouchers_that_can_t_be_checked_without_a_package_aren_t_called_broken(shop, tmp_path, monkeypatch, capsys):
    """Without the packages a voucher is checked with, verify() raises, saying what to install, and `provo verify`
    exits 2. Catches good receipts reported as BROKEN, which says someone changed them."""
    saved = _channel(shop)
    receipts, key = tmp_path / "receipts.jsonl", tmp_path / "agent.pub"
    receipts.write_text("".join(json.dumps(r) + "\n" for r in saved))
    key.write_bytes(SIGNER.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    command = ["verify", str(receipts), "--receipt-signer-key", str(key)]
    assert main(command) == 0 and "result:  OK" in capsys.readouterr().out
    monkeypatch.setitem(sys.modules, "eth_abi.abi", None)  # its import fails, as without it
    with pytest.raises(ImportError, match=r"voucher.*pip install \"x402\[evm\]"):
        verify(saved, [SIGNER.public_key()])
    assert main(command) == 2
    said = capsys.readouterr()
    assert "BROKEN" not in said.out and said.err.startswith("not checked: ") and "pip install" in said.err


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


def test_a_free_request_on_a_channel_keeps_the_chain_whole(shop):
    """Its voucher is for the running total as it was. Catches a chain that a seller breaks by asking for nothing."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    seller.price = "0"
    buy(session, seller.url, saved, "k2")
    totals = [d(r)["railDetail"].get("cumulativeAmount") for r in saved]
    assert totals[-1] == totals[-2] == "10000"
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


def test_a_request_below_zero_on_a_channel_isn_t_signed(shop):
    """Catches a voucher for less than the last, and resolve_channel() stopped by its missing price."""
    node, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    seller.price = "-5"
    buy(session, seller.url, saved, "k2", raises=Exception)
    assert d(saved[-1])["outcome"]["status"] == "failed" and "channelId" not in d(saved[-1])["railDetail"]
    seller.claim(next(iter(seller.channels)))
    config = X402Config(rpc={NET: node.url})
    made = resolve_channel([d(r) for r in saved], prev_hash=head(saved), signer=SIGNER, config=config)
    assert [d(r)["outcome"]["status"] for r in made] == ["settled"]


def test_a_request_after_a_lost_reply_keeps_the_chain_whole(shop):
    """The SDK signs the lost request's total again, since no answer moved it on. Catches a chain that one gateway
    error breaks for good. Two that were both accepted at one total are still found."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    seller.mode = "lost"
    buy(session, seller.url, saved, "k2")
    seller.mode = "ok"
    buy(session, seller.url, saved, "k3")
    assert [d(r)["outcome"]["status"] for r in saved] == ["escrowed", "pending", "settlement_unknown", "pending"]
    assert [d(r)["railDetail"]["cumulativeAmount"] for r in saved[2:]] == ["20000", "20000"]
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


@pytest.mark.parametrize("says", [{"extra": None}, {"extra": {}}, {"transaction": 1.5}, {"network": [1]}])
def test_an_answer_the_sdk_doesn_t_count_keeps_the_chain_whole(shop, says):
    """The seller took the request, but the SDK can't tell its total from the answer, so it signs that total again."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    seller.says = says
    buy(session, seller.url, saved, "k2")
    seller.says = None
    buy(session, seller.url, saved, "k3")
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


@pytest.mark.parametrize("price", ["5000", "0", "20000"])
@pytest.mark.parametrize("mode", ["gateway", "lost"])
def test_a_request_at_another_price_after_a_lost_one_keeps_the_chain_whole(shop, price, mode):
    """The SDK adds the new price to the last total it knows was taken, so the new total may be under the lost one's."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    seller.mode = mode
    buy(session, seller.url, saved, "k2")
    seller.mode, seller.price = "ok", price
    buy(session, seller.url, saved, "k3")
    assert d(saved[-1])["railDetail"]["cumulativeAmount"] == str(10000 + int(price))
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


def _on_channel(session, seller, saved, says):
    seller.says = says
    buy(session, seller.url, saved, f"k{len(saved)}", raises=Exception)  # the SDK raises on some
    seller.says = None
    buy(session, seller.url, saved, f"k{len(saved)}")


@pytest.mark.parametrize("charged", [None, 10000, "7000"])
def test_a_total_the_sdk_didn_t_count_isn_t_recorded_as_accepted(shop, charged):
    """The answer names the new total, but charges another amount than leads to it: the SDK stays where it was."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    state = {"channelState": {"chargedCumulativeAmount": "20000"}}
    _on_channel(session, seller, saved, {"extra": state if charged is None else {**state, "chargedAmount": charged}})
    assert "acceptedCumulative" not in d(saved[2])["railDetail"]
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


def test_a_seller_that_charges_less_than_signed_keeps_the_chain_whole(shop):
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    seller.says = {"extra": {"channelState": {"chargedCumulativeAmount": "17000"}, "chargedAmount": "7000"}}
    buy(session, seller.url, saved, "k2")
    seller.says, seller.price = None, "2000"
    buy(session, seller.url, saved, "k3")
    assert [d(r)["railDetail"]["cumulativeAmount"] for r in saved[1:]] == ["10000", "20000", "19000"]
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


@pytest.mark.parametrize("status", [200, 402])
def test_a_deposit_named_in_an_answer_the_sdk_can_t_read_keeps_its_transaction(shop, status):
    """Without it, resolve_channel() looks only at the chain's last blocks. A 402 beside it doesn't undo it."""
    _, seller, session = shop
    seller.says, seller.answers = {"network": [1]}, status
    saved: list = []
    buy(session, seller.url, saved, "k1")
    assert [d(r)["outcome"]["status"] for r in saved] == ["escrowed", "pending"]
    assert d(saved[0])["railReference"]


def test_a_deposit_that_never_arrived_isn_t_resolved_by_the_retry_s(shop):
    """Two deposits of one amount, the first lost on its way. Catches the second's transaction recorded twice."""
    node, seller, session = shop
    saved: list = []
    seller.mode = "gateway"
    buy(session, seller.url, saved, "k1")
    seller.mode = "ok"
    buy(session, seller.url, saved, "k2")
    seller.claim(next(iter(seller.channels)))
    made = resolve_channel(
        [d(r) for r in saved], prev_hash=head(saved), signer=SIGNER, config=X402Config(rpc={NET: node.url})
    )
    assert [d(r)["outcome"]["status"] for r in made] == ["settled"]
    report = verify([d(r) for r in [*saved, *made]], [SIGNER.public_key()])
    assert report.ok, report.error


@pytest.mark.parametrize("status", [200, 402, 500])
def test_a_refused_settlement_s_total_isn_t_recorded_as_accepted(shop, status):
    """The SDK keeps its old total after `success: false`, whatever total the answer names, and signs the same again."""
    _, seller, session = shop
    saved: list = []
    buy(session, seller.url, saved, "k1")
    state = {"channelState": {"chargedCumulativeAmount": "20000"}, "chargedAmount": "10000"}
    seller.says = {"success": False, "errorReason": "settlement_pending", "transaction": "", "extra": state}
    seller.answers = status
    buy(session, seller.url, saved, "k2", raises=Exception)
    seller.says, seller.answers = None, 200
    buy(session, seller.url, saved, "k3")
    assert "acceptedCumulative" not in d(saved[2])["railDetail"]
    report = verify([d(r) for r in saved], [SIGNER.public_key()])
    assert report.ok, report.error


@pytest.mark.parametrize("back", [False, True])
def test_a_first_deposit_whose_answer_was_lost_is_found_before_the_second(shop, back):
    """Only the second names its transaction. Catches a search that starts there, and so never finds the first."""
    node, seller, session = shop
    saved: list = []
    seller.mode = "lost"
    buy(session, seller.url, saved, "k1")
    seller.mode = "ok"
    buy(session, seller.url, saved, "k2")
    channel = next(iter(seller.channels))
    seller.claim(channel)
    if back:
        seller.refund(channel)
    made = resolve_channel(
        [d(r) for r in saved], prev_hash=head(saved), signer=SIGNER, config=X402Config(rpc={NET: node.url})
    )
    statuses = [d(r)["outcome"]["status"] for r in made]
    assert statuses[:2] == ["escrowed", "settled"] and ("released" in statuses) == back
    report = verify([d(r) for r in [*saved, *made]], [SIGNER.public_key()])
    assert report.ok, report.error
