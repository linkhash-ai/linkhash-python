"""Reading an EVM contract over an RPC URL, for the signers the x402 SDK reads the chain through."""

from __future__ import annotations

from functools import cached_property
from typing import Any


class ContractReader:
    """Calls a contract's view functions. web3 is imported at the first read: it comes with the x402 SDK's evm extra."""

    def __init__(self, rpc_url: str) -> None:
        self._rpc_url = rpc_url

    @cached_property
    def web3(self) -> Any:
        from web3 import Web3

        return Web3(Web3.HTTPProvider(self._rpc_url))

    def read(self, address: str, abi: list[dict[str, Any]], function_name: str, *args: Any) -> Any:
        """Return what the contract's function answers for these arguments."""
        from web3 import Web3

        contract = self.web3.eth.contract(address=Web3.to_checksum_address(address), abi=abi)
        return getattr(contract.functions, function_name)(*args).call()
