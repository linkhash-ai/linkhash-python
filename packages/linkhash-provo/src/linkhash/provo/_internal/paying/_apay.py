"""The async `apay()`: `pay()` from asyncio, including payments through a channel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...spec.personal import check_purpose
from ...spec.quote import Quote, QuoteStatus
from .. import _receipt_store
from .._call import calling
from .._options import URL_RAILS, Http, as_http, rail_of
from .._reading import reading_at_most
from ..picking._asking import aask
from ..picking._offers import NotTaken
from ..picking._one import OnePayment, OneQuote
from ..picking._pay_one import _apay_one
from ..picking._quote_one import _aquote_one
from ..picking._steps import _session
from ..picking._via import _agent
from ._parts import _given, _mandates, _policies, _set_up, _url_clients
from ._tries import NOT_GIVEN, NotGiven, _at_most, _details, _no_checkout, _not_opened, _quote_args, _quoted, _Tries

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ...mandates.ap2 import Mandate
    from .._options import PaymentOption
    from .._policy import Policy
    from .._receipt_store import ReceiptStore
    from ..block._payment import Payment
    from ..picking._marks import RailsGiven


def _a_session(via: RailsGiven) -> bool:
    """Whether via is an MPP session, whose manager pays each request by voucher."""
    return any(_session(c) for c in (via if isinstance(via, (list, tuple)) else [via]))


async def apay(
    to: str | Http | Quote,
    *,
    rails: RailsGiven,
    idempotency_key: str,
    prev_hash: str | None | NotGiven = NOT_GIVEN,
    store: ReceiptStore | None = None,
    options: PaymentOption | Sequence[PaymentOption] | None = None,
    mandates: Mandate | Sequence[Mandate] | None = None,
    agent_name: str | None = None,
    channel: str | None = None,
    purpose: str | None = None,
) -> Payment:
    """Pay a merchant from asyncio and return the payment with its signed receipts.

    The async form of `pay()`, with the same options, receipts and errors. It uses async clients: the ones
    `provo.setup()` makes for the call, or async clients you attached yourself. It also pays UCP checkouts over
    their MCP binding, and each request of an MPP session from `rails.session()`. Cards are synchronous: pay them
    with `pay()`.

    Args:
        to: The merchant's URL, a `provo.http(...)` request, or a quote from `quote()` or `aquote()`.
        rails: What `provo.setup()` returned, an MPP session from `rails.session()`, or a list of async clients you
            attached yourself.
        idempotency_key: Your key for this payment. Reuse it on every retry of the same payment.
        prev_hash: The hash of your newest receipt, or None to start a new chain. Give this or `store`, not both.
        store: A `ReceiptStore` that holds a chain several payments add to at once (rails from `provo.setup()`
            only). Each receipt is linked after the store's newest, kept there, and then countersigned by the vault.
        options: The payment options to try, in order. By default, the URL rails these rails pay, as far as the
            merchant's 402 reply names them.
        mandates: The user's AP2 mandates that each attempt must keep to.
        agent_name: The agent name written to each receipt. Defaults to the one in the config.
        channel: A payment channel to pay through (rails from `provo.setup()` only): "new" to open one, or the id
            of an open channel (`p.channel` from an earlier payment). Give a URL, with no quote or options.
        purpose: What the payment is for, at most 1024 characters. Each receipt holds it hashed.

    Returns:
        The `Payment`. `p.receipts` holds every receipt the call made, in order: save them all.

    Raises:
        PolicyBlocked: The last attempt was refused. The payment is on the exception as `e.payment`.
        ApprovalRequired: A policy asks a person to approve the payment first.
        NoRailOffered: The merchant takes none of your options. No receipt is made.
        QuoteNotPayable: The quote given can't be paid. No receipt is made.
        PriceExceeded: Paying a quote, the merchant asks more than the quoted price. The receipt says
            `failed` with `price_exceeded`.
        ChannelRefused: The channel is closed, unknown, another seller's, or holds too little. Nothing is signed.
        ValueError: An option's rail isn't set up here, both `prev_hash` and `store` were given, the channel id is
            malformed, or `purpose` is empty or too long.
        TypeError: Neither `prev_hash` nor `store` was given, or `channel` was given with rails not from
            `provo.setup()`, a quote, or options.
    """
    signer = _receipt_store.checked_store(store, prev_hash, NOT_GIVEN, rails)
    check_purpose(purpose)
    prepare, receipt_key = getattr(getattr(rails, "personal", None), "aprepare", None), getattr(rails, "signer", None)
    if purpose is not None and prepare is not None and receipt_key is not None:  # a salt made with the key, awaited
        await prepare(receipt_key, idempotency_key)
    with (
        calling(**_details(rails, purpose)) as call,
        _receipt_store.asks_held() as asks,
        _receipt_store.signed_later() as unsigned,
    ):
        # Each receipt is signed once its block has ended, then kept in the store if there is one, then
        # countersigned. The receipt key, the store and the vault are each awaited.
        try:
            given = None if isinstance(prev_hash, NotGiven) else prev_hash  # with a store, the store's newest
            newest = given if store is None else await _receipt_store.anewest(store)
            with _receipt_store.carried_by_its_error(call):
                made = await _apay_linked(
                    to, rails, idempotency_key, newest, options, mandates, None, agent_name, channel
                )
        except Exception as e:  # a refusal, an approval asked for, a failure: its receipts are kept all the same
            await _receipt_store.afinished(_receipt_store.ended_with(call, e), store, signer, asks, unsigned)
            raise
        except BaseException:  # canceled (a timeout) or Ctrl-C: nothing raised carries the payment, so the
            # receipts made so far are finished the same way before it propagates
            await _receipt_store.afinished_stopped(call, store, signer, asks, unsigned)
            raise
        await _receipt_store.afinished(made, store, signer, asks, unsigned)
        return made


async def _apay_linked(
    to: str | Http | Quote,
    rails: RailsGiven,
    idempotency_key: str,
    prev_hash: str | None,
    options: PaymentOption | Sequence[PaymentOption] | None,
    mandates: Mandate | Sequence[Mandate] | None,
    policy: Policy | Sequence[Policy] | None,
    agent_name: str | None,
    channel: str | None,
) -> Payment:
    """Pay as apay() does, linking the receipts after prev_hash."""
    if channel is not None:
        return await _through_channel(
            to,
            rails,
            channel,
            options,
            idempotency_key=idempotency_key,
            prev_hash=prev_hash,
            mandates=mandates,
            policy=policy,
            agent_name=agent_name,
        )
    with reading_at_most(_at_most(to)):
        return await _apay(
            to,
            rails=rails,
            idempotency_key=idempotency_key,
            prev_hash=prev_hash,
            options=options,
            mandates=mandates,
            policy=policy,
            agent_name=agent_name,
        )


async def _apay(
    to: str | Http | Quote,
    *,
    rails: RailsGiven,
    idempotency_key: str,
    prev_hash: str | None,
    options: PaymentOption | Sequence[PaymentOption] | None = None,
    mandates: Mandate | Sequence[Mandate] | None = None,
    policy: Policy | Sequence[Policy] | None = None,
    agent_name: str | None = None,
) -> Payment:
    """Try each option in turn until one pays; `apay()` documents the arguments."""
    via = rails  # what picking/'s one-option calls take
    if _a_session(via) or isinstance(to, Quote):
        return await _apay_as_given(to, via, idempotency_key, prev_hash, options, mandates, policy, agent_name)
    from ..block._errors import ApprovalRequired, PolicyBlocked

    req = as_http(to)
    chosen = _given(via, options)
    held, policies = _mandates(mandates), _policies(policy)
    _set_up(via, chosen, sync=False)
    agent_name = _agent(via, agent_name)
    async with _url_clients(via, chosen) as url_via:
        tries = _Tries(req, via, chosen, idempotency_key, prev_hash, url_via)
        for option in chosen:
            rail = rail_of(option)
            if rail in URL_RAILS and await _passed_over(tries, req, rail):
                continue
            refused = None
            try:
                p = await _apay_one(tries.one_payment(option, policies, held, agent_name))
            except PolicyBlocked as e:
                refusal_payment = getattr(e, "payment", None)
                if refusal_payment is None:
                    raise
                p, refused = refusal_payment, e
            except NotTaken as e:
                tries.pass_over(rail, str(e))
                continue
            except ApprovalRequired as e:
                if e.payment is not None:  # its block: with every receipt the call made before it
                    tries.with_earlier(e.payment)
                raise
            if p.receipt is None:
                if _not_opened(p):
                    tries.pass_over(rail, _no_checkout(p.checkout, rail))
                    continue
                return tries.with_earlier(p)
            if not tries.made_one(p, refused):
                break
        return tries.result()


async def _apay_as_given(
    to: str | Http | Quote,
    via: RailsGiven,
    idempotency_key: str,
    prev_hash: str | None,
    options: PaymentOption | Sequence[PaymentOption] | None,
    mandates: Mandate | Sequence[Mandate] | None,
    policy: Policy | Sequence[Policy] | None,
    agent_name: str | None,
) -> Payment:
    """Make a payment with nothing to choose: an MPP session's by voucher, or a quote's on its quoted terms."""
    if not isinstance(to, Quote):  # a channel pays by voucher: nothing to quote or choose
        req = as_http(to)
        return await _apay_one(
            OnePayment(
                url=req.url,
                via=via,
                idempotency_key=idempotency_key,
                prev_hash=prev_hash,
                agent_name=agent_name,
                method=req.method,
                policy=list(_policies(policy)),
                mandate=list(_mandates(mandates)) or None,
                **req.options(),
            )
        )
    _quoted(to, options, mandates, policy)
    req, kw = _quote_args(to)
    return await _apay_one(
        OnePayment(
            url=req.url,
            via=via,
            idempotency_key=idempotency_key,
            prev_hash=prev_hash,
            agent_name=agent_name,
            method=req.method,
            **kw,
            **req.options(),
        )
    )


async def _passed_over(tries: _Tries, req: Http, rail: str) -> bool:
    """Pass over a URL rail the seller doesn't name, or whose terms your client can't pay, and return True.

    Asks the seller first, once for all the rails."""
    from ..block._state import undecided

    if tries.asked is None:
        tries.asked = await aask(tries.url_via, req.url, req.method, req.options())
    if (why := tries.not_named(rail)) is not None:
        tries.pass_over(rail, why)
        return True
    if tries.asks_for_payment():
        with undecided():  # a look at its terms: the payment below is what every policy decides
            one = OneQuote(
                url=req.url, via=tries.url_via, method=req.method, rail=rail, asked=tries.asked, **req.options()
            )
            q = await _aquote_one(one)
        if q.status is QuoteStatus.UNSUPPORTED:  # your client can't pay the terms it asks: not taken
            why = (q.error.message if q.error else None) or "your client can't pay its terms"
            tries.pass_over(rail, why)
            return True
    return False


async def _through_channel(
    to: str | Http | Quote,
    rails: RailsGiven,
    channel: str,
    options: PaymentOption | Sequence[PaymentOption] | None,
    *,
    idempotency_key: str,
    prev_hash: str | None,
    mandates: Mandate | Sequence[Mandate] | None,
    policy: Policy | Sequence[Policy] | None,
    agent_name: str | None,
) -> Payment:
    """Pay through the channel named by apay(..., channel=...)."""
    from .. import _channel_pay
    from .._channels import NEW
    from ..setting_up._rails import Rails

    if not isinstance(rails, Rails):
        raise TypeError("channel=: pay through a channel with rails from provo.setup(), which keeps its channels")
    if isinstance(to, Quote) or options is not None:
        raise TypeError("channel=: a channel pays the seller's terms by voucher: give the URL, no quote or options")
    if not isinstance(channel, str) or not channel or (channel != NEW and not channel.startswith("0x")):
        raise ValueError(f'channel: "{NEW}", or a channel\'s id (0x…) from a payment through it (p.channel)')
    req = as_http(to)
    with reading_at_most(_at_most(to)):
        return await _channel_pay.apay(
            rails,
            req,
            channel,
            idempotency_key=idempotency_key,
            prev_hash=prev_hash,
            policy=list(_policies(policy)),
            mandate=list(_mandates(mandates)) or None,
            agent_name=_agent(rails, agent_name),
        )
