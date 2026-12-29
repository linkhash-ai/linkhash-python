"""What an x402 payment signed, read from the SDK's payment payload, for the vault to check before it is sent: the whole
payload the signature is over, with the signature, whoever signed it. Each check is (kind, payload, within): within, for
a voucher, the approval of its channel's deposit it is checked under."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.errors import PolicyServiceError

from . import _channels
from ._approval import approval

if TYPE_CHECKING:
    from x402.schemas.payments import PaymentRequirements as Requirements

EVM, SVM, TVM = "x402-evm", "x402-svm", "x402-tvm"
BATCH = "batch-settlement"


def checks(
    requirements: Requirements, payload: dict, *, deposit_channel: str | None = None
) -> list[tuple[str, dict, tuple | None]]:
    """The checks a signed x402 payment needs: one for what it pays, and, for a channel's deposit, one for its
    voucher."""
    network = str(requirements.network)
    family = network.partition(":")[0]
    if family == "eip155":
        if getattr(requirements, "scheme", None) == BATCH:
            return _batch(requirements, payload, deposit_channel)
        return [(EVM, _exact_evm(requirements, payload), None)]
    if family == "solana":
        return [(SVM, _solana(payload), None)]
    if family == "tvm":
        if not isinstance(payload.get("settlementBoc"), str):
            raise PolicyServiceError("the TON payment carries no settlement for the vault to read")
        return [(TVM, {"settlement": payload["settlementBoc"]}, None)]
    raise PolicyServiceError(f"{network}: a vault checks x402 on eip155 (EVM), solana and tvm (TON) networks")


def keep_deposit(requirements: Requirements, payload: dict) -> None:
    """Once a channel's deposit is checked, and so about to be sent: remember its approval, which the channel's later
    vouchers are checked under. Any other payment leaves nothing."""
    if getattr(requirements, "scheme", None) == BATCH and payload.get("type") == "deposit":
        _channels.keep(str((payload.get("voucher") or {}).get("channelId") or ""), *approval())


def _domain(requirements: Requirements) -> dict:
    """The token's EIP-712 domain, as the SDK signed with it (its name and version, from the 402 or its asset table)."""
    from x402.mechanisms.evm.utils import get_asset_info, get_evm_chain_id

    extra = dict(requirements.extra or {})
    if "name" not in extra:
        info = get_asset_info(str(requirements.network), requirements.asset)
        extra["name"], extra["version"] = info["name"], info.get("version", "1")
    return {
        "name": extra["name"],
        "version": str(extra.get("version", "1")),
        "chainId": get_evm_chain_id(str(requirements.network)),
        "verifyingContract": requirements.asset,
    }


def _exact_evm(requirements: Requirements, payload: dict) -> dict:
    if isinstance(payload.get("permit2Authorization"), dict):
        return _permit2(requirements, payload)
    authorization = payload.get("authorization")
    if not isinstance(authorization, dict):
        raise PolicyServiceError("the vault checks an EIP-3009 transfer or a payment by Permit2, and this is neither")
    typed = {"domain": _domain(requirements), "primaryType": "TransferWithAuthorization", "message": authorization}
    return {"typedData": typed, "signature": payload.get("signature")}


def _permit2(requirements: Requirements, payload: dict) -> dict:
    """A payment by Permit2, as the SDK signed it: over Permit2's own domain, which has no version."""
    from x402.mechanisms.evm.constants import PERMIT2_ADDRESS
    from x402.mechanisms.evm.utils import get_evm_chain_id

    signed = payload["permit2Authorization"]
    chain_id = get_evm_chain_id(str(requirements.network))
    domain = {"name": "Permit2", "chainId": chain_id, "verifyingContract": PERMIT2_ADDRESS}
    message = {name: signed.get(name) for name in ("permitted", "spender", "nonce", "deadline", "witness")}
    typed = {"domain": domain, "primaryType": "PermitWitnessTransferFrom", "message": message}
    return {"typedData": typed, "signature": payload.get("signature")}


def _voucher(network: str, voucher: dict) -> dict:
    from x402.mechanisms.evm.batch_settlement.utils import get_batch_settlement_eip712_domain
    from x402.mechanisms.evm.utils import get_evm_chain_id

    domain = dict(get_batch_settlement_eip712_domain(get_evm_chain_id(network)))
    message = {"channelId": voucher.get("channelId"), "maxClaimableAmount": str(voucher.get("maxClaimableAmount"))}
    return {
        "typedData": {"domain": domain, "primaryType": "Voucher", "message": message},
        "signature": voucher.get("signature"),
    }


def _batch(requirements: Requirements, payload: dict, deposit_channel: str | None) -> list:
    from x402.mechanisms.evm.batch_settlement.constants import ERC3009_DEPOSIT_COLLECTOR_ADDRESS
    from x402.mechanisms.evm.batch_settlement.encoding import build_erc3009_deposit_nonce

    network = str(requirements.network)
    voucher = payload.get("voucher") or {}
    channel = str(voucher.get("channelId") or "").lower()
    if payload.get("type") == "deposit":
        config = payload.get("channelConfig") or {}
        deposit = payload.get("deposit") or {}
        signed = (deposit.get("authorization") or {}).get("erc3009Authorization")
        if not isinstance(signed, dict):
            raise PolicyServiceError("the vault checks a deposit made by EIP-3009, and this one isn't (a Permit2's)")
        message = {
            "from": config.get("payer"),
            "to": ERC3009_DEPOSIT_COLLECTOR_ADDRESS,
            "value": str(deposit.get("amount")),
            "validAfter": str(signed.get("validAfter")),
            "validBefore": str(signed.get("validBefore")),
            "nonce": build_erc3009_deposit_nonce(channel, str(signed.get("salt"))),
        }
        typed = {"domain": _domain(requirements), "primaryType": "ReceiveWithAuthorization", "message": message}
        made = {
            "typedData": typed,
            "channelConfig": config,
            "salt": signed.get("salt"),
            "signature": signed.get("signature"),
        }
        return [(EVM, made, None), (EVM, _voucher(network, voucher), None)]  # its first voucher: the same approval
    within = None if deposit_channel == channel else _channels.approval_of(channel)
    if deposit_channel != channel and within is None:
        raise PolicyServiceError(
            "a voucher is checked under its channel's deposit's approval, which this process doesn't know: "
            "provo.vault(…).remember_channel(the deposit's receipt)"
        )
    return [(EVM, _voucher(network, voucher), within)]


def _solana(payload: dict) -> dict:
    """The transaction's message, whole, and its signatures by signer: the instrument's among them."""
    import base64

    from solders.message import to_bytes_versioned
    from solders.transaction import VersionedTransaction

    tx = VersionedTransaction.from_bytes(base64.b64decode(payload["transaction"]))
    keys = [str(k) for k in tx.message.account_keys]
    signatures = {keys[i]: bytes(sig).hex() for i, sig in enumerate(tx.signatures)}
    return {"message": base64.b64encode(to_bytes_versioned(tx.message)).decode(), "signatures": signatures}
