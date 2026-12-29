"""attach() + payment(): one payment, one receipt, linked to the previous one.
Offline: a stub seller answers like a real one, the SDK signs locally. A test pays
through requests (x402ClientSync); the ones whose answer depends on the client (how
a payment is made, refused or lost) run on httpx (the async x402Client) too: BOTH."""

import asyncio
import threading

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from datetime import UTC, datetime, timedelta

import httpx
import requests
from eth_account import Account
from support.clock import into_the_next_second
from support.rpc_node import NodeError, RpcNode, down_url
from support.servers import stop
from support.toncenter import toncenter
from support.values import present
from support.x402_seller import OTHER, PAYTO, TX, USDC
from x402 import x402Client, x402ClientSync
from x402.http.clients import wrapRequestsWithPayment
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, verify
from linkhash.provo.rails.x402 import X402Checks, X402Config, attach, payment
from linkhash.provo.spec.verdicts import deciding

KEY = LocalSigner(bytes(range(32)))
LOOP = asyncio.new_event_loop()
FLAVOUR = "requests"


@pytest.fixture(autouse=True)
def flavour(request):
    """The client a test pays through: requests, unless it asks for both (BOTH) or the async one (ASYNC)."""
    global FLAVOUR
    FLAVOUR = getattr(request, "param", "requests")
    yield FLAVOUR


BOTH = pytest.mark.parametrize("flavour", ["requests", "httpx"], indirect=True)  # the sync client, and the async one
ASYNC = pytest.mark.parametrize("flavour", ["httpx"], indirect=True)


class _Drive:
    """Drives the httpx.AsyncClient attach returned, from these sync tests."""

    def __init__(self, http):
        self.http = http

    def get(self, url):
        return LOOP.run_until_complete(self.http.get(url))


def _with_schemes[C: (x402Client, x402ClientSync)](client: C, controls, scheme: str) -> C:
    if scheme == "upto":
        from x402.mechanisms.evm.upto.client import UptoEvmScheme

        client.register("eip155:*", UptoEvmScheme(EthAccountSigner(Account.create())))
    else:
        register_exact_evm_client(client, EthAccountSigner(Account.create()))
    if controls is not None:
        client.set_spend_controls(controls)
    return client


def setup(controls=None, scheme="exact", **kw):
    if FLAVOUR == "httpx":
        return _Drive(attach(KEY, _with_schemes(x402Client(), controls, scheme), policy=NO_POLICY, **kw))
    return attach(KEY, _with_schemes(x402ClientSync(), controls, scheme), policy=NO_POLICY, **kw)


def pay(session, url, key="k1", prev=None):
    with payment(agent_name="test-agent", idempotency_key=key, prev_hash=prev) as p:
        try:
            p.response = session.get(url)
        except Exception as e:  # the SDK raises when it refuses; the receipt is set anyway
            p.response = e
    return p


@BOTH
@pytest.mark.parametrize("version", [2, 1])
def test_a_paid_request_gives_one_signed_receipt(seller, version):
    seller.version = version
    p = pay(setup(), seller.url)
    assert isinstance(p.response.raw, (requests.Response, httpx.Response))  # the paid answer, either client's own
    assert p.response.status_code == 200 and seller.paid == 1
    assert p.receipt is not None
    d = p.receipt.to_dict()
    assert d["outcome"]["status"] == "settled" and d["railReference"] == TX
    assert d["amountSettled"] == {"amount": "0.01", "currency": "USDC"}
    assert d["prevReceiptHash"] == "genesis" and d["idempotencyKey"] == "k1"
    assert d["intent"]["to"] == {"url": seller.url} and d["offer"]["payTo"] == PAYTO  # the URL you requested
    assert d["agent"]["name"] == "test-agent" and d["attempt"] == {"attemptNo": 1, "rail": "x402"}
    assert d["intent"]["maxMoney"] == {"amount": "0.01", "currency": "USDC"}  # the signed amount
    assert d["offer"]["offerRef"].startswith("sha256:")
    assert d["offer"]["network"] == ("base-sepolia" if version == 1 else "eip155:84532")  # as the seller named it
    assert d["verdict"]["kind"] == "allow"  # the SDK's controls let it through: their decision, the only one
    (v,) = d["verdict"]["decisions"]
    assert v["kind"] == "allow" and v["decisionId"].startswith("dec_") and v["policyMode"] == "local"
    assert v["policyId"] is None and v["decisionToken"] is None  # the rail's own controls: no policy, no token
    assert d["timestamps"]["policyAt"] is not None and set(v) == {
        "kind",
        "decisionId",
        "policyId",
        "policyMode",
        "policyVersion",
        "reasons",
        "decisionToken",
    }
    assert d["amountReported"] is None and d["anomalies"] is None  # the stub reports no amount
    assert d["railDetail"]["sdkSpendControls"] is True
    assert verify([d], [KEY.public_key()]).ok


# PRF §3.1: every normative key is present, even when null (main's field list, plus PRF 1.0's additions)
PRF_KEYS = {
    "assurance",  # optional in PRF (§8.6): the library says each receipt it writes is linked
    "schemaVersion",
    "receiptId",
    "idempotencyKey",
    "agent",
    "principal",
    "intent",
    "offer",
    "verdict",
    "attempt",
    "outcome",
    "amountSettled",
    "railReference",
    "amountReported",
    "anomalies",
    "railDetail",
    "timestamps",
    "latencyMs",
    "prevReceiptHash",
    "receiptHash",
    "signature",
}
NESTED = {
    "agent": {"name", "keyFingerprint", "signer"},
    "intent": {"to", "maxMoney", "purposeHash", "mandateRef", "mandate"},
    "offer": {"amount", "rail", "offerRef", "expires", "network", "payTo"},
    "timestamps": {"createdAt", "policyAt", "railSubmittedAt", "finalAt"},
}


def test_each_receipt_links_to_the_one_you_pass(seller):
    session = setup()
    first = pay(session, seller.url, "k1").receipt
    assert first is not None
    second = pay(session, seller.url, "k2", prev=first.receipt_hash).receipt
    assert second is not None
    assert second.prev_hash == first.receipt_hash
    assert verify([first.to_dict(), second.to_dict()], [KEY.public_key()]).ok


@BOTH
@pytest.mark.parametrize(
    "mode,price,status,code,stage",
    [
        ("ok", "10000", "settled", None, "settle"),
        ("fail", "10000", "failed", "insufficient_funds", "settle"),
        ("pending", "10000", "pending", None, "submit"),  # settlement_pending, naming its transaction: POV §5.1
        ("refuse", "10000", "failed", "credential_invalid", "validate"),
        ("lost", "10000", "settlement_unknown", "rail_unavailable", "submit"),
        ("ok", "2000000", "policy_blocked", "policy_denied", "validate"),  # over the SDK's cap: never signed
    ],
    ids=["settled", "failed", "pending", "refused", "lost", "policy_blocked"],
)
def test_what_the_seller_answered_becomes_the_outcome_on_a_receipt_with_every_prf_field(
    seller, mode, price, status, code, stage
):
    seller.mode, seller.price = mode, price
    d = present(pay(setup(), seller.url).receipt).to_dict()
    o = d["outcome"]
    assert (o["status"], (o.get("error") or {}).get("code"), o["stage"]) == (status, code, stage)
    assert set(d) == PRF_KEYS, set(d) ^ PRF_KEYS  # every field, null when unknown
    for key, inner in NESTED.items():
        if d[key] is not None:
            assert set(d[key]) == inner, (key, set(d[key]) ^ inner)
    assert d["schemaVersion"] == "prf/1.0" and d["principal"] is None
    assert d["intent"]["purposeHash"] is None and d["intent"]["mandateRef"] is None


def test_a_version_1_offer_never_says_permit2(seller):
    """The SDK ignores the seller's assetTransferMethod in version 1 and signs EIP-3009: the offer says no other."""
    seller.version = 1
    seller.extra = {"name": "USDC", "version": "2", "assetTransferMethod": "permit2"}
    p = pay(setup(), seller.url)
    assert p.receipt is not None and p.receipt.status == "settled"
    r = p.receipt.to_dict()
    assert r["railDetail"]["transferMethod"] == "eip3009" and "transferMethod" not in r["offer"]


