"""Deciding a payment: your policies, then the user's mandates where the rail carries them, one attempt at a
time; a refusal recorded as the decision; and releasing what an approval held."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from linkhash.core.canonical import i_json
from linkhash.core.times import now_rfc3339

from ...spec.models import UNREADABLE_PRICE, holdable
from ...spec.receipt import offer_object
from ...spec.verdicts import decision as make_decision
from ._fields import _purpose_fields
from ._mandate import covering, uncovered
from ._state import block_policies

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Sequence

    from linkhash.core.signing import RecordSigner

    from ...mandates.ap2 import Mandate
    from .._policy import Policy
    from ._block_state import BlockState


# Why a payment is refused when mandates are open and no policy() is: the policy decides every payment, and the
# mandate comes in after it, where the rail carries one.
MANDATE_ALONE = (
    "a mandate never decides a payment alone: give a policy() too, which decides every payment (the user's mandate "
    "also decides a UCP checkout under UCP's AP2 extension, after the policy)"
)


def decide(state: BlockState, d: dict) -> None:
    """Record one decision on the block, in the order made, and when the first was made."""
    if state.decisions is None:
        state.decisions = []
    state.decisions.append(d)
    if state.policy_at is None:
        state.policy_at = now_rfc3339()


def local_decision(kind: str, reasons: Iterable[object] = (), decision_id: str | None = None) -> dict:
    """Make a local decision with no policy id: a rail's own controls', the user's mandate's, or the library's own
    refusal of what it can't decide."""
    return make_decision(kind, reasons, decision_id=decision_id)


def authorize(state: BlockState | None, amount: dict, **named: Any) -> str | None:
    """Decide the block's payment before the rail signs anything, and return why it's refused, or None.

    Each policy the rail was attached with decides, in order, and holds the amount if it allows. Then, only where
    the rail carries the user's AP2 mandate (`mandated=True`, a UCP checkout under UCP's AP2 extension), the mandate
    for its currency decides; with none for it, the payment is refused. A mandate never decides alone: with mandates
    open and no policy, the payment is refused. The block records every decision in order. Its receipt carries the
    intent and offer decided on, which each allowing policy's decision token hashes, except the intent's mandate,
    which is bound by its own signature.

    Each rail calls this where it first knows the most it can charge (`amount`, a receipt Money dict), with what
    its receipt will say it pays: `url` or `to`, and `offer`. `signer` is the agent's key, which signs the decision
    tokens. Deciding happens once per block: a second call returns the first answer."""
    from .._policy import policy_decides

    steps = _authorizing(state, amount, **named)
    try:
        level, asked = next(steps)
        while True:
            try:
                d = policy_decides(level, cast("BlockState", state), **asked)
            except BaseException as stopped:  # a level stopped mid-decision: the others give theirs back
                steps.throw(stopped)
                raise
            level, asked = steps.send(d)
    except StopIteration as done:
        return done.value


async def aauthorize(state: BlockState | None, amount: dict, **named: Any) -> str | None:
    """Decide as `authorize()` does, awaiting each policy's engine, so a payment on an event loop doesn't block it."""
    from .._policy import policy_adecides

    steps = _authorizing(state, amount, **named)
    try:
        level, asked = next(steps)
        while True:
            try:
                d = await policy_adecides(level, cast("BlockState", state), **asked)
            except BaseException as stopped:  # canceled mid-decision: the others give theirs back
                steps.throw(stopped)
                raise
            level, asked = steps.send(d)
    except StopIteration as done:
        return done.value


def deciding[T](steps: Generator[tuple[tuple[BlockState | None, dict], dict], str | None, T]) -> T:
    """Run a rail's steps that may ask the policies, and return the steps' own result.

    The steps are a generator that yields what `authorize()` is called with, ((state, amount), named), and is sent
    each answer. One body of steps serves both the sync client (this) and the async one (`adeciding()`), so they
    can't decide differently."""
    try:
        asked = next(steps)
        while True:
            try:
                answer = authorize(*asked[0], **asked[1])
            except BaseException as stopped:  # stopped mid-decision: the steps see it where they asked
                steps.throw(stopped)
                raise
            asked = steps.send(answer)
    except StopIteration as done:
        return done.value


