"""Watch your x402 client: the SDK's hooks before and after each payment, the paid response, and what each records
in the `payment()` block.
"""

from __future__ import annotations

import base64
import json
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any, cast, overload

from linkhash.core.times import now_rfc3339

from ..._internal._channel_in_flight import refuse
from ..._internal._http import paying_client
from ..._internal._policy import attached
from ..._internal._reply import http_reply
from ..._internal.block._deciding import aauthorize, adeciding, authorize, decide, deciding, local_decision
from ..._internal.block._errors import NO_BLOCK, ONE_ATTEMPT
from ..._internal.block._refusing import refusal, refused_before
from ..._internal.block._state import _state
from ..._internal.picking._marks import mark
from ..._internal.vault._checks import checking
from ...spec.models import UNREADABLE_PRICE, holdable
from ...spec.outcome import ErrorCode
from . import _batch, _payment_id
from ._common import _atomic, _from_settle, log
from ._lookups import lookup_data
from ._outcome import sdk_refusal
from ._receipt import _Receipts

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    import httpx
    import requests
    from linkhash.core.signing import RecordSigner
    from x402 import x402Client, x402ClientSync
    from x402.http import x402HTTPClient, x402HTTPClientSync
    from x402.schemas import (
        AbortResult,
        PaymentCreatedContext,
        PaymentCreationContext,
        PaymentCreationFailureContext,
        PaymentPayload,
        PaymentPayloadV1,
        PaymentRequired,
        PaymentRequiredV1,
        PaymentResponseContext,
    )

    from ..._internal._policy import Policies
    from ..._internal.block._block_state import BlockState
    from ..._internal.vault._vault import Vault
    from ._common import HttpResponse, Requirements

_ATTACHED = "_provo_attached"  # on the x402 client: its hooks are Provo's already


@overload
def attach(
    signer: RecordSigner,
    client: x402ClientSync,
    session: requests.Session | None = None,
    *,
    policy: Policies,
    assets: dict | None = None,
    sdk_spend_controls: bool = True,
    vault: Vault | None = None,
    rpc: dict | None = None,
    **http_options: Any,
) -> requests.Session: ...
@overload
def attach(
    signer: RecordSigner,
    client: x402Client,
    session: None = None,
    *,
    policy: Policies,
    assets: dict | None = None,
    sdk_spend_controls: bool = True,
    vault: Vault | None = None,
    rpc: dict | None = None,
    **http_options: Any,
) -> httpx.AsyncClient: ...
def attach(
    signer: RecordSigner,
    client: x402Client | x402ClientSync,
    session: requests.Session | None = None,
    *,
    policy: Policies,
    assets: dict | None = None,
    sdk_spend_controls: bool = True,
    vault: Vault | None = None,
    rpc: dict | None = None,
    **http_options: Any,
) -> requests.Session | httpx.AsyncClient:
    """Attach Provo to your x402 client and return the HTTP client to pay through.

    An `x402ClientSync` gives a `requests.Session`; an async `x402Client` gives an `httpx.AsyncClient`. Attach each
    client once. Inside a `payment()` block, the SDK's hooks tell Provo what the seller asked for, what was signed and
    what the facilitator answered, and the block's end turns that into one receipt. One paid request per block: a second
    is stopped before signing.

    Args:
        signer: Your agent's receipt key, for example `LocalSigner(seed)`.
        client: Your x402 client, with your schemes registered and any SDK spend controls set.
        session: For an `x402ClientSync`, your own `requests.Session`; its adapter's retries and pool sizes are kept.
        policy: What decides every payment made through the client: what `provo.policy()` returned, a list of
            policies in the order they decide, or `provo.NO_POLICY`. Required.
        assets: Tokens outside the SDK's tables, as `{address: (symbol, decimals)}`.
        sdk_spend_controls: Keep the SDK's own spend controls on, recorded as a decision on each receipt. False turns
            them off on the client.
        vault: What `provo.vault()` made. Each signed payment is checked by the vault before it is sent. The vault
            countersigns it only if it is the payment the policy engine approved, signed with the approved key;
            otherwise it isn't sent.
        rpc: Each network's RPC URL, as `{network: url}`. When a facilitator's dry run of a payment fails without
            saying why, the payer's balance is read there, so a payer holding too little gets `insufficient_funds`
            rather than `counterparty_rejected`.
        **http_options: For requests, the SDK's adapter options; for httpx, `httpx.AsyncClient` options, for example
            `timeout=60`.

    Returns:
        The `requests.Session` or `httpx.AsyncClient` to pay through.

    Raises:
        TypeError: `client` isn't an x402 client, `session` or `http_options` can't be used, or `vault` isn't a vault.
        ValueError: The client is already attached.
    """
    from x402 import x402Client, x402ClientSync

    if not isinstance(client, (x402Client, x402ClientSync)):
        raise TypeError("pass an x402ClientSync (requests) or an x402Client (async, httpx)")
    if getattr(client, _ATTACHED, False):  # its hooks would refuse each other's payments
        raise ValueError("this x402 client is already attached: attach each client once")
    if (checks := checking(vault)) is not None:  # what the SDK signs, made readable to the vault
        checks.prepare("x402")
    policies = attached(policy, "x402.attach")
    if isinstance(client, x402Client):
        http = _attach_httpx(signer, client, session, assets, sdk_spend_controls, http_options, vault, rpc, policies)
    else:
        http = _attach_requests(signer, client, session, assets, sdk_spend_controls, http_options, vault, rpc, policies)
    _payment_id.register(client)  # x402's payment-identifier: the payment's key, where the seller declares it
    setattr(client, _ATTACHED, True)
    return http


