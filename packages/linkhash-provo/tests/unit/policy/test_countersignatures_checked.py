"""A vault's settled countersignature on a receipt, checked by verify(vaults=…): it is the vault's, over the receipt it
is on, and a key of the vault's history vouches for it only for what is dated before the key's retirement (the
decision's token, the policy service's word), never for a revoked key. The countersignature and the decision token are
made here with the service's and the vault's keys (support.service_signatures): what is checked is their format."""

from datetime import datetime, timedelta

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.service_signatures import PolicyService, Vault
from support.values import present
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import LocalSigner, payment, policy, verify
from linkhash.provo.rails.x402 import attach
from linkhash.provo.spec.countersignatures import issued_at

SIGNER = LocalSigner(bytes(range(32)))


@pytest.fixture
def service():
    return PolicyService(SIGNER)


@pytest.fixture
def vault():
    return Vault()


@pytest.fixture
def receipt(seller, service, vault) -> dict:
    """One payment the service decided, its receipt countersigned by the vault once settled."""
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    session = attach(SIGNER, client, policy=policy(policy_id="trip-42", decider=service))
    with payment(agent_name="briefing-agent", idempotency_key="k1", prev_hash=None) as p:
        session.get(seller.url)
    return vault.countersigned(present(p.receipt).to_dict())


def test_verify_checks_the_countersignatures_against_the_vaults_given(receipt, service, vault):
    """With vaults=, each countersignature is the vault's, over what it is on, and the settled receipts that still
    carry the settled one are counted: removing it can't be seen in the hash, so the count is how it is seen. Catches
    a countersignature by another key, one moved from another receipt, and a removed one passing as countersigned."""
    keys, issuers = [SIGNER.public_key()], [service.public_key()]
    checked = verify([receipt], keys, policy_service_keys=issuers, vaults=[vault.public_key])
    assert checked.ok and checked.countersigned == 1
    assert (
        verify([receipt], keys, policy_service_keys=issuers).countersigned == 0
    )  # no vaults given: nothing checked or counted
    elsewhere = verify([receipt], keys, policy_service_keys=issuers, vaults=[Vault().public_key])
    assert not elsewhere.ok and "no vault key given" in str(elsewhere.error)  # it names a key that isn't given
    [settled] = receipt["countersignatures"]
    statement = {**settled["statement"], "receiptHash": "sha256:" + "0" * 64}
    moved = {**receipt, "countersignatures": [{**settled, "statement": statement}]}
    assert not verify(
        [moved], keys, policy_service_keys=issuers, vaults=[vault.public_key]
    ).ok  # its signature no longer holds
    removed = {k: v for k, v in receipt.items() if k != "countersignatures"}
    stripped = verify([removed], keys, policy_service_keys=issuers, vaults=[vault.public_key])
    assert stripped.ok and stripped.countersigned == 0


def test_verify_takes_a_vault_s_key_history_a_retired_key_checks_what_its_decision_dates_before_its_retirement(
    receipt, service, vault
):
    """A vault's key replaced: given its key history, as the vault publishes it, the countersignatures its old key
    made check when the decision they answer was issued (its token's iat, the service's word) before that key's
    retirement, whatever time the countersignatures give themselves; a leaked key is held to leakedFrom; a revoked
    key's check never."""
    keys, issuers = [SIGNER.public_key()], [service.public_key()]
    [issued] = {at for at in (issued_at(d) for d in receipt["verdict"]["decisions"]) if at is not None}
    since = Vault().public_key  # the key that replaced it

    def history(ended: str, at: datetime, **more: str) -> dict:
        return {
            "service": "vault-1",
            "keys": [
                {"key": vault.public_key, "installedAt": "2026-01-01T00:00:00Z", ended: at.isoformat(), **more},
                {"key": since, "installedAt": at.isoformat()},
            ],
        }

    after = issued + timedelta(seconds=1)  # before the countersignature says it was made: its word isn't asked
    retired_after = verify([receipt], keys, policy_service_keys=issuers, vaults=[history("retiredAt", after)])
    assert retired_after.ok and retired_after.countersigned == 1
    retired_before = verify([receipt], keys, policy_service_keys=issuers, vaults=[history("retiredAt", issued)])
    assert not retired_before.ok and "dated after the vault's key that signed it was retired" in str(
        retired_before.error
    )
    leaked = verify(
        [receipt],
        keys,
        policy_service_keys=issuers,
        vaults=[history("retiredAt", after, leakedFrom=issued.isoformat())],
    )
    assert not leaked.ok and "dated after the vault's key that signed it leaked" in str(leaked.error)
    revoked = verify([receipt], keys, policy_service_keys=issuers, vaults=[history("revokedAt", after)])
    assert not revoked.ok and "was revoked" in str(revoked.error)
