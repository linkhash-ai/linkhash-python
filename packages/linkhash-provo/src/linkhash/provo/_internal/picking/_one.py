"""The arguments for paying or quoting one option, as one record.

pay(), apay(), quote() and aquote() each make it once and pass it down, so the sync and async paths read the same
arguments the same way."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ...mandates.ap2 import Mandate
    from ...spec.models import Money
    from ...spec.names import Rail, Transport
    from ...spec.quote import Quote
    from .._ceiling import Ceiling
    from .._options import CredentialStep
    from .._policy import Policy
    from ._marks import RailsGiven


@dataclass(frozen=True, kw_only=True)
class OneQuote:
    """The arguments for quoting one option.

    `via` is what provo.setup() or attach() returned, and `rail` limits it to one rail. `policy` holds the library's
    own per-call policies, such as pay(q)'s quoted price. `mandate` holds the user's AP2 mandates, one per currency.
    `cart`, `checkout`, `profile`, `transport` and `merchant` describe a checkout. `payee` and `instrument` are as
    the receipt names them. `headers` through `timeout` are the HTTP request's. `asked` is the seller's answer
    already in hand, as (response, error), so it isn't asked again."""

    url: str
    via: RailsGiven
    method: str = "GET"
    policy: Sequence[Policy | Ceiling] | None = None
    mandate: Mandate | list[Mandate] | tuple[Mandate, ...] | None = None
    rail: Rail | str | None = None
    cart: dict | None = None
    checkout: str | Quote | None = None
    profile: str | None = None
    transport: Transport | str | None = None
    merchant: str | None = None
    payee: dict | None = None
    instrument: dict | None = None
    headers: dict | None = None
    params: dict | None = None
    json: Any = None
    data: Any = None
    timeout: float | None = None
    asked: tuple | None = None

    @property
    def request_options(self) -> dict:
        """The HTTP options given, named as requests and httpx both name them.

        Auth, cookies and TLS belong to the client you attach, or to setup(auth=)."""
        given = {"headers": self.headers, "params": self.params, "json": self.json, "data": self.data}
        given["timeout"] = self.timeout
        return {k: v for k, v in given.items() if v is not None}

    @property
    def checks_out(self) -> bool:
        """Whether it is a checkout's (cart= or checkout=), not a URL's 402."""
        return self.cart is not None or self.checkout is not None


@dataclass(frozen=True, kw_only=True)
class OnePayment(OneQuote):
    """The arguments for paying one option in one payment block.

    `idempotency_key`, `prev_hash` and `agent_name` (None for the rails' own) are the block's, and `mandate_ref` its
    intent's. `credential` and `credential_provider` are a checkout's credential step. `card`, `card_limit`,
    `charge` and `keep_open` are a card payment's."""

    idempotency_key: str
    prev_hash: str | None
    agent_name: str | None = None
    mandate_ref: str | None = None
    credential: CredentialStep | None = None
    credential_provider: str | None = None
    card: str | None = None
    card_limit: Money | None = None
    charge: Callable[[Any], object] | None = None
    keep_open: bool = False

    @property
    def pays_by_card(self) -> bool:
        """Whether a card pays it (card= or card_limit=)."""
        return self.card is not None or self.card_limit is not None
