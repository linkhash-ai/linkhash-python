"""Watch your httpx client's ACP checkout and `delegate_payment` calls, and record each in its `payment()` block."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from linkhash.core.times import now_rfc3339

from ..._adapters._caps import Cap
from ..._adapters._caps import caps as _caps
from ..._adapters._caps import over as _over
from ..._adapters._checkout import _json, watch
from ..._adapters._policy import attached
from ..._adapters._reply import http_reply
from ..._adapters.block._deciding import deny
from ..._adapters.block._errors import NO_BLOCK, NoPaymentBlock, OnePaymentPerBlock
from ..._adapters.block._receipts import fiat
from ..._adapters.block._refusing import refusal
from ..._adapters.block._state import claim, current, governed, joins
from ..._adapters.picking._marks import attach_once, before_credential, mark
from ._common import ATTACHMENT, RAIL, _total, log
from ._outcome import _offer
from ._receipt import _Receipts

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping
    from decimal import Decimal

    import httpx
    from linkhash.core.signing import RecordSigner

    from ..._adapters._policy import Policies
    from ..._adapters.block._block_state import BlockState


def attach[C: httpx.Client | httpx.AsyncClient](
    signer: RecordSigner,
    http: C,
    *,
    policy: Policies,
    max_amount_per_payment: Mapping[str, str | Decimal] | Cap | None = None,
) -> C:
    """Watch the ACP checkout calls made through your httpx client, and return the same client.

    Attach every client you check out through: to the merchant, to the payment provider, or both. Inside a `payment()`
    block, Provo reads (never changes) the session the merchant last returned, the allowance you delegated, and what
    `complete` returned. If your `complete` request has no `Idempotency-Key`, Provo sets it to the block's idempotency
    key, so a retry with the same key can't charge twice.

    Args:
        signer: The key that signs the receipts.
        http: Your `httpx.Client` or `httpx.AsyncClient`.
        policy: What decides every payment made through `http`: what `provo.policy()` returned, a list of policies in
            the order they decide, or `provo.NO_POLICY`. Required.
        max_amount_per_payment: ACP's own cap per payment, as `{currency: amount}`, for example `{"USD": "100"}`. A
            session whose total is over it, or in a currency it doesn't name, is refused (`policy_blocked`) before its
            credential is asked for.

    Returns:
        `http`, with Provo's hooks added.
    """
    import httpx

    attach_once(http, RAIL)
    a = _Attachment(signer, _caps(max_amount_per_payment))
    a.policies = attached(policy, "acp.attach")
    watch(http, a._request, a._response, a._wants_body)
    setattr(http, ATTACHMENT, a)  # for a credential step that asks for its token elsewhere (issue_shared_payment_token)
    before_credential(http, a.before_credential)
    return mark(http, RAIL, sync=isinstance(http, httpx.Client))  # for provo.discover


def _kind(url: httpx.URL) -> tuple[str, str | None]:
    """Return what an ACP call is, and its session id, from its path."""
    parts = [p for p in url.path.split("/") if p]
    if parts[-2:] == ["agentic_commerce", "delegate_payment"]:
        return "delegate", None
    if "checkout_sessions" not in parts:
        return "other", None
    rest = parts[parts.index("checkout_sessions") + 1 :]
    if not rest:
        return "session", None
    if len(rest) == 2 and rest[1] in ("complete", "cancel"):
        return rest[1], rest[0]
    return "session", rest[0]


def _session_url(url: httpx.URL, session_id: str) -> str:
    """The session's own URL (GET it to ask again), without the query."""
    path = url.path
    cut = path.index("checkout_sessions") + len("checkout_sessions")
    return f"{url.scheme}://{url.netloc.decode()}{path[:cut]}/{session_id}"


