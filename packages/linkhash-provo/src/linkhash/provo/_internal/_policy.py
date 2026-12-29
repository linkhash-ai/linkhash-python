"""The agent's own spending limits, checked before every payment on every rail.

`policy()` makes a policy; give it to `provo.setup(policy=...)` or a rail's `attach(policy=...)`, and it decides
every payment made through them. The rules themselves are in `linkhash.provo.spec.policy`; docs/limits.md explains
how a policy holds and counts money.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import KW_ONLY, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Any, Protocol, overload

from linkhash.core.errors import EngineUnavailable

from ..spec._ids import new_decision_id
from ..spec.models import EXACT
from ..spec.names import PolicyMode, Rail, VerdictKind
from ..spec.policy import VERSION, Rules, Spend, counted, history, money_of, plain
from ..spec.tokens import issue
from ..spec.verdicts import KINDS, MODES, decision, policy_ids

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence

    from linkhash.core.services import InstanceKeys
    from linkhash.core.signing import RecordSigner

    from ..spec.receipt import Receipt
    from .block._block_state import BlockState

log = logging.getLogger("linkhash.provo")
MAX_POLICY_ID = 256

# The open policy() levels, innermost first.
_levels: contextvars.ContextVar[tuple] = contextvars.ContextVar("provo_policies", default=())


@dataclass(frozen=True, kw_only=True)
class DecisionRequest:
    """The question put to a decider: one payment, and what the policy has counted so far.

    The amounts are a snapshot taken when this payment's amount was set aside. Other payments may finish or be
    decided while the decider runs.

    Attributes:
        policy_id: The policy deciding.
        rail: The rail the payment is made on.
        agent: The agent's name, as the receipt will carry it.
        idempotency_key: The payment's idempotency key.
        intent: The receipt's `intent`. `intent["maxMoney"]` is the most the payment can charge, and
            `intent["to"]` says whom it pays.
        offer: The receipt's `offer`, or None when the rail has none.
        spent: What the policy's receipts and this run's finished payments count, by currency.
        spent_today: The same, for the current calendar day in UTC.
        held: What the policy's other running payments hold, by currency. This payment's own amount isn't in it.
        quote: True when deciding a quote, which signs, holds and pays nothing. A decider with side effects (an
            approval used once, a count of its own) should apply them only to a payment.
    """

    policy_id: str
    rail: Rail
    agent: str
    idempotency_key: str
    intent: dict
    offer: dict | None
    spent: dict[str, Decimal]
    spent_today: dict[str, Decimal]
    held: dict[str, Decimal]
    quote: bool = False


@dataclass(frozen=True)
class Decision:
    """A decider's answer on one payment.

    Attributes:
        kind: `allow`, `deny` or `ask`.
        reasons: Why, as short strings.
        policy_version: The version of the rules that decided.
        policy_mode: `local` (decided in this process), `enforce` (a policy service decided) or `shadow` (recorded
            but never enforced).
        decision_id: A policy service's id for the decision. When None, the library makes one.
        token: A policy service's signed decision token. When None, the library issues one for a local allow.
        policy_id: The policy a service decided under, in the service's own name for it. The decision is recorded
            under this id instead of the one `policy()` was given, so the local policy doesn't count it.
    """

    kind: VerdictKind | str
    reasons: tuple[str, ...] = ()
    _: KW_ONLY
    policy_version: int | str | None = None
    policy_mode: PolicyMode | str = PolicyMode.LOCAL
    decision_id: str | None = None
    token: str | None = None
    policy_id: str | None = None

    def __post_init__(self) -> None:  # a known kind or mode becomes its enum member; an unknown one is refused later
        for name, names in (("kind", VerdictKind), ("policy_mode", PolicyMode)):
            value = getattr(self, name)
            if isinstance(value, str) and value in tuple(names):
                object.__setattr__(self, name, names(value))


@dataclass(frozen=True)
class Unavailable:
    """The decider couldn't be reached or couldn't answer (`policy_unavailable` in the outcome vocabulary).

    Nothing was decided: the payment isn't made, its receipt records no decision, and the same idempotency key may be
    paid again once the decider answers.
    """

    reason: str


class Decider(Protocol):
    """Your own decision logic, given to `policy(decider=...)` in place of the built-in rules.

    Only `decide()` is required. A decider may also define `record(receipts)`, called with each payment's receipts
    after its block ends, and `async adecide(request)`, awaited instead of `decide()` for payments made on an event
    loop. An exception, or an answer that isn't a `Decision`, refuses the payment.
    """

    def decide(self, request: DecisionRequest) -> Decision:
        """Decide one payment.

        Args:
            request: The payment and what the policy has counted so far.

        Returns:
            The decision.
        """
        ...


class LocalRules:
    """The built-in decider: linkhash.provo.spec.policy's rules."""

    def __init__(self, rules: Rules) -> None:
        self.rules = rules

    def decide(self, request: DecisionRequest) -> Decision:
        amount = request.intent.get("maxMoney")
        currency, _ = money_of(amount)
        currency = currency or ""  # no amount: the rules refuse it, whatever was spent
        held = request.held.get(currency, Decimal(0))
        with localcontext(EXACT):  # whatever precision the host set
            spent = request.spent.get(currency, Decimal(0)) + held
            today = request.spent_today.get(currency, Decimal(0)) + held
        reasons = self.rules.check(amount=amount, to=request.intent.get("to"), spent=spent, today=today)
        return Decision("deny" if reasons else "allow", tuple(reasons), policy_version=VERSION)


