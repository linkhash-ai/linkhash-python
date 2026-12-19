"""Tempo's payment-channel escrow (TIP-1034), read for an MPP session's receipts.

Reads what a deposit moves, which escrow holds a channel, who signs its vouchers, and the escrow's events. Everything
comes from what the agent signed or what the chain says, never from the seller. eth-abi, eth-hash, eth-account and
rlp come with pympp's tempo extra, and are imported only when used."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

PRECOMPILE = "0x4d50500000000000000000000000000000000000"  # TIP-1034's channel escrow, pympp 0.22's default

_DESCRIPTOR = "(address,address,address,address,bytes32,address,bytes32)"
# the escrow's two deposits: (signature, argument types, which argument is the amount)
_DEPOSITS = (
    ("open(address,address,address,uint96,bytes32,address)", ["address"] * 3 + ["uint96", "bytes32", "address"], 3),
    (f"topUp({_DESCRIPTOR},uint96)", [_DESCRIPTOR, "uint96"], 1),
)

# name -> (signature, [(field, type, indexed)]), as TIP-1034's escrow emits them
EVENTS = {
    "ChannelOpened": (
        "ChannelOpened(bytes32,address,address,address,address,address,bytes32,bytes32,uint96)",
        [
            ("channelId", "bytes32", True),
            ("payer", "address", True),
            ("payee", "address", True),
            ("operator", "address", False),
            ("token", "address", False),
            ("authorizedSigner", "address", False),
            ("salt", "bytes32", False),
            ("expiringNonceHash", "bytes32", False),
            ("deposit", "uint96", False),
        ],
    ),
    "TopUp": (
        "TopUp(bytes32,address,address,uint96,uint96)",
        [
            ("channelId", "bytes32", True),
            ("payer", "address", True),
            ("payee", "address", True),
            ("additionalDeposit", "uint96", False),
            ("newDeposit", "uint96", False),
        ],
    ),
    "Settled": (
        "Settled(bytes32,address,address,uint96,uint96,uint96)",
        [
            ("channelId", "bytes32", True),
            ("payer", "address", True),
            ("payee", "address", True),
            ("cumulativeAmount", "uint96", False),
            ("deltaPaid", "uint96", False),
            ("newSettled", "uint96", False),
        ],
    ),
    "ChannelClosed": (
        "ChannelClosed(bytes32,address,address,uint96,uint96)",
        [
            ("channelId", "bytes32", True),
            ("payer", "address", True),
            ("payee", "address", True),
            ("settledToPayee", "uint96", False),
            ("refundedToPayer", "uint96", False),
        ],
    ),
}


def _keccak(data: bytes) -> bytes:
    from eth_hash.auto import keccak

    return keccak(data)


def topic(name: str) -> str:
    """topic0 of one of the escrow's events."""
    return "0x" + _keccak(EVENTS[name][0].encode()).hex()


def deposit(transaction: str) -> tuple[int, int | None]:
    """Return what a deposit moves into escrow and its `validBefore`, from its signed Tempo transaction.

    The transaction is type 0x76, or a 0x78 fee-payer envelope, whose last call is the escrow's `open` or `topUp`.
    Raises ValueError for anything else."""
    import rlp
    from eth_abi.abi import decode

    try:
        raw = bytes.fromhex(transaction.removeprefix("0x"))
        fields = rlp.decode(raw[1:]) if raw[:1] in (b"\x76", b"\x78") else None
    except Exception as e:
        raise ValueError("not a signed Tempo transaction") from e
    if not isinstance(fields, list) or len(fields) < 9 or not isinstance(fields[4], list) or not fields[4]:
        raise ValueError("not a signed Tempo transaction")
    call = fields[4][-1]
    data = call[2] if isinstance(call, list) and len(call) == 3 and isinstance(call[2], bytes) else b""
    for signature, types, at in _DEPOSITS:
        if data[:4] == _keccak(signature.encode())[:4]:
            amount = int(decode(types, data[4:])[at])
            before = fields[8]
            return amount, int.from_bytes(before, "big") if isinstance(before, bytes) and before else None
    raise ValueError("the transaction neither opens a channel nor tops one up")