def _attach_requests(
    signer: RecordSigner,
    client: x402ClientSync,
    session: requests.Session | None,
    assets: dict | None,
    sdk_spend_controls: bool,
    http_options: dict,
    vault: Vault | None = None,
    rpc: dict | None = None,
    policies: tuple = (),
) -> requests.Session:
    import requests
    from x402.http.clients.requests import x402HTTPAdapter

    from ..._internal._replay import requests_adapter

    session = session if session is not None else requests.Session()
    if not isinstance(session, requests.Session):
        raise TypeError("session must be a requests.Session")
    if any(isinstance(a, x402HTTPAdapter) for a in session.adapters.values()):
        raise TypeError("this session is already wrapped by the x402 SDK: pass a plain requests.Session")
    a = _Attachment(signer, assets, sdk_spend_controls, vault, rpc)
    a.policies = policies
    if not sdk_spend_controls:
        client.set_spend_controls(False)
    client.on_before_payment_creation(a._before)
    client.on_after_payment_creation(a._after)
    client.on_payment_creation_failure(a._failed)
    client.on_payment_response(a._response)

    # reads each reply itself (a request's own hooks= can't skip it); under the SDK's adapter, a 402 already in hand
    # answers its first request (_replay)
    class Adapter(x402HTTPAdapter, requests_adapter()):
        def send(self, request: requests.PreparedRequest, *args: Any, **kwargs: Any) -> requests.Response:
            response = super().send(request, *args, **kwargs)
            a._http_reader(response)
            return response

    adapter = Adapter(_http_client_sync(client, a), **{**_adapter_settings(session), **http_options})
    session.mount("https://", adapter)  # as the SDK's wrapRequestsWithPayment mounts its own
    session.mount("http://", adapter)
    mark(session, "x402", sync=True)
    return session


def _adapter_settings(session: requests.Session) -> dict:
    """The retries and pool sizes of the adapter session had for https://, kept on the paying one."""
    from requests.adapters import DEFAULT_POOLBLOCK, DEFAULT_POOLSIZE, HTTPAdapter

    mine = session.adapters.get("https://")
    if not isinstance(mine, HTTPAdapter):
        return {}
    return {  # requests keeps the pool's on private names: its defaults, should they go
        "max_retries": mine.max_retries,
        "pool_connections": getattr(mine, "_pool_connections", DEFAULT_POOLSIZE),
        "pool_maxsize": getattr(mine, "_pool_maxsize", DEFAULT_POOLSIZE),
        "pool_block": getattr(mine, "_pool_block", DEFAULT_POOLBLOCK),
    }


