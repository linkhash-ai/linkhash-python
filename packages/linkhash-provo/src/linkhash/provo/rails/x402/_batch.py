"""Read x402's batch settlement (the SDK's batch-settlement scheme, on EVM networks): a payment channel.

The payer deposits into the channel's escrow (the x402BatchSettlement contract) and pays each request with a signed
voucher, a running total the receiver may claim. The receiver claims from escrow (`Claimed`), and what the channel
didn't use comes back to the payer by a cooperative refund (`Refunded`) or a withdrawal (`WithdrawFinalized`). This
module reads what a payment carries and what the contract's events say.
"""

from __future__ import annotations

SCHEME = "batch-settlement"
ACTIONS = ("deposit", "voucher")  # what a paid request sends: a deposit with its first voucher, or a voucher alone
DOMAIN = ("x402 Batch Settlement", "1")  # the scheme's EIP-712 domain: name, version (the SDK's constants)

# The contract's events Provo reads: (signature, the types of its data, their names). channelId is topic 1.
EVENTS = {
    "Deposited": ("Deposited(bytes32,address,uint128,uint128)", ["uint128", "uint128"], ("amount", "newBalance")),
    "Claimed": ("Claimed(bytes32,address,uint128,uint128)", ["uint128", "uint128"], ("claimAmount", "newTotalClaimed")),
    "Refunded": ("Refunded(bytes32,address,uint128)", ["uint128"], ("amount",)),
    "WithdrawFinalized": ("WithdrawFinalized(bytes32,address,uint128)", ["uint128"], ("amount",)),
}


def contract() -> str:
    """The x402BatchSettlement contract (at the same address on every chain), as the SDK names it."""
    from x402.mechanisms.evm.batch_settlement.constants import BATCH_SETTLEMENT_ADDRESS

    return str(BATCH_SETTLEMENT_ADDRESS)


def step(payload: dict) -> dict | None:
    """What a batch-settlement payment carries, for its receipts: its action (a deposit with its first voucher, or a
    voucher), the channel, the voucher (its running total and signature), who signs vouchers, and a deposit's
    atomic amount. None for any other payload (a refund goes around the client, through the scheme)."""
    action = payload.get("type") if isinstance(payload, dict) else None
    voucher, config = (payload or {}).get("voucher") or {}, (payload or {}).get("channelConfig") or {}
    if action not in ACTIONS or not voucher.get("channelId"):
        return None
    deposit = payload.get("deposit") or {}
    authorization = deposit.get("authorization") or {}
    return {
        "action": action,
        "channelId": str(voucher["channelId"]).lower(),
        "cumulative": str(voucher.get("maxClaimableAmount")),
        "signature": voucher.get("signature"),
        "payerAuthorizer": config.get("payerAuthorizer"),
        "receiver": config.get("receiver"),
        "deposit": int(deposit["amount"]) if action == "deposit" and deposit.get("amount") is not None else None,
        "depositMethod": "permit2" if "permit2Authorization" in authorization else "eip3009",
    }


def _keccak(data: bytes) -> bytes:
    from eth_hash.auto import keccak

    return keccak(data)


def topic(name: str) -> str:
    """topic0 of one of the contract's events."""
    return "0x" + _keccak(EVENTS[name][0].encode()).hex()


def decode_log(log: dict) -> tuple[str, dict] | None:
    """(event name, its fields, with channelId) for one of the contract's logs (eth_getLogs' shape), or None."""
    from eth_abi.abi import decode

    topics = [t.lower() if isinstance(t, str) else "0x" + bytes(t).hex() for t in log.get("topics") or []]
    if len(topics) < 2:
        return None
    data = log.get("data") or b""
    raw = (
        bytes.fromhex(data.removeprefix("0x")) if isinstance(data, str) else bytes(data)
    )  # JSON-RPC's hex, web3's bytes
    for name, (_, types, names) in EVENTS.items():
        if topics[0] == topic(name):
            fields = dict(zip(names, (int(v) for v in decode(types, raw)), strict=True))
            return name, {"channelId": topics[1], **fields}
    return None


def voucher_signer(signature: str, *, channel: str, cumulative: int, chain_id: int, escrow: str) -> str | None:
    """Who signed this voucher (EIP-712 Voucher(bytes32 channelId, uint128 maxClaimableAmount), in the scheme's
    "x402 Batch Settlement" domain on its chain and contract), or None when the signature doesn't read."""
    from eth_abi.abi import encode

    from ..._adapters._evm import signer_of_digest

    try:  # a hostile channel, amount, chain or contract can't be encoded: then no one signed it
        name, version = DOMAIN
        domain = _keccak(
            encode(
                ["bytes32", "bytes32", "bytes32", "uint256", "address"],
                [
                    _keccak(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                    _keccak(name.encode()),
                    _keccak(version.encode()),
                    chain_id,
                    escrow,
                ],
            )
        )
        typehash = _keccak(b"Voucher(bytes32 channelId,uint128 maxClaimableAmount)")
        struct = _keccak(encode(["bytes32", "bytes32", "uint128"], [typehash, bytes.fromhex(channel[2:]), cumulative]))
        digest = _keccak(b"\x19\x01" + domain + struct)
        raw = bytes.fromhex(signature.removeprefix("0x"))
        if len(raw) != 65 or raw[64] not in (27, 28):
            return None
        return signer_of_digest(digest, raw)
    except Exception:
        return None
