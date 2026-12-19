"""Send each payment's idempotency key through x402's payment-identifier extension (x402 v2).

A seller that declares the extension takes an id with each payment and drops a second payment with an id it has
seen. With the payment's idempotency key as that id, retrying a payment can't pay that seller twice. The SDK's helpers
need its extensions extra (`x402[extensions]`); without it, payments carry no id."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from ..._adapters._install import pip
from ..._adapters.block._state import _state
from ._common import log

if TYPE_CHECKING:
    from x402 import x402Client, x402ClientSync
    from x402.schemas import PaymentPayload, PaymentRequired

KEY = "payment-identifier"  # the extension's name, x402's PAYMENT_IDENTIFIER


def payment_id(idempotency_key: str) -> str:
    """The payment's id: its idempotency key when x402 takes it as one (16 to 128 letters, digits, - and _), else
    provo_ and the key's SHA-256, the same for every attempt of the payment."""
    from x402.extensions.payment_identifier import is_valid_payment_id

    if is_valid_payment_id(idempotency_key):
        return idempotency_key
    return "provo_" + hashlib.sha256(idempotency_key.encode()).hexdigest()


class PaymentId:
    """An x402 client extension that adds the payment's id where the seller declared the extension, and nothing
    otherwise."""

    key = KEY

    def enrich_payment_payload(self, payload: PaymentPayload, payment_required: PaymentRequired) -> PaymentPayload:
        from x402.extensions.payment_identifier import append_payment_identifier_to_extensions

        state = _state.get()
        declared = (getattr(payment_required, "extensions", None) or {}).get(KEY)
        if state is None or declared is None:
            return payload
        extensions = dict(getattr(payload, "extensions", None) or {})
        extensions.setdefault(KEY, declared)
        append_payment_identifier_to_extensions(extensions, payment_id(state.key))  # the SDK's own helper
        return payload.model_copy(update={"extensions": extensions})


def register(client: x402Client | x402ClientSync) -> None:
    """Register `PaymentId` on the client, unless it has its own payment-identifier extension or the SDK's extension
    isn't installed."""
    try:
        import x402.extensions.payment_identifier  # noqa: F401
    except ImportError:
        log.debug("x402's payment-identifier extension needs %s: payments carry no id", pip("x402", "extensions"))
        return
    if any(getattr(extension, "key", None) == KEY for extension in client.get_extensions()):
        return
    # the SDK's ClientExtension protocol names hooks it reads with getattr(): an extension needs none of them
    client.register_extension(PaymentId())  # pyright: ignore[reportArgumentType]
