"""`attach()` and `attach_mcp()`: watch your UCP checkout calls and record each in the `payment()` block.

Over REST through an httpx client's event hooks; over MCP by wrapping an MCP session's `call_tool`."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, cast

from linkhash.core.parse import dict_at
from linkhash.core.times import now_rfc3339

from ..._internal._caps import Cap
from ..._internal._caps import caps as _caps
from ..._internal._caps import over as _over
from ..._internal._checkout import _json, watch
from ..._internal._header_key import header_key
from ..._internal._policy import attached
from ..._internal._reply import Reply, http_reply, mcp_object, mcp_reply
from ..._internal.block._deciding import adeciding, deny
from ..._internal.block._errors import NO_BLOCK, NoPaymentBlock, OnePaymentPerBlock
from ..._internal.block._receipts import fiat
from ..._internal.block._refusing import refusal
from ..._internal.block._state import claim, current, governed, joins
from ..._internal.picking._marks import attach_once, before_credential, mark
from ...spec.outcome import FinalityClass
from ._ap2 import _jws_header, _keys, _verified, checkout_jwt, require_sdk
from ._common import (
    ATTACHMENT,
    MCP_NOT_PROCESSED,
    MCP_TOOLS,
    RAIL,
    SESSIONS,
    MandateRequired,
    MerchantAuthorizationInvalid,
    _is_checkout,
    _payee,
    _sha256_b64url,
    _total,
    log,
)
from ._models import require
from ._receipt import _origin, _Receipts, decided_terms

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Mapping
    from decimal import Decimal

    import httpx
    from linkhash.core.signing import RecordSigner

    from ..._internal._policy import Policies
    from ..._internal.block._block_state import BlockState
    from ..._internal.picking._marks import McpSession
    from ._ap2 import BusinessKeys


def _need_ap2(business_keys: BusinessKeys | Callable[..., BusinessKeys | None] | None, where: str) -> None:
    """Raise ImportError before any call when business keys are given but AP2's SDK, which checks them, is missing."""
    if callable(business_keys) or _keys(business_keys):
        require_sdk(f"{where} with business_keys")


def attach[C: httpx.Client | httpx.AsyncClient](
    signer: RecordSigner,
    http: C,
    *,
    policy: Policies,
    finality: dict | None = None,
    business_keys: BusinessKeys | Callable[[str], BusinessKeys | None] | None = None,
    max_amount_per_payment: Mapping[str, str | Decimal] | Cap | None = None,
) -> C:
    """Watch the UCP checkout calls made through `http` and return it.

    `http` is your own client to the business, its tokenizer, or both. Attach every client you check out through.
    Each completed (or canceled) checkout inside a `payment()` block gets one signed receipt. If your complete
    request has no idempotency key, Provo sets it to the block's. The payment credential and buyer details are
    never recorded.

    Args:
        signer: The agent's receipt key.
        http: An `httpx.Client` or `httpx.AsyncClient`.
        policy: What decides every payment made through `http`: what `provo.policy()` returned, a list of them in
            the order they decide, or `provo.NO_POLICY` to pay with none.
        finality: How final a completed checkout is, by the selected instrument's `handler_id`, for example
            `{"crypto_handler": "irreversible"}`. Any other handler is `reversible_window` (a card's chargeback
            window).
        business_keys: The business's public keys (its profile's `keys[]`, as JWK dicts), to check its signature
            on each checkout (UCP's AP2 extension). Or a function given the checkout's URL that returns the keys
            (None for no check). It is called once per payment, so one client can serve many businesses and
            rotated keys are picked up.
        max_amount_per_payment: UCP's own cap per payment, as `{currency: amount}` (for example `{"USD": "100"}`),
            optionally with `"default": amount` for other currencies. A checkout over it, or in a currency it
            doesn't cover, is refused (policy_blocked) before its credential is asked for.

    Returns:
        `http`, now watched.

    Raises:
        ImportError: UCP's SDK (ucp-sdk) is not installed, or `business_keys` is given and AP2's SDK is not.
        TypeError: `policy` is not a policy.
        ValueError: `http` is already attached, or `max_amount_per_payment` is malformed.
    """
    import httpx

    require("ucp.attach")
    _need_ap2(business_keys, "ucp.attach")
    attach_once(http, RAIL)
    a = _Attachment(signer, finality, business_keys, "rest", caps=_caps(max_amount_per_payment))
    a.policies = attached(policy, "ucp.attach")
    watch(http, a._http_request, a._http_response, a._wants_body)
    setattr(http, ATTACHMENT, a)
    before_credential(http, a.before_credential)
    return mark(http, RAIL, sync=isinstance(http, httpx.Client), transport="rest")  # for provo.discover


