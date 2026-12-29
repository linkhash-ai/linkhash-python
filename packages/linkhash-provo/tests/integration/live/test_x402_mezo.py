"""Live Mezo testnet payments in an 18-decimal token, through the SDK's own
facilitator run locally (testnet only).

The public facilitator doesn't settle Mezo, so, as for TON, these tests run the
SDK's x402FacilitatorSync with its EVM exact scheme in-process: a local seller
verifies and settles through it, and the payer uses the SDK's EVM client,
attached. Balances are then read on-chain.

The token is the tests' own (PTUSD, scripts/mezo-testnet/setup.js): 18 decimals with
EIP-2612 permits, paid through Permit2 with the gasless approval, the same path
as Mezo's mUSD (whose minimum loan, 2,000 mUSD, rules it out for tests). Each
payment is 12.500000000000000001 PTUSD: over $10, and exact down to the last of
its 18 decimals (more than a 64-bit integer can hold in atomic units).

Needs $PROVO_TESTNET_WALLETS: your wallet file, with evm_payer, evm_seller,
mezo_facilitator (test BTC for gas, from https://faucet.test.mezo.org) and
mezo_test_token.address (written by setup.js). Run:
    PROVO_LIVE_TESTNET=1 uv run --group x402 pytest tests/integration/live/test_x402_mezo.py -v -s
One payment, one lost reply resolved from the chain (Permit2's nonce bitmap,
the token's Transfer event, and the nonce in the transaction's call data), and
one lost `upto` reply, whose Transfer event alone says how much was charged.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run live testnet payments", allow_module_level=True)

import requests
from eth_account import Account
from x402 import x402ClientSync
from x402.extensions.eip2612_gas_sponsoring.server import declare_eip2612_gas_sponsoring_extension
from x402.extensions.eip2612_gas_sponsoring.types import EIP2612_GAS_SPONSORING_KEY
from x402.facilitator import x402FacilitatorSync
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.mechanisms.evm.exact import register_exact_evm_client, register_exact_evm_facilitator
from x402.mechanisms.evm.signers import EthAccountSignerWithRPC, FacilitatorWeb3Signer
from x402.mechanisms.evm.upto import UptoEvmClientScheme
from x402.mechanisms.evm.upto.facilitator import UptoEvmScheme as UptoEvmFacilitatorScheme
from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo

# Your testnet wallet file (keys: keep it out of any repo), from new_testnet_wallets.py.
WALLETS_FILE = Path(os.environ.get("PROVO_TESTNET_WALLETS", "")).expanduser()
if not WALLETS_FILE.is_file():
    pytest.skip("set PROVO_TESTNET_WALLETS to your testnet wallet file (docs/testnets.md)", allow_module_level=True)
W = json.loads(WALLETS_FILE.read_text())
if not (W.get("mezo_facilitator") and (W.get("mezo_test_token") or {}).get("address")):
    pytest.skip(
        "no Mezo test token yet: fund mezo_facilitator, then run scripts/mezo-testnet/setup.js", allow_module_level=True
    )

NET, RPC = "eip155:31611", "https://rpc.test.mezo.org"
TOKEN = W["mezo_test_token"]
ASSET, SYMBOL, DECIMALS = TOKEN["address"], TOKEN["symbol"], TOKEN["decimals"]
AMOUNT = 12_500_000_000_000_000_001  # 12.500000000000000001 PTUSD (over $10)
AMOUNT_STR = "12.500000000000000001"
EXPLORER = "https://explorer.test.mezo.org/tx/"


def _rpc(method, params):
    said = "no answer"
    for _ in range(5):
        r = requests.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=20)
        if r.status_code == 200 and "result" in r.json():
            return r.json()["result"]
        said = f"{r.status_code} {r.text[:200]}"
        time.sleep(2)
    raise RuntimeError(f"Mezo RPC {method}: {said}")


def balance(owner):
    data = "0x70a08231" + owner.lower().removeprefix("0x").rjust(64, "0")
    return int(_rpc("eth_call", [{"to": ASSET, "data": data}, "latest"]), 16)


@pytest.fixture(scope="module")
def seller():
    """A local seller that verifies and settles through the SDK's facilitator."""
    signer = FacilitatorWeb3Signer(private_key=W["mezo_facilitator"]["key"], rpc_url=RPC)
    facilitator = register_exact_evm_facilitator(x402FacilitatorSync(), signer, networks=NET)
    facilitator.register([NET], UptoEvmFacilitatorScheme(signer))
    exact = PaymentRequirements(
        scheme="exact",
        network=NET,
        asset=ASSET,
        amount=str(AMOUNT),
        pay_to=W["evm_seller"]["address"],
        max_timeout_seconds=300,
        extra={"name": TOKEN["name"], "version": TOKEN["version"], "assetTransferMethod": "permit2"},
    )
    upto = exact.model_copy(
        update={"scheme": "upto", "extra": {**(exact.extra or {}), "facilitatorAddress": signer.address}}
    )
    # charged: an upto payment's, which settles this much of the most the payer signed for
    seen = {"verify": None, "settle": None, "drop_reply": False, "charged": None}

    class Seller(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            req = exact if seen["charged"] is None else upto
            sig = self.headers.get("PAYMENT-SIGNATURE")
            if not sig:
                self.send_response(402)
                self.send_header(
                    "PAYMENT-REQUIRED",
                    encode_payment_required_header(
                        PaymentRequired(
                            resource=ResourceInfo(url=f"http://{self.headers['Host']}{self.path}"),
                            accepts=[req],  # resource: as the SDK's own HTTP server sends it
                            extensions={EIP2612_GAS_SPONSORING_KEY: declare_eip2612_gas_sponsoring_extension()},
                        )
                    ),
                )
                self.end_headers()
                return
            payload = decode_payment_signature_header(sig)
            seen["verify"] = v = facilitator.verify(payload, req)
            if not v.is_valid:
                self.send_response(402)
                self.end_headers()
                return
            if seen["charged"] is not None:
                req = req.model_copy(update={"amount": str(seen["charged"])})
            seen["settle"] = s = facilitator.settle(payload, req)
            if seen["drop_reply"]:  # settled, but the reply is lost
                self.send_response(502)
                self.end_headers()
                return
            self.send_response(200 if s.success else 402)
            self.send_header("PAYMENT-RESPONSE", encode_payment_response_header(s))
            self.end_headers()
            self.wfile.write(b"ok")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Seller)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/data", seen
    stop(srv)