@BOTH
def test_a_lost_reply_receipt_records_what_the_chain_needs(seller):
    seller.mode = "lost"
    p = pay(setup(), seller.url)
    assert p.receipt is not None
    x = p.receipt.to_dict()["railDetail"]
    assert p.receipt.status == "settlement_unknown" and not hasattr(p, "lookup")
    assert x["transferMethod"] == "eip3009" and x["nonce"].startswith("0x") and x["payTo"] == PAYTO
    assert x["asset"] == USDC and x["amountAtomic"] == "10000" and x["validBefore"] > 0 and "dropped" not in x


# The standard EVM names the lookups ask a node for, as the chain knows them: a stand-in node answers only these, so
# a lookup that asks with the wrong selector, topic or contract finds nothing, as on a real chain.
AUTHORIZATION_STATE = "0xe94a0102"  # authorizationState(address,bytes32), EIP-3009
NONCE_BITMAP = "0x4fe02b44"  # nonceBitmap(address,uint256), Permit2
AUTHORIZATION_USED = "0x98de503528ee59b575ef0c0a2576a82497bfc029a5685b209e9ec333479b10a5"  # its event
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"  # ERC-20's Transfer event
PERMIT2 = "0x000000000022D473030F116dDEE9F6B43aC78BA3"  # Permit2's canonical deployment


# Transaction hashes, as a node gives them (32 bytes of hex)
EARLIER, OURS, UNREAD, ANOTHER = ("0x" + b * 32 for b in ("e1", "0c", "dd", "07"))


def _addresses(query: dict) -> list:
    """A log query's address: one, or a list of them (JSON-RPC takes both; web3 sends a list)."""
    found = query.get("address")
    return found if isinstance(found, list) else [found]


def _padded(address: str) -> str:
    return "0x" + address[2:].lower().rjust(64, "0")


@pytest.fixture
def node():
    """Starts a stand-in node answering from a function of (method, params); X402Config(rpc=) points at node.url."""
    started = []

    def start(answer):
        started.append(RpcNode(answer))
        return started[-1]

    yield start
    for n in started:
        n.close()


def _rpc(n, network="eip155:84532"):
    return X402Config(rpc={network: n.url})


class _Chain:
    """Stands in for an EVM node with 2-second blocks: the payment was sent at
    block SENT_BLOCK and settled two blocks later; the newest block is `behind`
    blocks after that. Answers authorizationState, block timestamps and logs
    (only for a range that holds the settlement, and of at most 100 blocks, as Base Sepolia's public node)."""

    SENT_BLOCK = 200_000

    def __init__(self, used, sent_epoch, behind=50, tx=TX):
        self.used, self.sent, self.behind, self.tx, self.calls = used, sent_epoch, behind, tx, []

    def __call__(self, method, params):
        self.calls.append(method)
        if method == "eth_call":
            if not (params[0]["to"] == USDC and params[0]["data"].startswith(AUTHORIZATION_STATE)):
                raise NodeError("execution reverted")
            return "0x" + ("1" if self.used else "0").rjust(64, "0")
        if method == "eth_blockNumber":
            return hex(self.SENT_BLOCK + self.behind)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(int(self.sent + 2 * (int(params[0], 16) - self.SENT_BLOCK)))}
        if method == "eth_getLogs":
            frm, to, at = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16), self.SENT_BLOCK + 2
            if to - frm >= 100:
                raise NodeError("query exceeds max block range 100")
            ours = USDC in _addresses(params[0]) and params[0]["topics"][0] == AUTHORIZATION_USED
            # AuthorizationUsed: both its fields are indexed, so its data is empty ("0x")
            return [{"transactionHash": self.tx, "data": "0x"}] if ours and self.used and frm <= at <= to else []
        raise AssertionError(method)


class _PrunedChain(_Chain):
    """A public node that has pruned everything older than shortly before the payment."""

    def __call__(self, method, params):
        if method == "eth_getBlockByNumber" and int(params[0], 16) < self.SENT_BLOCK - 5_000:
            raise NodeError("pruned history unavailable")
        return super().__call__(method, params)


def _sent(receipt) -> float:
    from datetime import datetime

    return datetime.fromisoformat(receipt.to_dict()["timestamps"]["railSubmittedAt"].replace("Z", "+00:00")).timestamp()


def _unknown(seller):
    seller.mode = "lost"
    first = pay(setup(), seller.url, key="k-first").receipt  # something before it in the chain
    seller.mode = "lost"
    assert first is not None
    return first, pay(setup(), seller.url, key="k-lost", prev=first.receipt_hash).receipt


@pytest.mark.parametrize(
    "used, expired, status", [(True, False, "settled"), (False, True, "failed"), (False, False, None)]
)
def test_resolve_reads_the_receipt_alone(seller, node, used, expired, status):
    from linkhash.provo.rails.x402 import resolve

    first, unknown = _unknown(seller)
    chain = _Chain(used, _sent(unknown), behind=100_000 if expired else 50)  # expired: by the chain's clock
    n = node(chain)
    assert unknown is not None
    r = resolve(
        unknown,
        prev_hash=unknown.receipt_hash,
        signer=KEY,
        config=_rpc(n),
    )
    assert seller.paid == 2  # resolving never pays again
    if status is None:  # the chain can't tell yet: no new receipt
        assert r is None
        return
    assert r is not None
    d = r.to_dict()
    assert d["outcome"]["status"] == status and "resolves" not in d
    assert (
        d["railDetail"]["resolvesReceiptId"] == unknown.receipt_id and d["railDetail"]["resolvesVia"] == "chain_query"
    )
    assert d["agent"]["name"] == unknown.to_dict()["agent"]["name"] and d["verdict"] is None
    u = unknown.to_dict()  # a resolution is the same payment's: its intent, offer, rail and submission time
    assert (d["intent"], d["offer"], d["attempt"]["rail"]) == (u["intent"], u["offer"], "x402")
    assert d["timestamps"]["railSubmittedAt"] == u["timestamps"]["railSubmittedAt"]
    if status == "settled":
        assert d["railReference"] == TX and d["amountSettled"] == {"amount": "0.01", "currency": "USDC"}
    else:  # unused and expired: nothing moved, nor can
        assert (d["outcome"]["error"]["code"], d["outcome"]["stage"]) == ("credential_expired", "authorize")
    assert first is not None
    chain = [first.to_dict(), unknown.to_dict(), d]
    assert verify(chain, [KEY.public_key()]).ok and verify(chain, [KEY.public_key()], checks=[X402Checks()]).ok
    # a window of a chain verified before may resolve a receipt before it; a chain from its start may not
    assert verify([d], [KEY.public_key()], checks=[X402Checks()], continue_from=[d["prevReceiptHash"]]).ok
    from linkhash.provo import seal

    orphan = seal({k: v for k, v in d.items() if k not in ("receiptHash", "signature", "prevReceiptHash")}, None, KEY)
    report = verify([orphan], [KEY.public_key()], checks=[X402Checks()])
    assert report.error is not None
    assert not report.ok and "x402: " in report.error


def test_a_lost_v1_reply_resolves_with_the_rpc_keyed_by_caip2(seller, node):
    """A v1 receipt names its network "base-sepolia"; X402Config.rpc is keyed by CAIP-2."""
    from linkhash.provo.rails.x402 import resolve

    seller.version = 1
    _, unknown = _unknown(seller)
    assert unknown is not None
    assert unknown.to_dict()["railDetail"]["network"] == "base-sepolia"
    chain = _Chain(True, _sent(unknown))
    n = node(chain)
    config = _rpc(n)
    r = resolve(unknown, prev_hash=unknown.receipt_hash, signer=KEY, config=config)
    assert r is not None and r.status == "settled" and r.to_dict()["railReference"] == TX