def _attach_httpx(
    signer: RecordSigner,
    client: x402Client,
    session: requests.Session | None,
    assets: dict | None,
    sdk_spend_controls: bool,
    http_options: dict,
    vault: Vault | None = None,
    rpc: dict | None = None,
    policies: tuple = (),
) -> httpx.AsyncClient:
    from x402.http.clients.httpx import x402AsyncTransport

    if session is not None:
        raise TypeError(
            "with the async x402Client, attach builds the httpx.AsyncClient (the SDK can't wrap "
            "an existing one): pass its options instead, e.g. attach(signer, client, timeout=60)"
        )
    a = _Attachment(signer, assets, sdk_spend_controls, vault, rpc)
    a.policies = policies
    if not sdk_spend_controls:
        client.set_spend_controls(False)

    async def before(
        ctx: PaymentCreationContext,
    ) -> AbortResult | None:  # async, so the SDK runs them inline (in the payment's context)
        return await a._abefore(ctx)

    async def after(ctx: PaymentCreatedContext) -> None:
        return await a._aafter(ctx)

    async def failed(ctx: PaymentCreationFailureContext) -> None:
        return a._failed(ctx)

    async def response(ctx: PaymentResponseContext) -> None:
        return a._response(ctx)

    client.on_before_payment_creation(before)
    client.on_after_payment_creation(after)
    client.on_payment_creation_failure(failed)
    client.on_payment_response(response)
    paying = _http_client_async(client, a)

    class Transport(x402AsyncTransport):  # reads each reply itself, whatever hooks the client has
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            reply = await super().handle_async_request(request)
            state = _state.get()
            a._read(reply, paid=state is not None and state.sent)  # httpx hands back the unpaid request
            return reply

    http = paying_client(lambda inner: Transport(paying, transport=inner), http_options)
    mark(http, "x402", sync=False)
    return http


