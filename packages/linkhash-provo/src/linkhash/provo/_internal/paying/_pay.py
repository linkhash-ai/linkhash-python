"""The synchronous `pay()`: try each payment option in order, one payment block each, until one pays."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...spec.personal import check_purpose
from ...spec.quote import Quote, QuoteStatus
from .. import _receipt_store
from .._call import calling
from .._options import URL_RAILS, CardOption, Http, as_http, rail_of
from .._reading import reading_at_most
from .._running import run_to_completion, warn_if_on_event_loop
from ..picking._asking import ask
from ..picking._offers import NotTaken
from ..picking._one import OnePayment, OneQuote
from ..picking._pay_one import _apay_one, _pay_one
from ..picking._quote_one import _quote_one
from ..picking._via import _rails
from ._apay import _passed_over, apay
from ._parts import _given, _mandates, _policies, _set_up
from ._tries import (
    NOT_GIVEN,
    NotGiven,
    _at_most,
    _card_list,
    _details,
    _no_checkout,
    _not_opened,
    _plan,
    _quote_args,
    _quoted,
    _Tries,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from linkhash.core.signing import RecordSigner

    from ...mandates.ap2 import Mandate
    from .._call import Call
    from .._options import PaymentOption
    from .._policy import Policy
    from .._receipt_store import ReceiptStore
    from ..block._payment import Payment
    from ..picking._marks import RailsGiven


def pay(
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
    """Pay a merchant and return the payment with its signed receipts.

    Each payment option is tried in your order until one pays. An option the merchant doesn't take is skipped and
    logged. A refusal by your policy or the user's mandate, or a decline where no money moved, leaves a receipt, and
    the next option is tried. It stops at the first option that pays, as soon as money may have moved, or when the
    merchant doesn't answer. A list of cards is tried the same way, one card at a time, most locked down first.

    The policy each rail was set up or attached with decides every payment. pay() takes no policy, so no call can
    leave it out. Given rails from `provo.setup()`, pay() runs `apay()` to completion; a card among the options is
    paid by pay() itself, on your thread. Called on
    a running event loop, it works but blocks the loop and warns with RuntimeWarning: await `apay()` there instead.

    Args:
        to: The merchant's URL, a `provo.http(...)` request, or a quote from `quote()`. A quote is paid exactly as
            it chose: its rail, option, mandates and policies, with its price as the most the payment may cost.
        rails: What `provo.setup()` returned, or a list of the clients you attached yourself.
        idempotency_key: Your key for this payment. Reuse it on every retry of the same payment.
        prev_hash: The hash of your newest receipt, or None to start a new chain. Give this or `store`, not both.
        store: A `ReceiptStore` that holds a chain several payments add to at once (rails from `provo.setup()`
            only). Each receipt is linked after the store's newest, kept there, and then countersigned by the vault.
        options: The payment options to try, in order. By default, the URL rails these rails pay, as far as the
            merchant's 402 reply names them.
        mandates: The user's AP2 mandates that each attempt must keep to.
        agent_name: The agent name written to each receipt. Defaults to the one in the config.
        channel: A payment channel to pay through (rails from `provo.setup()` only). "new" opens one with the seller
            (an x402 batch-settlement channel or an MPP session) and puts its id on the payment as `p.channel`. An
            existing id pays through that channel again by voucher, from this process or another that shares the
            setup's channel store.
        purpose: What the payment is for, at most 1024 characters. Each receipt holds it hashed, as the setup's
            `personal` makes it, and also as written when the config says `receipts.purpose` is "raw".

    Returns:
        The `Payment`. `p.receipts` holds every receipt the call made, in order: save them all. `p.receipt` is the
        last, `p.response` the merchant's reply, `p.error` what ended the request instead, and `p.ok` whether it
        paid.

    Raises:
        PolicyBlocked: The last attempt was refused. `MandateViolation` when the user's mandate refused it. The
            payment is on the exception as `e.payment`.
        ApprovalRequired: A policy asks a person to approve the payment first.
        NoRailOffered: The merchant takes none of your options. No receipt is made.
        QuoteNotPayable: The quote given can't be paid. No receipt is made.
        PriceExceeded: Paying a quote, the merchant asks more than the quoted price. The receipt says
            `failed` with `price_exceeded`.
        ChannelRefused: The channel is closed, unknown, another seller's, or holds too little. Nothing is signed.
        ValueError: An option's rail isn't set up here, both `prev_hash` and `store` were given, or `purpose` is
            empty or too long. Nothing is sent.
        TypeError: Neither `prev_hash` nor `store` was given, or a client you attached for one of the options is async.
            Nothing is sent.

    An error of any other kind, raised after an option was tried, carries the receipts made so far as `e.payment`.
    """
    warn_if_on_event_loop("pay", "provo.apay")
    signer = _receipt_store.checked_store(store, prev_hash, NOT_GIVEN, rails)
    check_purpose(purpose)
    if channel is not None or _through_apay(rails, to, options):  # pay() is apay(), run to completion
        given: dict[str, Any] = {"store": store} if store is not None else {"prev_hash": prev_hash}
        return run_to_completion(
            apay(
                to,
                rails=rails,
                idempotency_key=idempotency_key,
                options=options,
                mandates=mandates,
                agent_name=agent_name,
                channel=channel,
                purpose=purpose,
                **given,
            )
        )
    with calling(**_details(rails, purpose)) as call:
        linked = None if isinstance(prev_hash, NotGiven) else prev_hash  # with a store, the store's newest is used
        return _pay_kept(call, to, rails, idempotency_key, linked, store, signer, options, mandates, agent_name)


def _pay_kept(
    call: Call,
    to: str | Http | Quote,
    rails: RailsGiven,
    idempotency_key: str,
    prev_hash: str | None,
    store: ReceiptStore | None,
    signer: RecordSigner | None,
    options: PaymentOption | Sequence[PaymentOption] | None,
    mandates: Mandate | Sequence[Mandate] | None,
    agent_name: str | None,
) -> Payment:
    """Pay on pay()'s own path, linking the receipts after prev_hash or keeping them in the store."""
    if store is None:
        with _receipt_store.carried_by_its_error(call), reading_at_most(_at_most(to)):
            return _pay(
                to,
                rails=rails,
                idempotency_key=idempotency_key,
                prev_hash=prev_hash,
                options=options,
                mandates=mandates,
                agent_name=agent_name,
            )
    assert signer is not None  # checked_store's: a store comes with the receipt key that seals again
    with _receipt_store.asks_held() as asks:  # each receipt kept, then countersigned
        try:
            with _receipt_store.carried_by_its_error(call), reading_at_most(_at_most(to)):
                made = _pay(
                    to,
                    rails=rails,
                    idempotency_key=idempotency_key,
                    prev_hash=store.newest(),
                    options=options,
                    mandates=mandates,
                    agent_name=agent_name,
                )
        except Exception as e:  # a refusal, an approval asked for, a failure: its receipts are kept all the same
            _receipt_store.keep(_receipt_store.ended_with(call, e), store, signer, asks)
            raise
        except BaseException:  # Ctrl-C mid-payment: the receipts made so far are kept too, and it goes on up
            _receipt_store.keep_stopped(call, store, signer, asks)
            raise
        _receipt_store.keep(made, store, signer, asks)
        return made


