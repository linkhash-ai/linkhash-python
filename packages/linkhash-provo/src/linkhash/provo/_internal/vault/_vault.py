"""`vault()`: the hosted vault that authorizes this agent's payments, beside the policy engine that decides them.

    limits = policy(url="https://policy.example.com")
    keys = vault(url="https://vault.example.com", policy=limits, instrument="research-wallet")   # no key in the agent
    rails = setup(config, x402_signers=keys.x402_signers(["eip155:84532", "solana:...", "tvm:-3"]), vault=keys)
    cards = Cards(signer, keys.card_issuer("corp-card"), policy=limits)                            # minted by the vault
    step = ucp.issue_shared_payment_token(client, key=keys.stripe_tokens("corp-stripe"), payment_method="pm_...")

    keys = vault(countersign_url="https://vault.example.com", policy=limits)    # the agent signs with its own keys

With `url`, the vault holds every key (each chain's wallet, the card issuer's and Stripe's API keys), checks that the
payment is the one the engine approved, and gives each SDK what it needs: the agent holds none. With
`countersign_url`, the agent signs x402 and MPP on Tempo with its config's own keys, and the vault checks and
countersigns each payment all the same. Cards, Stripe tokens and MPP's other methods need `url`.

Every check is the vault's, on its server: this client sends it what the agent asks, signed as the agent's instance, and
hands each rail what the vault signed. A vault countersigns twice, and the receipt keeps both: approved (the intent and
the verdict), on the decision; and settled (the payment as it landed on the rail), in the
receipt's countersignatures, outside its hash. A settled payment that doesn't check out is marked as so.

No approved countersignature, no payment: given to setup(vault=...) (or a rail's attach(..., vault=...)), every x402 and
MPP payment through an attached client is checked by the vault once signed and before it is sent, whoever signed it: one
the vault didn't authorize, or that isn't signed with the approved instrument's key, isn't sent (NotSent). With
`countersign_url`, pay_when_unreachable=True lets the agent pay while that vault can't be reached, with a warning, the
decision marked as so.
"""

from __future__ import annotations

import logging
import warnings
from typing import TYPE_CHECKING, Any

from linkhash.core.decision_tokens import read as read_token
from linkhash.core.services.protocol import RemoteVault

from ...spec.receipt import as_dict
from ..config._policy import shown
from . import _channels, _deposits, _signed
from ._approval import achecked, checked, countersigned
from ._cards import VaultIssuer
from ._mpp import MARK
from ._tokens import VaultStripeTokens
from ._wallets import EVM, SVM, TVM, EvmVaultWallet, SvmVaultWallet, TvmVaultWallet

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from linkhash.core.services.protocol import Send

    from ...spec.receipt import Receipt
    from .._policy import Policy
    from ._mpp import MppEvmVaultAccount
    from ._tempo import TempoVaultAccount

log = logging.getLogger("linkhash.provo")
FAMILIES = {"eip155": EVM, "solana": SVM, "tvm": TVM}


MPP_METHODS = {"tempo": "tempo", "evm": EVM, "stripe": "stripe-spt"}  # pympp's method -> what the vault authorized


def kind_of(receipt: dict) -> str | None:
    """What a vault authorized a receipt's payment as: x402 by its network's family, a card, a Stripe token, and MPP
    by its method (Tempo; its EVM method, an EIP-3009 transfer as x402's; its Stripe method, a Stripe token)."""
    detail, offer = receipt.get("railDetail") or {}, receipt.get("offer") or {}
    rail = detail.get("rail") or offer.get("rail")
    if rail == "x402":
        return FAMILIES.get(str(offer.get("network") or detail.get("network") or "").partition(":")[0])
    if rail == "card":
        return "card"
    if rail in ("ucp", "acp"):
        return "stripe-spt"
    if rail == "mpp":
        method = detail.get("method") or str(offer.get("network") or "").partition(":")[0]
        return MPP_METHODS.get(str(method))
    return None