class _Attachment(_Receipts):
    policies: tuple = ()  # what decides every payment made through it (attach(policy=…))

    def __init__(
        self,
        signer: RecordSigner,
        assets: dict | None,
        sdk_spend_controls: bool,
        vault: Vault | None = None,
        rpc: dict | None = None,
    ) -> None:
        self.signer, self.vault = signer, checking(vault)
        self.rpc = {str(k): v for k, v in (rpc or {}).items() if v}  # each network's RPC: a payer's balance, read
        self.assets = {k.lower(): v for k, v in (assets or {}).items()}
        self.sdk_spend_controls = bool(sdk_spend_controls)

    def _decide(self, state: BlockState, kind: str, reason: str | None = None) -> None:
        """Record the SDK's spend controls and payment policies as one of the block's decisions.

        An allow is recorded only when they are on; a refusal always. Section 3.5 of the receipt spec defines decisions.
        """
        if kind == "allow" and not self.sdk_spend_controls:
            return
        d = local_decision(kind, [reason] if reason else [])
        if kind == "deny":
            state.controls_denied = d["decisionId"]
        decide(state, d)

    def _before(self, ctx: PaymentCreationContext) -> AbortResult | None:
        steps = self._before_steps(ctx)
        try:
            asked = next(steps)
            while True:
                try:
                    answer = authorize(*asked[0], **asked[1])
                except BaseException as stopped:
                    steps.throw(stopped)
                    raise
                asked = steps.send(answer)
        except StopIteration as done:
            return done.value

    async def _abefore(self, ctx: PaymentCreationContext) -> AbortResult | None:
        """Run the before-payment hook for the async client, awaiting the policies."""
        steps = self._before_steps(ctx)
        try:
            asked = next(steps)
            while True:
                try:
                    answer = await aauthorize(*asked[0], **asked[1])
                except BaseException as stopped:
                    steps.throw(stopped)
                    raise
                asked = steps.send(answer)
        except StopIteration as done:
            return done.value

    def _before_steps(
        self, ctx: PaymentCreationContext
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, AbortResult | None]:
        """The before-payment hook's steps.

        Yields what `authorize()` is called with, `((state, amount), named)`, is sent its answer, and returns what the
        SDK is told.
        """
        from x402.schemas import AbortResult

        state = _state.get()
        if state is None:  # no block where this runs (a worker thread, say): not paid unrecorded
            return AbortResult(reason="provo: " + NO_BLOCK)
        if refused_before(state):  # its receipt says refused: a retry needs a block of its own
            return AbortResult(reason="provo: " + ONE_ATTEMPT)
        if state.sent or state.owner not in (None, self):
            return AbortResult(reason="provo: one paid request per payment() block")
        mine = object()  # claimed before signing, so a concurrent second request can't sign too
        if state.paying is None:
            state.paying = mine
        if state.paying is not mine:
            return AbortResult(reason="provo: one paid request per payment() block")
        state.owner = self
        self._decide(state, "allow", "x402 SDK spend controls: within")  # they run before hooks
        try:
            req = ctx.selected_requirements
            state.requirements = req
            resource = getattr(ctx.payment_required, "resource", None)
            state.resource_url = getattr(req, "resource", None) or (
                getattr(resource, "url", None) if resource else None
            )
            offer = self.offer_of(req, state)
            if offer["decimals"] is None:  # can't read the amount: don't pay what can't be recorded
                state.aborted = "unknown token decimals (declare it in assets=)"
                return AbortResult(reason="provo: unknown token decimals")
            if holdable(offer["amount"]) is None:
                state.aborted = UNREADABLE_PRICE
                return AbortResult(reason=f"provo: {UNREADABLE_PRICE}")
            host = urllib.parse.urlsplit(str(state.resource_url or state.url or "")).hostname
            state.payee_name = host
            if refuse(state, req) is not None:  # a named channel that can't pay these terms: nothing is signed
                return AbortResult(reason=f"provo: {state.aborted}")
            if req.scheme == _batch.SCHEME and not state.quote:
                # a batch-settlement payment spends a channel's deposit by voucher: what's decided is a deposit, at
                # what it moves: before a vault signs it (the vault's signer asks), else once the scheme has signed
                # it (_after); a voucher alone spends what was decided
                state.decide_deposit = lambda atomic: deciding(self._decide_deposit(state, req, atomic))
                return None
            # the policies, at the most this can charge (exact: the price; upto: its maximum)
            refused = yield (
                (state, offer["amount"]),
                {
                    "rail": "x402",
                    "signer": self.signer,
                    "url": state.url or state.resource_url,
                    "offer": offer,
                    "payee_id": req.pay_to,
                    "payee_name": host,
                    "instrument": {"id": str(req.network), "type": "x402"},
                },
            )
            if refused:
                return AbortResult(reason="provo: " + refused)
            if state.quote:  # a quote stops here: the offer is known, nothing is signed
                state.quoted = True
                return AbortResult(reason="provo: a quote, not a payment")
        except Exception as e:
            log.exception("before-payment hook failed; payment aborted")
            state.aborted = f"provo error before payment ({type(e).__name__})"
            return AbortResult(reason="provo: error")
        return None

    def _after(self, ctx: PaymentCreatedContext) -> None:
        state = _state.get()
        if state is None:
            return None
        req = state.requirements
        if req is not None and req.scheme == _batch.SCHEME:
            deciding(self._batch(state, req, ctx.payment_payload))  # a deposit refused raises: nothing is sent
        self._checked(state, req, ctx.payment_payload)  # the vault's word, or nothing is sent
        return self._sent(state, req, ctx.payment_payload)

    async def _aafter(self, ctx: PaymentCreatedContext) -> None:
        """Run the after-payment hook for the async client, awaiting the policies and the vault."""
        state = _state.get()
        if state is None:
            return None
        req = state.requirements
        if req is not None and req.scheme == _batch.SCHEME:
            await adeciding(self._batch(state, req, ctx.payment_payload))  # refused, it raises: nothing is sent
        await self._achecked(state, req, ctx.payment_payload)  # the vault's word, or nothing is sent
        return self._sent(state, req, ctx.payment_payload)

    def _sent(self, state: BlockState, req: Requirements | None, payload: PaymentPayload | PaymentPayloadV1) -> None:
        """Record what the receipt and a later lookup need of a payment that is checked and about to be sent."""
        try:
            state.sent, state.submitted_at = True, now_rfc3339()
            # no requirements (no before-payment hook ran) raises here as it did, and is logged
            state.lookup = {"amountAtomic": str(_atomic(cast("Requirements", req)))}
            if state.batch is None:  # a batch payment is looked up by its channel, which its receipts name
                state.lookup.update(lookup_data(payload))
        except Exception:
            log.exception("after-payment hook failed (payment continues)")
        return None

    def _checked(self, state: BlockState, req: Requirements | None, payload: PaymentPayload | PaymentPayloadV1) -> None:
        """Have the vault check a signed payment before it is sent.

        The vault countersigns it only if it is the payment the policy engine approved. Otherwise the SDK is stopped
        before anything is sent, and the receipt says why.
        """
        vault = self.vault
        if vault is None or req is None:  # this hook checks only with a vault
            return
        try:
            vault.check_x402(req, _signed(payload), deposit_channel=state.deposit_channel)
        except Exception as e:
            state.aborted = f"not sent: {e}"[:300]
            raise

    async def _achecked(
        self, state: BlockState, req: Requirements | None, payload: PaymentPayload | PaymentPayloadV1
    ) -> None:
        vault = self.vault
        if vault is None or req is None:  # this hook checks only with a vault
            return
        try:
            await vault.acheck_x402(req, _signed(payload), deposit_channel=state.deposit_channel)
        except Exception as e:
            state.aborted = f"not sent: {e}"[:300]
            raise

    def _decide_deposit(
        self, state: BlockState, req: Requirements, atomic: int
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, str | None]:
        """Ask the policies about what a channel's deposit moves, before it is signed.

        Returns the refusal, or None. Yields what `authorize()` is called with and is sent its answer, as `deciding()`
        runs it.
        """
        if state.deposit_decided:
            return None
        state.deposit_decided = True
        amount = self._money(atomic, req)
        offer = self.offer_of(req, state)
        return (
            yield (
                (state, amount),
                {
                    "rail": "x402",
                    "signer": self.signer,
                    "url": state.url or state.resource_url,
                    "offer": {**offer, "amount": amount},
                    "payee_id": req.pay_to,
                    "payee_name": state.payee_name,
                    "instrument": {"id": str(req.network), "type": "x402"},
                },
            )
        )

    def _batch(
        self, state: BlockState, req: Requirements, payload: PaymentPayload | PaymentPayloadV1
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, None]:
        """Record a signed, unsent batch-settlement payment for its receipts.

        A deposit is decided by the policies, which can stop the SDK before anything is sent. Yields the steps
        `deciding()` runs.
        """
        found = _batch.step(cast("dict", payload.payload if hasattr(payload, "payload") else payload))
        if found is None:
            state.aborted = "a batch-settlement payment Provo can't read (no voucher or channel)"
            raise ValueError("provo: " + state.aborted)
        state.batch = {**found, "escrow": _batch.contract()}
        if found["deposit"] is not None:
            if state.deposit_channel is None:
                state.deposit_channel = found["channelId"]
            if (yield from self._decide_deposit(state, req, found["deposit"])):  # or decided before a vault signed
                raise refusal(state)

    def _failed(self, ctx: PaymentCreationFailureContext) -> None:
        """Record that the SDK couldn't create the payment, for example because your signer refused.

        The receipt names what raised. Its message goes to the log only.
        """
        state = _state.get()
        if state is not None and ctx.error is not None and state.creation_error is None:
            state.creation_error = type(ctx.error).__name__
            log.debug("no x402 payment was created: %s: %s", type(ctx.error).__name__, ctx.error)
        return None  # nothing recovered: the SDK raises it

    def _response(self, ctx: PaymentResponseContext) -> None:
        state = _state.get()
        try:
            if state is not None and ctx.settle_response is not None and state.settle is None:
                state.settle = _from_settle(ctx.settle_response.model_dump(by_alias=True))
        except Exception:
            log.exception("payment-response hook failed (not raised)")
        return None

    def _http_reader(
        self, resp: requests.Response, *_args: object, **_kwargs: object
    ) -> None:  # requests: x402 v1 (no SDK hook) and v2 alike
        h = resp.request.headers
        self._read(resp, paid=bool(h.get("X-PAYMENT") or h.get("PAYMENT-SIGNATURE")))

    def _read(self, resp: HttpResponse, paid: bool) -> None:
        state = _state.get()
        try:
            if state is None or state.owner is not self:
                return None
            state.response, state.reply = resp, http_reply(resp)  # the reply, for your own block too
            if state.settle is not None or not paid:
                return None
            raw = resp.headers.get("X-PAYMENT-RESPONSE") or resp.headers.get("PAYMENT-RESPONSE")
            if raw:
                state.settle = _from_settle(json.loads(base64.b64decode(raw)))
                if state.batch is not None:
                    state.batch["unread"] = True  # the SDK couldn't read it, so it doesn't move its total on
        except Exception:
            log.exception("HTTP reader failed (not raised)")
        return None


