"""An x402 client of your own attached with a vault: each payment is signed with the agent's key, checked by the vault,
and sent only once the vault has countersigned it, on a sync client as on an async one. Offline: a stand-in vault and
policy engine, and a stub seller."""

import asyncio

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.policy_engine_stand_in import PolicyEngine
from support.values import present
from support.vault_stand_in import StandInVault
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import LocalSigner, policy, vault
from linkhash.provo.rails.x402 import attach, payment

SIGNER = LocalSigner(bytes(range(32)))


@pytest.fixture
def stand_in():
    v = StandInVault()
    yield v
    v.close()


@pytest.fixture
def limits(tmp_path):
    engine = PolicyEngine(receipt_key=SIGNER)
    yield policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )
    engine.close()


@pytest.mark.parametrize("kind", [x402ClientSync, x402Client], ids=["sync", "async"])
@pytest.mark.parametrize("known", [True, False], ids=["countersigned", "refused"])
def test_a_payment_is_sent_only_if_the_vault_countersigns_it(seller, stand_in, limits, kind, known):
    """Catches a payment the vault refused reaching the seller, who can settle it, while its receipt says "not sent"."""
    account = Account.create()
    if known:
        stand_in.own.add(account.address)
    client = register_exact_evm_client(kind(), EthAccountSigner(account))
    http = attach(SIGNER, client, policy=limits, vault=vault(policy=limits, countersign_url=stand_in.url))

    async def on_a_loop():
        async with http:
            return await http.get(seller.url)

    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        try:
            asyncio.run(on_a_loop()) if kind is x402Client else http.get(seller.url, timeout=10)
        except Exception as refused:
            assert not known, refused
    outcome = present(p.receipt).to_dict()["outcome"]
    assert len(stand_in.checked) == 1
    assert (seller.paid, outcome["status"]) == ((1, "settled") if known else (0, "failed"))
    if not known:
        assert "vault didn't countersign" in outcome["error"]["message"]
