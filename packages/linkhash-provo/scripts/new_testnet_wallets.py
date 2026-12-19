"""Create a fresh wallet file for the live testnet tests.

    uv run --group x402 python scripts/new_testnet_wallets.py ~/provo-testnet-wallets.json
    export PROVO_TESTNET_WALLETS=~/provo-testnet-wallets.json

It writes new random keys (file mode 0600, never overwriting) and prints the
addresses to fund. Testnet use only: never put real funds on these keys, and
never commit the file to a public repo.
"""

import json
import os
import sys
from pathlib import Path

TON_TESTNET = "tvm:-3"
# Our own 18-decimal test token on Mezo testnet (EIP-2612 permits, paid through
# Permit2 like Mezo's mUSD); scripts/mezo-testnet/setup.js deploys it.
MEZO_TOKEN = {"symbol": "PTUSD", "name": "Provo Test USD", "version": "1", "decimals": 18}


def _evm():
    from eth_account import Account

    a = Account.create()
    return {"address": a.address, "key": a.key.hex().removeprefix("0x")}


def _sol():
    from solders.keypair import Keypair

    k = Keypair()
    return {"address": str(k.pubkey()), "key": list(bytes(k))}


def _ton_v5r1():
    from x402.mechanisms.tvm.signers import WalletV5R1Config, WalletV5R1MnemonicSigner

    key = os.urandom(32).hex()
    address = WalletV5R1MnemonicSigner(WalletV5R1Config.from_private_key(TON_TESTNET, key)).address
    return {"address": address, "key": key}


def _ton_highload():
    from x402.mechanisms.tvm.signers import FacilitatorHighloadV3Signer, HighloadV3Config

    key = os.urandom(32).hex()
    (address,) = FacilitatorHighloadV3Signer({TON_TESTNET: HighloadV3Config.from_private_key(key)}).get_addresses()
    return {"address": address, "key": key, "wallet": "highload v3"}


def _fundable(raw: str) -> str:
    """The non-bounceable testnet form (0Q…): coins sent to a new wallet's
    bounceable form bounce back."""
    from pytoniq_core import Address

    return Address(raw).to_str(is_bounceable=False, is_test_only=True)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1]).expanduser()
    if path.exists():
        sys.exit(f"{path} exists; not overwriting it")
    w = {"WARNING": "Testnet keys only. Never fund with real assets; never publish this file."}
    for role in ("payer", "seller"):
        w[f"evm_{role}"], w[f"sol_{role}"], w[f"ton_{role}"] = _evm(), _sol(), _ton_v5r1()
    w["ton_facilitator"] = _ton_highload()
    w["ton_test_jetton"] = {
        "minter": None,
        "decimals": 6,
        "note": "set minter to your test token's minter address (see the developer guide, docs/testnets.md)",
    }
    w["mezo_facilitator"] = {**_evm(), "note": "Mezo testnet: deploys the test token and pays settlement gas (BTC)"}
    w["mezo_test_token"] = {
        **MEZO_TOKEN,
        "address": None,
        "note": "set by scripts/mezo-testnet/setup.js when it deploys the token",
    }
    for k in ("ton_payer", "ton_seller", "ton_facilitator"):
        w[k]["address_testnet_nonbounceable"] = _fundable(w[k]["address"])
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(w, f, indent=2)
    print(f"wrote {path} (0600). Fund these, testnet only:")
    print(f"  test USDC, Base Sepolia:  {w['evm_payer']['address']}   (https://faucet.circle.com)")
    print(f"  test USDC, Solana devnet: {w['sol_payer']['address']}   (https://faucet.circle.com)")
    print(f"  test TON, payer:          {w['ton_payer']['address_testnet_nonbounceable']}   (@testgiver_ton_bot)")
    print(f"  test TON, facilitator:    {w['ton_facilitator']['address_testnet_nonbounceable']}   (at least 1.04 TON)")
    print(f"  test BTC, Mezo facilitator: {w['mezo_facilitator']['address']}   (https://faucet.test.mezo.org)")
    print("TON also needs a test token minted to the payer; set ton_test_jetton.minter.")
    print("Mezo: then run scripts/mezo-testnet/setup.js to deploy and mint the test token.")


if __name__ == "__main__":
    main()