@dataclass(frozen=True)
class _Counts:
    """What a policy counts: its finished payments (spends) and what running payments hold, by idempotency key.

    Immutable. Each change makes a new one under the policy's lock, so a reader without the lock always sees a
    consistent snapshot.
    """

    spends: tuple[Spend, ...] = ()
    holds: dict[str, tuple[str, Decimal]] = field(default_factory=dict)

    def holding(self, key: str, currency: str, value: Decimal) -> _Counts:
        return _Counts(self.spends, {**self.holds, key: (currency, value)})

    def releasing(self, key: str) -> _Counts:
        return _Counts(self.spends, {k: v for k, v in self.holds.items() if k != key})

    def counting(self, found: list[Spend]) -> _Counts:
        return _Counts((*self.spends, *found), self.holds)

    def held(self) -> dict:
        """Return what the running payments hold, by currency."""
        return _sum(self.holds.values())

    def totals(self, now: datetime) -> tuple[dict, dict]:
        """Return what was spent in total and today, by currency, each floored at zero.

        The floor stops a refund from making room that was never taken (a deposit missing from the receipts given).
        """
        totals: dict = {}
        today: dict = {}
        with localcontext(EXACT):
            for s in self.spends:
                totals[s.currency] = totals.get(s.currency, Decimal(0)) + s.amount
                if s.when is None or s.when.astimezone(UTC).date() == now.date():  # no date: counted as today's
                    today[s.currency] = today.get(s.currency, Decimal(0)) + s.amount
        floor = Decimal(0)
        return {c: max(v, floor) for c, v in totals.items()}, {c: max(v, floor) for c, v in today.items()}