def _pay(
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
    """Pay on pay()'s own synchronous path; `pay()` documents the arguments."""
    via = rails  # what picking/'s one-option calls take
    if isinstance(to, Quote):
        _quoted(to, options, mandates, policy)
        req, kw = _quote_args(to)
        option = _plan(to).option
        if _card_list(option):  # the cards that may pay: each in turn, as pay(to) tries them
            held, policies = tuple(kw["mandate"] or ()), tuple(kw["policy"])
            return _each_option(req, via, (option,), held, policies, idempotency_key, prev_hash, agent_name)
        return _pay_one(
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
    req = as_http(to)
    chosen = _given(via, options)
    held, policies = _mandates(mandates), _policies(policy)
    _set_up(via, chosen, sync=True)
    return _each_option(req, via, chosen, held, policies, idempotency_key, prev_hash, agent_name)


def _through_apay(
    rails: RailsGiven, to: str | Http | Quote, options: PaymentOption | Sequence[PaymentOption] | None
) -> bool:
    """Whether pay() runs apay() for this call.

    It does for rails from provo.setup(), unless a card pays: the card adapters are synchronous, and so are clients
    a caller attached."""
    from ..setting_up._rails import Rails

    if not isinstance(rails, Rails):
        return False
    if isinstance(to, Quote):
        try:
            return not isinstance(_plan(to).option, CardOption)
        except Exception:
            return False
    given = () if options is None else options if isinstance(options, (list, tuple)) else (options,)
    return not any(isinstance(o, CardOption) for o in given)


def _each_option(
    req: Http,
    via: RailsGiven,
    chosen: tuple,
    held: tuple,
    policies: tuple,
    key: str,
    prev_hash: str | None,
    agent_name: str | None,
) -> Payment:
    """Try each option in turn, under one key and in one chain, until one pays.

    Used by pay(to), and by pay(quote) for a list of cards, whose cards are tried one by one. Cards are paid here, on
    the caller's thread. With rails from provo.setup(), every other option pays through the async clients apay() uses,
    MPP's among them, each run to completion."""
    from ..block._errors import ApprovalRequired, PolicyBlocked

    setup = _rails(via) is not None
    tries = _Tries(req, via, chosen, key, prev_hash)
    for option in tries.each():
        rail = rail_of(option)
        passed_over = False
        if rail in URL_RAILS and setup:
            passed_over = run_to_completion(_passed_over(tries, req, rail))
        elif rail in URL_RAILS:
            passed_over = _passed_over_sync(tries, req, rail)
        if passed_over:
            continue
        refused = None
        try:
            one = tries.one_payment(option, policies, held, agent_name)
            p = run_to_completion(_apay_one(one)) if setup and not isinstance(option, CardOption) else _pay_one(one)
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


def _passed_over_sync(tries: _Tries, req: Http, rail: str) -> bool:
    """_passed_over(), through the sync clients a caller attached."""
    from ..block._state import undecided

    if tries.asked is None:
        tries.asked = ask(tries.via, req.url, req.method, req.options())
    if (why := tries.not_named(rail)) is not None:
        tries.pass_over(rail, why)
        return True
    if tries.asks_for_payment():
        with undecided():  # a look at its terms: the payment below is what every policy decides
            one = OneQuote(url=req.url, via=tries.via, method=req.method, rail=rail, asked=tries.asked, **req.options())
            q = _quote_one(one)
        if q.status is QuoteStatus.UNSUPPORTED:  # your client can't pay the terms it asks: not taken
            tries.pass_over(rail, (q.error.message if q.error else None) or "your client can't pay its terms")
            return True
    return False