def attach_mcp[S: McpSession](
    signer: RecordSigner,
    session: S,
    *,
    policy: Policies,
    finality: dict | None = None,
    business_keys: BusinessKeys | Callable[[str | None], BusinessKeys | None] | None = None,
    business: str | None = None,
    max_amount_per_payment: Mapping[str, str | Decimal] | Cap | None = None,
) -> S:
    """Watch the UCP checkout tools called through an MCP session and return it.

    Wraps the session's `call_tool`. An error raised by `complete_checkout` is recorded as `settlement_unknown`
    unless its JSON-RPC code says the request was never processed, since MCP's -32000 covers both a closed
    connection and UCP's protocol errors.

    Args:
        signer: The agent's receipt key.
        session: An MCP client session, or anything with an async `call_tool(name, arguments, ...)`, such as the
            MCP SDK's `ClientSession` or `Client`.
        policy: As for `attach()`.
        finality: As for `attach()`.
        business_keys: As for `attach()`. A function is given None, since an MCP checkout has no URL.
        business: The URL of the business whose MCP server the session is connected to. Each receipt names it as
            whom it pays (`intent.to.url`, `railDetail.business`), which a policy's merchant allowlist matches.
            Without it `intent.to` names only the session, and an allowlist refuses the payment.
        max_amount_per_payment: As for `attach()`.

    Returns:
        `session`, now watched.

    Raises:
        ImportError: UCP's SDK (ucp-sdk) is not installed, or `business_keys` is given and AP2's SDK is not.
        TypeError: `session` has no `call_tool`, or `policy` is not a policy.
        ValueError: `business` is not a URL, or the session is already attached.
    """
    require("ucp.attach_mcp")
    _need_ap2(business_keys, "ucp.attach_mcp")
    if not callable(getattr(session, "call_tool", None)):
        raise TypeError("pass an MCP client session (with an async call_tool)")
    if business is not None and _origin(business) is None:
        raise ValueError("business: the business's URL (https://...), where its MCP server is")
    attach_once(session, RAIL)
    a = _Attachment(
        signer, finality, business_keys, "mcp", business=_origin(business), caps=_caps(max_amount_per_payment)
    )
    a.policies = attached(policy, "ucp.attach_mcp")
    # the session's own call_tool, with whatever more than McpSession's it takes (no arguments, a timeout, ...)
    original = cast("Callable[..., Awaitable[Any]]", session.call_tool)

    async def call_tool(name: str, arguments: dict | None = None, *args: Any, **kwargs: Any) -> Any:
        kind, sid = _mcp_kind(name, arguments)
        arguments = await adeciding(a._mcp_request(kind, sid, arguments))  # the policies awaited, not waited on
        try:
            result = await original(name, arguments, *args, **kwargs)
        except Exception as e:
            a._mcp_error(kind, sid, e)
            raise
        a._mcp_result(kind, sid, result)
        return result

    session.call_tool = call_tool
    setattr(session, ATTACHMENT, a)
    before_credential(session, a.before_credential)
    return mark(session, RAIL, sync=False, transport="mcp")


def _kind(url: httpx.URL) -> tuple[str, str | None]:
    """(what the call is, the checkout id) from a REST path."""
    parts = [p for p in url.path.split("/") if p]
    if parts and parts[-1] == "tokenize":
        return "tokenize", None
    if SESSIONS not in parts:
        return "other", None
    rest = parts[parts.index(SESSIONS) + 1 :]
    if not rest:
        return "session", None
    if len(rest) == 2 and rest[1] in ("complete", "cancel"):
        return rest[1], rest[0]
    return "session", rest[0]


