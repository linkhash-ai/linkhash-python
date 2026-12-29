"""The record one payment block, or a quote, holds while it runs, which its receipt is written from when it ends.

It holds what the call gave, what decided the payment, and what the rail did. Every rail reads and fills in the same
record; a checkout rail's own steps go in its own part."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from ...mandates.ap2 import Mandate
    from ...spec.personal import Personal
    from ...spec.receipt import Receipt
    from .._call import Call
    from .._policy import Policy
    from .._reply import Reply
    from ..vault._checks import VaultChecks


class SettledCountersign(NamedTuple):
    """How to ask a vault for its settled countersignature on a receipt: in this thread, or awaited on an event loop.

    Each takes the receipt and returns it with the countersignature added, or None."""

    ask: Callable[[dict], dict | None]
    aask: Callable[[dict], Awaitable[dict | None]]


class BlockOwner(Protocol):
    """The rail that paid in a block: it writes the block's receipts when the block ends."""

    def finish_block(self, state: BlockState, error: BaseException | None) -> Receipt | list[Receipt] | None: ...

    # A rail whose seller answers after it is paid also has `forgets`: functions of the state, tried in order when the
    # answer can't be read, each dropping more of what the seller said.


@dataclass(slots=True, kw_only=True)
class UcpCheckout:
    """A UCP checkout's steps in the block: the call being made, the business's answers, and what the checkout
    carries (its instrument, the business's signed authorization, the AP2 checkout mandate)."""

    call: str | None = None  # the checkout call being made: create, update, complete, cancel, tokenize
    session_id: str | None = None
    session_url: str | None = None
    session: dict | None = None  # the checkout as the business last returned it
    sessions: dict[str, dict] | None = None  # {checkout id: its latest}, each checkout seen in the block
    idempotency_key: str | None = None
    signature: dict | None = None  # the request's signature headers, when it carries them
    request: Any = None  # the request as sent (httpx's): an error raised for it can say it never left
    reply: dict | None = None  # {"status", "body"}: the business's answer to the call
    mcp_code: int | None = None  # an MCP tool's error code, when the call went over MCP
    refused: str | None = None  # why Provo refused the business's answer (its authorization, say)
    business: str | None = None  # whom it pays: the business's URL
    transport: str | None = None  # rest or mcp: the checkout's own
    instrument: dict | None = None  # the selected instrument's handler and types, never its credential
    token: dict | None = None  # the credential's token, as the receipt names it (never the token itself)
    authorization: dict | None = None  # the business's signed authorization of the checkout being paid
    auths: dict[str, dict | None] | None = None  # {checkout id: its authorization}
    keys: dict | None = None  # the business's signing keys, as read for this block
    checkout_mandate: str | None = None  # the hash of the AP2 checkout mandate complete carried


@dataclass(slots=True, kw_only=True)
class AcpCheckout:
    """An ACP checkout's steps in the block: the call being made, the merchant's answers, and a delegated allowance."""

    call: str | None = None  # create, update, complete, cancel
    session_id: str | None = None
    session_url: str | None = None
    session: dict | None = None  # the checkout session as the merchant last returned it
    sessions: dict[str, dict] | None = None  # {session id: its latest}
    idempotency_key: str | None = None
    request: Any = None  # the request as sent (httpx's): an error raised for it can say it never left
    reply: dict | None = None  # {"status", "body"}: the merchant's answer to the call
    allowance: dict | None = None  # the delegated allowance a token was asked for, as the receipt records it


