"""Live TON payments through the SDK's own facilitator, run locally (testnet only).

The public facilitator doesn't settle TON, so these tests run the SDK's
x402FacilitatorSync with its TON scheme in-process: a local seller verifies and
settles through it, and the payer uses the SDK's TON client with the hooks
Provo registers. Balances are then read on-chain, not from the facilitator.

Needs:
  * $PROVO_TESTNET_WALLETS: your wallet file, with ton_payer, ton_seller,
    ton_facilitator (highload v3, >= 1.04 TON) and ton_test_jetton (the test token);
  * $PROVO_TONCENTER_KEY_FILE: a file holding your toncenter testnet API key.
Run:
    PROVO_LIVE_TESTNET=1 uv run --group x402 pytest tests/integration/live/test_x402_ton.py -v -s
One payment through requests, one through httpx (the async x402Client), and one lost reply
resolved from the chain (the payer wallet's transaction whose incoming body is
the payer's signed body). Each paid run moves 0.01 test token and costs the
facilitator about 0.0125 TON.
"""

import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("pytoniq_core", reason="install with: uv run --group x402 ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run live testnet payments", allow_module_level=True)

import httpx
import requests
from x402 import x402Client, x402ClientSync
from x402.facilitator import x402FacilitatorSync
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.mechanisms.tvm.exact.client import ExactTvmScheme as TvmClientScheme
from x402.mechanisms.tvm.exact.facilitator import ExactTvmScheme as TvmFacilitatorScheme
from x402.mechanisms.tvm.signers import (
    FacilitatorHighloadV3Signer,
    HighloadV3Config,
    WalletV5R1Config,
    WalletV5R1MnemonicSigner,
)
from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo

# Your testnet wallet file and toncenter API key file (keep both out of any repo).
WALLETS_FILE = Path(os.environ.get("PROVO_TESTNET_WALLETS", "")).expanduser()
KEY_FILE = Path(os.environ.get("PROVO_TONCENTER_KEY_FILE", "")).expanduser()
if not (WALLETS_FILE.is_file() and KEY_FILE.is_file()):
    pytest.skip("set PROVO_TESTNET_WALLETS and PROVO_TONCENTER_KEY_FILE (docs/testnets.md)", allow_module_level=True)
W = json.loads(WALLETS_FILE.read_text())
API_KEY = KEY_FILE.read_text().strip()
NET, AMOUNT = "tvm:-3", 10_000  # 0.01 test token (6 decimals)
MINTER = W["ton_test_jetton"]["minter"]
V3 = "https://testnet.toncenter.com/api/v3"


def jetton_balance(owner):
    said = "no answer"
    for _ in range(5):
        r = requests.get(
            f"{V3}/jetton/wallets",
            params={"owner_address": owner, "jetton_address": MINTER},
            headers={"X-API-Key": API_KEY},
            timeout=20,
        )
        if r.status_code == 200:
            ws = r.json().get("jetton_wallets", [])
            return int(ws[0]["balance"]) if ws else 0
        said = str(r.status_code)
        time.sleep(2)
    raise RuntimeError(f"toncenter v3 answered {said}")


