"""x402.quote / aquote, offline against the stub seller: the seller's terms and policy's
answer, stopped before anything is signed; every case named, nothing paid, no receipt."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

import requests
from eth_account import Account
from support.servers import stop
from support.values import present
from support.x402_seller import OTHER, PAYTO
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, QuoteStatus
from linkhash.provo.rails.x402 import aquote, attach, payment, quote
from linkhash.provo.spec.verdicts import deciding

SEED = bytes(range(32))


def session(schemes=True, **options):
    client = x402ClientSync()
    if schemes:
        register_exact_evm_client(client, EthAccountSigner(Account.create()))
    return attach(LocalSigner(SEED), client, policy=NO_POLICY, **options)


@pytest.fixture
def plain():
    """A server answering with the status its path names (/200, /404, /503)."""

    class H(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            self.send_response(int(self.path.strip("/")))
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    stop(server)


def test_an_offer_is_what_the_payment_then_records(seller):
    s = session()
    q = quote(s, seller.url)
    assert q.status is QuoteStatus.OFFERED and q.allowed and seller.paid == 0  # nothing signed or sent
    assert q.offer is not None
    assert q.offer["amount"] == {"amount": "0.01", "currency": "USDC"} and q.offer["payTo"] == PAYTO
    assert q.verdict is not None
    assert q.verdict["kind"] == "allow"  # the SDK's spend controls let it through
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        s.get(seller.url)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert seller.paid == 1 and r["prevReceiptHash"] == "genesis"  # the quote took no place in the chain
    for k in ("amount", "rail", "offerRef", "network", "payTo"):
        assert q.offer[k] == r["offer"][k]  # the same offer, so the same offerRef


def test_over_the_sdk_cap_is_offered_and_denied(seller):
    seller.price = "2000000"  # 2 USDC, over the SDK's $1 cap
    q = quote(session(), seller.url)
    assert q.status is QuoteStatus.OFFERED and not q.allowed and seller.paid == 0
    assert q.verdict is not None
    assert q.verdict["kind"] == "deny" and present(deciding(q.verdict))["reasons"] == ["over your SDK cap per payment"]


def test_terms_this_client_cant_pay_are_unsupported(seller):
    q = quote(session(schemes=False), seller.url)  # no scheme registered for the network
    assert q.error is not None
    assert q.status is QuoteStatus.UNSUPPORTED and q.error.code.value == "unsupported_capability"
    assert q.offer is not None and q.verdict is None  # what was asked, for the record
    seller.asset = OTHER  # a token no table knows, with the SDK's controls off
    q = quote(session(sdk_spend_controls=False), seller.url)
    assert q.error is not None
    assert q.status is QuoteStatus.UNSUPPORTED and q.error.code.value == "validation_failed"
    assert q.error.message is not None
    assert "decimals" in q.error.message and seller.paid == 0


def test_free_and_unavailable(plain):
    s = session()
    assert quote(s, plain + "/200").status is QuoteStatus.FREE
    for path, code in (("/404", "counterparty_rejected"), ("/503", "rail_unavailable")):
        q = quote(s, plain + path)
        assert q.error is not None
        assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == code
    q = quote(s, "http://127.0.0.1:9/nothing")  # nobody listening
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == "rail_unavailable" and q.error.retryable


def test_a_url_that_isn_t_one_or_a_session_attach_didn_t_return_raises(seller):
    """Mistakes in the calling code raise; they aren't outcomes. Catches a quote that answers "unavailable" for a
    malformed URL, or reads a 402 through a session nobody attached (which would never record a payment)."""
    with pytest.raises(ValueError, match="Failed to parse"):
        quote(session(), "not a url")
    with requests.Session() as plain_session, pytest.raises(ValueError, match="attach"):
        quote(plain_session, seller.url)
    assert seller.paid == 0


def test_a_quote_inside_a_payment_block_leaves_the_payment_alone(seller):
    s = session()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        assert quote(s, seller.url).status is QuoteStatus.OFFERED
        s.get(seller.url)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and seller.paid == 1


def test_aquote_offers_the_seller_s_terms_and_allows_them_without_paying(seller):
    client = x402Client()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    http = attach(LocalSigner(SEED), client, policy=NO_POLICY)
    q = asyncio.run(aquote(http, seller.url))
    assert q.verdict is not None
    assert q.status is QuoteStatus.OFFERED and q.verdict["kind"] == "allow" and seller.paid == 0