class Vault:
    """A hosted vault, as `vault()` makes it and the rails take it.

    Args:
        remote: The vault that holds the keys, or None when the agent signs with its own.
        instrument: With `remote`, what pays, as the policy engine names it.
        policy: The policy engine's policy, whose approvals the vault authorizes.
        countersigner: The vault that checks and countersigns each payment: `remote` unless given.
        pay_when_unreachable: Without `remote`, pay while the countersigner can't be reached.
    """

    def __init__(
        self,
        *,
        remote: RemoteVault | None,
        instrument: str | None = None,
        policy: Policy | None = None,
        countersigner: RemoteVault | None = None,
        pay_when_unreachable: bool = False,
    ) -> None:
        self.remote, self.instrument, self.policy = remote, instrument, policy
        self.countersigner = countersigner or remote
        self.pay_when_unreachable = bool(pay_when_unreachable) and remote is None  # never for a key the vault holds

    # ---- what pays ------------------------------------------------------------------------

    def x402_signers(self, networks: Sequence[str] | None = None) -> dict:
        """Return the x402 SDK's signers with the key in the vault: its wallet on each network named.

        Args:
            networks: The networks to sign on: EVM (`eip155:`), Solana (`solana:`) and TON (`tvm:`).

        Returns:
            `{network: signer}`, for `setup(x402_signers=...)`.

        Raises:
            ValueError: No network named, a network the vault doesn't sign on, or a vault that signs with the
                agent's own keys (`countersign_url`), whose signers are the agent's.
        """
        if self.remote is None:
            raise ValueError(
                "a vault given countersign_url checks what the agent signs with its own keys: give those keys to "
                "setup() as without a vault (vault(url=...) holds the keys instead)"
            )
        if not networks:
            raise ValueError("a vault given a URL signs on the networks you name: x402_signers(['eip155:84532'])")
        if not self.instrument:
            raise ValueError("a vault given a URL is told what pays (instrument=…), as the engine names it")
        return {network: self._wallet(network) for network in networks}

    def _wallet(self, network: str) -> EvmVaultWallet | SvmVaultWallet | TvmVaultWallet:
        assert self.remote is not None and self.instrument is not None
        family = FAMILIES.get(network.partition(":")[0])
        if family == EVM:
            return EvmVaultWallet(self.remote, self.instrument)
        if family == SVM:
            return SvmVaultWallet(self.remote, self.instrument)
        if family == TVM:
            return TvmVaultWallet(self.remote, self.instrument, network)
        raise ValueError(f"{network}: a vault signs x402 on eip155 (EVM), solana and tvm (TON) networks")

    def _remote(self, what: str) -> RemoteVault:
        if self.remote is None:
            raise ValueError(f"{what} is through a vault that holds the keys: vault(url=...)")
        return self.remote

    def tempo_account(self, instrument: str | None = None) -> TempoVaultAccount:
        """Return pympp's Tempo account, with the key in the vault: `tempo.charge(account=keys.tempo_account(), ...)`.

        Args:
            instrument: What pays, as the policy engine names it: the vault's instrument unless given.

        Raises:
            ValueError: The agent signs with its own keys (`countersign_url`).
        """
        from ._tempo import TempoVaultAccount

        return TempoVaultAccount(self._remote("a Tempo account"), instrument or str(self.instrument))

    def mpp_evm_account(self, instrument: str | None = None) -> MppEvmVaultAccount:
        """Return pympp's EVM account, with the key in the vault: `evm.charge(account=keys.mpp_evm_account(), ...)`.

        Args:
            instrument: What pays, as the policy engine names it: the vault's instrument unless given.

        Raises:
            ValueError: The agent signs with its own keys (`countersign_url`).
        """
        from ._mpp import MppEvmVaultAccount

        return MppEvmVaultAccount(self._remote("an MPP EVM account"), instrument or str(self.instrument))

    def mpp_stripe_token(self, payment_method: str, instrument: str | None = None) -> Callable[[Any], Awaitable[str]]:
        """Return pympp's `create_token`, issuing through the vault.

        Use it as `stripe.charge(create_token=keys.mpp_stripe_token("pm_..."), ...)`.

        Args:
            payment_method: The instrument's Stripe PaymentMethod, `pm_...`.
            instrument: What pays, as the policy engine names it: the vault's instrument unless given.

        Raises:
            ValueError: The agent signs with its own keys (`countersign_url`).
        """
        from ._mpp import vault_stripe_token

        remote = self._remote("an MPP Stripe token")
        return vault_stripe_token(remote, instrument or str(self.instrument), payment_method)

    def card_issuer(self, instrument: str | None = None) -> VaultIssuer:
        """Return the card rail's issuer, minting cards through the vault: `Cards(signer, keys.card_issuer(...), ...)`.

        Args:
            instrument: The card instrument, as the policy engine names it: the vault's instrument unless given.

        Raises:
            ValueError: The agent signs with its own keys (`countersign_url`).
        """
        return VaultIssuer(self._remote("a card issuer"), instrument or str(self.instrument))

    def stripe_tokens(self, instrument: str | None = None) -> VaultStripeTokens:
        """Return what issues Stripe tokens in place of the agent's Stripe key.

        Pass it to the checkout rails' `issue_shared_payment_token(key=...)`.

        Args:
            instrument: What pays, as the policy engine names it: the vault's instrument unless given.

        Raises:
            ValueError: The agent signs with its own keys (`countersign_url`).
        """
        return VaultStripeTokens(self._remote("a Stripe token"), instrument or str(self.instrument))

    # ---- what the rails ask of it as they pay ---------------------------------------------

    @property
    def signs_for_agent(self) -> bool:
        """Whether the vault signs payments for the agent (`url`), or the agent signs its own. It countersigns both."""
        return self.remote is not None

    @property
    def is_remote(self) -> bool:
        """`signs_for_agent`, by the name 0.1.0 gave it."""
        warnings.warn("a vault's is_remote is now signs_for_agent", DeprecationWarning, stacklevel=2)
        return self.signs_for_agent

    @property
    def checks(self) -> bool:
        """Whether the vault checks each payment after it is signed and before it is sent."""
        return self.countersigner is not None

    def prepare(self, rail: str) -> None:
        """Prepare a rail's SDK so the vault can read what it signs. Called once as a rail is attached.

        x402: the SDK's batch-settlement deposit step records what a deposit pays. MPP: pytempo's signing step takes
        the vault's key, and pympp's session client sends its vouchers to the vault.

        Args:
            rail: The rail being attached.
        """
        if rail == "x402":
            _deposits.install()
        elif rail == "mpp":
            from ._tempo import install

            install()

    def pays_through(self, method: object) -> bool:
        """Return whether an MPP method pays through this vault: its account, or its token maker, is the vault's.

        Args:
            method: The pympp client method.
        """
        makes = getattr(method, "create_credential", None)
        held = [method, *(c.cell_contents for c in getattr(makes, "__closure__", None) or ())]
        return any(getattr(getattr(h, f, None), MARK, False) for h in held for f in ("account", "create_token"))

    def check(self, kind: str, signed: dict, *, within: tuple[str, dict, dict, dict] | None = None) -> None:
        """Have the vault check the payment being made, signed, before it is sent.

        Args:
            kind: What was signed, as the vault names it (`x402-evm`, `tempo`, ...).
            signed: What was signed, with its signature, for the vault to read whole.
            within: For a use of what an earlier approval set aside (a channel's voucher), that approval.

        Raises:
            NotSent: The vault didn't countersign it, so it isn't sent.
        """
        assert self.countersigner is not None
        checked(self.countersigner, kind, signed, pay_when_unreachable=self.pay_when_unreachable, within=within)

    async def acheck(self, kind: str, signed: dict, *, within: tuple[str, dict, dict, dict] | None = None) -> None:
        """Have the vault check the signed payment as `check()` does, for a payment made on an event loop.

        Args:
            kind: What was signed.
            signed: What was signed, with its signature.
            within: For a channel's voucher, its deposit's approval.
        """
        assert self.countersigner is not None
        await achecked(self.countersigner, kind, signed, pay_when_unreachable=self.pay_when_unreachable, within=within)

    def check_x402(self, requirements: Any, payload: dict, *, deposit_channel: str | None = None) -> None:
        """Have the vault check an x402 payment after it is signed and before it is sent.

        Args:
            requirements: The SDK's selected payment requirements.
            payload: What the scheme signed.
            deposit_channel: The channel a deposit made in this block opens.

        Raises:
            NotSent: The vault won't have it sent.
        """
        for kind, signed, within in _signed.checks(requirements, payload, deposit_channel=deposit_channel):
            self.check(kind, signed, within=within)
        _signed.keep_deposit(requirements, payload)

    async def acheck_x402(self, requirements: Any, payload: dict, *, deposit_channel: str | None = None) -> None:
        """Have the vault check an x402 payment as `check_x402()` does, for a payment made on an event loop.

        Args:
            requirements: The SDK's selected payment requirements.
            payload: What the scheme signed.
            deposit_channel: The channel a deposit made in this block opens.
        """
        for kind, signed, within in _signed.checks(requirements, payload, deposit_channel=deposit_channel):
            await self.acheck(kind, signed, within=within)
        _signed.keep_deposit(requirements, payload)

    def check_tempo(self, transaction: Any) -> None:
        """Have the vault check a Tempo transaction signed in this process, before pympp sends it.

        A session's deposit is decided first: nothing has decided it yet as pympp signs it, and the vault checks only
        what was approved.

        Args:
            transaction: The signed transaction.

        Raises:
            NotSent: The vault won't have it sent.
            PolicyBlocked: A policy refuses the session's deposit.
        """
        from ._tempo import KIND, decide_deposit_of

        decide_deposit_of(transaction)
        self.check(KIND, {"transaction": "0x" + transaction.encode().hex()})

    def remember_channel(self, deposit_receipt: Receipt | dict) -> bool:
        """Learn a channel's deposit from its receipt, so this process can sign and check the channel's vouchers.

        Args:
            deposit_receipt: The deposit's receipt.

        Returns:
            Whether it was a deposit's receipt.
        """
        d = as_dict(deposit_receipt)
        return _channels.remember(d)

    def countersign(self, receipt: Receipt | dict, resolves: Receipt | dict | None = None) -> dict:
        """Return the receipt with the vault's settled countersignature added, or its mismatch marked.

        As it is when it isn't settled, or the vault can't tell yet. Under the engine's allow the receipt carries,
        or, for one that carries none, the allow of `resolves`. Never raises for the vault's answer.

        Args:
            receipt: The receipt.
            resolves: The receipt that carries the approval, when this one carries none: one that `resolve()` wrote,
                or a channel's claim under its deposit.

        Returns:
            The receipt, as a dict.
        """
        d = as_dict(receipt)
        source = d if resolves is None or allow_of(d) else as_dict(resolves)
        if self.countersigner is None:
            return d
        kind = kind_of(d)
        token = allow_of(source)
        if kind is None or token is None:
            return d
        try:
            claims = read_token(token)[1]
        except ValueError:
            return d
        return countersigned(self.countersigner, kind, token, claims, d, None if source is d else source) or d

    def __repr__(self) -> str:
        where = self.remote.url if self.remote is not None else getattr(self.countersigner, "url", None)
        return f"Vault({shown(where) if isinstance(where, str) else None!r})"


