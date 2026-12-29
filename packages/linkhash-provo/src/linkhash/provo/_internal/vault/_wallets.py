"""The x402 SDK's client signers, with the key in a vault: each time the SDK asks for a signature, the wallet sends
the vault the whole payload it would sign, with the engine's approval of the payment (provo.decided()), in a request
signed with the instance's key. The vault answers with the signature and its approved countersignature, which goes on
the receipt's decision; its settled one is asked for once the receipt is settled.

- EvmVaultWallet: EVM (sign_typed_data): an EIP-3009 transfer (the exact scheme); a channel's deposit (batch
  settlement: decided before it is signed, and sent with the channel's configuration and its random number, which the
  SDK's deposit step records, _deposits) and its vouchers, under the deposit's approval (_channels).
- EvmVaultWalletWithRpc: the same, reading the chain too, for a network with an rpc_url.
- SvmVaultWallet: Solana (its keypair's sign_message): the whole transaction message.
- TvmVaultWallet, and its scheme(): TON. The SDK's TON signer is handed only a hash, and a vault takes the whole
  settlement: the scheme builds the settlement with its signature blank, sends it to the vault whole, and puts the
  signature the vault answers in.
"""

from __future__ import annotations

import base64
import functools
from typing import TYPE_CHECKING, Any

from linkhash.core.errors import PolicyServiceError
from linkhash.core.services.protocol import RemoteVault

from .._contract_reader import ContractReader
from . import _channels, _deposits
from ._approval import approval, kept
from ._payment import being_made

if TYPE_CHECKING:
    from pytoniq_core.tlb.account import StateInit
    from solders.pubkey import Pubkey
    from solders.signature import Signature
    from solders.transaction import VersionedTransaction
    from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField
    from x402.mechanisms.tvm.exact import ExactTvmClientScheme
    from x402.schemas.payments import PaymentRequirements

EVM, SVM, TVM = "x402-evm", "x402-svm", "x402-tvm"
DEPOSIT, VOUCHER = "ReceiveWithAuthorization", "Voucher"


def _authorize(
    remote: RemoteVault,
    kind: str,
    payload: dict,
    within: tuple[str, dict, dict, dict] | None = None,
    *,
    voucher: bool = False,
) -> dict:
    """The vault's answer for the payment being made (or, within: a use of what an earlier approval set aside), with
    payload; its countersignature kept for the receipt.

    Without one, nothing it signed is used: no approved countersignature, no payment (the service protocol). Only a
    channel's voucher may come without: the vault gives that one's when it checks the voucher (`/v1/check`)."""
    token, claims, intent, offer = approval(within)
    answer = remote.authorize({"kind": kind, "token": token, "intent": intent, "offer": offer, **payload}, claims)
    if not voucher and "countersignature" not in answer:  # one that is there was checked as it was read
        raise PolicyServiceError("the vault authorized this payment without countersigning it, so it isn't sent")
    kept(remote, kind, token, claims, answer)
    return answer


def _signature(answer: dict) -> bytes:
    """The signature the vault answered with, in hex (with 0x or without); PolicyServiceError for anything else."""
    found = answer.get("signature")
    try:
        if isinstance(found, str):
            return bytes.fromhex(found.removeprefix("0x"))
    except ValueError:
        pass
    raise PolicyServiceError("the vault's answer has no signature, in hex, for what it authorized")


def _wallet_field(found: dict, name: str, kind: type) -> Any:
    """One field of a key the vault describes, of the kind it must be; PolicyServiceError when it isn't."""
    value = found.get(name)
    if not isinstance(value, kind) or isinstance(value, bool):
        raise PolicyServiceError(f"the vault's answer for its TON wallet has no {name} of the right kind")
    return value


def _deposit(typed: dict) -> dict:
    """A channel's deposit, decided before it goes to the vault, with the channel's configuration sent beside it."""
    made = _deposits.current()
    if made is None:
        raise PolicyServiceError(
            "a deposit is signed through a vault only as the SDK's batch scheme makes it (provo.setup() with "
            "vault=…, or x402.attach(…, vault=…), has it record what the deposit pays)"
        )
    payment = being_made()
    if payment is not None:  # the policies, on what the deposit moves: before anything is signed
        payment.decide_deposit(int(typed["message"]["value"]))
    return made


