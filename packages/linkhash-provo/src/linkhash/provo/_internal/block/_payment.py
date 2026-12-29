"""`payment()`: the block one payment is made in, its receipt kept and logged when it ends; and a quote's verdict."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from linkhash.core.chain import check_prev_hash
from linkhash.core.times import now_rfc3339

from ...spec import _principal as principals
from ...spec import personal as personals
from ...spec.receipt import Receipt
from ...spec.verdicts import combine
from .._call import current as current_call
from .._reply import Reply, reply_of
from ._block_state import BlockState
from ._errors import NOT_PAID, ApprovalRequired, PaymentNotSettled, PolicyBlocked
from ._mandate import MAX_MANDATE_REF, _mandates
from ._recording import recorded
from ._refusing import refusal
from ._state import _state, _undecided, block_policies

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ...spec.personal import Personal


log = logging.getLogger("linkhash.provo")


@dataclass(kw_only=True)
class Payment:
    """What a payment block produced: its receipts, and the reply or error that ended the request.

    On most rails a payment makes one receipt. A request that also moves money into a payment channel, such as an
    MPP session's deposit, makes two: the deposit's, then the request's. Save them all, in order.

    Attributes:
        receipt: The last receipt, or None when no payment was asked for.
        receipts: Every receipt the payment made, oldest first, each linked after the one before.
        mandate: This payment's AP2 presentation, the open mandate and then the closed one, under a `mandate()` block.
        rail: The rail it paid through.
        error: The error that ended the request instead of a reply, such as a lost reply or a refusal.
        checkout: The checkout that the business's complete call returned, for a checkout payment.
        channel: The id of the payment channel it paid through. Pass it as `channel=` to pay through it again.
    """

    receipt: Receipt | None = None
    receipts: list[Receipt] = field(default_factory=list)
    mandate: str | None = None
    rail: str | None = None
    error: BaseException | None = None
    checkout: dict | None = None
    channel: str | None = None
    _reply: Reply = field(default_factory=Reply, init=False, repr=False, compare=False)
    _reply_set: bool = field(default=False, init=False, repr=False, compare=False)  # set by provo.pay, or by you

    @property
    def response(self) -> Reply:
        """The reply, read the same way on every rail.

        It has `status_code`, `headers`, `text`, `json()`, and `raw`, the client's own object: a requests or httpx
        Response, an MCP tool's result, or your card step's answer. `raw` is None when no reply came. In your own
        block, the rail fills it in from the paid reply it saw; set it yourself for a card."""
        return self._reply

    @response.setter
    def response(self, value: object) -> None:
        """Set the reply from any client's answer, read as a `provo.Reply`."""
        self._reply, self._reply_set = reply_of(value), True

    def __repr__(self) -> str:
        return (
            f"Payment(receipt={self.receipt!r}, receipts={self.receipts!r}, rail={self.rail!r}, "
            f"response={self._reply!r}, error={self.error!r})"
        )

    @property
    def ok(self) -> bool:
        """Whether the payment didn't fail.

        True when no error ended it and its receipt, if any, says it settled or is pending as asked, such as a
        channel's voucher or a card kept open. This is what `raise_for_status()` lets through."""
        return self.error is None and (self.receipt is None or self.receipt.status not in NOT_PAID)

    def raise_for_status(self) -> Payment:
        """Return the payment if it is `ok`, else raise.

        Returns:
            The payment itself, so `p = provo.pay(...).raise_for_status()` works.

        Raises:
            PaymentNotSettled: The receipt says the payment didn't settle, or can't tell yet.
            Exception: With no receipt, the error that ended the request, as it is.
        """
        receipt, error = self.receipt, self.error
        if receipt is None:  # nothing recorded: ok, unless an error ended it, which raises as it is
            if error is not None:
                raise error
            return self
        if self.ok:
            return self
        out = receipt.outcome
        code = (out.get("error") or {}).get("code")
        said = (out.get("error") or {}).get("message")
        why = f"{out['status']}" + (f" ({code}{': ' + said if said else ''})" if code else "")
        raise PaymentNotSettled(f"receipt {receipt.receipt_id}: {why}", payment=self) from error