def channel_id(descriptor: dict, *, chain_id: int, escrow: str) -> str:
    """The channel id TIP-1034 derives from a channel's descriptor, chain and escrow."""
    from eth_abi.abi import encode

    d = descriptor
    types = ["address", "address", "address", "address", "bytes32", "address", "bytes32", "address", "uint256"]
    values = [
        d["payer"],
        d["payee"],
        d["operator"],
        d["token"],
        bytes.fromhex(d["salt"].removeprefix("0x")),
        d["authorizedSigner"],
        bytes.fromhex(d["expiringNonceHash"].removeprefix("0x")),
        escrow,
        chain_id,
    ]
    return "0x" + _keccak(encode(types, values)).hex()


def escrow_of(descriptor: dict | None, channel: str, chain_id: object, candidates: Iterable[str | None]) -> str | None:
    """Return the escrow, among `candidates`, that derives `channel` from this descriptor and chain.

    That is the escrow the agent's vouchers were signed for. None when no candidate matches or there is no
    descriptor."""
    if not isinstance(descriptor, dict) or not isinstance(chain_id, int):
        return None
    for escrow in dict.fromkeys(c for c in candidates if c):
        try:
            if channel_id(descriptor, chain_id=chain_id, escrow=escrow).lower() == str(channel).lower():
                return escrow
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
    return None


def signer_of(descriptor: dict | None) -> str | None:
    """Who signs the channel's vouchers: its authorizedSigner, or its payer when that's the zero address."""
    if not isinstance(descriptor, dict):
        return None
    signer = str(descriptor.get("authorizedSigner") or "")
    try:
        return descriptor.get("payer") if int(signer, 16) == 0 else signer
    except ValueError:
        return None


def voucher_signer(signature: str, *, channel: str, cumulative: int, chain_id: int, escrow: str) -> str | None:
    """Return who signed this voucher, or None when the signature can't be read.

    The voucher is TIP-1034's EIP-712 `Voucher(bytes32 channelId, uint96 cumulativeAmount)`, in the escrow's
    "TIP20 Channel Reserve" domain."""
    from eth_abi.abi import encode

    from ..._adapters._evm import signer_of_digest

    try:  # a hostile channel, amount, chain or contract can't be encoded: then no one signed it
        domain = _keccak(
            encode(
                ["bytes32", "bytes32", "bytes32", "uint256", "address"],
                [
                    _keccak(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                    _keccak(b"TIP20 Channel Reserve"),
                    _keccak(b"1"),
                    chain_id,
                    escrow,
                ],
            )
        )
        typehash = _keccak(b"Voucher(bytes32 channelId,uint96 cumulativeAmount)")
        struct = _keccak(encode(["bytes32", "bytes32", "uint96"], [typehash, bytes.fromhex(channel[2:]), cumulative]))
        digest = _keccak(b"\x19\x01" + domain + struct)
        raw = bytes.fromhex(signature.removeprefix("0x"))
        if len(raw) != 65 or raw[64] not in (27, 28):
            return None
        return signer_of_digest(digest, raw)
    except Exception:
        return None


def _hex(value: str | bytes) -> str:
    """A topic as lower-case 0x hex: web3 gives bytes, JSON-RPC hex."""
    return value.lower() if isinstance(value, str) else "0x" + bytes(value).hex()


def decode_log(log: dict) -> tuple[str, dict] | None:
    """Return the event name and fields of one of the escrow's logs (as eth_getLogs gives it), or None."""
    from eth_abi.abi import decode

    topics = [_hex(t) for t in log.get("topics") or []]
    for name, (_, fields) in EVENTS.items():
        if not topics or topics[0] != topic(name):
            continue
        indexed = [f for f in fields if f[2]]
        rest = [f for f in fields if not f[2]]
        if len(topics) != len(indexed) + 1:
            return None
        args = {}
        for (field, kind, _), value in zip(indexed, topics[1:], strict=True):
            args[field] = _plain(kind, decode([kind], bytes.fromhex(value[2:]))[0])
        data = log.get("data") or b""
        values = decode([f[1] for f in rest], bytes.fromhex(data[2:]) if isinstance(data, str) else bytes(data))
        for (field, kind, _), value in zip(rest, values, strict=True):
            args[field] = _plain(kind, value)
        return name, args
    return None


def _plain(kind: str, value: Any) -> str | int:
    if kind == "bytes32":
        return "0x" + bytes(value).hex()
    if kind == "address":
        return str(value).lower()
    return int(value)