def _sdk_reports(
    a: _Attachment,
) -> tuple[
    Callable[[PaymentRequired | PaymentRequiredV1, str], None],
    Callable[[PaymentRequired | PaymentRequiredV1, Exception], None],
    Callable[[PaymentRequired | PaymentRequiredV1, Exception], None],
]:
    """Return the `(asked, refused, aborted)` callbacks the SDK's HTTP client calls before signing.

    They write to the block's state, so the SDK's refusals (a `NoMatchingRequirementsError`, a hook's abort) become
    receipts.
    """

    def asked(payment_required: PaymentRequired | PaymentRequiredV1, request_url: str) -> None:
        state = _state.get()
        if state is not None and request_url and state.url is None:  # what the caller requested (intent.to.url)
            state.url = str(request_url)
        if state is not None and getattr(payment_required, "accepts", None):
            if state.owner is None:
                state.owner = a
            if state.first_option is None:
                state.first_option = payment_required.accepts[0]
            resource = getattr(payment_required, "resource", None)
            if state.resource_url is None:
                state.resource_url = getattr(resource, "url", None) if resource else None

    def refused(payment_required: PaymentRequired | PaymentRequiredV1, e: Exception) -> None:
        state = _state.get()
        if state is not None:
            state.refused = str(e)
            code, reason = sdk_refusal(str(e))
            if code is ErrorCode.POLICY_DENIED:
                a._decide(state, "deny", reason)
            if state.requirements is None:
                state.requirements = state.first_option or payment_required.accepts[0]

    def aborted(payment_required: PaymentRequired | PaymentRequiredV1, e: Exception) -> None:
        """Record a before-payment hook's `AbortResult`.

        Provo's own hooks say why when they stop a payment; any other hook is yours, and your policy refused it.
        """
        state = _state.get()
        reason = str(getattr(e, "reason", "") or e)
        if state is None or reason.startswith("provo:") or state.refused is not None or state.sent:
            return
        state.refused, state.refused_by = reason, "x402_hook"
        a._decide(state, "deny", "a before-payment hook you registered: " + reason[:200])
        if state.requirements is None:
            state.requirements = state.first_option or payment_required.accepts[0]

    return asked, refused, aborted