class _Attachment(_Receipts):
    """What `attach()` adds to a client: the request and response hooks, and the receipt they make."""

    policies: tuple = ()  # what decides every payment made through it (attach(policy=…))

    def __init__(self, signer: RecordSigner, caps: Cap | None = None) -> None:
        self.signer, self.caps = signer, caps

    def _request(
        self, request: httpx.Request
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, None]:
        """Check and record a request before it leaves. Yields the policy steps `deciding()` runs."""
        state = current()
        kind, sid = _kind(request.url)
        if state is None:
            if kind == "complete" and request.method == "POST":  # a payment where no block is open: not sent
                raise NoPaymentBlock(NO_BLOCK)
            return
        if kind in ("complete", "cancel") and request.method == "POST" and sid:
            # what's checked and recorded is the session being completed, not the last one seen
            state.acp.session = (state.acp.sessions or {}).get(str(sid)) or {}
        if (
            kind in ("complete", "cancel")
            and request.method == "POST"
            and (state.sent or state.owner not in (None, self))
        ):
            raise OnePaymentPerBlock(f"one payment per payment() block: this {kind} wasn't sent")
        if self._over_cap(state, kind, sid, request) or (yield from self._check_policies(state, kind, sid, request)):
            raise refusal(state)  # before the token is issued, or complete is sent
        try:
            if kind == "delegate" and request.method == "POST":
                body = json.loads(request.content or b"{}")
                method = body.get("payment_method") if isinstance(body.get("payment_method"), dict) else {}
                self._record_allowance(state, body.get("allowance") or {}, method)
            elif kind in ("complete", "cancel") and request.method == "POST":
                claim(state, self)
                if "Idempotency-Key" not in request.headers:
                    request.headers["Idempotency-Key"] = state.key[:255]
                state.acp.call = kind
                state.acp.session_id = sid
                state.acp.session_url = _session_url(request.url, sid) if sid else None
                state.acp.idempotency_key = request.headers["Idempotency-Key"]
                state.acp.reply = None  # an earlier call's reply (a cancel's, say) isn't this one's
                if kind == "complete":
                    state.sent, state.submitted_at = True, now_rfc3339()
                    state.acp.request = request  # an error raised for it can say it never left
        except Exception:
            log.exception("ACP request hook failed (not raised)")

    def _check_policies(
        self, state: BlockState, kind: str, sid: str | None, request: httpx.Request
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, str | None]:
        """Ask the client's policies about the most this checkout can charge.

        That is the delegated allowance's `max_amount` when the token is asked for, else the session's total at
        `complete`. Yields the steps `deciding()` runs, and returns why the policies refused, or None.
        """
        if not governed(state, self) or request.method != "POST" or kind not in ("delegate", "complete"):
            return None
        if kind == "delegate":
            allowance = json.loads(request.content or b"{}").get("allowance") or {}
            return (yield from self._decide_allowance(state, allowance, request))
        if state.authorized is not None:
            bound = (state.acp.allowance or {}).get("allowanceSessionId")
            if bound and bound != sid:  # decided for another session: not this one's limit
                return self._deny(state, sid, request, f"the delegated allowance is for {bound}, not {sid}")
            if not joins(state, self):
                return None  # decided when the allowance was asked for, by every policy this client has
            # this client's policies decide what the allowance's client decided
            session = state.acp.session or {}
            return (yield from self._decide_at(state, state.authorized, None, session, sid, request))
        session = state.acp.session or {}
        total = _total(session)
        if total is None or not session.get("currency"):
            reason = "the checkout's total isn't known: create, update or fetch the session inside the block"
            return self._deny(state, sid, request, reason)
        return (yield from self._decide_at(state, fiat(total, session["currency"]), None, session, sid, request))

    def allowance_steps(self, state: BlockState, allowance: dict, method: dict) -> Generator[Any, Any, None]:
        """Decide and record a delegated allowance asked for outside this client.

        For a token another step asks for (a Stripe shared payment token, for example). ACP's own cap and the policies
        decide it, raising as `delegate_payment`'s request would when they refuse. Yields the steps `deciding()` runs.

        Args:
            state: The block's state.
            allowance: The allowance the token will carry.
            method: The payment method, for its display details.
        """
        allowed, sid = _allowed(allowance), allowance.get("checkout_session_id")
        refused = allowed is not None and self._deny_over(state, sid, None, allowed)
        if refused or (governed(state, self) and (yield from self._decide_allowance(state, allowance, None))):
            raise refusal(state)
        self._record_allowance(state, allowance, method)

    def _over_cap(self, state: BlockState, kind: str, sid: str | None, request: httpx.Request) -> str | None:
        """Check ACP's own cap at the most this checkout can charge.

        That is the allowance's `max_amount` when the token is asked for, else the session's total at `complete`.
        """
        if self.caps is None or request.method != "POST" or kind not in ("delegate", "complete"):
            return None
        if kind == "delegate":
            allowance = json.loads(request.content or b"{}").get("allowance") or {}
            allowed = _allowed(allowance)
            if allowed is None:
                return None  # not an allowance: the provider will refuse it, and complete is checked anyway
            return self._deny_over(state, allowance.get("checkout_session_id"), request, allowed)
        return self._deny_over(state, sid, request, _money_of(state.acp.session or {}))

    def _deny_over(
        self, state: BlockState, sid: str | None, request: httpx.Request | None, money: dict | None
    ) -> str | None:
        reason = _over(self.caps, money, "ACP")
        return self._deny(state, sid, request, reason) if reason else None

    def before_credential(self, checkout: dict) -> None:
        """Check ACP's own cap at a session's total before its credential is asked for.

        Raises the block's refusal when the cap says no, so no step issues a credential.

        Args:
            checkout: The checkout session.
        """
        state = current()
        if state is not None and self._deny_over(state, checkout.get("id"), None, _money_of(checkout)):
            raise refusal(state)

    def _decide_allowance(
        self, state: BlockState, allowance: dict, request: httpx.Request | None
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, str | None]:
        """Ask the policies about a delegated allowance's `max_amount`; return why they refused, or None."""
        if not isinstance(allowance.get("max_amount"), int) or not allowance.get("currency"):
            return None  # not an allowance: the provider will refuse it
        amount, merchant = fiat(allowance["max_amount"], allowance["currency"]), allowance.get("merchant_id")
        sid = allowance.get("checkout_session_id")
        session = (state.acp.sessions or {}).get(str(sid)) or {}
        return (yield from self._decide_at(state, amount, merchant, session, sid, request))

    @staticmethod
    def _record_allowance(state: BlockState, allowance: dict, method: dict) -> None:
        state.acp.allowance = {
            "paymentMethodType": method.get("type"),  # what paid: display details, never the number
            "paymentMethodBrand": method.get("display_brand"),
            "paymentMethodLast4": method.get("display_last4"),
            "allowanceMaxMinor": allowance.get("max_amount"),
            "allowanceCurrency": allowance.get("currency"),
            "allowanceMerchantId": allowance.get("merchant_id"),
            "allowanceSessionId": allowance.get("checkout_session_id"),
            "allowanceExpiresAt": allowance.get("expires_at"),
        }

    def _decide_at(
        self,
        state: BlockState,
        amount: dict,
        merchant: str | None,
        session: dict,
        sid: str | None,
        request: httpx.Request | None,
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, str | None]:
        """Ask the policies about `amount`; return why they refused, or None. Yields what `authorize()` takes."""
        to = {"url": state.acp.session_url}  # as the receipt names whom it pays (_to)
        if merchant:
            to["merchantId"] = merchant
        refused = yield (
            (state, amount),
            {
                "rail": RAIL,
                "signer": self.signer,
                "asker": self,
                "to": to,
                "offer": _offer(session, {"allowanceMerchantId": merchant}) if session else None,
                "payee_id": merchant,
                "payee_name": merchant,
                "instrument": {"id": RAIL, "type": RAIL},
            },
        )
        return self._deny(state, sid, request, refused) if refused else None

    def _deny(self, state: BlockState, sid: str | None, request: httpx.Request | None, reason: str) -> str:
        claim(state, self)
        if sid:
            if state.acp.session_id is None:
                state.acp.session_id = sid
            # at delegate_payment, the session seen earlier says
            if request is not None and "checkout_sessions" in request.url.path and state.acp.session_url is None:
                state.acp.session_url = _session_url(request.url, sid)
        if not state.denied and not state.asked:  # found here, not by a policy or an ask
            deny(state, reason)
        return reason

    @staticmethod
    def _wants_body(response: httpx.Response) -> bool:
        return current() is not None and _kind(response.request.url)[0] in ("session", "complete", "cancel")

    def _response(self, response: httpx.Response) -> None:
        state = current()
        try:
            if state is None:
                return
            kind, sid = _kind(response.request.url)
            if kind not in ("session", "complete", "cancel"):
                return  # not a checkout reply (its body may not even be read)
            body = _json(response)
            if kind == "session" and response.is_success and isinstance(body, dict) and body.get("id"):
                if state.acp.sessions is None:
                    state.acp.sessions = {}
                state.acp.sessions[body["id"]] = body  # each session's latest word on its offer
                if state.acp.session_id in (None, body["id"]):
                    state.acp.session = body
                if state.acp.session_url is None:
                    state.acp.session_url = _session_url(response.request.url, body["id"])
            if kind in ("complete", "cancel") and state.owner is self and state.acp.session_id == sid:
                state.reply = http_reply(response)  # the reply, for your own block too
                state.acp.reply = {
                    "status": response.status_code,
                    "body": body if isinstance(body, dict) else {},
                    "replayed": response.headers.get("Idempotent-Replayed") == "true",
                }
                if response.is_success and isinstance(body, dict) and body.get("id") and not state.acp.session:
                    state.acp.session = body  # none seen before complete: its reply says what was offered
        except Exception:
            log.exception("ACP response hook failed (not raised)")


def _money_of(session: dict) -> dict | None:
    """The most a session charges, its total, as a Money dict; None when it isn't known."""
    total = _total(session)
    return fiat(total, session["currency"]) if total is not None and session.get("currency") else None


def _allowed(allowance: dict) -> dict | None:
    """The most a delegated allowance lets the token charge, as a Money dict; None when it names no amount."""
    if not isinstance(allowance.get("max_amount"), int) or not allowance.get("currency"):
        return None
    return fiat(allowance["max_amount"], allowance["currency"])