class Policy:
    """A spending policy, as `provo.policy()` makes it.

    Give it to `provo.setup(policy=...)` or a rail's `attach(policy=...)`. The same object decides, holds and counts
    every payment made through them, from any thread or task. Make one with `provo.policy()`; a policy engine's
    policy (`policy(url=...)`) is a subclass.

    Args:
        policy_id: The id written on each of its decisions.
        decider: What decides each payment.
        receipts: The receipts it counts what it spent from, in any order.
        credits: Money that came back on past payments outside Provo, by receipt id.

    Attributes:
        decider: What decides each payment: the built-in rules, your own `Decider`, or a policy engine's client.
    """

    def __init__(
        self,
        *,
        policy_id: str,
        decider: Decider,
        receipts: Iterable[Receipt | dict] = (),
        credits: Mapping[str, dict] | None = None,
    ) -> None:
        self._policy_id = policy_id
        self.decider = decider
        self._lock = threading.Lock()  # held only to change the counts, never while a decider runs
        self._counts = _Counts(tuple(history(receipts, policy_id, dict(credits) if credits is not None else None)))

    @property
    def policy_id(self) -> str:
        """The id written on each of this policy's decisions (section 3.8 of the receipt spec)."""
        return self._policy_id

    # ---- what it counts ------------------------------------------------------------------

    @property
    def spent(self) -> dict[str, str]:
        """What this policy's finished payments count, by currency, from its receipts and this run's payments."""
        totals, _ = self._counts.totals(datetime.now(UTC))
        return {c: plain(v) for c, v in sorted(totals.items())}

    @property
    def held(self) -> dict[str, str]:
        """What this policy's running payments hold, by currency, from their decision until they end."""
        return {c: plain(v) for c, v in sorted(self._counts.held().items())}

    @property
    def left(self) -> dict[str, str] | None:
        """What this policy still allows, by currency, or None for a decider of your own.

        Covers each currency with a `budget` or `max_per_day`: the smaller of the two remainders, less what running
        payments hold.
        """
        rules = getattr(self.decider, "rules", None) if isinstance(self.decider, LocalRules) else None
        if rules is None:
            return None
        counts = self._counts
        totals, today = counts.totals(datetime.now(UTC))
        held = counts.held()
        left = {}
        with localcontext(EXACT):
            for currency in sorted(set(rules.budget) | set(rules.max_per_day)):
                caps = []
                if currency in rules.budget:
                    caps.append(rules.budget[currency] - totals.get(currency, Decimal(0)))
                if currency in rules.max_per_day:
                    caps.append(rules.max_per_day[currency] - today.get(currency, Decimal(0)))
                left[currency] = plain(max(min(caps) - held.get(currency, Decimal(0)), Decimal(0)))
        return left

    # ---- what became of an ask -----------------------------------------------------------

    def asked(self, about: object, wait: float = 0) -> dict:
        """Return the state of a payment the decider asked a person about.

        Only a decider that keeps asks supports this, such as a policy engine's (`policy(url=...)`).

        Args:
            about: The `ApprovalRequired` that `pay()` raised, its payment, the verdict, or the decision's or the
                ask's id.
            wait: How many seconds the decider may wait for a person's answer before replying.

        Returns:
            A dict with `askId`, `state` and `expiresAt`. The state is `waiting`, `approved`, `refused`, `lapsed`
            or `used`.

        Raises:
            TypeError: The decider keeps no asks.
        """
        return self._asks("asked")(about, wait)

    def wait_for_answer(self, about: object, timeout: float) -> str:
        """Wait for a person's answer to an ask and return its state.

        On `approved`, pay the same payment again under the same idempotency key.

        Args:
            about: What to look up, as `asked()` takes it.
            timeout: The most seconds to wait.

        Returns:
            The ask's state, `waiting` when nobody has answered yet.

        Raises:
            TypeError: The decider keeps no asks.
        """
        return self._asks("wait_for_answer")(about, timeout)

    def _asks(self, name: str) -> Callable[..., Any]:
        found = getattr(self.decider, name, None)
        if not callable(found):
            raise TypeError(
                f"{name}(): this policy's decider keeps no asks (a policy engine's does: policy(url=…)). With your own "
                "decider, an ask is yours to follow"
            )
        return found

    # ---- before a payment ----------------------------------------------------------------

    def _deciding(
        self, state: BlockState, intent: dict, offer: dict | None, *, rail: str, signer: RecordSigner, reserve: bool
    ) -> Generator[DecisionRequest, Decision | Unavailable, dict]:
        """Run one decision as a generator, so the sync and async callers share it.

        Yields the request for the decider, is sent the answer, and returns the decision as a dict. If an exception
        is thrown in, it releases what it set aside.
        """
        key = state.key
        currency, value = money_of(intent.get("maxMoney"))
        if reserve and currency is not None and value is not None:
            counts, held = self._take(key, currency, value)
        else:  # a quote, or an amount it can't count: nothing set aside, the counts as they are
            counts, held = self._counts, False
        try:
            totals, today = counts.totals(datetime.now(UTC))
            request = DecisionRequest(
                policy_id=self.policy_id,
                rail=Rail(rail),
                agent=state.agent,
                idempotency_key=key,
                intent=intent,
                offer=offer,
                spent=totals,
                spent_today=today,
                held=counts.held(),
                quote=bool(state.quote),
            )
            answer = yield request
            if isinstance(answer, Unavailable):  # nothing decided: give back what was set aside
                if held:
                    release_hold(self, key)
                    held = False
                return {"unavailable": answer.reason}
            allowed = reserve and answer.kind == "allow" and answer.policy_mode != "shadow"
            if allowed and key in counts.holds:  # a payment with this key is already running
                answer = Decision(
                    "deny", ("a payment with this idempotency key is already running",), policy_version=VERSION
                )
            elif allowed and (currency is None or value is None):  # holding nothing would undercount it
                answer = Decision("deny", ("unreadable_amount",), policy_version=answer.policy_version)
            if held and not (answer.kind == "allow" and answer.policy_mode != "shadow"):
                release_hold(self, key)  # refused, asked or shadow: nothing is paid on this decision
                held = False
            decision_id = answer.decision_id or new_decision_id()
            policy_id = answer.policy_id or self.policy_id  # a service's own name for its policy, when it gave one
            token = answer.token  # a service signs every answer, refusals and asks included
            if held and token is None and answer.policy_mode == "local":
                try:
                    token = issue(
                        signer,
                        decision_id=decision_id,
                        policy_id=policy_id,
                        policy_version=answer.policy_version,
                        intent=intent,
                        offer=offer,
                        now=time.time(),
                    )
                except Exception as e:  # the agent's key can't sign now, so it couldn't sign the receipt either
                    release_hold(self, key)
                    held = False
                    log.exception("policy %s: no decision token could be issued; refused", self.policy_id)
                    return decision(
                        "deny",
                        [f"decision_token_failed: {type(e).__name__}"],
                        decision_id=decision_id,
                        policy_id=policy_id,
                        policy_version=answer.policy_version,
                    )
            return decision(
                answer.kind,
                answer.reasons,
                decision_id=decision_id,
                policy_id=policy_id,
                policy_mode=answer.policy_mode,
                policy_version=answer.policy_version,
                token=token,
            )
        except BaseException:  # interrupted mid-decision (Ctrl-C while a decider waits): give back what was set aside
            if held:
                release_hold(self, key)
            raise

    def _ask_decider(self, request: DecisionRequest) -> Decision | Unavailable:
        """Ask the decider. Unavailable if it couldn't answer; any other failure refuses the payment."""
        try:
            answer = self.decider.decide(request)
        except EngineUnavailable as e:
            return self._unavailable(e)
        except Exception as e:
            log.exception("policy %s: its decider failed; the payment is refused", self.policy_id)
            return Decision("deny", (f"engine_error: {type(e).__name__}",))
        return self._checked(answer)

    async def _aask_decider(self, request: DecisionRequest) -> Decision | Unavailable:
        """Ask the decider from an event loop.

        Awaits `adecide()` when the decider has one, runs the built-in rules in place, and runs any other `decide()`
        on a thread, since it may block.
        """
        import asyncio

        try:
            adecide = getattr(self.decider, "adecide", None)
            if adecide is not None:
                answer = await adecide(request)
            elif isinstance(self.decider, LocalRules):
                answer = self.decider.decide(request)
            else:
                answer = await asyncio.to_thread(self.decider.decide, request)
        except EngineUnavailable as e:
            return self._unavailable(e)
        except Exception as e:
            log.exception("policy %s: its decider failed; the payment is refused", self.policy_id)
            return Decision("deny", (f"engine_error: {type(e).__name__}",))
        return self._checked(answer)

    def _unavailable(self, error: EngineUnavailable) -> Unavailable:
        log.warning("policy %s: its decider couldn't answer (%s); the payment isn't made", self.policy_id, error)
        return Unavailable(
            f"its decider couldn't answer ({type(error).__name__}): pay again with the same idempotency key"
        )

    def _checked(self, answer: Any) -> Decision:
        """Return the answer if it is a well-formed Decision, else a refusal."""
        valid = (
            isinstance(answer, Decision)
            and answer.kind in KINDS
            and answer.policy_mode in MODES
            and isinstance(answer.reasons, (list, tuple))
            and all(isinstance(r, str) for r in answer.reasons)
            and (answer.decision_id is None or (isinstance(answer.decision_id, str) and answer.decision_id))
            and (answer.token is None or isinstance(answer.token, str))
            and (answer.policy_id is None or (isinstance(answer.policy_id, str) and bool(answer.policy_id.strip())))
        )
        if not valid:
            log.error("policy %s: its decider answered %r, not a Decision; refused", self.policy_id, answer)
            return Decision("deny", ("engine_answer_invalid",))
        return answer

    def _take(self, key: str, currency: str, value: Decimal) -> tuple[_Counts, bool]:
        """Set a payment's amount aside under the lock.

        Returns the counts as they stood just before, which the decision is made from, and whether the amount was
        taken. It isn't when a payment with the same idempotency key already holds.
        """
        with self._lock:
            counts = self._counts
            if key in counts.holds:
                return counts, False
            self._counts = counts.holding(key, currency, value)
        return counts, True

    def __repr__(self) -> str:
        return f"Policy({self.policy_id!r})"