def _log_receipt(receipt: Receipt) -> None:
    """Log one INFO line per receipt on the "linkhash.provo" logger: the first thing to look at when a payment
    goes wrong."""
    if not log.isEnabledFor(logging.INFO):
        return
    d = receipt.to_dict()
    out, detail = d["outcome"], d.get("railDetail") or {}
    money = d.get("amountSettled") or (d.get("intent") or {}).get("maxMoney") or {}
    error = out.get("error") or {}
    log.info(
        "receipt %s · %s · %s%s · %s %s · %s",
        d["receiptId"],
        detail.get("rail") or (d.get("attempt") or {}).get("rail"),
        out["status"],
        f" ({error['code']}: {error.get('message') or ''})" if error else "",
        money.get("amount", "?"),
        money.get("currency", ""),
        d.get("idempotencyKey"),
    )


def _record_all(state: BlockState, receipts: list[Receipt]) -> None:
    """Have each policy and the mandate that decided the block release its hold and count what was charged.

    Every one releases, even when an earlier one can't count a receipt (a mandate raises rather than undercount): a
    hold left behind would shrink its budget for good and refuse that idempotency key again. The first error is
    raised once all have released."""
    from ...mandates.ap2._mandate import count_mandate_block
    from .._policy import count_block

    counts = [(count_mandate_block, state.mandate)] if state.mandate is not None else []
    failed = None
    for count, level in [*counts, *((count_block, p) for p in block_policies(state))]:
        try:
            count(level, state, receipts)
        except Exception as e:  # raised below, once every level has released
            failed = failed or e
    if failed is not None:
        raise failed


def _check_given(
    agent_name: object, idempotency_key: object, prev_hash: str | None, mandate_ref: object, mandates: object
) -> None:
    """Check payment()'s arguments before anything begins, raising ValueError that says which is wrong."""
    if not isinstance(agent_name, str) or not agent_name.strip():
        raise ValueError("agent_name must be a non-empty string")
    if not isinstance(idempotency_key, str) or not idempotency_key:
        raise ValueError("idempotency_key must be a non-empty string")
    check_prev_hash(prev_hash)
    if mandate_ref is not None and (not isinstance(mandate_ref, str) or not 0 < len(mandate_ref) <= MAX_MANDATE_REF):
        raise ValueError(f"mandate_ref must be a non-empty string of at most {MAX_MANDATE_REF} characters")
    if mandates and mandate_ref is not None:
        raise ValueError("inside a mandate() block, the mandate names itself: drop mandate_ref")