def test_expiry_is_read_from_the_chain_s_clock_not_ours(seller, node):
    """By this machine's clock the authorization expired long ago, but the node's newest block is from before then: it
    may still be used in a block the node hasn't seen. Not failed: ask again later."""
    from linkhash.provo.rails.x402 import resolve

    seller.valid_for = -1000  # its window ended 1000 s ago, by this clock (validBefore = now - 1000)
    _, unknown = _unknown(seller)
    chain = _Chain(False, _sent(unknown) - 10_000, behind=10)  # the chain's clock: its newest block 10,000 s back
    n = node(chain)
    assert unknown is not None
    assert resolve(unknown, prev_hash=unknown.receipt_hash, signer=KEY, config=_rpc(n)) is None


def test_resolve_without_an_rpc_says_so(seller):
    """No RPC for the payment's network is a setup mistake: it raises, saying what to give. Catches None returned
    instead, which also means "the chain can't tell yet", and so reads as "ask again later" forever."""
    import pytest

    from linkhash.provo.rails.x402 import resolve

    _, unknown = _unknown(seller)
    with pytest.raises(ValueError, match="no RPC for eip155:84532: give X402Config"):
        assert unknown is not None
        resolve(unknown, prev_hash=unknown.receipt_hash, signer=KEY)


def test_resolve_ignores_a_receipt_that_is_not_unknown(seller):
    from linkhash.provo.rails.x402 import resolve

    r = pay(setup(), seller.url).receipt
    assert r is not None
    assert r.status == "settled" and resolve(r, prev_hash=r.receipt_hash, signer=KEY) is None


@BOTH
def test_an_sdk_spend_control_refusal_is_policy_blocked_and_its_error_still_reaches_you(seller):
    seller.price = "2000000"  # 2 USDC: over the SDK's default $1 cap
    p = pay(setup(), seller.url)
    assert isinstance(p.response.raw, Exception) and "spend_controls" in str(p.response.raw) and seller.paid == 0
    assert p.receipt is not None
    d = p.receipt.to_dict()
    o, v = d["outcome"], d["verdict"]
    assert (o["status"], o["error"]["code"], o["stage"]) == ("policy_blocked", "policy_denied", "validate")
    assert v["kind"] == "deny" and present(deciding(v))["reasons"] == ["over your SDK cap per payment"]
    assert o["decisionId"] == present(deciding(v))["decisionId"] and d["timestamps"]["policyAt"] is not None
    assert d["intent"]["maxMoney"] is None  # nothing was signed
    assert d["railDetail"]["refusedBy"] == "x402_sdk" and verify([d], [KEY.public_key()]).ok


def test_with_the_sdk_controls_off_there_is_no_verdict(seller):
    d = present(pay(setup(sdk_spend_controls=False), seller.url).receipt).to_dict()
    assert d["verdict"] is None and d["timestamps"]["policyAt"] is None


def test_the_x402_checks_catch_what_the_core_verify_cannot_read(seller):
    """A resolution pointing at a settled receipt breaks PRF §3.3; only x402's checks read railDetail."""
    from linkhash.provo import seal

    good = present(pay(setup(), seller.url).receipt).to_dict()
    body = {k: v for k, v in good.items() if k not in ("receiptHash", "signature", "prevReceiptHash")}
    body = {
        **body,
        "receiptId": "rcpt_forged",
        "outcome": {
            "status": "failed",
            "stage": "settle",
            "finalityClass": "none",
            "error": {"code": "counterparty_rejected", "retryable": False, "retryAction": "escalate_human"},
        },
        "amountSettled": None,
        "railReference": None,
        "railDetail": {**good["railDetail"], "resolvesReceiptId": good["receiptId"]},
    }
    bad = seal(body, good["receiptHash"], KEY)
    assert verify([good, bad], [KEY.public_key()], checks=()).ok  # the core layer alone doesn't read railDetail
    for report in (
        verify([good, bad], [KEY.public_key()], checks=[X402Checks()]),
        verify([good, bad], [KEY.public_key()]),
    ):
        assert report.error is not None  # x402's checks, given or run by default
        assert not report.ok and "already final" in report.error and report.broken_at == "rcpt_forged"
    body["railDetail"] = {**good["railDetail"], "payTo": "0x" + "99" * 20}  # railDetail disagrees with the offer
    odd = seal(body, good["receiptHash"], KEY)
    assert "payTo differs" in present(verify([good, odd], [KEY.public_key()], checks=[X402Checks()]).error)
    body["railDetail"] = {**good["railDetail"], "network": "eip155:8453"}  # paid on another chain than was offered
    odd = seal(body, good["receiptHash"], KEY)
    assert "network differs" in present(verify([good, odd], [KEY.public_key()], checks=[X402Checks()]).error)


def _settled(seller, scheme, settle):
    """The receipt of one payment to the stub seller, its offer in scheme, its settlement reply saying settle
    ({SettleResponse field: value}; None: no reply)."""
    seller.scheme = scheme
    if settle is None:
        seller.mode = "lost"
    else:
        seller.settles = settle
    return present(pay(setup(scheme=scheme), seller.url).receipt).to_dict()


def test_upto_records_what_the_facilitator_reports(seller):
    d = _settled(seller, "upto", {"amount": "4000"})
    assert d["outcome"]["status"] == "settled" and d["amountSettled"] == {"amount": "0.004", "currency": "USDC"}
    assert d["amountReported"] == d["amountSettled"] and d["intent"]["maxMoney"]["amount"] == "0.01"
    assert d["anomalies"] is None


def test_upto_without_a_reported_amount_is_unknown(seller):
    d = _settled(seller, "upto", {"amount": None})
    assert d["outcome"]["status"] == "settlement_unknown" and d["railReference"] == TX and d["amountSettled"] is None


def test_upto_reported_above_what_was_signed_is_flagged(seller):
    d = _settled(seller, "upto", {"amount": "20000"})
    assert d["anomalies"] == ["settled_above_ceiling", "settled_above_offer"]


def test_exact_keeps_the_signed_amount_and_flags_a_different_report(seller):
    d = _settled(seller, "exact", {"amount": "9000"})
    assert d["amountSettled"]["amount"] == "0.01" and d["amountReported"]["amount"] == "0.009"
    assert d["anomalies"] == ["settled_amount_mismatch"]


def _transfer_log(atomic, payer, tx=TX, to=PAYTO):
    return {
        "address": USDC,
        "topics": [TRANSFER, _padded(payer), _padded(to)],
        "data": hex(atomic),
        "transactionHash": tx,
    }


class _UptoChain:
    """An EVM node where a Permit2 upto payment (the payer's, with its nonce) settled 4000 of the 10000 signed, at
    block 902. The same transaction moved other amounts of the token too, before it: from the payer to someone else, and
    from someone else to the seller. reverted: it says the transaction failed."""

    def __init__(self, sent, payer, nonce, reverted=False):
        self.sent, self.payer, self.nonce, self.reverted = sent, payer, int(nonce), reverted

    def __call__(self, method, params):
        if method == "eth_call":  # nonceBitmap: the nonce's bit of its word is used
            if not (params[0]["to"] == PERMIT2 and params[0]["data"].startswith(NONCE_BITMAP)):
                raise NodeError("execution reverted")
            owner, word = params[0]["data"][10:74], int(params[0]["data"][74:138], 16)
            used = owner == _padded(self.payer)[2:] and word == self.nonce >> 8
            return "0x" + format(1 << (self.nonce & 0xFF) if used else 0, "064x")  # one ABI word, as a node answers
        if method == "eth_getTransactionReceipt":
            others = [_transfer_log(9000, self.payer, to=OTHER), _transfer_log(7000, OTHER)]
            return {"status": "0x0" if self.reverted else "0x1", "logs": [*others, _transfer_log(4000, self.payer)]}
        if method == "eth_blockNumber":
            return hex(1000)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(int(self.sent + 2 * (int(params[0], 16) - 900)))}
        if method == "eth_getLogs":
            frm, to = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
            ours = params[0]["topics"] == [TRANSFER, _padded(self.payer), _padded(PAYTO)]
            return [_transfer_log(4000, self.payer)] if ours and frm <= 902 <= to else []
        if method == "eth_getTransactionByHash":
            return {"input": "0xdeadbeef" + hex(self.nonce)[2:].rjust(64, "0")}
        raise AssertionError(method)


