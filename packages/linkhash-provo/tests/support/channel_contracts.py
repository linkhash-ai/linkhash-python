"""The payment-channel contracts' events, as the stand-in nodes record them: Tempo's channel escrow (TIP-1034, an MPP
session's) and x402's batch-settlement contract. Written from the protocols, not taken from the library, so the
library's reading of them is checked against an account of its own."""

from eth_hash.auto import keccak

# Tempo's channel escrow: its address (pympp 0.22's default) and its events, name -> (signature, [(field, type,
# indexed)])
ESCROW = "0x4d50500000000000000000000000000000000000"
ESCROW_EVENTS = {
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

# x402's batch settlement: the scheme's name, and the contract's events, name -> (signature, the types of its data,
# their names); channelId is topic 1, the sender topic 2
BATCH_SCHEME = "batch-settlement"
BATCH_EVENTS = {
    "Deposited": ("Deposited(bytes32,address,uint128,uint128)", ["uint128", "uint128"], ("amount", "newBalance")),
    "Claimed": ("Claimed(bytes32,address,uint128,uint128)", ["uint128", "uint128"], ("claimAmount", "newTotalClaimed")),
    "Refunded": ("Refunded(bytes32,address,uint128)", ["uint128"], ("amount",)),
    "WithdrawFinalized": ("WithdrawFinalized(bytes32,address,uint128)", ["uint128"], ("amount",)),
}


def batch_contract() -> str:
    """The x402BatchSettlement contract, at the same address on every chain, as the x402 SDK names it."""
    from x402.mechanisms.evm.batch_settlement.constants import BATCH_SETTLEMENT_ADDRESS

    return str(BATCH_SETTLEMENT_ADDRESS)


def topic(signature: str) -> str:
    """An event's topic 0: the hash of its signature."""
    return "0x" + keccak(signature.encode()).hex()
