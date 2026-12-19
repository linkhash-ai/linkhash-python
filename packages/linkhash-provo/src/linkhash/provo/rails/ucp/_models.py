"""Read a business's replies through UCP's official SDK (ucp-sdk), whose pydantic models are UCP's schemas.

Checkouts, orders, errors and profiles are all read this way. A body the schema rejects is treated like one that
isn't JSON: Provo acts only on what the SDK reads, and says why a body didn't read, by field place and schema error,
never by value."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._adapters._install import pip

if TYPE_CHECKING:
    from pydantic import BaseModel, ValidationError
    from ucp_sdk.models.schemas.common.types.error_response import ErrorResponse
    from ucp_sdk.models.schemas.profile import BusinessSchema
    from ucp_sdk.models.schemas.shopping.checkout import Checkout
    from ucp_sdk.models.schemas.shopping.order import Order


INSTALL = pip("ucp-sdk")  # UCP's official SDK: its schemas, as models


def require(where: str) -> None:
    """Raise ImportError, saying what to install, when UCP's SDK is missing."""
    try:
        import ucp_sdk  # noqa: F401
    except ImportError as e:
        raise ImportError(f"{where} needs UCP's SDK: {INSTALL}") from e


def _read[M: BaseModel](model: type[M], body: object) -> tuple[M | None, str | None]:
    """Return `(body as model, None)`, or `(None, why it isn't one)`."""
    from pydantic import ValidationError

    if not isinstance(body, dict):
        return None, "not a JSON object"
    try:
        return model.model_validate(body), None
    except ValidationError as e:
        return None, why(e)


def why(e: ValidationError) -> str:
    """Say what UCP's schema found wrong, by place: at most three errors, never a value."""
    found = [f"{'.'.join(map(str, x['loc'])) or 'the body'}: {x['type']}" for x in e.errors(include_input=False)]
    return "; ".join(found[:3]) + (f"; and {len(found) - 3} more" if len(found) > 3 else "")


def checkout(body: object) -> tuple[Checkout | None, str | None]:
    """Read `body` as UCP's `Checkout`, or say why it isn't one."""
    from ucp_sdk.models.schemas.shopping.checkout import Checkout

    return _read(Checkout, body)


def read_checkout(body: object) -> tuple[Checkout | None, str | None]:
    """Read a business's reply as a UCP checkout, the way Provo does before paying it.

    Provo pays only what it reads as a checkout.

    Args:
        body: The reply's parsed JSON.

    Returns:
        `(checkout, None)` with ucp-sdk's `Checkout`, or `(None, reason)`. The reason names each field's place and
        the schema's error, never a value.

    Raises:
        ImportError: UCP's SDK (ucp-sdk) is not installed.
    """
    return checkout(body)


def unread(body: object) -> str | None:
    """Say why `body` isn't a UCP checkout, as a reason it can't be paid; None when it is one."""
    _, why = checkout(body)
    return f"the business's reply isn't a UCP checkout ({why})" if why else None


def error(body: object) -> ErrorResponse | None:
    """Read `body` as UCP's error response (the business refused and returned no checkout), or return None."""
    from ucp_sdk.models.schemas.common.types.error_response import ErrorResponse

    return _read(ErrorResponse, body)[0]


def order(body: object) -> tuple[Order | None, str | None]:
    """Read `body` as UCP's `Order` (Get Order's answer), or say why it isn't one."""
    from ucp_sdk.models.schemas.shopping.order import Order

    return _read(Order, body)


def profile(body: object) -> tuple[BusinessSchema | None, str | None]:
    """Read `body` as a business's UCP profile (its /.well-known/ucp), or say why it isn't one."""
    from ucp_sdk.models.schemas.profile import BusinessSchema

    return _read(BusinessSchema, body)