def allow_of(receipt: dict) -> str | None:
    """The token of the engine's enforced allow a receipt carries, or None."""
    decisions = ((receipt.get("verdict") or {}).get("decisions")) or ()
    return next(
        (
            x.get("decisionToken")
            for x in reversed(decisions)
            if x.get("kind") == "allow" and x.get("policyMode") == "enforce" and x.get("decisionToken")
        ),
        None,
    )


def vault(
    *,
    policy: Policy,
    url: str | None = None,
    instrument: str | None = None,
    countersign_url: str | None = None,
    pay_when_unreachable: bool = False,
    timeout: float = 5.0,
    send: Send | None = None,
) -> Vault:
    """Return the hosted vault that authorizes this agent's payments, for `setup(vault=...)` and the rails.

    LinkHash's hosted vault isn't open yet. Join the waitlist at https://www.linkhash.ai/#join and we'll notify you
    when it's ready. Until then, leave out `setup()`'s `vault=`: your agent signs with its own keys, and every rail
    works without a vault.

    A vault authorizes only what the policy engine approved, so its policy is the engine's (`policy(url=...)`). Give
    `url` for a vault that holds the keys away from the agent, or `countersign_url` for one that checks and
    countersigns what the agent signs with its own keys.

    Args:
        policy: The policy engine's policy.
        url: A vault that holds the keys.
        instrument: With `url`, what pays, as the policy engine names it.
        countersign_url: A vault that checks and countersigns each payment the agent signs with its own keys.
        pay_when_unreachable: With `countersign_url`, pay while that vault can't be reached. Each such payment logs
            a warning and its decision is marked.
        timeout: Seconds to wait for the vault.
        send: A transport of your own in place of HTTP: `(method, path, body bytes or None, headers) -> (status,
            parsed JSON)`.

    Raises:
        TypeError: Neither `url` nor `countersign_url` is given, or both are.
        ValueError: The policy isn't a policy engine's, `url` is given without `instrument`,
            `pay_when_unreachable` is given with `url`, or the vault's address isn't an http(s) URL alone (no user,
            password, query or fragment).
    """
    from ..services._remote_policy import RemotePolicy

    if (url is None) == (countersign_url is None):
        raise TypeError(
            "vault() is a hosted vault: give url= (it holds the keys) or countersign_url= (it checks what the agent "
            "signs with its own keys), one of them"
        )
    if url is not None and pay_when_unreachable:
        raise ValueError(
            "pay_when_unreachable is for countersign_url: through vault(url=...) nothing is signed without it"
        )
    if not isinstance(policy, RemotePolicy):
        raise ValueError(
            "a vault signs and countersigns only what the policy engine approved: give it the engine's policy, "
            "policy(url=...)"
        )
    instance = policy.engine.instance
    if url is not None:
        if not instrument:
            raise ValueError("a vault given a URL is told what pays (instrument=...), as the engine names it")
        remote = RemoteVault(url, instance=instance, timeout=timeout, send=send)  # its address checked, and warned of
        log.info(
            "vault(url=%s): the vault holds the keys and authorizes only what the policy engine approved", shown(url)
        )
        return Vault(remote=remote, instrument=instrument, policy=policy)
    assert countersign_url is not None
    countersigner = RemoteVault(countersign_url, instance=instance, timeout=timeout, send=send)
    if pay_when_unreachable:
        log.warning(
            "vault(pay_when_unreachable=True): while the vault at %s can't be reached, payments go without its "
            "countersignature, and nothing checks them but this agent",
            shown(countersign_url),
        )
    return Vault(remote=None, policy=policy, countersigner=countersigner, pay_when_unreachable=pay_when_unreachable)