def _mcp_kind(name: str, arguments: dict | None) -> tuple[str, str | None]:
    """(what the call is, the checkout id) from an MCP tool call."""
    kind = MCP_TOOLS.get(name, "other")
    sid = (arguments or {}).get("id") if isinstance(arguments, dict) else None
    return kind, str(sid) if sid else None


def _session_url(url: httpx.URL, session_id: str) -> str:
    """The checkout's own URL (Get Checkout asks again), without the query."""
    path = url.path
    cut = path.index(SESSIONS) + len(SESSIONS)
    return f"{url.scheme}://{url.netloc.decode()}{path[:cut]}/{session_id}"


def _body(request: httpx.Request) -> dict:
    try:
        body = json.loads(request.content or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _signed(checkout: dict | None) -> bool:
    """The business signed this checkout (ap2.merchant_authorization): UCP's AP2 extension is on for it."""
    return isinstance(checkout, dict) and bool(dict_at(checkout, "ap2").get("merchant_authorization"))


def _instrument(body: dict) -> dict:
    """The selected instrument's handler and types (never its credential), from any body: {} when it names none."""
    instruments = dict_at(body, "payment").get("instruments")
    picked = [i for i in instruments if isinstance(i, dict)] if isinstance(instruments, list) else []
    i = next((i for i in picked if i.get("selected")), picked[0] if picked else {})
    credential, display = dict_at(i, "credential"), dict_at(i, "display")
    found = {
        "handlerId": i.get("handler_id"),
        "instrumentType": i.get("type"),
        "credentialType": credential.get("type"),
        "instrumentBrand": display.get("brand"),
        "instrumentLast4": display.get("last_digits") or display.get("last4"),
    }
    found.update(_x402_credential(credential.get("token")))
    return found


def _x402_credential(token: object) -> dict:
    """A credential that is a signed x402 payment (a crypto handler's): who signed it, and what it
    authorizes (network, token, payee, amount, nonce). Never the signature."""
    import base64

    if not isinstance(token, str) or len(token) > 16384:
        return {}
    try:
        p = json.loads(base64.b64decode(token + "=" * (-len(token) % 4)))
    except (ValueError, TypeError):
        return {}
    if not isinstance(p, dict) or "x402Version" not in p:
        return {}
    payload, accepted = dict_at(p, "payload"), dict_at(p, "accepted")
    if isinstance(payload.get("permit2Authorization"), dict):  # Permit2: the token's amount, to the witness's payee
        auth = payload["permit2Authorization"]
        permitted, witness = dict_at(auth, "permitted"), dict_at(auth, "witness")
        method, to, value, expires = "permit2", witness.get("to"), permitted.get("amount"), auth.get("deadline")
    else:  # EIP-3009
        auth = dict_at(payload, "authorization")
        method, to, value, expires = "eip3009", auth.get("to"), auth.get("value"), auth.get("validBefore")
    try:
        expires = int(expires) if expires else None
    except (TypeError, ValueError):
        expires = None
    found = {
        "x402Payer": auth.get("from"),
        "x402Network": accepted.get("network") or p.get("network"),
        "x402Asset": accepted.get("asset"),
        "x402PayTo": to or accepted.get("payTo"),
        "x402AmountAtomic": str(value) if value is not None else None,
        "x402Nonce": str(auth["nonce"]) if auth.get("nonce") is not None else None,
        "x402ValidBefore": expires,
    }
    if found["x402Nonce"]:
        found["x402TransferMethod"] = method
    return {k: v for k, v in found.items() if v is not None}


def _signature(headers: httpx.Headers) -> dict:
    """The request signature's key id and tag (RFC 9421 Signature-Input), if the request was signed."""
    found = headers.get("Signature-Input") or ""
    keyid = re.search(r';keyid="([^"]*)"', found)
    tag = re.search(r';tag="([^"]*)"', found)
    return {"signatureKeyId": keyid.group(1) if keyid else None, "signatureTag": tag.group(1) if tag else None}


class _Attachment(_Receipts):
    policies: tuple = ()  # what decides every payment made through it (attach(policy=…))

    def __init__(
        self,
        signer: RecordSigner,
        finality: dict | None,
        business_keys: BusinessKeys | Callable[..., BusinessKeys | None] | None,
        transport: str,
        business: str | None = None,
        caps: Cap | None = None,
    ) -> None:
        self.signer, self.transport, self.business, self.caps = signer, transport, business, caps
        self.finality = {k: FinalityClass(v) for k, v in (finality or {}).items()}
        if callable(business_keys):
            self._key_source, self.keys = business_keys, {}
        else:
            self._key_source, self.keys = None, _keys(business_keys)

    def keys_now(self, state: BlockState | None, url: str | None) -> dict:
        """Return the business's keys for this payment: as given, or what your function returns for the URL.

        The function is called once per payment, so all of one payment's checks use the same keys."""
        if self._key_source is None:
            return self.keys
        if state is None:
            return _keys(self._key_source(url))
        if state.ucp.keys is None:
            state.ucp.keys = {}
        held = state.ucp.keys
        if id(self) not in held:
            held[id(self)] = _keys(self._key_source(url))
        return held[id(self)]

    def _http_request(
        self, request: httpx.Request
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, None]:
        """Before a request leaves: the steps deciding() runs (they ask the policies where a payment is decided)."""
        state = current()
        kind, sid = _kind(request.url)
        if state is None:
            if kind == "complete" and request.method == "POST":  # a payment where no block is open: not sent
                raise NoPaymentBlock(NO_BLOCK)
            return
        if request.method != "POST" and kind != "session":
            return
        where = _session_url(request.url, sid) if sid else None
        key = request.headers.get("Idempotency-Key")
        if kind in ("complete", "cancel") and request.method == "POST" and not key and self._mine(state):
            key = request.headers["Idempotency-Key"] = header_key(state.key)[:255]
        if kind == "session" and request.method in ("POST", "PUT", "PATCH"):  # create or update: what you chose
            self._chosen(state, _body(request))
        if request.method == "POST":
            yield from self.call_steps(state, kind, sid, _body(request), where, key, _signature(request.headers))
            if kind == "complete" and state.owner is self:
                state.ucp.request = request  # an error raised for it can say it never left

    @staticmethod
    def _wants_body(response: httpx.Response) -> bool:
        return current() is not None and _kind(response.request.url)[0] in ("session", "complete", "cancel")

    def _http_response(self, response: httpx.Response) -> None:
        state = current()
        if state is None:
            return
        kind, sid = _kind(response.request.url)
        if kind not in ("session", "complete", "cancel"):
            return  # not a checkout reply (its body may not even be read)
        body = _json(response)
        where = _session_url(response.request.url, body["id"]) if _is_checkout(body) else None
        self._reply(state, kind, sid, response.status_code, body, where, http_reply(response))

    def _mcp_request(
        self, kind: str, sid: str | None, arguments: dict | None
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, dict | None]:
        """Before a tool is called: the steps deciding() runs, returning the arguments to call it with."""
        state = current()
        if state is None and kind == "complete":  # a payment where no block is open: not sent
            raise NoPaymentBlock(NO_BLOCK)
        if state is None or kind == "other":
            return arguments
        if self.business and state.ucp.business is None:  # the business the session is connected to: whom it pays
            state.ucp.business = self.business
        arguments = dict(arguments or {})
        meta = dict(arguments.get("meta") or {})
        if kind in ("complete", "cancel") and not meta.get("idempotency-key") and self._mine(state):
            meta["idempotency-key"] = state.key[:255]
            arguments["meta"] = meta
        checkout = arguments.get("checkout")
        body = checkout if isinstance(checkout, dict) else {}
        if kind == "session":  # create or update: the instrument you chose, if it names one
            self._chosen(state, body)
        if kind != "session" or sid is None:  # create, complete, cancel: what a REST POST would carry
            yield from self.call_steps(state, kind, sid, body, None, meta.get("idempotency-key"), {})
        return arguments

    def _mcp_result(self, kind: str, sid: str | None, result: object) -> None:
        state = current()
        if state is None or kind == "other":
            return
        body, failed = mcp_object(result), getattr(result, "is_error", None) or getattr(result, "isError", None)
        status = 500 if failed else 200  # it ran, and failed; or it answered
        self._reply(state, kind, sid, status, body if isinstance(body, dict) else {}, None, mcp_reply(result))

    def _mcp_error(self, kind: str, sid: str | None, error: Exception) -> None:
        state = current()
        if state is None or kind not in ("complete", "cancel"):
            return
        code = getattr(error, "code", None)
        if isinstance(code, int) and state.owner is self and state.ucp.session_id == sid:
            state.ucp.mcp_code = code
            if code in MCP_NOT_PROCESSED:  # refused as a request: it never ran (railDetail.mcpErrorCode says why)
                state.ucp.reply = {"status": 400, "body": {}}

    def _mine(self, state: BlockState) -> bool:
        return state.owner in (None, self) and not state.sent

    def call_steps(
        self,
        state: BlockState,
        kind: str,
        sid: str | None,
        body: dict,
        where: str | None,
        key: str | None,
        signature: dict,
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, None]:
        """Record a call about to go out, and raise to stop it when it mustn't go. Runs as steps under `deciding()`."""
        if kind in ("complete", "cancel") and (state.sent or state.owner not in (None, self)):
            raise OnePaymentPerBlock(f"one payment per payment() block: this {kind} wasn't sent")
        if kind in ("complete", "cancel") and sid:
            # what's checked and recorded is the checkout being completed, not the last one seen
            state.ucp.session = (state.ucp.sessions or {}).get(sid) or {}
            state.ucp.authorization = (state.ucp.auths or {}).get(sid)
        if kind == "complete":
            # what would pay, read before anything decides: a complete refused here records it too
            state.ucp.instrument = _instrument(body)
            self.check_authorization(state, sid, where)  # the business's signature first: a bad one says so
        if kind in ("tokenize", "complete"):
            self._check_negotiated(state, kind, sid, body, where)
        if self._over_cap(state, kind, sid, body, where) or (
            yield from self._check_policies(state, kind, sid, body, where)
        ):
            raise refusal(state)  # before the token is issued, or complete is sent
        try:
            if kind == "tokenize":
                limits = dict_at(body, "usage_limits")
                binding = dict_at(body, "binding")
                state.ucp.token = {
                    "tokenMaxMinor": limits.get("max_amount"),
                    "tokenCurrency": limits.get("currency"),
                    "tokenExpiresAt": limits.get("expires_at"),
                    "tokenBindingType": binding.get("type"),
                    "tokenBindingId": binding.get("id"),
                }
            elif kind in ("complete", "cancel"):
                claim(state, self)
                state.ucp.call, state.ucp.session_id, state.ucp.idempotency_key = kind, sid, key
                state.ucp.reply = None  # an earlier call's reply (a cancel's, say) isn't this one's
                state.ucp.mcp_code = None
                if where:
                    state.ucp.session_url = where
                state.ucp.signature = signature
                if kind == "complete":
                    mandate = (
                        (body.get("ap2") or {}).get("checkout_mandate") if isinstance(body.get("ap2"), dict) else None
                    )
                    if isinstance(mandate, str) and mandate:
                        state.ucp.checkout_mandate = _sha256_b64url(mandate.split("~")[0])
                    state.sent, state.submitted_at = True, now_rfc3339()
        except Exception:
            log.exception("UCP request hook failed (not raised)")

    def _reply(
        self, state: BlockState, kind: str, sid: str | None, status: int, body: object, where: str | None, reply: Reply
    ) -> None:
        try:
            if kind == "session" and 200 <= status < 300 and _is_checkout(body):
                self.saw_checkout(state, body, where)
            if kind in ("complete", "cancel") and state.owner is self and state.ucp.session_id in (None, sid):
                state.reply = reply  # the reply, for your own block too
                state.ucp.reply = {"status": status, "body": body if isinstance(body, dict) else {}}
                if 200 <= status < 300 and _is_checkout(body) and not state.ucp.session:
                    state.ucp.session = body  # none seen before complete: its reply says what was offered
        except Exception:
            log.exception("UCP response hook failed (not raised)")

    def saw_checkout(self, state: BlockState, checkout: dict, where: str | None) -> None:
        """Keep the business's latest checkout, and whether its signature holds, by the checkout's id.

        Complete is then checked against its own checkout."""
        cid = str(checkout.get("id"))
        info = self.authorization_of(checkout, self.keys_now(state, where))
        if state.ucp.sessions is None:
            state.ucp.sessions = {}
        state.ucp.sessions[cid] = checkout
        if state.ucp.auths is None:
            state.ucp.auths = {}
        state.ucp.auths[cid] = info
        if state.ucp.session_id in (None, cid):
            state.ucp.session, state.ucp.authorization = checkout, info
            if state.ucp.instrument is None:  # none named in this block: the instrument the checkout carries
                self._chosen(state, checkout)
        # the checkout's own transport: a handler's tokenizer may be called over REST while the checkout is on MCP
        if state.ucp.transport is None:
            state.ucp.transport = self.transport
        if where and state.ucp.session_url is None:
            state.ucp.session_url = where

    @staticmethod
    def _chosen(state: BlockState, body: dict) -> None:
        """Record the instrument a body names in `payment.instruments`, before anything decides.

        So a checkout refused before complete still says what would have paid. Complete's own body replaces it."""
        found = _instrument(body)
        if found.get("handlerId") or found.get("instrumentType"):
            state.ucp.instrument = found

    def authorization_of(self, checkout: dict, keys: dict) -> dict | None:
        """Return the checkout's signature as `{"kid", "verified", "hash"}`, or None when it isn't signed.

        `verified` is None when no keys are given. A signature that can't be read doesn't verify."""
        auth = dict_at(checkout, "ap2").get("merchant_authorization")
        if not auth:
            return None
        try:
            kid, hashed = _jws_header(auth).get("kid"), _sha256_b64url(checkout_jwt(checkout))
        except Exception:  # not a detached JWS Provo can read: it can't hold
            return {"kid": None, "verified": False if keys else None, "hash": None}
        verified = bool(_verified(checkout, keys)) if keys else None  # None: no keys given, nothing checked
        return {"kid": kid, "verified": verified, "hash": hashed}

    def _check_negotiated(self, state: BlockState, kind: str, sid: str | None, body: dict, where: str | None) -> None:
        """Raise `MandateRequired` for a signed checkout whose mandates aren't closed yet.

        Under UCP's AP2 extension, a checkout is paid only in AP2's order: `ucp.mandates()` closes the mandates, your
        credential provider checks the payment mandate before it issues the token, then complete goes. UCP requires
        a completion without mandates to fail, so until then the token isn't asked for and complete isn't sent."""
        if kind == "tokenize":
            binding = dict_at(body, "binding")
            sid = binding.get("id") if isinstance(binding.get("id"), str) else None
        checkout = (state.ucp.sessions or {}).get(sid) if sid else state.ucp.session
        if not _signed(checkout) or state.mandate_token:
            return  # not under UCP's AP2 extension, or its mandates are closed (ucp.mandates())
        if state.mandates:
            reason = (
                "mandate_required: the checkout negotiated UCP's AP2 extension: close the user's mandates for it "
                "first (ucp.mandates()), and hand the payment mandate to your credential provider, which checks it "
                "before it issues the payment token (AP2)"
            )
        else:
            reason = (
                "mandate_required: the checkout negotiated UCP's AP2 extension (the business signed it), and no "
                "mandate is open: UCP lets nothing complete it without the user's mandates"
            )
        claim(state, self)
        if sid and state.ucp.session_id is None:
            state.ucp.session_id = sid
        if where and state.ucp.session_url is None:
            state.ucp.session_url = where
        state.ucp.refused = reason
        raise MandateRequired(reason)

    def check_authorization(self, state: BlockState, sid: str | None, where: str | None) -> None:
        """Raise `MerchantAuthorizationInvalid` unless the checkout's signature verifies, when keys are given.

        An unsigned or unreadable signature is refused like a bad one."""
        if not self.keys_now(state, where or state.ucp.session_url):
            return
        auth = state.ucp.authorization
        if auth is None or auth["verified"] is not True:
            if auth is None:
                reason = "merchant_authorization_missing: the business's keys were given, but the checkout isn't signed"
            else:
                reason = "merchant_authorization_invalid: the business's signature on the checkout didn't verify"
            claim(state, self)
            if state.ucp.session_id is None:
                state.ucp.session_id = sid
            if where and state.ucp.session_url is None:
                state.ucp.session_url = where
            state.ucp.refused = reason
            raise MerchantAuthorizationInvalid(reason)

    def _check_policies(
        self, state: BlockState, kind: str, sid: str | None, body: dict, where: str | None
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, str | None]:
        """Ask this client's policies about the most this checkout can charge; return their refusal, or None.

        The amount is the token's usage limit when a tokenizer is asked for one, else the checkout's total at
        complete, unless `ucp.mandates()` decided already. Yields the arguments for `authorize()` and is sent its
        answer."""
        if not governed(state, self) or kind not in ("tokenize", "complete"):
            return None
        if kind == "tokenize":
            limits = dict_at(body, "usage_limits")
            if not isinstance(limits.get("max_amount"), int) or not limits.get("currency"):
                return None  # no limit on this token: checked at complete, against the total
            amount = fiat(limits["max_amount"], limits["currency"])
            sid = (body.get("binding") or {}).get("id") if isinstance(body.get("binding"), dict) else None
        else:
            if state.authorized is not None:
                if not joins(state, self):
                    return None  # decided at the token's limit, or by mandates(), by every policy this client has
                amount = state.authorized  # this client's policies decide what the token's client decided
            else:
                checkout = state.ucp.session or {}
                total = _total(checkout)
                if total is None or not checkout.get("currency"):
                    reason = "the checkout's total isn't known: create, update or fetch the checkout inside the block"
                    return self.deny(state, sid, where, reason)
                amount = fiat(total, checkout["currency"])
        self.bind_transaction(state)
        payee = _payee(state.ucp.session or {})
        to, offer = decided_terms(state, where if kind == "complete" else None, sid)
        named = {"rail": RAIL, "signer": self.signer, "asker": self, "to": to, "offer": offer, **payee}
        refused = yield (state, amount), {**named, "instrument": {"id": RAIL, "type": RAIL}}
        return self.deny(state, sid, where, refused) if refused else None

    def _over_cap(self, state: BlockState, kind: str, sid: str | None, body: dict, where: str | None) -> str | None:
        """Check UCP's own cap (`max_amount_per_payment`) against the most this checkout can charge.

        The amount is the token's limit when a tokenizer is asked for one, else the total at complete. Returns why
        it says no, or None."""
        if self.caps is None or kind not in ("tokenize", "complete"):
            return None
        if kind == "tokenize":
            limits = dict_at(body, "usage_limits")
            if not isinstance(limits.get("max_amount"), int) or not limits.get("currency"):
                return None  # no limit on this token: checked at complete, against the total
            reason = _over(self.caps, fiat(limits["max_amount"], limits["currency"]), "UCP")
        else:
            reason = _over(self.caps, _money_of(state.ucp.session or {}), "UCP")
        return self.deny(state, sid, where, reason) if reason else None

    def before_credential(self, checkout: dict) -> None:
        """Check UCP's own cap at the checkout's total before any credential step runs.

        Raises the block's refusal when the cap says no, so no step issues a credential."""
        state = current()
        if state is None:
            return
        reason = _over(self.caps, _money_of(checkout), "UCP")
        if reason:
            self.deny(state, checkout.get("id"), None, reason)
            raise refusal(state)

    @staticmethod
    def bind_transaction(state: BlockState) -> None:
        """Use a signed checkout's hash as the AP2 transaction id, so its payment mandate can't pay another."""
        auth = state.ucp.authorization
        if auth and not state.transaction_id:
            state.transaction_id = auth["hash"]

    def deny(self, state: BlockState, sid: str | None, where: str | None, reason: str) -> str:
        claim(state, self)
        if sid and state.ucp.session_id is None:
            state.ucp.session_id = sid
        if where and state.ucp.session_url is None:
            state.ucp.session_url = where
        if not state.denied and not state.asked:  # found here, not by a policy, mandate or ask
            deny(state, reason)
        return reason


def _money_of(checkout: dict) -> dict | None:
    """The most a checkout charges, its total, as a Money dict; None when it isn't known."""
    total = _total(checkout)
    return fiat(total, checkout["currency"]) if total is not None and checkout.get("currency") else None