@pytest.mark.parametrize("settle", [{"amount": None}, None], ids=["no-amount", "no-reply"])
def test_resolve_reads_what_an_upto_payment_moved(seller, node, settle):
    """upto: the payer signed at most 0.01; only the chain's Transfer event says how much moved."""
    from datetime import datetime

    from linkhash.provo.rails.x402 import resolve

    d = _settled(seller, "upto", settle)
    assert d["outcome"]["status"] == "settlement_unknown"
    sent = d["timestamps"].get("railSubmittedAt") or d["timestamps"]["createdAt"]
    x = d["railDetail"]
    chain = _UptoChain(datetime.fromisoformat(sent.replace("Z", "+00:00")).timestamp(), x["payer"], x["nonce"])
    n = node(chain)
    config = _rpc(n)
    out = present(resolve(d, prev_hash=d["receiptHash"], signer=KEY, config=config)).to_dict()
    assert out["outcome"]["status"] == "settled" and out["railReference"] == TX
    assert out["amountSettled"] == {"amount": "0.004", "currency": "USDC"} and out["anomalies"] is None
    assert verify([d, out], [KEY.public_key()], checks=[X402Checks()]).ok


def test_an_upto_payment_whose_reported_transaction_failed_isn_t_settled(seller, node):
    """The facilitator named a transaction and no amount, and the chain says that transaction failed. Catches its amount
    recorded as paid on the facilitator's word."""
    from linkhash.provo.rails.x402 import resolve

    d = _settled(seller, "upto", {"amount": None})
    x = d["railDetail"]
    n = node(_UptoChain(datetime.now(UTC).timestamp(), x["payer"], x["nonce"], reverted=True))
    assert resolve(d, prev_hash=d["receiptHash"], signer=KEY, config=_rpc(n)) is None
    assert "eth_getTransactionReceipt" in n.methods


TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"  # SPL Token's


class _SolanaNode:
    """Solana devnet as x402's Solana client and resolve() see it: the mint (SPL Token's, 6 decimals), a blockhash,
    and the payer's recent transactions: another payment, then, once land() is told of it, the transaction the seller
    was sent (its id the facilitator's signature, which settling adds in slot 0). busy: a full page (1000) of later
    transactions of the payer's comes before those. holds: what each of the payer's two accounts of the token has."""

    def __init__(self, landed=True, failed=False, valid=True, busy=False, holds=0):
        from solders.hash import Hash

        self.landed, self.failed, self.valid, self.busy, self.holds = landed, failed, valid, busy, holds
        self.blockhash, self.sent, self.tx = str(Hash.new_unique()), None, None

    def land(self, payload):
        """The facilitator sends the transaction in payload (as the seller decoded it), signing for the fee."""
        import base64

        from solders.transaction import VersionedTransaction

        self.tx = VersionedTransaction.from_bytes(base64.b64decode(payload.payload["transaction"]))

    def __call__(self, method, params):
        import base64
        import time

        if method == "getAccountInfo":  # a mint: its decimals are its byte 44
            data = base64.b64encode(bytes(44) + bytes([6]) + bytes(37)).decode()
            value = {"data": [data, "base64"], "executable": False, "lamports": 1, "owner": TOKEN_PROGRAM}
            return {"context": {"slot": 1}, "value": {**value, "rentEpoch": 0, "space": 82}}
        if method == "getLatestBlockhash":  # the payment is signed now
            self.sent = time.time()
            return {"context": {"slot": 1}, "value": {"blockhash": self.blockhash, "lastValidBlockHeight": 100}}
        if method == "isBlockhashValid":
            return {"context": {"slot": 1}, "value": self.valid and params[0] == self.blockhash}
        if method == "getSignaturesForAddress":
            sent = int(present(self.sent))  # asked once the payment was signed (getLatestBlockhash)
            if self.busy and params[1].get("before") != "LATER-999":  # newest first, 1000 at a time
                return [{"signature": f"LATER-{i}", "blockTime": sent + 5000 - i} for i in range(1000)]
            keys = [str(k) for k in self.tx.message.account_keys] if self.tx else []
            ours = [{"signature": "OURS", "blockTime": sent + 5}] if self.landed and params[0] in keys else []
            return [*ours, {"signature": "OTHER", "blockTime": sent + 1}]
        if method == "getTokenAccountsByOwner":
            info = {"tokenAmount": {"amount": str(self.holds), "decimals": 6}}
            account = {"account": {"data": {"parsed": {"info": info, "type": "account"}, "program": "spl-token"}}}
            return {"context": {"slot": 1}, "value": [account, account]}
        if method == "getTransaction":
            mine = params[0] == "OURS"
            sigs = (
                ["OURS", *(str(sig) for sig in present(self.tx).signatures[1:])] if mine else ["OTHER", "someone-else"]
            )
            return {"transaction": {"signatures": sigs}, "meta": {"err": {"x": 1} if mine and self.failed else None}}
        raise AssertionError(method)


def _paid_on_solana(seller, n, **options) -> dict:
    """The receipt of one payment to the stub seller in devnet USDC, signed by x402's own Solana client, which reads
    the node n."""
    from solders.keypair import Keypair
    from x402.mechanisms.svm.constants import SOLANA_DEVNET_CAIP2, USDC_DEVNET_ADDRESS
    from x402.mechanisms.svm.exact import register_exact_svm_client
    from x402.mechanisms.svm.signers import KeypairSigner

    seller.network, seller.asset = SOLANA_DEVNET_CAIP2, USDC_DEVNET_ADDRESS
    seller.pay_to, seller.extra = str(Keypair().pubkey()), {"feePayer": str(Keypair().pubkey())}
    client = register_exact_svm_client(x402ClientSync(), KeypairSigner(Keypair()), rpc_url=n.url)
    return present(pay(attach(KEY, client, policy=NO_POLICY, **options), seller.url).receipt).to_dict()


@pytest.mark.parametrize(
    "switches, status",
    [
        ({}, "settled"),
        ({"failed": True}, "failed"),
        ({"landed": False, "valid": False}, "failed"),
        ({"landed": False}, None),
        ({"busy": True, "valid": False}, "settled"),  # on the second page: never "nothing moved" for want of looking
    ],
    ids=["landed", "landed-failed", "expired-unsent", "not-yet", "second-page"],
)
def test_resolve_finds_a_solana_payment_by_the_payers_signature(seller, node, switches, status):
    """A Solana payment whose reply was lost, signed by x402's own Solana client (its mint and blockhash from the
    node): its id is the facilitator's signature, unknown to the payer, so resolve finds the transaction by the
    payer's own signature among the payer's transactions, and says nothing moved once its blockhash expired unsent."""
    from x402.mechanisms.svm.constants import SOLANA_DEVNET_CAIP2

    from linkhash.provo.rails.x402 import resolve

    chain = _SolanaNode(**switches)
    n = node(chain)
    seller.mode = "lost"
    d = _paid_on_solana(seller, n)
    assert d["outcome"]["status"] == "settlement_unknown" and d["offer"]["amount"]["currency"] == "USDC"
    chain.land(seller.payloads[-1])
    r = resolve(d, prev_hash=d["receiptHash"], signer=KEY, config=_rpc(n, SOLANA_DEVNET_CAIP2))
    if status is None:  # its blockhash is still valid: it may yet land
        assert r is None
        return
    assert r is not None
    out = r.to_dict()
    assert out["outcome"]["status"] == status
    if status == "settled":
        assert out["railReference"] == "OURS" and out["amountSettled"] == d["offer"]["amount"]
    assert verify([d, out], [KEY.public_key()], checks=[X402Checks()]).ok


@BOTH  # each client turns the SDK's controls off its own way
def test_with_the_sdk_controls_off_the_same_payment_goes_through(seller):
    seller.price = "2000000"
    p = pay(setup(sdk_spend_controls=False), seller.url)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and p.receipt.to_dict()["railDetail"]["sdkSpendControls"] is False


def test_an_unknown_token_is_refused_unless_declared(seller):
    seller.asset = OTHER
    allow = {"allowed_assets": [{"network": "eip155:84532", "asset": OTHER, "max_amount_per_payment": "100000"}]}
    p = pay(setup(allow), seller.url)
    assert p.receipt is not None
    assert seller.paid == 0 and p.receipt.to_dict()["outcome"]["error"]["code"] == "validation_failed"
    p = pay(setup(allow, assets={OTHER: ("TST", 6)}), seller.url)
    assert p.receipt is not None
    assert p.receipt.to_dict()["amountSettled"] == {"amount": "0.01", "currency": "TST"}