def _voucher_approval(typed: dict) -> tuple[str, dict, dict, dict] | None:
    """The approval a voucher is signed under: its channel's deposit's, made here or remembered from its receipt."""
    payment = being_made()
    if payment is not None and payment.decides and payment.deposit_channel == _channel(typed):
        return None  # the deposit being made, with its first voucher: the block's own approval
    found = _channels.approval_of(_channel(typed))
    if found is None:
        raise PolicyServiceError(
            "a voucher is signed under its channel's deposit's approval, which this process doesn't know: "
            "provo.vault(…).remember_channel(the deposit's receipt)"
        )
    return found


def _channel(typed: dict) -> str:
    return str(typed["message"].get("channelId") or "").lower()


def _typed(domain: TypedDataDomain | dict, primary_type: str, message: dict[str, Any]) -> dict:
    def get(key: str, attribute: str) -> Any:
        return domain.get(key, domain.get(attribute)) if isinstance(domain, dict) else getattr(domain, attribute, None)

    return {
        "domain": {
            "name": get("name", "name"),
            "version": get("version", "version"),
            "chainId": get("chainId", "chain_id"),
            "verifyingContract": get("verifyingContract", "verifying_contract"),
        },
        "primaryType": primary_type,
        "message": _as_json(message),
    }


def _as_json(value: Any) -> Any:
    """A typed message's value as the service protocol sends it: bytes as 0x hex and integers as decimal strings, in the
    structs inside it too (Permit2's)."""
    if isinstance(value, dict):
        return {k: _as_json(v) for k, v in value.items()}
    if isinstance(value, (bytes, bytearray)):
        return "0x" + value.hex()
    return str(value) if isinstance(value, int) else value