def policy_decides(
    policy: Policy,
    state: BlockState,
    intent: dict,
    offer: dict | None,
    *,
    rail: str,
    signer: RecordSigner,
    reserve: bool,
) -> dict:
    """Return this policy's decision on one payment (section 3.8 of the receipt spec).

    For a payment (`reserve`), the amount is set aside first and the decider decides from a snapshot, outside the
    lock. An allow keeps the amount held until the block ends and gets a decision token signed by `signer`; any
    other answer releases it at once.
    """
    steps = policy._deciding(state, intent, offer, rail=rail, signer=signer, reserve=reserve)
    request = next(steps)
    try:
        answer = policy._ask_decider(request)
    except BaseException as stopped:  # interrupted mid-decision (Ctrl-C while a decider waits)
        steps.throw(stopped)
        raise
    return _returned(steps, answer)


async def policy_adecides(
    policy: Policy,
    state: BlockState,
    intent: dict,
    offer: dict | None,
    *,
    rail: str,
    signer: RecordSigner,
    reserve: bool,
) -> dict:
    """Return this policy's decision, as `policy_decides()` does, awaiting the decider (for `apay()`)."""
    steps = policy._deciding(state, intent, offer, rail=rail, signer=signer, reserve=reserve)
    request = next(steps)
    try:
        answer = await policy._aask_decider(request)
    except BaseException as stopped:  # canceled mid-decision
        steps.throw(stopped)
        raise
    return _returned(steps, answer)