def _resolved(p):
    """The lost reply's receipt, resolved from the chain (a fresh transaction takes a few seconds to show)."""
    for _ in range(20):
        found = resolve(p.receipt, prev_hash=CHAIN[-1]["receiptHash"], signer=KEY, config=X402Config(rpc={NET: RPC}))
        if found is not None:
            CHAIN.append(found.to_dict())
            return CHAIN[-1]
        time.sleep(3)
    raise AssertionError("the chain never told")


def _wait_for_balances(payer, to, before, moved=AMOUNT):
    after = before
    for _ in range(30):
        after = balance(payer), balance(to)
        if after[1] - before[1] == moved:
            return after
        time.sleep(2)
    return after


from support.servers import stop  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, verify  # noqa: E402
from linkhash.provo.rails.x402 import X402Checks, X402Config, attach, payment, resolve  # noqa: E402

KEY = LocalSigner(bytes(range(32)))
CHAIN = []  # this file's receipts, in order: each links to the one before


def _pay(session, url, key):
    prev = CHAIN[-1]["receiptHash"] if CHAIN else None
    with payment(agent_name="test-agent", idempotency_key=key, prev_hash=prev) as p:
        try:
            p.response = session.get(url, timeout=400)
        except Exception as e:  # a lost reply: the receipt is set anyway
            p.response = e
    assert p.receipt is not None
    CHAIN.append(p.receipt.to_dict())
    return p


def _session(upto=False):
    """The SDK's EVM client, attached. The test token isn't in the SDK's tables: declared
    to its spend controls (kept on) and to Provo (decimals). The RPC signer is
    needed for Permit2's gasless approval."""
    c = x402ClientSync()
    payer = EthAccountSignerWithRPC(Account.from_key(W["evm_payer"]["key"]), RPC)
    register_exact_evm_client(c, payer)
    if upto:
        c.register(NET, UptoEvmClientScheme(payer))
    c.set_spend_controls(
        {"allowed_assets": [{"network": NET, "asset": ASSET, "max_amount_per_payment": str(20 * 10**DECIMALS)}]}
    )
    return attach(KEY, c, policy=NO_POLICY, assets={ASSET: (SYMBOL, DECIMALS)})