@BOTH
def test_one_paid_request_per_block(seller):
    session = setup()
    with payment(agent_name="test-agent", idempotency_key="k1", prev_hash=None) as p:
        session.get(seller.url)
        with pytest.raises(Exception, match="one paid request per payment"):  # the SDK's error, carrying Provo's reason
            session.get(seller.url)  # a second payment in one block is aborted before signing
    assert p.receipt is not None
    assert seller.paid == 1 and p.receipt.status == "settled"


@BOTH
def test_attach_keeps_your_session_and_refuses_a_wrapped_one(seller, flavour):
    if flavour == "httpx":
        with pytest.raises(TypeError, match="builds the httpx.AsyncClient"):
            yours: dict = {"session": requests.Session()}  # as a dict: the type checker refuses it with x402Client too
            attach(KEY, x402Client(), policy=NO_POLICY, **yours)
        return
    mine = requests.Session()
    mine.headers["X-Mine"] = "yes"
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    assert attach(KEY, client, mine, policy=NO_POLICY) is mine
    pay(mine, seller.url)
    assert seller.headers_seen[-1]["X-Mine"] == "yes"
    with pytest.raises(TypeError, match="already wrapped"):
        attach(KEY, x402ClientSync(), wrapRequestsWithPayment(requests.Session(), client), policy=NO_POLICY)


def test_bad_arguments_raise_before_anything_is_paid(seller):
    session = setup()
    bad = [
        ({"agent_name": "", "idempotency_key": "k", "prev_hash": None}, "agent_name"),
        ({"agent_name": "test-agent", "idempotency_key": "", "prev_hash": None}, "idempotency_key"),
        ({"agent_name": "test-agent", "idempotency_key": "k", "prev_hash": "0xnot-a-receipt-hash"}, "receiptHash"),
    ]
    for args, message in bad:
        with pytest.raises(ValueError, match=message), payment(**args):
            session.get(seller.url)
    assert seller.paid == 0


@ASYNC
def test_the_async_example_as_you_would_write_it(seller, flavour):
    """payment() is a plain `with`, so it works inside a coroutine around `await`."""
    import httpx

    async def main():
        client = x402Client()
        register_exact_evm_client(client, EthAccountSigner(Account.create()))
        http = attach(KEY, client, policy=NO_POLICY, timeout=60)
        assert isinstance(http, httpx.AsyncClient)
        async with http:
            with payment(agent_name="test-agent", idempotency_key="a1", prev_hash=None) as p:
                r = await http.get(seller.url)
            assert p.receipt is not None
            with payment(agent_name="test-agent", idempotency_key="a2", prev_hash=p.receipt.receipt_hash) as q:
                await http.get(seller.url)
        return r, p, q

    r, p, q = asyncio.run(main())
    assert p.receipt is not None
    assert q.receipt is not None
    assert r.status_code == 200 and p.receipt.status == q.receipt.status == "settled" and seller.paid == 2
    assert verify([p.receipt.to_dict(), q.receipt.to_dict()], [KEY.public_key()]).ok


@ASYNC
def test_two_async_payments_at_once_get_their_own_receipts(seller, flavour):
    """Each task has its own payment() context, so concurrent payments don't mix."""

    async def one(http, key):
        with payment(agent_name="test-agent", idempotency_key=key, prev_hash=None) as p:
            await http.get(seller.url)
        return p.receipt

    async def main():
        client = x402Client()
        register_exact_evm_client(client, EthAccountSigner(Account.create()))
        async with attach(KEY, client, policy=NO_POLICY) as http:
            return await asyncio.gather(one(http, "c1"), one(http, "c2"))

    a, b = asyncio.run(main())
    assert a is not None
    assert b is not None
    assert {a.idempotency_key, b.idempotency_key} == {"c1", "c2"} and a.status == b.status == "settled"
    assert seller.paid == 2


# ---- resolving a payment on its chain, and what a refused or unfinished settlement comes to ---------------


def test_a_payment_far_older_than_5000_blocks_is_still_found(seller, node):
    """The search starts at the payment's own block (found by its timestamp), not at
    the newest block minus a fixed window, and it takes few calls."""
    from linkhash.provo.rails.x402 import resolve

    _, unknown = _unknown(seller)
    chain = _Chain(True, _sent(unknown), behind=800_000)  # about 18 days later, on 2-second blocks
    n = node(chain)
    assert unknown is not None
    r = resolve(
        unknown,
        prev_hash=unknown.receipt_hash,
        signer=KEY,
        config=_rpc(n),
    )
    assert r is not None and r.status == "settled" and r.to_dict()["railReference"] == TX
    assert len(chain.calls) < 40, chain.calls  # a binary search and a window, not 50 windows


def _ton_receipt(body: str) -> dict:
    """A lost TON payment's receipt, its signed body's hash as given."""
    return {
        "receiptId": "r",
        "offer": {"amount": {"amount": "0.01", "currency": "TST"}},
        "timestamps": {"railSubmittedAt": "2026-11-02T00:00:00.000Z"},
        "railDetail": {
            "transferMethod": "tvm",
            "scheme": "exact",
            "network": "tvm:-3",
            "payer": "0:aa",
            "tonBodyHash": body,
        },
    }


@pytest.mark.parametrize(
    "description, status",
    [
        ({"aborted": False, "compute_ph": {"success": True}}, "settled"),
        ({"aborted": True, "compute_ph": {"success": True}}, None),
        ({"aborted": False, "compute_ph": {"success": False}}, None),
        ({"aborted": True, "compute_ph": {"skipped": True, "reason": "no_gas"}}, None),
    ],
    ids=["succeeded", "aborted", "compute-failed", "compute-skipped"],
)
def test_a_ton_transaction_that_failed_isn_t_a_payment(description, status):
    """The payer's transaction is on the chain with the body that was signed, and it failed: no token moved. Catches it
    recorded as settled."""
    import base64

    from linkhash.provo.rails.x402 import X402Lookups

    body = "ab" * 32
    found = {
        "hash": base64.b64encode(bytes(32)).decode(),
        "description": description,
        "in_msg": {"message_content": {"hash": base64.b64encode(bytes.fromhex(body)).decode()}},
    }
    url, asked, server = toncenter(lambda path, params: {"transactions": [found]})
    try:
        o = X402Lookups(X402Config(toncenter_url=url)).get_outcome(_ton_receipt(body))
    finally:
        stop(server)
    assert (o.status.value if o is not None else None) == status and len(asked) == 1


def test_the_ton_search_starts_at_the_payment_and_pages():
    """Catches the search starting anywhere but the payment, not paging on, the API key not sent, or toncenter_url
    not used."""
    import base64
    from datetime import datetime

    from linkhash.provo.rails.x402 import X402Lookups

    body = "ab" * 32

    def transactions(path, params):
        assert path == "/transactions"
        limit, offset = int(params["limit"]), int(params["offset"])
        if offset < 2 * limit:  # two full pages of other transactions
            return {"transactions": [{"in_msg": {"message_content": {"hash": "x"}}}] * limit}
        ours = base64.b64encode(bytes.fromhex(body)).decode()
        return {
            "transactions": [
                {
                    "hash": base64.b64encode(bytes(32)).decode(),
                    "description": {"compute_ph": {"success": True}},
                    "in_msg": {"message_content": {"hash": ours}},
                }
            ]
        }

    url, asked, server = toncenter(transactions)
    try:
        o = X402Lookups(X402Config(toncenter_url=url, toncenter_api_key="t-key")).get_outcome(_ton_receipt(body))
    finally:
        stop(server)
    assert o is not None and o.status.value == "settled" and len(asked) == 3
    pages = [(int(p["offset"]), int(p["limit"])) for _, p, _ in asked]
    assert [offset for offset, _ in pages] == [0, pages[0][1], 2 * pages[0][1]]  # page after page
    first = asked[0][1]
    sent = int(datetime(2026, 11, 2, tzinfo=UTC).timestamp())
    assert first["account"] == "0:aa" and first["sort"] == "asc" and int(first["start_utime"]) == sent - 120
    assert {key for *_, key in asked} == {"t-key"}