def release_hold(policy: Policy, key: str) -> None:
    with policy._lock:
        if key in policy._counts.holds:
            policy._counts = policy._counts.releasing(key)


def count_block(policy: Policy, state: BlockState, receipts: Sequence[Receipt]) -> None:
    """After a block ends, release its hold (if this policy held it) and count what its receipts say was paid."""
    found = []
    for r in receipts:
        d = r.to_dict()
        if policy.policy_id not in policy_ids(d):
            continue
        try:
            spend = counted(d)
        except ValueError:
            log.exception("policy %s: couldn't count receipt %s", policy.policy_id, d.get("receiptId"))
            continue
        if spend is not None:
            found.append(spend)
    mine = any(level is policy for level in state.held_by or ())
    with policy._lock:  # release and count in one step, so a snapshot never sees both or neither
        counts = policy._counts.releasing(state.key) if mine else policy._counts
        policy._counts = counts.counting(found)
    record = getattr(policy.decider, "record", None)
    if callable(record) and receipts:
        try:
            record([r.to_dict() for r in receipts])
        except Exception:
            log.exception("policy %s: its decider's record() failed (not raised)", policy.policy_id)


@contextmanager
def beside(policy: Policy) -> Iterator[Policy]:
    """Add a policy that decides every `payment()` block opened inside, before the rail's own policies.

    This is how `pay(quote)` holds a payment to its quoted price. Internal: callers give policies to `setup()` or
    `attach()`, so no payment can bypass them.
    """
    from .block._state import close_block, open_block

    open_block(_levels, (policy, *_levels.get()))
    try:
        yield policy
    finally:
        close_block()


def _sum(pairs: Iterable[tuple[str, Decimal]]) -> dict:
    out: dict = {}
    with localcontext(EXACT):
        for currency, value in pairs:
            out[currency] = out.get(currency, Decimal(0)) + value
    return out


def levels() -> tuple:
    """Return the policies opened with `beside()` in this context, innermost first."""
    return _levels.get()