async def adeciding[T](steps: Generator[tuple[tuple[BlockState | None, dict], dict], str | None, T]) -> T:
    """deciding(), each policy's engine awaited (aauthorize): what a rail runs its steps with on an event loop, so
    the loop is held for no engine's answer."""
    try:
        asked = next(steps)
        while True:
            try:
                answer = await aauthorize(*asked[0], **asked[1])
            except BaseException as stopped:  # canceled mid-decision: the steps see it where they asked
                steps.throw(stopped)
                raise
            asked = steps.send(answer)
    except StopIteration as done:
        return done.value


def _authorizing(
    state: BlockState | None,
    amount: dict,
    *,
    rail: str,
    signer: RecordSigner | None = None,
    url: str | None = None,
    to: dict | None = None,
    offer: dict | None = None,
    payee_id: str | None = None,
    payee_name: str | None = None,
    instrument: dict | None = None,
    mandated: bool = False,
    asker: object = None,
) -> Generator[tuple[Policy, dict], dict, str | None]:
    """authorize()'s steps, whoever asks each policy and however: yields (a policy, what its decision is asked
    with), is sent that decision, and returns authorize()'s answer."""
    if state is None:
        return None
    from .. import _ceiling

    if _ceiling.stopped(state) or (state.authorized is None and _ceiling.stop_if_over(state, amount)):
        return state.denied  # above the payment's own ceiling: price_exceeded, before any policy decides
    mandates, policies = state.mandates or (), block_policies(state, asker)
    if not mandates and not policies:
        return None  # nothing decides this call
    if state.denied or state.asked:
        return state.denied or state.asked
    first = state.authorized is None
    # a client that joins a payment already decided brings its own policies: they decide it too, on what was decided
    policies = tuple(p for p in policies if not any(p is heard for heard in state.heard))
    if not first and not policies:
        return None
    quote = bool(state.quote)
    if first:
        intent = _first_decided(state, amount, rail, signer, url, to, offer)
        if undecidable := _undecidable(policies, amount):
            return deny(state, undecidable)
    else:
        intent = _decided(state)["intent"]
    state.heard.extend(policies)
    held, asked = (state.held_by or []) if not first else [], None
    try:
        for level in policies:
            d = yield (
                level,
                {
                    "intent": intent,
                    "offer": _decided(state)["offer"],
                    "rail": rail,
                    "signer": signer,
                    "reserve": not quote,
                },
            )
            stop = _heard(state, level, d, held, quote, intent)
            if stop is not None:
                return stop
            if d["policyMode"] != "shadow" and d["kind"] not in ("allow", "deny"):  # it asks for a person's approval
                asked = asked or d
        if asked is not None:
            _unhold(state, held)
            state.asked, state.asked_id = (
                f"policy {asked['policyId']}: a person's approval is needed",
                asked["decisionId"],
            )
            return state.asked
        if first and mandated and mandates:  # the mandate decides last, on what every policy allowed
            refused = _by_mandate(state, mandates, amount, rail, payee_id, payee_name, instrument, quote)
            if refused is not None:
                _unhold(state, held)
                return deny(state, refused, by="mandate")
    except BaseException:  # a level stopped mid-decision (Ctrl-C while an engine waits): the others give theirs back
        _unhold(state, held)
        raise
    _allowed(state, amount, held)
    return None


def _undecidable(policies: Sequence[Policy], amount: dict) -> str | None:
    """Why no policy is asked about a payment, which is refused, or None."""
    if not policies:
        return MANDATE_ALONE
    return UNREADABLE_PRICE if holdable(amount) is None else None


def _allowed(state: BlockState, amount: dict, held: list[Policy]) -> None:
    """Every policy allowed the payment: the amount as first decided (a client that joined decided on the same), and
    the policies that hold it until the block ends."""
    if state.authorized is None:
        state.authorized = amount
    state.held_by = held


def _first_decided(
    state: BlockState,
    amount: dict,
    rail: str,
    signer: RecordSigner | None,
    url: str | None,
    to: dict | None,
    offer: dict | None,
) -> dict:
    """The intent and offer every policy decides on, kept in state as first decided: a client that joins the payment
    later decides on the same. Returns the intent."""
    intent = i_json(
        {
            "to": dict(to) if to is not None else {"url": url},
            "maxMoney": holdable(amount),
            **_purpose_fields(state, signer),
            "mandateRef": state.mandate_ref,  # a reference you gave (payment(mandate_ref=)); a mandate's below
            "mandate": None,
        }
    )
    state.decided = {"intent": intent, "offer": i_json(offer_object(offer, rail))}
    state.offer_decimals = (offer or {}).get("decimals")
    state.offer_asset = (offer or {}).get("asset")
    return intent


