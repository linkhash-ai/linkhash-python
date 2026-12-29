"""MPP on Tempo through a vault. pympp signs a Tempo transaction itself, with the account's raw key
(tx.sign(account.private_key)), and has no signer to hand a vault. The library teaches pytempo's signing step a key that
signs the transaction itself (a TempoKey, installed by install_tempo_signing()): a vault's key is
one, which isn't a key at all. The transaction is sent to the vault whole with the engine's approval, and the
signature the vault answers is put in. The agent's Tempo account (TempoVaultAccount) holds no
key, so any signing path this misses (an access key's, a session voucher's hash) fails rather than going around the
vault.

With a vault that checks payments (setup(vault=…)), a transaction signed with a key here is checked by the vault
before pympp sends it, as every payment is (the library asks the payment's checking vault, check_tempo): one it
won't countersign isn't sent.

A session: its deposit (the escrow's open, a top-up) is decided before it goes to the vault (the block's
"decide_deposit"), whoever signs it. For a key the vault holds, the vault answers with the channel's id; for a key here,
the first voucher signed after the deposit names it. pympp's voucher and close signing (sign_voucher,
sign_close_authorization, which hand an account only the digest) are taught the vault too, so each voucher goes to it
with its channel and running total, under the deposit's approval.

Pinned to pytempo's signing step as this library knows it: install() refuses one that isn't, so an update breaks
loudly, never by going around the vault.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

from linkhash.core.errors import PolicyServiceError
from linkhash.core.services.protocol import RemoteVault

from .._tempo_signing import SdkChanged, install_tempo_signing
from . import _channels
from ._payment import being_made

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytempo.models import Signature, TempoTransaction

KIND = "tempo"
_MARK = "_provo_vault_signing"


def _blank() -> Signature:
    from pytempo.models import Signature

    return Signature(r=1, s=1, v=27)  # stands for the signature the vault will make: never valid for any key


_VOUCHERS = ["account", "channel_id", "cumulative_amount", "chain_id", "escrow"]


class VaultKey:
    """What a TempoVaultAccount gives as its key: not a key, but a TempoKey, which the library's signing step has sign
    the transaction itself (send it to the vault); anything else that takes it for a key fails."""

    def __init__(self, account: TempoVaultAccount) -> None:
        self.account = account

    def __repr__(self) -> str:
        return f"VaultKey({self.account.instrument})"

    def sign_tempo(self, tx: TempoTransaction) -> TempoTransaction:
        """The transaction, signed by the vault for the payment being made (and checked again before it is sent)."""
        import attrs
        from pytempo.models import Signature, as_address

        from ._approval import checked
        from ._wallets import _authorize

        # sent whole with its signature blank (a Tempo transaction can't be encoded without one); the vault signs it
        blank = attrs.evolve(tx, sender_signature=_blank(), fee_payer_signature=None)
        raw = "0x" + blank.encode().hex()
        payment = being_made()
        decide_deposit_of(tx)  # a session's: the policies on what it moves, before signing
        answer = _authorize(self.account.remote, KIND, {"transaction": raw})
        if answer.get("channelId"):  # its vouchers are signed under this approval
            from ._approval import approval

            token, claims, intent, offer = approval()
            _channels.keep(str(answer["channelId"]), token, claims, intent, offer)
            if payment is not None:
                payment.deposit_channel = str(answer["channelId"])
        signature = Signature.from_bytes(bytes.fromhex(str(answer["signature"]).removeprefix("0x")))
        signed = attrs.evolve(tx, sender_signature=signature, sender_address=as_address(self.account.address))
        checked(self.account.remote, KIND, {"transaction": "0x" + signed.encode().hex()})
        return signed


class TempoVaultAccount:
    """pympp's Tempo account, with the key in a vault: what tempo.charge(account=…) is given."""

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        install()
        self.remote, self.instrument = remote, instrument

    @property
    def address(self) -> str:
        return self.remote.address(self.instrument, KIND)

    @property
    def private_key(self) -> VaultKey:
        return VaultKey(self)

    def sign_hash(self, msg_hash: bytes) -> bytes:
        raise PolicyServiceError(
            "a vault never signs a bare hash: a Tempo transaction goes to it whole, a session's voucher with its "
            "channel and running total"
        )