def test_resolve_refuses_an_edited_receipt_or_another_key(seller):
    """Catches a receipt resolved that isn't this signer's own, unedited and signed: each refused, saying which."""
    from linkhash.provo.rails.x402 import resolve

    first, unknown = _unknown(seller)
    assert unknown is not None
    edited = unknown.to_dict()
    edited["railDetail"]["nonce"] = "0x" + "00" * 32
    with pytest.raises(ValueError, match="^this receipt was edited: its hash doesn't match$"):
        resolve(edited, prev_hash=unknown.receipt_hash, signer=KEY)
    with pytest.raises(ValueError, match="^this receipt wasn't signed by this signer's key$"):
        resolve(unknown, prev_hash=unknown.receipt_hash, signer=LocalSigner(bytes(range(1, 33))))
    assert first is not None
    forged = {**unknown.to_dict(), "signature": first.to_dict()["signature"]}  # its own hash, another's signature
    with pytest.raises(ValueError, match="^this receipt's signature doesn't check out$"):
        resolve(forged, prev_hash=unknown.receipt_hash, signer=KEY)


def test_resolve_returns_none_on_network_errors_and_raises_on_bugs(seller, node):
    """A node that can't be reached means ask again later (None); a reply Provo misreads is a bug, and raises."""
    from linkhash.provo.rails.x402 import X402Config, resolve

    _, unknown = _unknown(seller)
    down = X402Config(rpc={"eip155:84532": down_url()})
    assert unknown is not None
    assert resolve(unknown, prev_hash=unknown.receipt_hash, signer=KEY, config=down) is None

    chain = _Chain(True, _sent(unknown))
    n = node(lambda m, ps: {"number": ps[0]} if m == "eth_getBlockByNumber" else chain(m, ps))  # no timestamp
    with pytest.raises(KeyError, match="timestamp"):
        resolve(unknown, prev_hash=unknown.receipt_hash, signer=KEY, config=_rpc(n))


# x402.org's reason for a settlement its node refused, as it sends it (Base Sepolia)
X402ORG_NOT_SENT = (
    "invalid_exact_evm_transaction_failed: Missing or invalid parameters. Double check you have provided the correct "
    "parameters. URL: https://sepolia.base.org"
)


@pytest.mark.parametrize(
    "reason,code,stage",
    [
        ("invalid_exact_evm_insufficient_balance", "insufficient_funds", "settle"),
        ("invalid_exact_evm_payload_authorization_valid_before", "credential_expired", "authorize"),
        ("invalid_exact_evm_payload_signature", "credential_invalid", "authorize"),
        # the transfer pays less than asked: the payload is wrong, the payer's balance isn't
        ("invalid_exact_svm_payload_amount_insufficient", "credential_invalid", "authorize"),
        ("invalid_upto_evm_payload", "credential_invalid", "authorize"),  # x402's, before broadcast
        ("invalid_upto_evm_required_amount", "credential_invalid", "authorize"),
        # TON: the facilitator's own balance is below its minimum. Not the payer's; nothing moved, retry later
        ("facilitator_insufficient_balance", "rail_unavailable", "authorize"),
        # Cardano (x402 2.28.0): the facilitator couldn't read the chain to check it, before sending: its fault
        ("exact_cardano_facilitator_chain_lookup_failed", "rail_unavailable", "authorize"),
        ("exact_cardano_facilitator_evidence_unavailable", "rail_unavailable", "authorize"),
        ("exact_cardano_facilitator_input_value_unavailable", "rail_unavailable", "authorize"),
        # Solana's new pre-broadcast checks (x402 2.28.0): the transaction the payer signed is wrong
        ("invalid_exact_svm_payload_unknown_instruction", "credential_invalid", "authorize"),
        # not valid yet (the payer's clock), whatever the scheme says it in
        ("permit2_not_yet_valid", "credential_invalid", "authorize"),
        ("invalid_batch_settlement_evm_payload_authorization_valid_after", "credential_invalid", "authorize"),
        # signed as asked, and the chain wouldn't take it (as on Solana devnet, the payer short of USDC):
        # the payment failed, not its credential
        ("invalid_exact_svm_transaction_simulation_failed", "counterparty_rejected", "authorize"),
        ("unexpected_settle_error", "counterparty_rejected", "settle"),
        # the facilitator's own transaction failed, and it names none: its fault, nothing moved, ask again (POV §10.1)
        ("transaction_failed", "rail_unavailable", "authorize"),
        ("invalid_upto_evm_transaction_failed", "rail_unavailable", "authorize"),
        ("invalid_batch_settlement_evm_deposit_transaction_failed", "rail_unavailable", "authorize"),
        ("erc20_approval_tx_failed", "rail_unavailable", "authorize"),
        # x402.org's, which x402 doesn't declare, with its node's words after it (as on Base Sepolia)
        (X402ORG_NOT_SENT, "rail_unavailable", "authorize"),
    ],
)
def test_a_refused_settlement_gets_its_pov_code(seller, reason, code, stage):
    o = _settled(seller, "exact", {"success": False, "transaction": "", "error_reason": reason})["outcome"]
    assert (o["status"], o["error"]["code"], o["stage"]) == ("failed", code, stage)


def test_a_facilitator_s_failed_transaction_is_asked_again_with_its_words_kept(seller):
    """A facilitator's transaction that failed to send is to be asked again under the same key, its words kept on the
    receipt: the payer's credential is fine, and the same payment settles when asked again. Catches it read as
    credential_invalid (fix your configuration), by the words in its name."""
    o = _settled(seller, "exact", {"success": False, "transaction": "", "error_reason": X402ORG_NOT_SENT})["outcome"]
    assert o["error"]["retryAction"] == "retry_same_key" and "Missing or invalid parameters" in o["error"]["message"]


@pytest.mark.parametrize(
    "reason,tx",
    [
        # x402's own facilitators: this payment's authorization is spent on chain (its nonce is random, so by
        # this payment), or the facilitator holds this very transaction already
        ("invalid_exact_evm_nonce_already_used", ""),
        ("duplicate_settlement", ""),
        # the same, with a facilitator's words after the name, as x402.org writes its reasons (never read as
        # failed: nothing moved)
        ("invalid_exact_evm_nonce_already_used: the authorization's nonce is used", ""),
        ("duplicate_settlement: this transaction is being settled", ""),
        # sent, and its receipt never came: x402 declares it (its Python facilitator names the transaction instead)
        ("invalid_batch_settlement_evm_wait_for_receipt_failed", ""),
        # sent, but not confirmed and not saved for a retry: the facilitator names it for reconciliation
        ("transaction_failed", TX),
        ("unexpected_settle_error", TX),  # whatever the reason: a refusal naming a transaction sent one
    ],
)
def test_a_refusal_that_may_have_moved_the_money_stays_open(seller, reason, tx):
    d = _settled(seller, "exact", {"success": False, "transaction": tx, "error_reason": reason})
    o = d["outcome"]
    assert (o["status"], o["error"]["code"], o["stage"]) == ("settlement_unknown", "rail_unavailable", "settle")
    assert o["error"]["retryAction"] == "reconcile_first" and d["railReference"] == (tx or None)
    assert d["railDetail"]["errorReason"] == reason


@pytest.mark.parametrize(
    "said",
    [
        # x402's own facilitator: its send raised, and it names no transaction; its words are in errorMessage
        {
            "error_reason": "transaction_failed",
            "error_message": (
                "HTTPSConnectionPool(host='sepolia.base.org', port=443): Read timed out. (read timeout=10)"
            ),
        },
        # x402.org's, its node's words after the name
        {"error_reason": "invalid_exact_evm_transaction_failed: The request took too long to respond."},
        {"error_reason": "transaction_failed", "error_message": "504 Server Error: Gateway Timeout"},
    ],
)
def test_a_facilitator_s_send_that_timed_out_stays_open(seller, said):
    """A send that timed out may have reached the node, though the facilitator names no transaction: the money may
    have moved, so the receipt stays open, and resolve() reads the chain. Only a send the node refused is failed."""
    o = _settled(seller, "exact", {"success": False, "transaction": "", **said})["outcome"]
    assert (o["status"], o["error"]["code"], o["stage"]) == ("settlement_unknown", "timeout", "submit")
    assert o["error"]["retryAction"] == "reconcile_first"