@dataclass(slots=True, kw_only=True)
class BlockState:
    """One block's record. Set when it opens: what the call gave (agent, key, prev_hash, ...). Then filled in by the
    deciding (decisions, decided, denied, ...) and by the rail that pays (owner, sent, reply, its own steps)."""

    # ---- what the block was opened with ----
    agent: str
    key: str  # the payment's idempotency key
    created_at: str
    prev_hash: str | None = None
    quote: bool = False  # a quote: each rail stops before signing, and nothing is held
    undecided: bool = False  # the library's own look at a merchant's terms: no policy decides it
    asker: object = None  # a quote's: the attachment it is asked through
    mandate_ref: str | None = None
    mandates: tuple[Mandate, ...] = ()  # the AP2 mandates open around the block
    policies: tuple[Policy, ...] = ()  # the call's own policies (beside()), deciding before the rails'
    ceiling: dict | None = None  # the most it may cost (pay(q): the quoted price)
    payee: dict | None = None
    instrument: dict | None = None
    purpose: str | None = None
    personal: Personal | None = None  # None: the library's default, PlainPersonal
    principal: str | None = None
    call: Call | None = None  # the pay() call this block is an attempt of, which numbers it

    # ---- who decides it, and what they decided ----
    owner: BlockOwner | None = None  # the rail that pays in it: the first attached client that asks
    paying: object = None  # the client paying now: a second asking at once is turned away
    parts: list[object] = field(default_factory=list)  # every attachment that took part, in the order they came
    parts_policies: tuple[Policy, ...] | None = None  # the first part's policies, to warn when another's differ
    decided_by: tuple[Policy, ...] | None = None  # the policies that decide it, once known
    heard: list[Policy] = field(default_factory=list)  # the policies that have decided it
    held_by: list[Policy] | None = None  # the policies holding its amount until the block ends
    decisions: list[dict] | None = None  # every decision, in the order made
    policy_at: str | None = None  # when the first decision was made
    authorized: dict | None = None  # the amount first decided on
    decided: dict | None = None  # {"intent", "offer"}: what the decisions were made on, as the receipt carries them
    offer_decimals: int | None = None  # the decimals of the offer's token, when its rail knows them
    offer_asset: str | None = None  # the offer's token contract, when its rail knows it
    denied: str | None = None  # why a policy (or the ceiling) refused it
    denied_id: str | None = None
    denied_by: str | None = None
    unavailable: bool = False  # nothing decided: a decider couldn't answer
    asked: str | None = None  # a person's approval is needed: why
    asked_id: str | None = None
    controls_denied: str | None = None  # the decision the x402 SDK's spend controls refused under
    refused: str | None = None  # the SDK, or a hook of yours, refused before signing
    refused_by: str | None = None
    aborted: str | None = None  # Provo stopped it before anything was sent: why
    refusal_reason: str | None = None
    mandate: Mandate | None = None  # the mandate that decides it, once one does
    mandate_token: str | None = None  # the AP2 mandate as presented
    mandate_for: str | None = None  # the payment mandate's audience (the credential provider)
    mandate_minor: int | None = None  # what the mandate holds, in minor units, until released
    mandate_reserved: int | None = None  # what the mandate authorized
    mandate_field: str | None = None  # the receipt's intent.mandate, once made
    mandate_field_made: bool = False
    purpose_fields: dict | None = None  # the intent's purpose fields, once made
    unreadable: str | None = None  # the seller's answer can't be read, so the receipt says this instead
    beside: dict | None = None  # what the receipt keeps beside it, by name
    attempt_no: int | None = None  # its attempt number in its pay() call
    decide_deposit: Callable[[int], str | None] | None = None  # the policies on a channel's deposit
    deposit_decided: bool = False
    deposit_channel: str | None = None  # the channel a deposit made in the block opens, lower case
    countersign: SettledCountersign | None = None  # a vault's settled countersignature, once settled
    tempo_vault: VaultChecks | None = None  # the vault that checks what is signed in the block

    # ---- what the rail did ----
    url: str | None = None  # what the caller requested
    resource_url: str | None = None
    payee_name: str | None = None
    first_option: Any = None  # x402: the seller's first payment option
    requirements: Any = None  # x402: the payment option it paid (the SDK's PaymentRequirements)
    challenge: Any = None  # MPP: the challenge it paid (pympp's)
    fresh_challenge: Any = None  # MPP: the seller's next challenge, after a refusal
    method_obj: Any = None  # MPP: the method that paid (pympp's)
    quoted: bool = False
    sent: bool = False  # something that pays went to the seller
    submitted_at: str | None = None
    paid: bool = False
    ended: bool = False  # the request's final answer came
    status_code: int | None = None
    response: Any = None  # x402: the seller's response (the client's own)
    reply: Reply | None = None  # the paid reply, as its rail saw it
    problem: dict | None = None  # MPP: the seller's problem details
    failure: Any = None  # MPP: the payment's error
    creation_error: str | None = None  # x402: the SDK's error making the payment
    settle: dict | None = None  # x402: the facilitator's settlement
    lookup: dict | None = None  # what resolve() reads the chain with
    receipt: dict | None = None  # MPP: the seller's payment receipt
    offered_at: datetime | None = None
    batch: dict | None = None  # x402's batch settlement: the channel's step
    session: dict | None = None  # an MPP session's steps in the block
    card: dict | None = None  # the card that paid
    card_request: dict | None = None
    card_error: Exception | None = None
    card_reused: str | None = None
    stripe_profile: str | None = None  # the Stripe profile a shared payment token is issued to
    transaction_id: str | None = None  # what an AP2 payment mandate binds to
    ucp: UcpCheckout = field(default_factory=UcpCheckout)
    acp: AcpCheckout = field(default_factory=AcpCheckout)