def _heard(state: BlockState, level: Policy, d: dict, held: list[Policy], quote: bool, intent: dict) -> str | None:
    """One policy's decision, taken: recorded, and an allow holds what it reserved (not for a quote). Returns what
    stops authorize() (no decision, or a deny, after the others give back what they held), else None. A shadow
    policy's decision is recorded and stops nothing."""
    if "unavailable" in d:  # no decision: none is recorded, and what the others held goes back
        _unhold(state, held)
        return _unavailable(state, f"policy {level.policy_id}: {d['unavailable']}")
    decide(state, d)
    if d["policyMode"] == "shadow":
        return None
    if d["kind"] == "allow":
        if not quote:
            held.append(level)
        return None
    if d["kind"] != "deny":
        return None
    _unhold(state, held)
    from ...spec.policy import explain
    from .._policy import LocalRules

    said = f"policy {d['policyId']}: {', '.join(d['reasons']) or 'denied'}"
    rules = getattr(level.decider, "rules", None) if isinstance(level.decider, LocalRules) else None
    if rules is not None and (words := explain(rules, d["reasons"], intent["maxMoney"])):
        said += f" ({words})"
    return _refuse(state, d, said, by="policy")


def _by_mandate(
    state: BlockState,
    mandates: Sequence[Mandate],
    amount: dict,
    rail: str,
    payee_id: str | None,
    payee_name: str | None,
    instrument: dict | None,
    quote: bool,
) -> str | None:
    """After the policies allowed it: the user's mandate that counts the payment's currency decides it, holding it
    (a quote's only checks), and the receipt's intent names and carries the closed mandate. Why it refuses, or
    None."""
    m = covering(mandates, amount.get("currency"))
    if m is None:
        return uncovered(mandates, amount.get("currency"))
    state.mandate = m  # the one that decides it: it holds the payment, and counts it when the block ends
    payee = state.payee or {}
    from ...mandates.ap2._mandate import mandate_authorizes

    refused, ref, token = mandate_authorizes(
        m,
        state,
        amount,
        rail=rail,
        payee_id=payee.get("id") or payee_id,
        payee_name=payee.get("name") or payee_name,
        payee_website=payee.get("website"),
        instrument=state.instrument or instrument,
        reserve=not quote,
    )
    if not quote:  # a quote's closed mandate is dropped: it's never sent
        state.mandate_ref, state.mandate_token = ref, token
        mine = {"mandateRef": ref, "mandate": token}
        _decided(state)["intent"] = {**_decided(state)["intent"], **mine}
    if refused is None:
        decide(state, local_decision("allow", ["ap2: within the mandate"]))
    return refused


def _decided(state: BlockState) -> dict:
    """{"intent", "offer"}: what the block's first decision was made on (set before any policy is asked)."""
    assert state.decided is not None
    return state.decided


def _unhold(state: BlockState, held: list[Policy]) -> None:
    """Give back what this payment held at the policies that allowed it: a later one refused. Once: held is emptied,
    so a second call gives back nothing a later payment with the same key holds. (The mandate decides last, so it
    holds nothing when one refuses; what it holds, the block's end gives back.)"""
    from .._policy import release_hold

    for level in held:
        release_hold(level, state.key)
    held.clear()


def _unavailable(state: BlockState, reason: str) -> str:
    """Stop the block's payment before signing, as a refused one is, with no decision to name."""
    state.denied, state.denied_id, state.denied_by, state.unavailable = reason, None, "unavailable", True
    return reason


def _refuse(state: BlockState, d: dict, reason: str, *, by: str | None) -> str:
    state.denied, state.denied_id, state.denied_by = reason, d["decisionId"], by
    return reason


def deny(state: BlockState, reason: str, *, by: str | None = None) -> str:
    """Refuse this block's payment before anything is signed, with reason: a local decision (no policy id), and the
    block's outcome policy_blocked. by: "mandate" when the user's mandate said no; by default the library's own
    refusal of a payment it can't decide (a checkout whose total isn't known, say). Returns the reason."""
    d = local_decision("deny", [reason])
    decide(state, d)
    return _refuse(state, d, reason, by=by)