def _http_client_sync(client: x402ClientSync, a: _Attachment) -> x402HTTPClientSync:
    """Return the SDK's HTTP client for your `x402ClientSync`, reporting to Provo before signing.

    Its errors are raised unchanged.
    """
    from x402.http import x402HTTPClientSync
    from x402.schemas.errors import NoMatchingRequirementsError, PaymentAbortedError

    asked, refused, aborted = _sdk_reports(a)

    class ProvoHTTPClientSync(x402HTTPClientSync):
        def handle_payment_required(
            self, payment_required: PaymentRequired | PaymentRequiredV1, request_url: str
        ) -> dict[str, str] | None:
            asked(payment_required, request_url)
            return super().handle_payment_required(payment_required, request_url)

        def create_payment_payload(
            self, payment_required: PaymentRequired | PaymentRequiredV1
        ) -> PaymentPayload | PaymentPayloadV1:
            try:
                return super().create_payment_payload(payment_required)
            except NoMatchingRequirementsError as e:
                refused(payment_required, e)
                raise
            except PaymentAbortedError as e:
                aborted(payment_required, e)
                raise

    return ProvoHTTPClientSync(client)


def _http_client_async(client: x402Client, a: _Attachment) -> x402HTTPClient:
    """Return the SDK's HTTP client for your async `x402Client`, as `_http_client_sync` does."""
    from x402.http import x402HTTPClient
    from x402.schemas.errors import NoMatchingRequirementsError, PaymentAbortedError

    asked, refused, aborted = _sdk_reports(a)

    class ProvoHTTPClient(x402HTTPClient):
        async def handle_payment_required(
            self, payment_required: PaymentRequired | PaymentRequiredV1, request_url: str
        ) -> dict[str, str] | None:
            asked(payment_required, request_url)
            return await super().handle_payment_required(payment_required, request_url)

        async def create_payment_payload(
            self, payment_required: PaymentRequired | PaymentRequiredV1
        ) -> PaymentPayload | PaymentPayloadV1:
            try:
                return await super().create_payment_payload(payment_required)
            except NoMatchingRequirementsError as e:
                refused(payment_required, e)
                raise
            except PaymentAbortedError as e:
                aborted(payment_required, e)
                raise

    return ProvoHTTPClient(client)


def _signed(payload: PaymentPayload | PaymentPayloadV1) -> dict:
    """What the scheme signed, from the SDK's payment payload."""
    return cast("dict", payload.payload if hasattr(payload, "payload") else payload)