class _NoPolicy:
    """The type of `NO_POLICY`: passed as `policy=` to pay with no policy, stated explicitly."""

    def __repr__(self) -> str:
        return "NO_POLICY"


NO_POLICY = _NoPolicy()

# What setup() and each rail's attach() take as policy=
type Policies = Policy | list[Policy] | tuple[Policy, ...] | _NoPolicy


def attached(policy: Policies, where: str) -> tuple[Policy, ...]:
    """Return the policies that decide payments through an attached client, in the order they decide.

    Args:
        policy: A `Policy`, a list or tuple of them, or `NO_POLICY`.
        where: The calling function's name, for error messages.

    Raises:
        TypeError: `policy` is none of those, or lists one policy twice.
    """
    if policy is NO_POLICY:
        return ()
    given = (policy,) if isinstance(policy, Policy) else tuple(policy) if isinstance(policy, (list, tuple)) else None
    if not given or not all(isinstance(p, Policy) for p in given):
        raise TypeError(
            f"{where}(policy=…): what provo.policy() returned, or a list of them in the order they decide; "
            "to pay with no policy, say so: policy=provo.NO_POLICY"
        )
    if len({id(p) for p in given}) != len(given):
        raise TypeError(f"{where}(policy=…): the same policy twice")
    return given


_LOCAL = ("policy_id", "max_per_tx", "max_per_day", "budget", "merchant_allowlist", "receipts", "credits", "decider")
_ENGINE = ("instance_key", "enrollment_token", "instrument", "config")


@overload
def policy(
    *,
    url: str,
    instance_key: str | os.PathLike[str] | InstanceKeys | None = None,
    enrollment_token: str | Callable[[], str] | None = None,
    instrument: str | Mapping[str, Any] | Callable[[DecisionRequest], str | dict] | None = None,
    config: str | os.PathLike[str] | dict | None = None,
) -> Policy: ...


@overload
def policy(
    *,
    policy_id: str,
    max_per_tx: Mapping[str, str | Decimal] | None = None,
    max_per_day: Mapping[str, str | Decimal] | None = None,
    budget: Mapping[str, str | Decimal] | None = None,
    merchant_allowlist: Collection[str] | None = None,
    receipts: Iterable[Receipt | dict] | None = None,
    credits: Mapping[str, dict] | None = None,
    decider: Decider | None = None,
) -> Policy: ...