class EvmVaultWallet:
    """The x402 SDK's EVM client signer (its address, and sign_typed_data), with the key in a vault."""

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        self.remote, self.instrument = remote, instrument

    @property
    def address(self) -> str:
        return self.remote.address(self.instrument, EVM)

    def reading(self, rpc_url: str) -> EvmVaultWalletWithRpc:
        """The same wallet, reading the chain through this RPC too."""
        return EvmVaultWalletWithRpc(self.remote, self.instrument, rpc_url)

    def sign_typed_data(
        self,
        domain: TypedDataDomain | dict,
        types: dict[str, list[TypedDataField]],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        typed = _typed(domain, primary_type, message)
        if primary_type == DEPOSIT:
            made = _deposit(typed)
            payment = being_made()
            if payment is not None:
                payment.deposit_channel = made["channelId"]
            payload = {"typedData": typed, "channelConfig": made["channelConfig"], "salt": made["salt"]}
            answer = _authorize(self.remote, EVM, payload)
            token, claims, intent, offer = approval()
            _channels.keep(made["channelId"], token, claims, intent, offer)
        elif primary_type == VOUCHER:
            answer = _authorize(self.remote, EVM, {"typedData": typed}, within=_voucher_approval(typed), voucher=True)
        else:
            answer = _authorize(self.remote, EVM, {"typedData": typed})
        return _signature(answer)


class EvmVaultWalletWithRpc(EvmVaultWallet):
    """An `EvmVaultWallet` that also reads the chain, as the SDK's EthAccountSignerWithRPC does: its gas sponsoring
    extension needs it. What the SDK then has it sign goes to the vault like anything else, under the payment's
    approval."""

    def __init__(self, remote: RemoteVault, instrument: str, rpc_url: str) -> None:
        super().__init__(remote, instrument)
        self._chain = ContractReader(rpc_url)

    def read_contract(self, address: str, abi: list[dict[str, Any]], function_name: str, *args: Any) -> Any:
        return self._chain.read(address, abi, function_name, *args)


class _VaultKeypair:
    """What the Solana SDK signs a message with (sign_message, pubkey), with the key in a vault."""

    def __init__(self, wallet: SvmVaultWallet) -> None:
        self.wallet = wallet

    def pubkey(self) -> Pubkey:
        from solders.pubkey import Pubkey

        return Pubkey.from_string(self.wallet.address)

    def sign_message(self, message: bytes) -> Signature:
        from solders.signature import Signature

        answer = _authorize(self.wallet.remote, SVM, {"message": base64.b64encode(bytes(message)).decode()})
        return Signature.from_bytes(_signature(answer))


class SvmVaultWallet:
    """The x402 SDK's Solana client signer (its address, its keypair, sign_transaction), with the key in a vault: the
    vault is sent the whole transaction message."""

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        self.remote, self.instrument = remote, instrument

    @property
    def address(self) -> str:
        return self.remote.address(self.instrument, SVM)

    @property
    def keypair(self) -> _VaultKeypair:
        return _VaultKeypair(self)

    def sign_transaction(self, tx: VersionedTransaction) -> VersionedTransaction:
        from solders.message import to_bytes_versioned
        from solders.transaction import VersionedTransaction

        signature = self.keypair.sign_message(to_bytes_versioned(tx.message))
        keys = list(tx.message.account_keys)
        signatures = list(tx.signatures)
        signatures[keys.index(self.keypair.pubkey())] = signature
        return VersionedTransaction.populate(tx.message, signatures)


class TvmVaultWallet:
    """The x402 SDK's TON client signer (address, network, wallet_id, state_init), with the key in a vault. It signs
    nothing itself (sign_message is handed only a hash): TvmVaultScheme sends the vault the whole settlement."""

    takes_provider = True  # setup() gives it the network's toncenter key and URL (toncenter_api_key, toncenter_url)

    def __init__(self, remote: RemoteVault, instrument: str, network: str, api_key: str | None = None) -> None:
        self.remote, self.instrument, self.network = remote, instrument, network
        self._key: dict | None = None
        # how the SDK's scheme reads the chain (seqno, emulation): toncenter, keyless unless given one (about one
        # request a second)
        self.api_key: str | None = api_key
        self.provider_base_url: str | None = None

    def _wallet(self) -> dict:
        if self._key is None:
            self._key = self.remote.key_of(self.instrument, TVM, self.network)
        return self._key

    @property
    def address(self) -> str:
        return _wallet_field(self._wallet(), "address", str)

    @property
    def wallet_id(self) -> int:
        return _wallet_field(self._wallet(), "walletId", int)

    @property
    def state_init(self) -> StateInit:
        from x402.mechanisms.tvm.codecs.w5 import build_w5r1_state_init

        public = _wallet_field(self._wallet(), "publicKey", str)
        try:
            key = bytes.fromhex(public)
        except ValueError:
            raise PolicyServiceError("the vault's answer for its TON wallet has no publicKey in hex") from None
        return build_w5r1_state_init(key, self.wallet_id)

    def sign_message(self, message: bytes) -> bytes:
        return bytes(64)  # blank: the scheme sends the whole settlement to the vault and puts its signature in

    def scheme(self) -> ExactTvmClientScheme:
        """The x402 SDK's TON exact scheme, signing through the vault."""
        return _tvm_vault_scheme()(self)


@functools.cache
def _tvm_vault_scheme() -> type[ExactTvmClientScheme]:
    """The x402 SDK's TON exact scheme, with the settlement signed by the vault: built with its signature blank, sent
    to the vault whole, and given the vault's signature in place of the blank. Made once the SDK's TON support is
    there.

    The SDK estimates the TON to attach by emulating the payment, and its emulation skips the outer message's
    signature check but not the wallet's own check of the signed request inside it: with the blank signature the
    wallet takes the request and does nothing, and the estimate fails. So this scheme attaches the most a facilitator
    accepts (the SDK's jetton message amount, 0.03 TON, beside any forward amount): more than the emulation finds for
    a jetton transfer, and the jetton wallet sends back what isn't spent."""
    from x402.mechanisms.tvm.exact import ExactTvmClientScheme

    class TvmVaultScheme(ExactTvmClientScheme):
        def __init__(self, wallet: TvmVaultWallet) -> None:
            super().__init__(wallet)
            self.wallet = wallet

        def _estimate_required_inner_value(self, *, requirements: PaymentRequirements, **_: Any) -> int:
            from x402.mechanisms.tvm.constants import DEFAULT_JETTON_WALLET_MESSAGE_AMOUNT

            return DEFAULT_JETTON_WALLET_MESSAGE_AMOUNT + int(requirements.extra.get("forwardTonAmount", 0))

        def create_payment_payload(self, requirements: PaymentRequirements) -> dict[str, Any]:
            from pytoniq_core import Cell, begin_cell
            from pytoniq_core.tlb.transaction import MessageAny
            from x402.mechanisms.tvm.codecs.common import normalize_address

            payload = super().create_payment_payload(requirements)
            answer = _authorize(self.wallet.remote, TVM, {"settlement": payload["settlementBoc"]})
            message = MessageAny.deserialize(
                Cell.one_from_boc(base64.b64decode(payload["settlementBoc"])).begin_parse()
            )
            unsigned = message.body.begin_parse().copy()
            unsigned.bits = unsigned.bits[:-512]
            body = begin_cell().store_slice(unsigned).store_bytes(_signature(answer)).end_cell()
            payer = normalize_address(message.info.dest)
            return {**payload, "settlementBoc": self._build_settlement_boc(payer, body, message.init is not None)}

    return TvmVaultScheme
