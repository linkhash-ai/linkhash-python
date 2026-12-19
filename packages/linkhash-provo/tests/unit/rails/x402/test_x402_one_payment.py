"""One payment() block, one payment, on x402: an attached client won't pay where no block is
open (a worker thread doesn't inherit one), a retry after a refusal isn't paid under the
refusal's receipt, and two requests at once in one block don't both pay. Offline."""

import asyncio
import contextlib
import contextvars
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.x402_seller import StubSeller
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, policy
from linkhash.provo.rails.x402 import attach, payment

KEY = LocalSigner(bytes(range(32)))


@pytest.fixture
def seller():
    s = StubSeller()
    yield s
    s.close()


def session(sdk_spend_controls=True, policy=NO_POLICY):
    c = x402ClientSync()
    register_exact_evm_client(c, EthAccountSigner(Account.create()))
    return attach(KEY, c, policy=policy, sdk_spend_controls=sdk_spend_controls)


def test_no_block_open_nothing_is_paid(seller):
    with pytest.raises(Exception, match=r"no payment\(\) block is open"):
        session().get(seller.url, timeout=10)
    assert seller.paid == 0


def test_a_worker_thread_pays_only_in_the_block_s_context(seller):
    s = session()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p, ThreadPoolExecutor(1) as pool:
        with pytest.raises(Exception, match=r"no payment\(\) block is open"):  # threads don't inherit it
            pool.submit(s.get, seller.url, timeout=10).result()
        assert seller.paid == 0
        response = pool.submit(contextvars.copy_context().run, s.get, seller.url, timeout=10).result()
    assert p.receipt is not None
    assert response.status_code == 200 and seller.paid == 1 and p.receipt.status == "settled"


def test_the_policy_decides_a_payment_made_on_another_thread(seller):
    """The policy is the attached client's, so it decides wherever the client pays: on a worker thread too."""
    limits = policy(policy_id="t", merchant_allowlist=["someone-else"])
    s = session(policy=limits)

    def buy():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p, contextlib.suppress(Exception):
            s.get(seller.url, timeout=10)
        return p.receipt

    with ThreadPoolExecutor(1) as pool:
        r = pool.submit(buy).result()  # the block opens on the thread: the policy comes with the client, not a context
    assert limits.spent == {}
    assert r is not None
    assert r.status == "policy_blocked" and seller.paid == 0


@pytest.mark.parametrize("sdk_spend_controls", [True, False])
def test_a_retry_after_a_refusal_in_the_same_block_isn_t_paid(seller, sdk_spend_controls):
    """The block's one attempt was refused, and its receipt says so: a retry inside the same
    block would be paid under that receipt, so it isn't made. It needs a block of its own."""
    limits = policy(policy_id="t", max_per_tx={"USDC": "0.5"})
    s = session(sdk_spend_controls, policy=limits)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        seller.price = "900000"  # 0.90 USDC: over the policy
        with pytest.raises(Exception, match="per_tx_cap"):
            s.get(seller.url, timeout=10)
        seller.price = "10000"  # 0.01: within it
        with pytest.raises(Exception, match="open a new block"):
            s.get(seller.url, timeout=10)
    assert limits.spent == {}
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert seller.paid == 0 and r["outcome"]["status"] == "policy_blocked" and r["verdict"]["kind"] == "deny"


def test_a_retry_after_the_sdk_s_own_refusal_isn_t_paid(seller):
    s = session()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        seller.price = "2000000"  # 2 USDC: over the SDK's default $1 per payment
        with pytest.raises(Exception, match="spend_controls"):
            s.get(seller.url, timeout=10)
        seller.price = "10000"
        with pytest.raises(Exception, match="open a new block"):
            s.get(seller.url, timeout=10)
    assert p.receipt is not None
    assert seller.paid == 0 and p.receipt.status == "policy_blocked"


def test_two_requests_at_once_in_one_block_pay_once():
    """The block is claimed before signing, so a concurrent second request is aborted before
    it signs, and the policy checks the one that pays."""
    cheap, dear = StubSeller(), StubSeller()
    cheap.price, dear.price = "10000", "500000"  # 0.01 and 0.50 USDC
    try:
        c = x402Client()
        register_exact_evm_client(c, EthAccountSigner(Account.create()))
        limits = policy(policy_id="t", max_per_tx={"USDC": "0.10"})
        http = attach(KEY, c, policy=limits)

        async def go():
            with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
                results = await asyncio.gather(http.get(cheap.url), http.get(dear.url), return_exceptions=True)
            return p.receipt, results

        receipt, results = asyncio.run(go())
        assert limits.held == {}
        assert cheap.paid + dear.paid <= 1 and dear.paid == 0
        if cheap.paid:
            assert receipt is not None
            assert receipt.status == "settled" and receipt.to_dict()["amountSettled"]["amount"] == "0.01"
        assert sum(1 for r in results if isinstance(r, Exception)) >= 1
    finally:
        cheap.close()
        dear.close()