def policy(
    *,
    policy_id: str | None = None,
    max_per_tx: Mapping[str, str | Decimal] | None = None,
    max_per_day: Mapping[str, str | Decimal] | None = None,
    budget: Mapping[str, str | Decimal] | None = None,
    merchant_allowlist: Collection[str] | None = None,
    receipts: Iterable[Receipt | dict] | None = None,
    credits: Mapping[str, dict] | None = None,
    decider: Decider | None = None,
    url: str | None = None,
    instance_key: str | os.PathLike[str] | InstanceKeys | None = None,
    enrollment_token: str | Callable[[], str] | None = None,
    instrument: str | Mapping[str, Any] | Callable[[DecisionRequest], str | dict] | None = None,
    config: str | os.PathLike[str] | dict | None = None,
) -> Policy:
    """Make a policy that decides every payment made through the rails it is given to.

    A policy is either your own limits, checked in this process, or a policy engine's, given by `url`. Give the
    result to `provo.setup(policy=...)` or a rail's `attach(policy=...)`. To combine your own limits with an
    engine's, make two policies and give both: `setup(policy=[yours, engines])`.

    Your own limits are each in one currency, with no conversion. Amounts are strings (`"20.00"`) or Decimals.

    Args:
        policy_id: The id written on each of this policy's decisions, yours to choose (a trip's, a task's, the
            agent's). Policies with the same id share one history. Required without `url`.
        max_per_tx: The most one payment may cost, by currency.
        max_per_day: The most all payments may cost per calendar day (UTC), by currency.
        budget: The most all payments may cost in total, by currency.
        merchant_allowlist: The hosts, origins, URLs or merchant ids it may pay, compared case-insensitively.
        receipts: Your receipts, in any order (your whole chain is fine), read once here. Required with
            `max_per_day` or `budget`; pass `[]` for a new chain.
        credits: Money that came back on past payments outside Provo, by receipt id, as
            `provo.check_refunds(...).credits()` returns it.
        decider: Your own `Decider`, in place of the four rules above.
        url: A policy engine's address. LinkHash's hosted policy engine isn't open yet: join the waitlist at
            https://www.linkhash.ai/#join and we'll notify you when it's ready. The engine alone decides and counts, so
            none of the parameters above may be given with it.
        instance_key: With `url`: the file this agent's instance makes and keeps its key in, or a store of its keys
            (a `linkhash.core.services.InstanceKeys`, such as a KMS's), whose keys never leave it.
        enrollment_token: With `url`: the token an operator issued for this agent at the engine, or a function that
            returns it. Read only when the instance has to enroll.
        instrument: With `url`: what pays, as the engine names it: an instrument's id, a wallet as
            `{"address", "network"}`, one for each rail (`{"x402": ..., "card": ...}`), or a function of the
            `DecisionRequest` that returns one.
        config: With `url`: where the config is, as `setup()` takes it (a path or a dict). By default, the file
            `setup()` would find. Its `policy` section gives the settings not given here, when its `url` matches.

    Returns:
        The policy.

    Raises:
        TypeError: No `policy_id` without `url`, or parameters that don't go together, such as a rule with `url` or
            with `decider`, or an engine's setting without `url`, or one the config's section doesn't take.
        ValueError: A rule it can't read, no rules at all, or `max_per_day` or `budget` without `receipts`. With
            `url`, an address that isn't one, a setting it can't read, or no `instance_key` or `instrument`.
        IntegrationError: The engine turned this setup away. An engine that can't be reached is only logged, and
            payments are refused until it answers.
    """
    given = {name: value for name, value in locals().items() if value is not None}
    if url is not None:
        _only_with(
            "url=, where the policy engine alone decides (to keep limits of your own as well, make them a second "
            "policy and give both: setup(policy=[yours, the engine's]))",
            given,
            ("url", *_ENGINE),
        )
        from .services._remote_policy import remote_policy

        settings = {"instance_key": instance_key, "enrollment_token": enrollment_token, "instrument": instrument}
        return remote_policy(url, settings, config)
    _only_with("a policy of your own (no url=)", given, _LOCAL)
    if policy_id is None:
        raise TypeError("policy_id is required: the id written on each of this policy's decisions, yours to choose")
    if not isinstance(policy_id, str) or not policy_id.strip() or len(policy_id) > MAX_POLICY_ID:
        raise ValueError(f"policy_id is a non-empty string of at most {MAX_POLICY_ID} characters")
    if decider is not None:
        if any(x is not None for x in (max_per_tx, max_per_day, budget, merchant_allowlist)):
            raise TypeError("decider= decides on its own: give it the rules, not policy()")
        if not callable(getattr(decider, "decide", None)):
            raise TypeError("a decider has decide(request) -> Decision")
    else:
        rules = Rules.of(
            max_per_tx=max_per_tx, max_per_day=max_per_day, budget=budget, merchant_allowlist=merchant_allowlist
        )
        if rules.empty:
            raise ValueError(
                "a policy with no rules allows everything: give max_per_tx, max_per_day, budget or "
                "merchant_allowlist (or decider=)"
            )
        if rules.needs_history and receipts is None:
            raise ValueError(
                "max_per_day and budget count what this policy already spent: pass receipts=, your whole "
                "chain ([] for a new one)"
            )
        decider = LocalRules(rules)
    return Policy(policy_id=policy_id, decider=decider, receipts=receipts or (), credits=credits)


def _only_with(what: str, given: Mapping[str, object], allowed: Collection[str]) -> None:
    """Raise TypeError naming each given parameter that doesn't apply to `what`."""
    wrong = [name for name in given if name not in allowed]
    if wrong:
        verb = "doesn't" if len(wrong) == 1 else "don't"
        raise TypeError(f"policy(): {', '.join(f'{name}=' for name in wrong)} {verb} apply with {what}")


def _returned(steps: Generator[DecisionRequest, Decision | Unavailable, dict], answer: Decision | Unavailable) -> dict:
    """Send the answer into a decision's steps and return what they return."""
    try:
        steps.send(answer)
    except StopIteration as done:
        return done.value
    raise RuntimeError("a decision's steps asked twice")