def test_a_transaction_sent_and_not_yet_confirmed_is_pending_on_the_network_until_resolve_reads_the_chain(seller, node):
    """x402's settlement_pending names the transaction the facilitator broadcast, whose confirmation it didn't see:
    POV's pending · network (§5.1, §10.4), at submit, finalityClass conditional, the transaction its railReference and
    the facilitator's word in railDetail. resolve() then reads the chain and settles it. Catches it read as
    settlement_unknown, or a pending receipt resolve() won't ask about."""
    from linkhash.provo.rails.x402 import resolve

    seller.mode = "pending"
    sent = present(pay(setup(), seller.url).receipt)
    d = sent.to_dict()
    o = d["outcome"]
    assert (o["status"], o["stage"], o["pendingReason"], o["finalityClass"]) == (
        "pending",
        "submit",
        "network",
        "conditional",
    )
    assert d["railReference"] == TX and d["railDetail"]["errorReason"] == "settlement_pending" and "error" not in o
    n = node(_Chain(True, _sent(sent)))
    r = present(resolve(sent, prev_hash=sent.receipt_hash, signer=KEY, config=_rpc(n))).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railDetail"]["resolvesReceiptId"] == d["receiptId"]
    assert verify([d, r], [KEY.public_key()], checks=[X402Checks()]).ok


def test_settlement_pending_naming_no_transaction_stays_unknown(seller):
    """settlement_pending with no transaction can't say anything was sent: settlement_unknown."""
    o = _settled(seller, "exact", {"success": False, "transaction": "", "error_reason": "settlement_pending"})[
        "outcome"
    ]
    assert (o["status"], o["error"]["code"]) == ("settlement_unknown", "timeout")


def test_a_payment_whose_authorization_was_already_used_resolves_to_settled(seller, node):
    """The facilitator refuses this settle because the payment's own authorization is spent on chain: an earlier
    settle of it went through (a retry after settlement_pending, say). The receipt stays open, and resolve() finds
    the transfer, through the real SDK."""
    from linkhash.provo.rails.x402 import resolve

    seller.mode, seller.fail_with = "fail", ("invalid_exact_evm_nonce_already_used", "")
    unknown = pay(setup(), seller.url).receipt
    assert unknown is not None
    assert unknown.status == "settlement_unknown"
    chain = _Chain(True, _sent(unknown))
    n = node(chain)
    config = _rpc(n)
    r = present(resolve(unknown, prev_hash=unknown.receipt_hash, signer=KEY, config=config)).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railReference"] == TX
    assert r["amountSettled"] == {"amount": "0.01", "currency": "USDC"}
    receipts = [unknown.to_dict(), r]
    assert verify(receipts, [KEY.public_key()], checks=[X402Checks()]).ok


def test_the_facilitator_never_overwrites_what_was_signed_or_offered(seller):
    d = _settled(seller, "exact", {"payer": "0x" + "99" * 20, "network": "base-sepolia"})
    signed = seller.payloads[-1].payload["authorization"]["from"]
    assert d["railDetail"]["payer"].lower() == signed.lower() != "0x" + "99" * 20  # from the signed authorization
    assert d["railDetail"]["network"] == d["offer"]["network"] == "eip155:84532"
    assert verify([d], [KEY.public_key()], checks=[X402Checks()], continue_from=[d["prevReceiptHash"]]).ok


def test_an_offer_s_expiry_counts_from_the_402_not_from_when_the_receipt_is_made(seller):
    """An x402 seller gives no expiry time, only how long its terms hold (max_timeout_seconds): the offer's expiry
    counts from when its 402 arrived. Catches it counted from when the receipt is made, after the seller took its time
    over the paid request (here into the next second): the same terms would then read differently."""
    seller.gate = threading.Barrier(2, action=into_the_next_second, timeout=10)  # once the paid request is there
    letting_it_through = threading.Thread(target=seller.gate.wait)
    letting_it_through.start()
    p = pay(setup(), seller.url)
    letting_it_through.join()
    assert p.receipt is not None and p.receipt.status == "settled"
    d = p.receipt.to_dict()
    sent = datetime.fromisoformat(d["timestamps"]["railSubmittedAt"])  # after the 402 arrived, before it was answered
    assert datetime.fromisoformat(d["offer"]["expires"]) <= sent + timedelta(seconds=seller.valid_for)


def test_the_search_never_asks_a_pruned_node_for_old_blocks(seller, node):
    from linkhash.provo.rails.x402 import resolve

    _, unknown = _unknown(seller)
    chain = _PrunedChain(True, _sent(unknown), behind=50)
    n = node(chain)
    assert unknown is not None
    r = resolve(
        unknown,
        prev_hash=unknown.receipt_hash,
        signer=KEY,
        config=_rpc(n),
    )
    assert r is not None and r.status == "settled"


def test_permit2_picks_the_transfer_carrying_this_nonce(node):
    """Two transfers of the same amount to the same seller: only one carries the nonce."""
    from linkhash.provo.rails.x402 import X402Lookups

    nonce = 12345

    def rpc(method, params):
        if method == "eth_call":
            return "0x" + format(1 << (nonce & 0xFF), "064x")  # the nonce's bit is set: used
        if method == "eth_blockNumber":
            return hex(100)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(1_000 + 2 * int(params[0], 16))}
        if method == "eth_getLogs":
            return [
                {"transactionHash": EARLIER, "data": hex(10_000)},
                {"transactionHash": OURS, "data": hex(10_000)},
            ]
        if method == "eth_getTransactionByHash":
            return {"input": "0xabcd" + (format(nonce, "064x") if params[0] == OURS else "00" * 32)}
        raise AssertionError(method)

    n = node(rpc)
    receipt = {
        "receiptId": "r",
        "offer": {"amount": {"amount": "0.01", "currency": "USDC"}},
        "timestamps": {"railSubmittedAt": "1970-01-01T00:16:50.000Z"},
        "railDetail": {
            "transferMethod": "permit2",
            "scheme": "exact",
            "network": "eip155:84532",
            "asset": USDC,
            "payer": "0x" + "22" * 20,
            "payTo": PAYTO,
            "nonce": str(nonce),
            "deadline": 10**12,
            "amountAtomic": "10000",
        },
    }
    o = X402Lookups(_rpc(n)).get_outcome(receipt)
    assert o is not None and o.rail_reference == OURS


def _permit2_receipt(nonce: int) -> dict:
    """A lost Permit2 payment's receipt, sent a minute ago, its authorization good for years."""
    from datetime import datetime, timedelta

    sent = (datetime.now(UTC) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "receiptId": "r",
        "offer": {"amount": {"amount": "0.01", "currency": "USDC"}},
        "timestamps": {"railSubmittedAt": sent},
        "railDetail": {
            "transferMethod": "permit2",
            "scheme": "exact",
            "network": "eip155:84532",
            "asset": USDC,
            "payer": "0x" + "22" * 20,
            "payTo": PAYTO,
            "nonce": str(nonce),
            "deadline": 10**12,
            "amountAtomic": "10000",
        },
    }