@pytest.fixture(scope="module")
def seller():
    """A local seller that verifies and settles through the SDK's facilitator."""
    cfg = HighloadV3Config.from_private_key(W["ton_facilitator"]["key"])
    cfg.api_key = API_KEY
    signer = FacilitatorHighloadV3Signer({NET: cfg})
    facilitator = x402FacilitatorSync()  # register() returns it as the SDK's base type: keep it as it is
    facilitator.register([NET], TvmFacilitatorScheme(signer))
    req = PaymentRequirements(
        scheme="exact",
        network=NET,
        asset=MINTER,
        amount=str(AMOUNT),
        pay_to=W["ton_seller"]["address"],
        max_timeout_seconds=300,
        extra={"areFeesSponsored": True},
    )
    seen = {"verify": None, "settle": None, "drop_reply": False}

    class Seller(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            sig = self.headers.get("PAYMENT-SIGNATURE")
            if not sig:
                self.send_response(402)
                self.send_header(
                    "PAYMENT-REQUIRED",
                    encode_payment_required_header(
                        PaymentRequired(
                            resource=ResourceInfo(url=f"http://{self.headers['Host']}{self.path}"),
                            accepts=[req],
                        )
                    ),
                )  # resource: as the SDK's own HTTP server sends it
                self.end_headers()
                return
            payload = decode_payment_signature_header(sig)
            seen["verify"] = v = facilitator.verify(payload, req)
            if not v.is_valid:
                self.send_response(402)
                self.end_headers()
                return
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
    signer.close()


def _wait_for_balances(payer, to, before):
    after = before
    for _ in range(30):
        after = jetton_balance(payer), jetton_balance(to)
        if after[1] - before[1] == AMOUNT:
            return after
        time.sleep(4)
    return after


from support.servers import stop  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, verify  # noqa: E402
from linkhash.provo.rails.x402 import X402Checks, X402Config, attach, payment, resolve  # noqa: E402

KEY = LocalSigner(bytes(range(32)))
CHAIN = []  # this file's receipts, in order: each links to the one before


def _pay(session, url, key):
    prev = CHAIN[-1]["receiptHash"] if CHAIN else None
    if not hasattr(session, "mount"):  # an httpx.AsyncClient

        async def go():
            async with session:
                with payment(agent_name="test-agent", idempotency_key=key, prev_hash=prev) as p:
                    p.response = await session.get(url, timeout=400)
            return p

        p = asyncio.run(go())
    else:
        with payment(agent_name="test-agent", idempotency_key=key, prev_hash=prev) as p:
            try:
                p.response = session.get(url, timeout=400)
            except Exception as e:  # a lost reply: the receipt is set anyway
                p.response = e
    assert p.receipt is not None
    CHAIN.append(p.receipt.to_dict())
    return p


def _session(use_httpx=False):
    """The SDK's TON client, attached. The test token isn't in the SDK's tables:
    declared to its spend controls (kept on) and to Provo (decimals)."""
    cfg = WalletV5R1Config.from_private_key(NET, W["ton_payer"]["key"])
    cfg.api_key = API_KEY
    c = x402Client() if use_httpx else x402ClientSync()
    c.register(NET, TvmClientScheme(WalletV5R1MnemonicSigner(cfg)))
    c.set_spend_controls({"allowed_assets": [{"network": NET, "asset": MINTER, "max_amount_per_payment": "1000000"}]})
    return attach(KEY, c, policy=NO_POLICY, assets={MINTER: ("TST", 6)})


def test_live_ton_payment(seller, capsys):
    url, seen = seller
    payer, to = W["ton_payer"]["address"], W["ton_seller"]["address"]
    before = jetton_balance(payer), jetton_balance(to)
    p = _pay(_session(), url, "ton-" + os.urandom(3).hex())
    assert isinstance(p.response.raw, requests.Response)  # the sync client's own answer
    assert p.response.status_code == 200 and seen["settle"].success
    assert p.receipt is not None
    d = p.receipt.to_dict()
    assert d["outcome"]["status"] == "settled" and d["railReference"] == seen["settle"].transaction
    assert d["amountSettled"] == {"amount": "0.01", "currency": "TST"} and d["prevReceiptHash"] == "genesis"
    after = _wait_for_balances(payer, to, before)
    assert before[0] - after[0] == AMOUNT and after[1] - before[1] == AMOUNT
    with capsys.disabled():
        print(f"\n  TON: {d['receiptId']} settled {seen['settle'].transaction}")


def test_live_ton_payment_through_httpx(seller, capsys):
    url, seen = seller
    payer, to = W["ton_payer"]["address"], W["ton_seller"]["address"]
    before = jetton_balance(payer), jetton_balance(to)
    p = _pay(_session(use_httpx=True), url, "ton-httpx-" + os.urandom(3).hex())
    assert isinstance(p.response.raw, httpx.Response)  # the async client's own answer
    assert p.response.status_code == 200 and seen["settle"].success
    assert p.receipt is not None
    d = p.receipt.to_dict()
    assert d["outcome"]["status"] == "settled" and d["railReference"] == seen["settle"].transaction
    assert d["prevReceiptHash"] == CHAIN[-2]["receiptHash"]
    after = _wait_for_balances(payer, to, before)
    assert before[0] - after[0] == AMOUNT and after[1] - before[1] == AMOUNT
    with capsys.disabled():
        print(f"\n  TON (httpx): {d['receiptId']} settled {seen['settle'].transaction}")


def test_live_ton_lost_reply_is_resolved_from_the_chain(seller, capsys):
    url, seen = seller
    seen["drop_reply"] = True
    try:
        p = _pay(_session(), url, "ton-lost-" + os.urandom(3).hex())
    finally:
        seen["drop_reply"] = False
    assert p.receipt is not None
    assert seen["settle"].success and p.receipt.status == "settlement_unknown"
    assert p.receipt.prev_hash == CHAIN[-2]["receiptHash"]
    resolved = None
    for _ in range(20):
        resolved = resolve(
            p.receipt, prev_hash=CHAIN[-1]["receiptHash"], signer=KEY, config=X402Config(toncenter_api_key=API_KEY)
        )
        if resolved is not None:
            break
        time.sleep(4)
    assert resolved is not None
    d = resolved.to_dict()
    CHAIN.append(d)
    assert d["outcome"]["status"] == "settled" and d["railReference"] == seen["settle"].transaction
    assert (
        d["railDetail"]["resolvesReceiptId"] == p.receipt.receipt_id and d["railDetail"]["resolvesVia"] == "chain_query"
    )
    report = verify(CHAIN, [KEY.public_key()], checks=[X402Checks()])
    assert report.ok and report.chains == 1 and report.count == 4, report
    with capsys.disabled():
        print(f"\n  TON lost reply: {d['receiptId']} resolves {p.receipt.receipt_id}; chain of 4 verifies")
