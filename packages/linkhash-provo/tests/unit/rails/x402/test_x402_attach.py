"""What attach() keeps of yours, and what it records of your own refusals: a client is attached
once; httpx's TLS, pool and proxy settings reach the transport under the payment's, and a
session's adapter keeps its retries and pool sizes; a request's own hooks= doesn't hide the
settlement; a before-payment hook of yours that refuses is your policy's refusal; and a float
in the seller's terms doesn't stop the payment. Offline: stub sellers on localhost."""

import asyncio
import ssl

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")  # with its httpx and requests

import httpx  # noqa: E402, RUF100
import requests  # noqa: E402, RUF100
from eth_account import Account
from requests.adapters import HTTPAdapter
from support.values import present
from support.x402_seller import ForwardProxy, StubSeller
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner
from x402.schemas import AbortResult

from linkhash.provo import NO_POLICY, LocalSigner
from linkhash.provo.rails.x402 import attach, payment, quote
from linkhash.provo.spec.verdicts import deciding

KEY = LocalSigner(bytes(range(32)))


@pytest.fixture
def seller():
    s = StubSeller()
    yield s
    s.close()


def x402_client[C: (x402Client, x402ClientSync)](kind: type[C]) -> C:
    return register_exact_evm_client(kind(), EthAccountSigner(Account.create()))


def paid_async(http, url):
    async def go():
        async with http:
            with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
                response = await http.get(url)
        return p.receipt, response

    return asyncio.run(go())


@pytest.mark.parametrize("kind", [x402ClientSync, x402Client])
def test_a_client_is_attached_once(seller, kind):
    c = x402_client(kind)
    http = attach(KEY, c, policy=NO_POLICY)
    with pytest.raises(ValueError, match="already attached"):
        attach(KEY, c, policy=NO_POLICY)
    if kind is x402ClientSync:
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            http.get(seller.url, timeout=10)
        receipt = p.receipt
    else:
        receipt, _ = paid_async(http, seller.url)
    assert receipt is not None
    assert seller.paid == 1 and receipt.status == "settled"  # the one attachment pays


def test_httpx_tls_settings_reach_the_paying_transport(tmp_path):
    seller = StubSeller(tls_dir=tmp_path)
    try:
        trusted = ssl.create_default_context(cafile=seller.ca)
        receipt, response = paid_async(
            attach(KEY, x402_client(x402Client), policy=NO_POLICY, verify=trusted), seller.url
        )
        assert receipt is not None
        assert response.status_code == 200 and seller.paid == 1 and receipt.status == "settled"
    finally:
        seller.close()


def test_an_httpx_proxy_carries_the_paid_request_too(seller):
    proxy = ForwardProxy()
    try:
        receipt, response = paid_async(
            attach(KEY, x402_client(x402Client), policy=NO_POLICY, proxy=proxy.url), seller.url
        )
        assert receipt is not None
        assert response.status_code == 200 and seller.paid == 1 and receipt.status == "settled"
        assert proxy.seen == [seller.url, seller.url]  # the unpaid request and the paid one
    finally:
        proxy.close()


def test_httpx_options_that_would_bypass_the_payment_are_refused():
    with pytest.raises(TypeError, match="mounts"):
        attach(KEY, x402_client(x402Client), policy=NO_POLICY, mounts={"http://": httpx.AsyncHTTPTransport()})
    with pytest.raises(TypeError, match="your transport"):
        attach(KEY, x402_client(x402Client), policy=NO_POLICY, transport=httpx.AsyncHTTPTransport(), verify=False)


def test_a_session_s_adapter_keeps_its_retries_and_pool_sizes(seller):
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=5, pool_maxsize=50))
    attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY, session=session)
    adapter = session.get_adapter("https://api.example/")
    assert isinstance(adapter, HTTPAdapter)  # the one mounted, kept
    assert adapter.max_retries.total == 5 and adapter.poolmanager.connection_pool_kw["maxsize"] == 50
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    assert seller.paid == 1 and p.receipt.status == "settled"


@pytest.mark.parametrize("version", [1, 2])
def test_a_request_s_own_hooks_don_t_hide_the_settlement(seller, version):
    seen = []
    seller.version = version
    session = attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url, timeout=10, hooks={"response": [lambda r, *a, **k: seen.append(r.status_code)]})
    assert p.receipt is not None
    assert seen and p.receipt.status == "settled", p.receipt.to_dict()["outcome"]

    seller.mode = "refuse"  # a 402 again, after the payment was sent
    with payment(agent_name="a", idempotency_key="k2", prev_hash=None) as p:
        session.get(seller.url, timeout=10, hooks={"response": [lambda r, *a, **k: None]})
    assert p.receipt is not None
    assert p.receipt.status == "failed"


