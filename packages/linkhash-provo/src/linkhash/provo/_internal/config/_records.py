"""The frozen records the config is read into, which setup() makes its clients from."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from .._key_ring import Held

if TYPE_CHECKING:
    from .._caps import Cap


@dataclass(frozen=True)
class _Asset:
    address: str
    symbol: str
    decimals: int
    cap: Decimal | None  # the most one payment may cost, in the token

    def atomic_cap(self) -> str:
        return str(int(self.cap * 10**self.decimals))


@dataclass(frozen=True)
class _Batch:
    """x402's batch settlement on a network: the SDK's batch-settlement scheme's options."""

    deposit_multiplier: int | None
    salt: str | None
    storage: Path | None


@dataclass(frozen=True)
class _X402Network:
    network: str
    kind: str
    key: object = field(repr=False)
    rpc: str | None
    assets: tuple
    toncenter_key: str | Held | None = field(repr=False)
    where: str = "x402.networks"  # how messages name it
    batch: _Batch | None = None
    signer: object = field(default=None, repr=False)  # yours (x402_signers), in place of key
    toncenter_url: str | None = None  # TON: toncenter's v3 API, when not toncenter's own


@dataclass(frozen=True)
class _Session:
    """What rails.session() makes an MPP session with, from the config: pympp's session manager's limits."""

    max_deposit: Decimal
    top_up_amount: Decimal | None


@dataclass(frozen=True)
class _Tempo:
    chain_id: int
    key: str | Held | None = field(repr=False)  # None: a vault holds it
    currency: str
    decimals: int
    symbol: str | None
    max_amount: Decimal | None
    rpc: str | None
    where: str = "mpp.tempo"  # how messages name it
    session: _Session | None = None


@dataclass(frozen=True)
class _Token:
    """A checkout's credential step, from the config's stripe.shared_payment_tokens: a Stripe shared payment token,
    issued for each checkout when it's paid, by the agent's Stripe account (key) from payment_method to the
    business's Stripe profile, for the checkout's total. The config holds no token: only what each one is issued
    with."""

    key: str = field(repr=False)
    payment_method: str
    expires_in: int = 900
    base_url: str | None = None  # Stripe's API, when not Stripe's own (a stand-in's, say)


@dataclass(frozen=True)
class _Stripe:
    """The agent's Stripe account (the config's stripe), for every rail it takes part in: its shared payment tokens
    (UCP's and ACP's checkouts), and Stripe Issuing (the card rail's options), each None when the config doesn't
    use it."""

    key: str = field(repr=False)
    base_url: str | None
    tokens: _Token | None
    issuing: dict | None


@dataclass(frozen=True)
class _Checkout:
    rail: str
    profile: str | None
    timeout: float | None
    finality: dict | None
    business_keys: list[dict] | None
    step: _Token | None  # the config's credential step: the agent's Stripe shared payment tokens, else your own
    transports: tuple = ("rest",)  # UCP's, in your order
    caps: Cap | None = None  # the rail's own max_amount_per_payment (a _caps.Cap), or None: no cap


@dataclass(frozen=True)
class _Issuer:
    name: str
    key: str = field(repr=False)
    options: dict
    base_url: str | None = None  # the issuer's API, when not its own (a stand-in's, say)


@dataclass(frozen=True)
class _PolicyEngine:
    """The config's policy section: the policy engine that decides for this agent, and what it knows the agent by.

    Only the address is checked here; `policy(url=...)` reads the settings, kept as written."""

    url: str
    settings: dict  # every key but url, as written
    base: Path  # the folder a relative path in the settings is read from
