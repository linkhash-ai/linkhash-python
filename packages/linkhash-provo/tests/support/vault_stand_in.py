"""A stand-in vault for payments: the core's stand-in of the protocol (service_stand_ins.vault), holding one EVM
wallet key. What vault(url=…) talks to in tests.

    vault = StandInVault()
    keys = provo.vault(url=vault.url, policy=limits, instrument="research-wallet")
    ...
    vault.close()

It authorizes an EIP-3009 transfer, a payment by Permit2, an EIP-2612 permit, or a batch-settlement channel's deposit
and vouchers, signed with the wallet's key;
and checks (/v1/check) one signed by its own wallet or by one of own (the addresses of instruments whose agents keep
their keys), and refuses any other.
The rest (its identity, the policy's proof, countersigning, reads, its switches and what it saw) is the core stand-in's.
"""

from typing import Any

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils.crypto import keccak

from support.payments_vault import PaymentsVault

WALLET_KEY = "0x" + "5d" * 32
TYPES = {
    "TransferWithAuthorization": [
        {"name": "from", "type": "address"},
        {"name": "to", "type": "address"},
        {"name": "value", "type": "uint256"},
        {"name": "validAfter", "type": "uint256"},
        {"name": "validBefore", "type": "uint256"},
        {"name": "nonce", "type": "bytes32"},
    ]
}


class StandInVault(PaymentsVault):
    def __init__(self, vault_id: str = "vault-1", prefix: str = ""):
        self.wallet = Account.from_key(WALLET_KEY)
        self.own: set[str] = set()  # addresses of instruments whose agents keep their keys
        super().__init__(vault_id, prefix)

    def address(self, instrument: str, kind: str, network: str | None) -> dict:
        return {"address": self.wallet.address}

    def sign_for(self, body: dict) -> tuple[dict, str]:
        signable = _signable(body["typedData"])
        signed = self.wallet.sign_message(signable)
        return {"signature": "0x" + signed.signature.hex(), "address": self.wallet.address}, _digest(signable)

    def signed_here(self, body: dict) -> str | None:
        try:
            signable = _signable(body["typedData"])
            by = Account.recover_message(signable, signature=body["signature"])
        except Exception:
            return None
        if by != self.wallet.address and by not in self.own:
            return None
        return _digest(signable)


def _signable(typed: dict):
    if typed.get("primaryType") in ("Permit", "PermitWitnessTransferFrom"):  # what only the x402 SDK has signed
        from x402.mechanisms.evm.constants import EIP2612_PERMIT_TYPES, PERMIT2_WITNESS_TYPES

        types = EIP2612_PERMIT_TYPES if typed["primaryType"] == "Permit" else PERMIT2_WITNESS_TYPES
        return encode_typed_data(
            domain_data={k: v for k, v in typed["domain"].items() if v is not None},
            message_types=types,
            message_data=_whole(typed["message"]),
        )
    if typed.get("primaryType") in ("ReceiveWithAuthorization", "Voucher"):  # a channel's, as the SDK has them signed
        from x402.mechanisms.evm.batch_settlement.constants import RECEIVE_AUTHORIZATION_TYPES, VOUCHER_TYPES

        types = VOUCHER_TYPES if typed["primaryType"] == "Voucher" else RECEIVE_AUTHORIZATION_TYPES
        message = {
            k: bytes.fromhex(v[2:]) if k in ("nonce", "channelId") else _whole(v) for k, v in typed["message"].items()
        }
        return encode_typed_data(domain_data=typed["domain"], message_types=types, message_data=message)
    m = typed["message"]
    message = {
        **m,
        "value": int(m["value"]),
        "validAfter": int(m["validAfter"]),
        "validBefore": int(m["validBefore"]),
        "nonce": bytes.fromhex(m["nonce"].removeprefix("0x")),
    }
    return encode_typed_data(domain_data=typed["domain"], message_types=TYPES, message_data=message)


def _whole(value: Any) -> Any:
    """A message's numbers, sent as text, as numbers."""
    if isinstance(value, dict):
        return {k: _whole(v) for k, v in value.items()}
    return int(value) if isinstance(value, str) and value.isdigit() else value


def _digest(signable) -> str:
    """The hex of the 32 bytes a wallet signs for typed data (EIP-712): what the vault says it authorized."""
    return keccak(b"\x19" + signable.version + signable.header + signable.body).hex()