@contextmanager
def payment(
    *,
    agent_name: str,
    idempotency_key: str,
    prev_hash: str | None,
    mandate_ref: str | None = None,
    payee: dict | None = None,
    instrument: dict | None = None,
    purpose: str | None = None,
    principal: str | None = None,
    personal: Personal | None = None,
) -> Iterator[Payment]:
    """Open a block for one payment through an attached client, on any rail.

    The block's receipt is set on the yielded `Payment` when the block ends, whether it returned or raised. Each
    policy the client was attached with decides the payment, in order, before anything is signed. Inside
    `mandate()` blocks, a UCP checkout under UCP's AP2 extension is then decided by the mandate for its currency.
    A mandate never decides alone: through a client attached with no policy, it refuses the payment.

    Args:
        agent_name: The agent's name, written to the receipt's `agent.name`. It may carry a version, such as
            "name/1.4.0".
        idempotency_key: Your key for this payment. Reuse it on every retry of the same payment.
        prev_hash: The hash of your newest receipt, or None for the first receipt of a chain.
        mandate_ref: Outside a `mandate()` block, a reference to the authority the user gave, such as an AP2
            mandate's id, written to `intent.mandateRef` unchecked. At most 256 characters.
        payee: Who is paid, as `{"id", "name", "website"}`. Defaults to what the rail says.
        instrument: What pays, as `{"id", "type"}`. Defaults to what the rail says.
        purpose: What the payment is for. The receipt carries it hashed, as `personal` makes it. Inside `pay()` or
            `apay()`, the call's purpose unless given.
        principal: Who the agent acts for: an opaque id such as "org:acme", never a name or an email. Inside
            `pay()` or `apay()`, the call's unless given.
        personal: What makes the purpose and the user's AP2 mandate receipt content. Defaults to the call's, else
            `PlainPersonal`. `provo.SaltedPersonal()` keeps the mandate beside the receipt.

    Yields:
        The `Payment`, filled in when the block ends.

    Raises:
        ValueError: An argument is empty or malformed, or `mandate_ref` is given inside a `mandate()` block.
        PolicyBlocked: A policy refused the payment. `MandateViolation` when the mandate did.
        ApprovalRequired: A policy asks for a person's approval first.
        OnePaymentPerBlock: A second payment was attempted in the block.
    """
    from .._ceiling import current as ceiling
    from .._policy import levels

    mandates = _mandates.get()
    _check_given(agent_name, idempotency_key, prev_hash, mandate_ref, mandates)
    call = current_call()
    purpose = personals.check_purpose(purpose if purpose is not None or call is None else call.purpose)
    principal = principals.check(principal if principal is not None or call is None else call.principal)
    if personal is not None:
        personal = personals.check_personal(personal)
    elif call is not None:
        personal = call.personal
    p = Payment()
    state = BlockState(
        agent=agent_name,
        key=idempotency_key,
        prev_hash=prev_hash,
        mandate_ref=mandate_ref,
        mandates=mandates,
        policies=levels(),
        ceiling=ceiling(),  # this payment's own (pay(q): the quoted price), checked before the policies
        payee=payee,
        instrument=instrument,
        created_at=now_rfc3339(),
        purpose=purpose,
        personal=personal,  # None: the library's default, PlainPersonal
        principal=principal,
        call=call,  # the pay() call this block is an attempt of, which numbers it
    )
    token = _state.set(state)
    error = None
    try:
        yield p
    except BaseException as e:  # a canceled task or Ctrl-C too: the receipt names what stopped it
        error = e
        raise
    finally:
        _state.reset(token)
        owner = state.owner
        try:
            if owner is not None:
                try:
                    # what ended the request: raised out of the block, or kept on the payment by pay() and apay()
                    ended = error if error is not None else p.error
                    p.receipts = recorded(owner, state, ended)
                    p.receipt = p.receipts[-1] if p.receipts else None
                    for r in p.receipts:
                        _log_receipt(r)
                except Exception:
                    log.exception(
                        "couldn't record the payment (its details follow): %s",
                        {
                            "agent": state.agent,
                            "key": state.key,
                            "prev_hash": state.prev_hash,
                            "created_at": state.created_at,
                            "url": state.url,
                        },
                    )
                    if error is None:
                        raise
        finally:
            p.mandate = state.mandate_token
            if call is not None and p.receipts:  # pay() and apay() reach them here when the call is stopped
                call.made.append(p)
            _record_all(state, p.receipts)
            if not p._reply_set and isinstance(reply := state.reply, Reply):
                p._reply = reply  # the paid reply, as its rail saw it: in your own block, you needn't set it
        if isinstance(error, (PolicyBlocked, ApprovalRequired)):
            error.payment = p
        elif error is not None and (state.denied or state.asked):
            stopped = refusal(state)  # the rail's own error for it, named
            stopped.payment = p
            raise stopped from error


@contextmanager
def quoting(*, payee: dict | None = None, instrument: dict | None = None, asker: object = None) -> Iterator[BlockState]:
    """Yield the state a quote runs in, ending with no receipt.

    Like a payment block's, but marked as a quote, so each rail stops before signing, and the mandate and policies
    check without holding anything."""
    from ...spec._ids import new_decision_id
    from .._policy import levels

    state = BlockState(
        quote=True,
        agent="quote",
        key="quote-" + new_decision_id(),
        mandates=_mandates.get(),
        policies=levels(),
        undecided=_undecided.get(),
        asker=asker,  # the attachment the quote is asked through: its policies check it
        payee=payee,
        instrument=instrument,
        created_at=now_rfc3339(),
    )
    token = _state.set(state)
    try:
        yield state
    finally:
        _state.reset(token)


def quote_verdict(state: BlockState) -> dict | None:
    """A quote's verdict: every decision made, the rail's own controls' included; None when nothing decided."""
    return combine(state.decisions)
