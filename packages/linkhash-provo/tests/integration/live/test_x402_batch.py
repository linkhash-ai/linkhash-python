"""Live, on Base Sepolia: a batch-settlement channel through the official x402 SDK, paid through Provo's attach(),
against a local seller built on the SDK's own resource server and batch-settlement scheme, settling through the
public x402.org facilitator, or your own (PROVO_BASE_FACILITATOR). Three requests (a deposit with its first voucher,
then vouchers alone), a cooperative refund (the seller claims what it's owed, and the rest comes back), and
resolve_channel reading the contract's events. The seller's receiver and authorizer are fresh accounts. About 0.03
test USDC.

    PROVO_LIVE_TESTNET=1 uv run --group x402 pytest tests/integration/live/test_x402_batch.py -v -s
"""

import os
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run live testnet payments", allow_module_level=True)

from eth_account import Account
from support.live_chains import NETWORKS, WALLETS, a_facilitator
from support.servers import stop
from x402 import x402ClientSync, x402ResourceServerSync
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.mechanisms.evm.batch_settlement.authorizer_signer import LocalAuthorizerSigner
from x402.mechanisms.evm.batch_settlement.client import BatchSettlementDepositPolicy, BatchSettlementEvmScheme
from x402.mechanisms.evm.batch_settlement.server.scheme import BatchSettlementEvmScheme as BatchServerScheme
from x402.mechanisms.evm.batch_settlement.server.scheme import BatchSettlementEvmSchemeServerConfig
from x402.mechanisms.evm.signers import EthAccountSigner
from x402.schemas import PaymentPayload, ResourceConfig, ResourceInfo

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify
from linkhash.provo.rails.x402 import X402Checks, X402Config, attach, resolve_channel

NET = NETWORKS["base-sepolia"]
KEY = LocalSigner.generate()
EXPLORER = "https://sepolia.basescan.org/tx/"


class Seller:
    """The SDK's resource server and batch-settlement scheme, behind a local HTTP server. Not under test."""

    def __init__(self):
        self.receiver = Account.create().address  # where its claims settle: a fresh address
        config = BatchSettlementEvmSchemeServerConfig(
            receiver_authorizer_signer=LocalAuthorizerSigner(Account.create()),
            withdraw_delay=3600,  # seconds: the least a facilitator may ask for (PayAI's does)
        )
        self.core = x402ResourceServerSync(a_facilitator())
        # x402 2.28.0's own BatchSettlementEvmScheme doesn't match its SchemeNetworkServer protocol (payment_flows'
        # type, and enhance_payment_requirements' last parameter, _extension_keys for extensions): an SDK typing bug
        self.core.register(NET["caip2"], BatchServerScheme(self.receiver, config))  # pyright: ignore[reportArgumentType]
        self.core.initialize()
        resource = ResourceConfig(scheme="batch-settlement", pay_to=self.receiver, price="$0.01", network=NET["caip2"])
        self.requirements = self.core.build_payment_requirements(resource)
        seller = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                seller.serve(self)

            do_POST = do_GET

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/route"

    def _ask(self, h, error=None):
        pr = self.core.create_payment_required_response(self.requirements, ResourceInfo(url=self.url), error)
        h.send_response(402)
        h.send_header("PAYMENT-REQUIRED", encode_payment_required_header(pr))
        h.end_headers()

    def serve(self, h):
        sig = h.headers.get("PAYMENT-SIGNATURE")
        if not sig:
            return self._ask(h)
        payload = decode_payment_signature_header(sig)
        assert isinstance(payload, PaymentPayload)  # x402 v2's, as batch settlement pays
        req = self.core.find_matching_requirements(self.requirements, payload) or self.requirements[0]
        checked = self.core.verify_payment(payload, req)
        if not checked.is_valid:
            return self._ask(h, checked.invalid_reason)
        sr = self.core.settle_payment(payload, req)
        h.send_response(200 if sr.success else 402)
        h.send_header("PAYMENT-RESPONSE", encode_payment_response_header(sr))
        h.end_headers()
        h.wfile.write(b'{"route": "ok"}')


def test_a_batch_settlement_channel_on_base_sepolia():
    seller = Seller()
    scheme = BatchSettlementEvmScheme(
        EthAccountSigner(Account.from_key(WALLETS["evm_payer"]["key"])),
        BatchSettlementDepositPolicy(deposit_multiplier=10),  # 0.10 USDC: likewise
    )
    client = x402ClientSync()
    client.register(NET["caip2"], scheme)
    session = attach(KEY, client, policy=NO_POLICY)
    saved: list = []
    try:
        for i in range(3):
            prev = saved[-1].receipt_hash if saved else None
            with payment(agent_name="route-agent", idempotency_key=f"route-{i}", prev_hash=prev) as p:
                answer = session.get(seller.url, timeout=180)
            assert answer.status_code == 200, answer.text
            saved += p.receipts
        back = scheme.refund(seller.url)  # the seller claims what it's owed, and the rest comes back
        assert back.success, back
        config = X402Config(rpc={NET["caip2"]: NET["rpc"]})
        found = []
        for _ in range(20):  # the node may serve the refund's logs a few seconds after it's mined
            found = resolve_channel(saved, prev_hash=saved[-1].receipt_hash, signer=KEY, config=config)
            if len(found) >= 2:
                break
            time.sleep(3)
        saved += found
    finally:
        stop(seller.http)
    rs = [r.to_dict() for r in saved]
    for r in rs:
        tx = r["railReference"]
        amount = (r["amountSettled"] or r["intent"]["maxMoney"])["amount"]
        print(r["outcome"]["status"], amount, EXPLORER + tx if tx else "")
    assert [r["outcome"]["status"] for r in rs] == ["escrowed", "pending", "pending", "pending", "settled", "released"]
    assert rs[4]["railDetail"]["resolvesReceiptId"] == rs[3]["receiptId"]
    # three requests of 0.01: all the seller claimed, and the rest of the deposit came back
    settled, released = Decimal(rs[4]["amountSettled"]["amount"]), Decimal(rs[5]["amountSettled"]["amount"])
    assert settled == Decimal("0.03")
    assert settled + released == Decimal(rs[0]["amountSettled"]["amount"])
    report = verify(rs, [KEY.public_key()], checks=[X402Checks()])
    assert report.ok, report.error
