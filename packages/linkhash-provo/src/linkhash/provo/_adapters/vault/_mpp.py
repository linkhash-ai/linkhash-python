"""MPP's EVM and Stripe methods through a vault. pympp's errors in its hooks are swallowed, so a payment can't be
stopped from one: each goes to the vault as it is made, before pympp has anything to send.

- MppEvmVaultAccount: what evm.charge(account=…) signs EIP-3009 authorizations with: its address, and sign_typed_data,
  which sends the vault the whole authorization with the engine's approval and returns the vault's signature.
- vault_stripe_token(): what stripe.charge(create_token=…) is given: it sends the vault the shared payment token's
  request (the Stripe profile the challenge names, the amount, the expiry) with the approval, and returns the token.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from linkhash.core.services.protocol import RemoteVault

from ._approval import approval, checked
from ._tokens import KIND as STRIPE
from ._wallets import EVM, _authorize

if TYPE_CHECKING:
    from mpp.methods.stripe.client import CreateTokenFn, OnChallengeParameters

PRIMARY = "TransferWithAuthorization"
MARK = "_provo_vault"  # on what the vault gives a method: attach(…, vault=…) lets only these pay beside a vault


class _Signed:
    """What eth-account's sign_typed_data returns, as pympp reads it: its signature."""

    def __init__(self, signature: bytes) -> None:
        self.signature = signature


class MppEvmVaultAccount:
    """pympp's EVM account, with the key in a vault."""

    _provo_vault = True

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        self.remote, self.instrument = remote, instrument

    @property
    def address(self) -> str:
        return self.remote.address(self.instrument, EVM)

    def sign_typed_data(
        self,
        domain_data: dict[str, Any] | None = None,
        message_types: dict[str, Any] | None = None,
        message_data: dict[str, Any] | None = None,
        **_: Any,
    ) -> _Signed:
        message = {
            k: ("0x" + v.hex() if isinstance(v, (bytes, bytearray)) else str(v) if isinstance(v, int) else v)
            for k, v in (message_data or {}).items()
        }
        typed = {"domain": dict(domain_data or {}), "primaryType": PRIMARY, "message": message}
        answer = _authorize(self.remote, EVM, {"typedData": typed})
        checked(self.remote, EVM, {"typedData": typed, "signature": answer["signature"]})  # before it is sent
        return _Signed(bytes.fromhex(str(answer["signature"]).removeprefix("0x")))


def vault_stripe_token(remote: RemoteVault, instrument: str, payment_method: str) -> CreateTokenFn:
    """pympp's create_token, issuing through the vault (payment_method: the instrument's PaymentMethod)."""

    async def create_token(params: OnChallengeParameters) -> str:
        import asyncio

        _, claims, _, _ = approval()
        expires = min(int(params.expires_at), int(claims["validUntil"]))  # never after the approval
        fields = {
            "payment_method": payment_method,
            "seller_details": {"network_business_profile": params.network_id},
            "usage_limits": {
                "currency": str(params.currency).lower(),
                "max_amount": int(params.amount),
                "expires_at": int(math.ceil(expires / 60) * 60),
            },
            "shared_metadata": {},
        }

        def issue() -> str:
            answer = _authorize(remote, STRIPE, {"fields": fields})
            checked(remote, STRIPE, {"fields": fields, "reference": str(answer["token"])})  # before it is sent
            return str(answer["token"])

        return await asyncio.to_thread(issue)

    create_token._provo_vault = True  # type: ignore[attr-defined]
    return create_token
