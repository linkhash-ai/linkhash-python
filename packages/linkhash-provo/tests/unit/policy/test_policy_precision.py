"""A policy's limits hold whatever decimal precision the host set: every sum it decides by is exact."""

import decimal

import pytest
from support.values import present

from linkhash.provo import LocalSigner, PolicyBlocked, payment, policy

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo.rails.x402 import attach

SIGNER = LocalSigner(bytes(range(32)))


def pay(limits, url, key):
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    try:
        with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p:
            attach(SIGNER, client, policy=limits).get(url)
    except PolicyBlocked as e:
        return present(present(e.payment).receipt)
    return present(p.receipt)


@pytest.mark.parametrize(
    "limits", [{"budget": {"USDC": "0.3"}}, {"max_per_day": {"USDC": "0.3"}}], ids=lambda x: next(iter(x))
)
def test_a_limit_isn_t_passed_by_rounding(seller, limits: dict[str, dict]):
    """Catches a payment let through because its sum with what was spent was rounded down, to the host's precision."""
    seller.price = "150010"  # 0.15001 USDC, twice: 0.30002, or 0.3 at four digits
    with decimal.localcontext(prec=4):
        held_to = policy(policy_id="p", receipts=[], budget=limits.get("budget"), max_per_day=limits.get("max_per_day"))
        assert pay(held_to, seller.url, "one").status == "settled"
        refused = pay(held_to, seller.url, "two")
        assert refused.status == "policy_blocked"
        assert held_to.spent == {"USDC": "0.15001"} and held_to.left == {"USDC": "0.14999"}
    assert seller.paid == 1


def test_what_a_run_before_spent_is_counted_exactly(seller):
    """Catches the receipts of earlier runs added with rounding."""
    seller.price = "500010"
    first = policy(policy_id="p", budget={"USDC": "10"}, receipts=[])
    receipts = [pay(first, seller.url, f"k{n}") for n in range(3)]
    with decimal.localcontext(prec=4):
        assert policy(policy_id="p", budget={"USDC": "10"}, receipts=receipts).spent == {"USDC": "1.50003"}