def test_live_mezo_lost_upto_reply_reads_what_moved(seller, capsys):
    """upto: the payer signs for at most 12.5 PTUSD and a unit, and the seller charges 5. With the reply lost, only the
    chain's Transfer event says how much moved. First: what's left of the payer's allowance to Permit2 is replaced, and
    used up, by the payments after it."""
    url, seen = seller
    payer, to, charged = W["evm_payer"]["address"], W["evm_seller"]["address"], 5 * 10**DECIMALS
    before = balance(payer), balance(to)
    seen.update(drop_reply=True, charged=charged)
    try:
        p = _pay(_session(upto=True), url, "mezo-upto-" + os.urandom(3).hex())
    finally:
        seen.update(drop_reply=False, charged=None)
    assert p.receipt is not None and seen["settle"].success, seen["settle"]
    lost = p.receipt.to_dict()
    assert lost["outcome"]["status"] == "settlement_unknown" and lost["railDetail"]["scheme"] == "upto"
    d = _resolved(p)
    assert d["outcome"]["status"] == "settled" and d["railReference"] == seen["settle"].transaction
    assert d["intent"]["maxMoney"]["amount"] == AMOUNT_STR
    assert d["amountSettled"] == {"amount": "5", "currency": SYMBOL} and d["anomalies"] is None
    after = _wait_for_balances(payer, to, before, charged)
    assert (before[0] - after[0], after[1] - before[1]) == (charged, charged)
    with capsys.disabled():
        print(
            f"\n  Mezo lost upto reply: settled 5 of {AMOUNT_STR} {SYMBOL}\n    {EXPLORER}{seen['settle'].transaction}"
        )


def test_live_mezo_18_decimal_payment(seller, capsys):
    """Over $10 in an 18-decimal token, to the last of its 18 decimals."""
    url, seen = seller
    payer, to = W["evm_payer"]["address"], W["evm_seller"]["address"]
    before = balance(payer), balance(to)
    assert before[0] >= AMOUNT, f"the payer holds {before[0]} units; run scripts/mezo-testnet/setup.js"
    p = _pay(_session(), url, "mezo-" + os.urandom(3).hex())
    assert seen["verify"] is not None and seen["verify"].is_valid, seen["verify"]
    assert isinstance(p.response.raw, requests.Response)  # the sync client's own answer
    assert p.response.status_code == 200 and seen["settle"].success, seen["settle"]
    assert p.receipt is not None
    d = p.receipt.to_dict()
    assert d["outcome"]["status"] == "settled" and d["railReference"] == seen["settle"].transaction
    assert d["amountSettled"] == {"amount": AMOUNT_STR, "currency": SYMBOL}
    after = _wait_for_balances(payer, to, before)
    assert before[0] - after[0] == AMOUNT and after[1] - before[1] == AMOUNT
    with capsys.disabled():
        print(f"\n  Mezo: {d['receiptId']} settled {AMOUNT_STR} {SYMBOL}\n    {EXPLORER}{seen['settle'].transaction}")


def test_live_mezo_lost_reply_is_resolved_from_the_chain(seller, capsys):
    url, seen = seller
    seen["drop_reply"] = True
    try:
        p = _pay(_session(), url, "mezo-lost-" + os.urandom(3).hex())
    finally:
        seen["drop_reply"] = False
    assert p.receipt is not None
    assert seen["settle"].success and p.receipt.status == "settlement_unknown"
    d = _resolved(p)
    assert d["outcome"]["status"] == "settled" and d["railReference"] == seen["settle"].transaction
    assert d["amountSettled"] == {"amount": AMOUNT_STR, "currency": SYMBOL}
    report = verify(CHAIN, [KEY.public_key()], checks=[X402Checks()])
    assert report.ok and report.chains == 1 and report.count == len(CHAIN) == 5, report
    with capsys.disabled():
        print(f"\n  Mezo lost reply: {d['receiptId']} resolves {p.receipt.receipt_id}; chain of 5 verifies")
