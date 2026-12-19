"""The x402 SDK's EVM client signer, with its key held behind the signer interface, by name.

Does what the SDK's EthAccountSigner does: typed data is hashed as eth_account hashes it (EIP-712 under EIP-191's
0x19 0x01 prefix) and the key signs the digest, so the signature matches. With an RPC URL it also does what
EthAccountSignerWithRPC does: read the chain and sign EIP-1559 transactions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from linkhash.core.signers import SECP256K1

if TYPE_CHECKING:
    from linkhash.core.signers import KeyedSigner
    from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField


class KeyedEvmAccount:
    def __init__(self, keys: KeyedSigner, ref: str) -> None:
        self._keys, self._ref = keys, ref
        self._address: str | None = None

    @property
    def address(self) -> str:
        if self._address is None:
            from eth_utils.address import to_checksum_address
            from eth_utils.crypto import keccak

            self._address = to_checksum_address(keccak(self._keys.public_key_of(self._ref, SECP256K1))[-20:])
        return self._address

    def sign_typed_data(
        self,
        domain: TypedDataDomain | dict[str, Any],
        types: dict[str, list[TypedDataField]] | dict[str, list[dict[str, str]]],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        from eth_account.messages import encode_typed_data
        from eth_utils.crypto import keccak

        signable = encode_typed_data(domain_data=_domain(domain), message_types=_types(types), message_data=message)
        digest = keccak(b"\x19" + signable.version + signable.header + signable.body)
        return self._sign(digest, {"use": "x402", "primaryType": primary_type})

    def _sign(self, digest: bytes, context: dict) -> bytes:
        return self._keys.sign_with(self._ref, SECP256K1, digest, context)


class KeyedEvmAccountWithRpc(KeyedEvmAccount):
    """A `KeyedEvmAccount` that also reads the chain, as EthAccountSignerWithRPC does.

    The SDK's extensions (gas sponsoring) and recovering a channel from the chain need it.
    """

    def __init__(self, keys: KeyedSigner, ref: str, rpc_url: str) -> None:
        from web3 import Web3

        super().__init__(keys, ref)
        self._w3 = Web3(Web3.HTTPProvider(rpc_url))

    def read_contract(self, address: str, abi: list[dict[str, Any]], function_name: str, *args: Any) -> Any:
        from web3 import Web3

        contract = self._w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi)
        return getattr(contract.functions, function_name)(*args).call()

    def sign_transaction(self, tx: dict[str, Any]) -> str:
        """Sign an EIP-1559 transaction and return it RLP-encoded, as 0x-hex, as eth_account does."""
        from eth_account._utils.legacy_transactions import encode_transaction  # what eth_account's own signing uses
        from eth_account.typed_transactions.typed_transaction import TypedTransaction

        unsigned = TypedTransaction.from_dict(tx)
        signature = self._sign(unsigned.hash(), {"use": "x402-transaction"})
        r, s, v = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:64], "big"), signature[64] - 27
        return "0x" + encode_transaction(unsigned, vrs=(v, r, s)).hex()

    def get_transaction_count(self, address: str) -> int:
        from web3 import Web3

        return self._w3.eth.get_transaction_count(Web3.to_checksum_address(address))

    def estimate_fees_per_gas(self) -> tuple[int, int]:
        """Return `(maxFeePerGas, maxPriorityFeePerGas)` in wei, estimated as EthAccountSignerWithRPC does."""
        latest = self._w3.eth.get_block("latest")
        base_fee = latest.get("baseFeePerGas", 1_000_000_000)
        max_priority_fee = self._w3.eth.max_priority_fee
        return base_fee * 2 + max_priority_fee, max_priority_fee


def _types(types: dict[str, list[TypedDataField]] | dict[str, list[dict[str, str]]]) -> dict[str, list[dict[str, str]]]:
    """Convert the typed data's types to eth_account's form, as EthAccountSigner does."""
    from x402.mechanisms.evm.types import TypedDataField

    return {
        name: [{"name": f.name, "type": f.type} if isinstance(f, TypedDataField) else f for f in fields]
        for name, fields in types.items()
    }


def _domain(domain: TypedDataDomain | dict[str, Any]) -> dict[str, Any]:
    from x402.mechanisms.evm.types import TypedDataDomain

    if isinstance(domain, TypedDataDomain):
        return {
            "name": domain.name,
            "version": domain.version,
            "chainId": domain.chain_id,
            "verifyingContract": domain.verifying_contract,
        }
    return domain