def decide_deposit_of(tx: TempoTransaction) -> None:
    """Have the policies decide what a transaction deposits into a session's channel, if it deposits anything."""
    deposit, payment = _deposit_of(tx), being_made()
    if deposit is not None and payment is not None:
        payment.decide_deposit(deposit)


def _deposit_of(tx: TempoTransaction) -> int | None:
    """What a transaction deposits into a session's channel (the escrow's open, or a top-up), or None."""
    from eth_utils.crypto import keccak

    if len(tx.calls) != 1:
        return None
    data = bytes(tx.calls[0].data)
    if data[:4] == keccak(text="open(address,address,address,uint96,bytes32,address)")[:4]:
        return int.from_bytes(data[4 + 96 : 4 + 128], "big")
    descriptor = "(address,address,address,address,bytes32,address,bytes32)"
    if data[:4] == keccak(text=f"topUp({descriptor},uint96)")[:4]:
        return int.from_bytes(data[4 + 224 : 4 + 256], "big")
    return None


def _voucher_approval(channel_id: str) -> tuple[str, dict, dict, dict] | None:
    """The approval a voucher is signed and checked under: its channel's deposit's, made in this block or known here."""
    payment = being_made()
    if payment is not None and payment.decides and payment.deposit_channel == channel_id.lower():
        return None  # the deposit being made, with its first voucher: the block's own approval
    found = _channels.approval_of(channel_id)
    if found is None:
        raise PolicyServiceError(
            "a session's voucher is signed under its channel's deposit's approval, which this process doesn't know: "
            "provo.vault(…).remember_channel(the deposit's receipt)"
        )
    return found


def _voucher_signing(original: Callable[..., str], close: bool) -> Callable[..., str]:
    """pympp's sign_voucher (or sign_close_authorization), sending the vault the voucher whole."""

    def sign(account: Any, *, channel_id: str, cumulative_amount: int, chain_id: int, escrow: str | None = None) -> str:
        from ._approval import approval, checked
        from ._wallets import _authorize

        more = {} if escrow is None else {"escrow": escrow}
        voucher = {"channelId": channel_id, "cumulativeAmount": str(cumulative_amount), "chainId": chain_id, **more}
        if close:
            voucher["close"] = True
        if isinstance(account, TempoVaultAccount):
            within = _voucher_approval(channel_id)
            answer = _authorize(account.remote, KIND, {"voucher": voucher}, within=within, voucher=True)
            checked(account.remote, KIND, {"voucher": voucher, "signature": answer["signature"]}, within=within)
            return str(answer["signature"])
        signature = original(
            account, channel_id=channel_id, cumulative_amount=cumulative_amount, chain_id=chain_id, **more
        )
        from ._vault import Vault

        payment = being_made()
        vault = payment.checking_vault if payment is not None else None
        if payment is not None and isinstance(vault, Vault):  # signed here: the vault's word before it is sent
            deposited = payment.deposit_decided and payment.deposit_channel is None  # the first voucher on a deposit
            within = None if deposited else _voucher_approval(channel_id)
            vault.check(KIND, {"voucher": voucher, "signature": signature}, within=within)
            if deposited:  # the vault found it on that deposit's channel: its later vouchers come under this approval
                payment.deposit_channel = channel_id
                _channels.keep(channel_id, *approval())
        return signature

    sign.__doc__ = original.__doc__
    return sign


def _install_vouchers() -> None:
    """pympp's session client signs its vouchers with the names it imported: they are taught the vault there."""
    try:
        from mpp.methods.tempo.session.client import _ops
    except ImportError:
        return  # pympp without sessions: nothing to teach
    if getattr(_ops, _MARK, False):
        return
    for name, close in (("sign_voucher", False), ("sign_close_authorization", True)):
        original = getattr(_ops, name, None)
        if original is None or list(inspect.signature(original).parameters) != _VOUCHERS:
            raise SdkChanged(
                f"pympp's {name} has changed: this library can't send a session's vouchers to a vault, so it won't "
                "pay an MPP session through one until it is updated"
            )
        setattr(_ops, name, _voucher_signing(original, close))
    setattr(_ops, _MARK, True)


def install() -> None:
    """Teach pytempo's signing step a vault's key (the library's TempoKey), and pympp's session client its vouchers
    through the vault (once)."""
    install_tempo_signing()
    _install_vouchers()