@pytest.mark.parametrize("past, status", [(3600, "failed"), (60, None), (-3600, None)])
def test_a_permit2_payment_past_its_deadline_failed_only_if_its_own_nonce_is_unused(node, past, status):
    """Permit2 keeps its nonces 256 to a word, by payer. Here every other word and payer has all of them used. Catches
    another word read for this payment's, and one that expired unused left open forever, or called failed while a block
    may still take it."""
    from linkhash.provo.rails.x402 import X402Lookups

    nonce, receipt = 256 * 7 + 3, _permit2_receipt(256 * 7 + 3)
    deadline = receipt["railDetail"]["deadline"] = 2_000_000_000

    def rpc(method, params):
        if method == "eth_call":
            assert params[0]["to"] == PERMIT2 and params[0]["data"].startswith(NONCE_BITMAP)
            asked = params[0]["data"][10:]
            ours = _padded(receipt["railDetail"]["payer"])[2:] + format(nonce >> 8, "064x")
            return "0x" + ("0" if asked == ours else "f") * 64
        if method == "eth_blockNumber":
            return hex(100)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(deadline + past + 2 * (int(params[0], 16) - 100))}
        if method == "eth_getLogs":
            return []
        raise AssertionError(method)

    o = X402Lookups(_rpc(node(rpc))).get_outcome(receipt)
    assert (o.status.value if o is not None else None) == status
    if o is not None:
        assert present(o.error).code.value == "credential_expired"


def _two_transfers(nonce: int, ours: str | None):
    """A stand-in node whose nonce bitmap says the nonce is used, with two transfers of the amount to the seller:
    it answers null for the first one's transaction (it isn't in step with the nodes it's balanced with), and ours,
    when there is one, carries the nonce."""
    from support.evm_node import EvmNode

    def call(_method, params):
        if params[0] == UNREAD:
            return None
        return {"input": "0xabcd" + (format(nonce, "064x") if params[0] == ours else "00" * 32)}

    logs = [
        {"transactionHash": UNREAD, "data": hex(10_000)},
        {"transactionHash": ours or ANOTHER, "data": hex(10_000)},
    ]
    return EvmNode({"eth_getLogs": logs, "eth_getTransactionByHash": call})


def test_permit2_looks_past_a_transfer_the_node_can_t_give():
    """A public RPC's nodes behind a load balancer aren't always in step: one can answer null for a transaction
    another has (Mezo testnet's did, flipping from one call to the next). A transfer the node can't give doesn't end
    the search: the one carrying this payment's nonce is still found, and the payment resolved."""
    from linkhash.provo.rails.x402 import X402Lookups

    nonce = 256 * 7  # its bit in its bitmap word is bit 0, which the node says is set: used
    node = _two_transfers(nonce, ours=OURS)
    o = X402Lookups(X402Config(rpc={"eip155:84532": node.url})).get_outcome(_permit2_receipt(nonce))
    assert o is not None and o.rail_reference == OURS and o.status.value == "settled"


def test_permit2_with_a_transfer_the_node_can_t_give_and_none_carrying_the_nonce_can_t_tell_yet(caplog):
    """The transfer the node couldn't give may be this payment's: with no other carrying the nonce, it can't be
    told yet (ask again), for the node's reason, never as a payment whose transaction isn't on the chain."""
    from linkhash.provo.rails.x402 import X402Lookups

    nonce = 256 * 7
    node = _two_transfers(nonce, ours=None)
    with caplog.at_level("WARNING", logger="linkhash.provo"):
        o = X402Lookups(X402Config(rpc={"eip155:84532": node.url})).get_outcome(_permit2_receipt(nonce))
    assert o is None
    assert f"no answer yet for eth_getTransactionByHash {UNREAD}" in caplog.text
    assert "wasn't found" not in caplog.text


def test_a_node_answering_null_means_ask_again_later(node, caplog):
    """A node that hasn't caught up returns null for a new block or transaction: not an outcome yet, and the log
    says why."""
    import logging

    from linkhash.provo.rails.x402 import X402Lookups

    n = node(lambda method, params: None)
    receipt = {
        "receiptId": "r",
        "offer": {"amount": {"amount": "0.01", "currency": "USDC"}},
        "timestamps": {"railSubmittedAt": "2026-11-02T00:00:00.000Z"},
        "railDetail": {"transferMethod": "eip3009", "scheme": "exact", "network": "eip155:84532", "asset": USDC},
    }
    with caplog.at_level(logging.WARNING):
        assert X402Lookups(_rpc(n)).get_outcome(receipt) is None
    assert "no answer yet for eth_blockNumber" in caplog.text and n.methods == ["eth_blockNumber"]


def test_success_without_a_transaction_is_unknown_not_lost(seller):
    d = _settled(seller, "exact", {"transaction": ""})
    assert d["outcome"]["status"] == "settlement_unknown" and d["railReference"] is None


def test_raise_for_status_says_what_the_receipt_says(seller):
    """Catches the refusal's code or its words left out of the error a developer reads, or a payment with no receipt
    raised without its own error."""
    from linkhash.provo import PaymentNotSettled

    seller.mode, seller.fail_with = "fail", ("invalid_exact_evm_insufficient_balance", "")
    p = pay(setup(), seller.url)
    with pytest.raises(PaymentNotSettled) as e:
        p.raise_for_status()
    assert p.receipt is not None
    assert (
        str(e.value)
        == f"receipt {p.receipt.receipt_id}: failed (insufficient_funds: invalid_exact_evm_insufficient_balance)"
    )
    assert e.value.payment is p
    seller.mode = "refuse"  # asked again after the payment: a refusal with no words of its own
    p = pay(setup(), seller.url, key="k1b")
    with pytest.raises(PaymentNotSettled) as e:
        p.raise_for_status()
    assert p.receipt is not None
    assert str(e.value) == f"receipt {p.receipt.receipt_id}: failed (credential_invalid)"
    seller.mode = "ok"
    assert present(pay(setup(), seller.url, key="k2").raise_for_status().receipt).status == "settled"


@BOTH
def test_your_own_block_gets_its_reply_from_the_rail(seller):
    """In your own payment() block, x402 fills in p.response from the paid reply it saw, either client's: nothing to
    set. Catches p.response left empty (no reply) unless you set it."""
    s = setup()
    with payment(agent_name="test-agent", idempotency_key="k-reply", prev_hash=None) as p:
        s.get(seller.url)
    assert p.response.status_code == 200 and p.response.text == "ok"


@pytest.mark.parametrize(
    "held,code", [(5000, "insufficient_funds"), (10000, "counterparty_rejected"), (None, "counterparty_rejected")]
)
def test_a_failed_dry_run_is_short_funds_when_the_chain_shows_too_little(seller, node, held, code):
    """Catches a payer's short balance filed as the far side's refusal: a facilitator's failed dry run doesn't say
    why, so the payer's balance of the token is read on the chain (each network's RPC, as setup gives it). Too
    little: insufficient_funds, with both amounts; enough, or the node unread: the refusal stays as it was."""

    def answer(method, params):
        if method == "eth_call" and params[0]["data"].startswith("0x70a08231"):  # balanceOf
            if held is None:
                raise NodeError("the node isn't answering")
            payer = seller.payloads[-1].payload["authorization"]["from"]
            ours = params[0]["to"].lower() == USDC.lower() and params[0]["data"][10:] == _padded(payer)[2:]
            return "0x" + format(held if ours else 0, "064x")  # any other wallet, or token, has none
        raise NodeError("execution reverted")

    seller.scheme, seller.settles = (
        "exact",
        {"success": False, "transaction": "", "error_reason": "invalid_exact_evm_transaction_simulation_failed"},
    )
    chain = node(answer)
    d = present(pay(setup(rpc={"eip155:84532": chain.url}), seller.url).receipt).to_dict()
    assert d["outcome"]["error"]["code"] == code
    if code == "insufficient_funds":
        assert "holds 0.005 USDC, less than the 0.01 USDC asked" in d["outcome"]["error"]["message"]


@pytest.mark.parametrize("each, code", [(2500, "insufficient_funds"), (5000, "counterparty_rejected")])
def test_a_solana_payer_s_balance_is_all_its_accounts_of_the_token(seller, node, each, code):
    """A wallet may hold a token in several accounts. Catches a payer that holds enough told it holds too little."""
    from x402.mechanisms.svm.constants import SOLANA_DEVNET_CAIP2

    n = node(_SolanaNode(holds=each))  # in each of two accounts, for a payment of 10000
    seller.settles = {
        "success": False,
        "transaction": "",
        "error_reason": "invalid_exact_svm_transaction_simulation_failed",
    }
    d = _paid_on_solana(seller, n, rpc={SOLANA_DEVNET_CAIP2: n.url})
    assert d["outcome"]["error"]["code"] == code and "getTokenAccountsByOwner" in n.methods