@pytest.mark.parametrize("version", [1, 2])
def test_a_seller_s_stated_refusal_is_kept(seller, version):
    """A payment refused after it was sent is failed (credential_invalid, POV 10.1) either way; when the seller
    says why (x402's PaymentRequired error), its words are on the receipt too."""
    seller.version, seller.mode = version, "refuse"
    session = attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key="quiet", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    quiet = p.receipt.to_dict()
    assert quiet["outcome"]["error"]["code"] == "credential_invalid" and "sellerError" not in quiet["railDetail"]
    seller.refusal = "sold out"
    with payment(agent_name="a", idempotency_key="said", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    said = p.receipt.to_dict()
    assert said["outcome"]["error"]["code"] == "credential_invalid" and said["railDetail"]["sellerError"] == "sold out"


def refuse_over_a_cent(ctx):
    if int(ctx.selected_requirements.amount) > 10_000:
        return AbortResult(reason="over my per-call limit")
    return None


@pytest.mark.parametrize("first", ["yours", "provo"])
def test_your_own_hook_s_refusal_is_your_policy_s(seller, first):
    """Registered before or after attach: policy_blocked, with your hook's reason, not a retry."""
    c = x402_client(x402ClientSync)
    if first == "yours":
        c.on_before_payment_creation(refuse_over_a_cent)
    session = attach(KEY, c, policy=NO_POLICY)
    if first == "provo":
        c.on_before_payment_creation(refuse_over_a_cent)
    seller.price = "20000"
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p, pytest.raises(Exception, match="per-call"):
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert seller.paid == 0 and r["outcome"]["status"] == "policy_blocked", r["outcome"]
    assert r["verdict"]["kind"] == "deny" and "over my per-call limit" in present(deciding(r["verdict"]))["reasons"][0]
    assert r["railDetail"]["refusedBy"] == "x402_hook"

    seller.price = "10000"  # within it: your hook lets it through
    with payment(agent_name="a", idempotency_key="k2", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    assert seller.paid == 1 and p.receipt.status == "settled"


@pytest.mark.parametrize("kind", [x402ClientSync, x402Client])
def test_a_payment_policy_of_yours_that_leaves_no_offer_is_your_policy_s_refusal(seller, kind):
    """A payment policy registered on the x402 client filters the seller's offers. Catches its refusal recorded as a
    fault of the seller's, not as a payment your policy blocked."""
    c = x402_client(kind)
    c.register_policy(lambda version, offers: [])
    http = attach(KEY, c, policy=NO_POLICY)

    async def on_a_loop():
        with pytest.raises(Exception, match="filtered out by policies"):
            await http.get(seller.url)

    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        if kind is x402Client:
            asyncio.run(on_a_loop())
        else:
            with pytest.raises(Exception, match="filtered out by policies"):
                http.get(seller.url, timeout=10)
    r = present(p.receipt).to_dict()
    assert seller.paid == 0 and r["outcome"]["status"] == "policy_blocked"
    assert r["outcome"]["error"]["code"] == "policy_denied" and r["verdict"]["kind"] == "deny"


def test_a_float_in_the_seller_s_terms_doesn_t_stop_the_payment(seller):
    seller.extra = {"name": "USDC", "version": "2", "feeRate": 0.5}
    session = attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY)
    assert quote(session, seller.url, timeout=10).status.value == "offered"
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    assert seller.paid == 1 and p.receipt.status == "settled"
    assert p.receipt.to_dict()["offer"]["offerRef"].startswith("sha256:")


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    "refusal, price_after, code, stage",
    [
        (None, "50000", "price_exceeded", "authorize"),  # asks 0.05 after 0.01 was signed: over its ceiling (§7.1)
        ("insufficient_funds", None, "insufficient_funds", "authorize"),  # the payer's wallet, not its config
        ("authorization expired", None, "credential_expired", "authorize"),
        ("sold out", "5000", "credential_invalid", "validate"),  # asks less: not a price it went over
        # its facilitator's simulation failed (as on Solana devnet, the payer short of USDC): the
        # payment was signed as asked and failed, so not a credential's fault, nor a configuration to fix
        (
            "the facilitator refused it: invalid_exact_svm_transaction_simulation_failed",
            None,
            "counterparty_rejected",
            "authorize",
        ),
    ],
)
def test_a_seller_that_asks_again_after_the_payment_says_why(seller, version, refusal, price_after, code, stage):
    """A 402 after the payment was sent: a price now over what was signed is price_exceeded, a short balance
    insufficient_funds (never credential_invalid, retryAction fix_configuration, for an empty wallet)."""
    seller.version, seller.mode, seller.refusal, seller.price_after = version, "refuse", refusal, price_after
    session = attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    out = p.receipt.to_dict()["outcome"]
    assert (out["status"], out["error"]["code"], out["stage"]) == ("failed", code, stage)


def test_a_fresh_402_header_of_version_1_is_read_too(seller):
    """A seller may ask again in the PAYMENT-REQUIRED header with a version-1 payload, which the SDK decodes too:
    its price is maxAmountRequired there. Catches the price lost, and a receipt that says credential_invalid without
    the seller's words. Version 1 only: after a version-2 payment, x402 2.28.0's client itself fails on such a header
    (PaymentRequiredV1 has no extensions), before Provo reads it."""
    version = 1
    seller.version, seller.mode, seller.refusal, seller.price_after = version, "refuse", "the price went up", "50000"
    seller.again_in_v1_header = True
    session = attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    out = p.receipt.to_dict()["outcome"]
    assert (out["status"], out["error"]["code"], out["stage"], out["error"].get("message")) == (
        "failed",
        "price_exceeded",
        "authorize",
        "the price went up",
    )


def test_amounts_are_exact_whatever_precision_the_host_set(seller):
    """An atomic price becomes its amount exactly, even with the host's decimal precision set below its digits."""
    import decimal

    seller.price = "300499"  # 0.300499 USDC: six digits, under the SDK's default cap of 1
    session = attach(KEY, x402_client(x402ClientSync), policy=NO_POLICY)
    with decimal.localcontext(prec=4), payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url, timeout=10)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["offer"]["amount"] == r["amountSettled"] == {"amount": "0.300499", "currency": "USDC"}
