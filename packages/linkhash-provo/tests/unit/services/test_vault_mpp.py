"""MPP through a vault: pytempo's signing step, taught a vault's key, signs as it did
with any other key; a Tempo account from the vault holds no key, so anything that takes what it gives for a key fails,
and it never signs a bare hash. Beside a vault, MPP's EVM and Stripe methods pay only through it."""

import pytest

pytest.importorskip("pytempo", reason="install with: uv run --group mpp ...")

from eth_account import Account
from linkhash.core.errors import PolicyServiceError
from pytempo import Call, TempoTransaction

from linkhash.provo import Vault


class Remote:
    """What the account asks of a vault before anything is signed: the instrument's address."""

    def address(self, instrument, kind):
        return "0x" + "11" * 20


def vault_here() -> Vault:
    return Vault(remote=Remote(), instrument="wallet-1")  # pyright: ignore[reportArgumentType]


def transaction():
    return TempoTransaction.create(
        chain_id=42431,
        gas_limit=100_000,
        max_fee_per_gas=1,
        max_priority_fee_per_gas=1,
        nonce=0,
        nonce_key=1,
        fee_token="0x20c0000000000000000000000000000000000001",
        valid_before=10**10,
        calls=(Call.create(to="0x20c0000000000000000000000000000000000001", value=0, data=b"\x01"),),
    )


def test_a_key_here_still_signs_as_it_did_and_a_vault_s_isn_t_a_key():
    keys = vault_here()
    account = keys.tempo_account()  # teaches pytempo's signing step a vault's key
    keys.tempo_account()  # once
    key = Account.create()
    assert transaction().sign(key.key.hex()).recover_sender() == key.address  # outside a vault-checked payment
    with pytest.raises((TypeError, ValueError, AttributeError)):
        Account.from_key(account.private_key)  # a path that takes it for a key fails, never signs around the vault
    with pytest.raises(PolicyServiceError, match="never signs a bare hash"):
        account.sign_hash(b"\x00" * 32)
    with pytest.raises(PolicyServiceError):  # no payment decided here: the vault is never asked
        transaction().sign(account.private_key)  # pyright: ignore[reportArgumentType]  (not a key: the point)


def test_beside_a_vault_mpp_s_evm_and_stripe_methods_pay_only_through_it():
    from mpp.methods.evm import BASE_USDC
    from mpp.methods.evm import client as evm
    from mpp.methods.stripe import client as stripe

    from linkhash import provo
    from linkhash.provo.rails import mpp

    keys, usdc = vault_here(), BASE_USDC
    signer = provo.LocalSigner(bytes(range(32)))

    async def own_token(params):
        return "spt_mine"

    for own in (
        evm.charge(currency=usdc, account=Account.create()),
        stripe.charge(create_token=own_token, payment_method="pm_card_visa"),
    ):
        with pytest.raises(ValueError, match="pays only through it"):
            mpp.attach(signer, [own], policy=provo.NO_POLICY, vault=keys)
    through = [
        evm.charge(currency=usdc, account=keys.mpp_evm_account()),
        stripe.charge(create_token=keys.mpp_stripe_token("pm_card_visa"), payment_method="pm_card_visa"),
    ]
    assert mpp.attach(signer, through, policy=provo.NO_POLICY, vault=keys) is not None


def test_beside_a_vault_that_holds_the_keys_a_tempo_entry_names_none():
    """setup(vault=…): the vault holds the paying key, so mpp.tempo's entry names no payer_key, as x402's networks name
    none beside x402_signers. Catches a config that must carry a key the vault then ignores."""
    from linkhash import provo

    signer = provo.LocalSigner(bytes(range(32)))
    tempo = {"chain_id": 42431, "token_address": "0x20c0000000000000000000000000000000000001"}
    config = {"agent": {"name": "briefing-agent"}, "mpp": {"tempo": [tempo]}}
    rails = provo.setup(config, policy=provo.NO_POLICY, signer=signer, vault=vault_here())
    assert next(r for r in rails.list_rails() if r["rail"] == "mpp")["status"] == "configured"
    with pytest.raises(ValueError, match="pay through a vault"):
        provo.setup(config, policy=provo.NO_POLICY, signer=signer)
    keyed = {"agent": {"name": "briefing-agent"}, "mpp": {"tempo": [{**tempo, "payer_key": "0x" + "11" * 32}]}}
    with pytest.raises(ValueError, match="names none"):
        provo.setup(keyed, policy=provo.NO_POLICY, signer=signer, vault=vault_here())
