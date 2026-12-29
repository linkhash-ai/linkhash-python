"""MPP sessions (Tempo payment channels, TIP-1034): Provo as the transport under pympp's session manager.

Every request the manager sends goes through this transport, so Provo sees each step (the deposit, each voucher, a
top-up, the close) and each answer. It records them in the `payment()` block they happen in: the deposit as
escrowed, then the paid request as pending."""

from __future__ import annotations

import base64
import binascii
import json
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from linkhash.core.times import now_rfc3339

from ..._internal._channel_in_flight import refuse
from ..._internal._policy import attached
from ..._internal._reply import http_reply
from ..._internal.block._deciding import adeciding, deciding
from ..._internal.block._errors import NO_BLOCK, NoPaymentBlock, OnePaymentPerBlock, PolicyBlocked
from ..._internal.block._receipts import money
from ..._internal.block._refusing import refusal
from ..._internal.block._state import claim, current
from ..._internal.vault._checks import checking
from . import _escrow
from ._common import RAIL, Tokens, log
from ._receipt import session_receipts

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx
    from linkhash.core.signing import RecordSigner
    from mpp import Challenge, Credential
    from mpp.methods.tempo.account import TempoAccount
    from mpp.methods.tempo.session.client import SessionManager

    from ..._internal._policy import Policies
    from ..._internal.block._block_state import BlockState
    from ..._internal.vault._checks import VaultChecks
    from ..._internal.vault._vault import Vault
    from ...spec.receipt import Receipt
    from ._common import ChallengeLike

DEPOSITS = ("open", "topUp")  # the steps that move the agent's money into escrow
REQUESTS = ("open", "voucher")  # the steps that pay for a request: open carries the first voucher


def session_transport(
    signer: RecordSigner,
    *,
    policy: Policies,
    assets: dict | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    vault: Vault | None = None,
    **http_options: Any,
) -> httpx.AsyncBaseTransport:
    """Return the httpx transport to give pympp's session manager, so each session payment gets its receipts.

    Each paid request, and each `top_up()`, must run in a `payment()` block of its own. Outside one, a session's
    challenge isn't paid (`NoPaymentBlock`). Each deposit is checked by the policies as it leaves for the seller, at
    what its signed transaction moves. Only the seller can broadcast it, so a refused deposit never moves. A close
    needs no block: `resolve_session()` records what the escrow did afterward.

        transport = session_transport(signer, policy=limits)
        manager = tempo.session_manager(account=account, max_deposit="1", transport=transport)
        with payment(agent_name="trip-agent", idempotency_key="route-1", prev_hash=last) as p:
            response = await manager.fetch(url)
        save(p.receipts)  # the deposit's receipt (when this request opened or topped up), then the request's

    Args:
        signer: The agent's receipt key.
        policy: What decides every deposit: what `provo.policy()` returned, a list of them in the order they
            decide, or `provo.NO_POLICY` to pay with none.
        assets: Tokens outside the built-in table, as `{address: (symbol, decimals)}`.
        transport: Your own httpx transport to send through. Otherwise one is built from `http_options`.
        vault: What `provo.vault()` made. The deposit is decided before the vault signs it, and the vault checks
            every step (the deposit, each voucher, the close) before it is sent.
        **http_options: Options for the `httpx.AsyncHTTPTransport` built when `transport` is not given (`verify`,
            `cert`, `http2`, `proxy`, ...).

    Returns:
        The transport.

    Raises:
        TypeError: Both `transport` and `http_options` are given, `policy` is not a policy, or `vault` is not a vault.
    """
    import httpx

    if transport is not None and http_options:
        raise TypeError(f"{', '.join(sorted(http_options))}: set these on your transport=, not here")
    made = _Session(signer, transport or httpx.AsyncHTTPTransport(**http_options), assets, checking(vault))
    made.policies = attached(policy, "mpp.session_transport")
    return made


def session(
    signer: RecordSigner,
    *,
    account: TempoAccount | Any,  # or a vault's Tempo account
    policy: Policies,
    assets: dict | None = None,
    vault: Vault | None = None,
    **manager_options: Any,
) -> SessionManager:
    """Return pympp's session manager for an MPP session (a Tempo payment channel), with Provo as its transport.

    Pay with it through `provo.apay(url, rails=[session], ...)`, each paid request in a block of its own, or call
    `await session.fetch(url)` inside your own `payment()` blocks. Open it as pympp's manager is opened
    (`async with`) and close it with its own `close()`; then `resolve_session()` records what the escrow did.

    Args:
        signer: The agent's receipt key.
        account: The payer's `TempoAccount`, or a vault's (`Vault.tempo_account()`).
        policy: As for `session_transport()`.
        assets: As for `session_transport()`.
        vault: As for `session_transport()`.
        **manager_options: pympp's session manager options (`max_deposit`, `top_up_amount`, `rpc_url`, ...).

    Returns:
        pympp's `SessionManager`.
    """
    from mpp.methods.tempo import client as tempo

    from ..._internal.picking._marks import mark

    if (checks := checking(vault)) is not None:
        from ..._internal._tempo_signing import install_tempo_signing

        install_tempo_signing()
        checks.prepare("mpp")
    transport = session_transport(signer, policy=policy, assets=assets, vault=vault)
    manager = tempo.session_manager(account=account, transport=transport, **manager_options)
    return mark(manager, "mpp", sync=False, transport="session")


try:
    import httpx as _httpx

    _BASES = (_httpx.AsyncBaseTransport, Tokens)
except ImportError:  # no httpx (nor pympp, which brings it): verify still reads MPP receipts, sessions need it
    _BASES = (Tokens,)


class _Session(*_BASES):
    policies: tuple = ()  # what decides every payment made through it (attach(policy=…))

    def __init__(
        self,
        signer: RecordSigner,
        inner: httpx.AsyncBaseTransport,
        assets: dict | None,
        vault: VaultChecks | None = None,
    ) -> None:
        self.signer, self.vault = signer, vault
        self._inner = inner
        self.assets = {k.lower(): v for k, v in (assets or {}).items()}

    async def aclose(self) -> None:
        await self._inner.aclose()

    @staticmethod
    def _forget_answers(state: BlockState) -> None:
        for step in (state.session or {}).get("steps") or ():
            step["answer"] = {}

    @staticmethod
    def _forget_problems(state: BlockState) -> None:
        for step in (state.session or {}).get("steps") or ():
            step["problem"] = {}

    @staticmethod
    def _forget_replies(state: BlockState) -> None:
        for step in (state.session or {}).get("steps") or ():
            step["status"] = None

    forgets = (_forget_answers, _forget_problems, _forget_replies)

    def finish_block(self, state: BlockState, error: BaseException | None) -> list[Receipt]:
        return session_receipts(self, state, error)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        found = _credential(request)
        if found is None:
            response = await self._inner.handle_async_request(request)
            asked = _session_challenge(response) if response.status_code == 402 else None
            if asked is not None:
                try:
                    self._asked(asked, request)
                except Exception:
                    await response.aclose()
                    raise
            return response
        credential, challenge = found
        action = credential.payload.get("action")
        state = current()
        if action == "close" and (state is None or state.owner not in (None, self)):
            return await self._inner.handle_async_request(request)  # moves nothing out: the chain says what came back
        refused = await adeciding(self._check(state, credential, challenge, action))  # the policies awaited
        if refused is not None or state is None:  # _check refuses a request outside a block
            refused = refused or NoPaymentBlock(NO_BLOCK)
            if state is not None and state.owner is self:
                assert state.session is not None  # set as it was asked
                state.session["refused"] = refused  # for the receipt: Provo held it back, nothing was sent
            if action == "topUp":  # pympp's own top-up POST: answered here, never sent (see _refusal)
                log.warning("a session top-up was not sent: %s", refused)
                return _refusal(request, refused)
            raise refused
        assert state.session is not None  # set as it was asked
        step = state.session["steps"][-1]
        try:
            response = await self._inner.handle_async_request(request)
        except BaseException as e:
            step["lost"] = e  # the seller may have it: money may move
            raise
        answered = await _read_answer(step, response, request)
        if state.owner is self:
            state.reply = http_reply(answered)  # the reply, for your own block too
        return answered

    def _asked(self, challenge: Challenge, request: httpx.Request) -> None:
        """Apply the block's rules to a 402 that asks to pay a session request, before pympp signs anything."""
        state = current()
        if state is None:
            raise NoPaymentBlock(NO_BLOCK)
        s = state.session or {}
        if state.owner not in (None, self) or any(st["action"] in REQUESTS for st in s.get("steps", ())):
            raise OnePaymentPerBlock("one paid request per payment() block")
        if not self._payable(challenge):
            claim(state, self)
            state.aborted = self._unreadable(challenge)
            if state.session is None:
                state.session = {"steps": []}
            state.session["challenge"] = challenge
            raise ValueError(f"not paid: {state.aborted}")
        claim(state, self)
        if state.session is None:
            state.session = {"steps": []}
        s = state.session
        s["challenge"], s["url"] = challenge, str(request.url)
        if refuse(state, challenge) is not None:  # a named channel that can't pay it: nothing is signed
            raise ValueError(f"not paid: {state.aborted}")
        # a deposit is decided before a vault signs it (its signer asks); with a vault, each step is checked by it
        state.decide_deposit = lambda atomic: deciding(self._decide_deposit(state, challenge, atomic))
        if self.vault is not None:
            state.tempo_vault = self.vault

    def _check(
        self, state: BlockState | None, credential: Credential, challenge: SimpleNamespace, action: str | None
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, Exception | None]:
        """Decide whether to send this step: None to send it (recorded in the block), else the error to raise.

        Refused: no block, another rail's block, a second deposit, a deposit Provo can't read, or one the policies
        refuse. Runs as steps under `deciding()`."""
        if state is None:
            return NoPaymentBlock(NO_BLOCK)
        if not claim(state, self):
            return OnePaymentPerBlock("one payment per payment() block: this block paid on another rail")
        if state.session is None:
            state.session = {"steps": []}
        s = state.session
        s.setdefault("challenge", challenge)
        step = {"action": action, "payload": credential.payload, "source": credential.source, "challenge": challenge}
        if action in DEPOSITS:
            if any(st["action"] in DEPOSITS and not _turned_away(st) for st in s["steps"]):
                return OnePaymentPerBlock("one deposit per payment() block: top up in a block of its own")
            symbol, decimals = self.token_of(challenge)
            try:
                atomic, valid_before = _escrow.deposit(str(credential.payload.get("transaction") or ""))
            except ValueError as e:
                return ValueError(f"not sent: can't read what the deposit moves ({e})")
            if decimals is None:
                return ValueError(f"not sent: {self._unreadable(challenge)}")
            amount = money(atomic, decimals, symbol)
            reserved = state.authorized
            if reserved is not None and Decimal(amount["amount"]) > Decimal(reserved["amount"]):
                return PolicyBlocked("a retried deposit for more than was decided: pay it in a new block")
            if not self._as_decided(state, challenge):
                return PolicyBlocked("a retried deposit to another payee, network or token than was decided")
            if (yield from self._decide_deposit(state, challenge, atomic)):
                return refusal(state)
            step.update(deposit=atomic, validBefore=valid_before)
        step["submitted_at"] = now_rfc3339()
        s["steps"].append(step)
        return None

    def _as_decided(self, state: BlockState, challenge: ChallengeLike) -> bool:
        """Whether a fresh challenge pays whom, where and in what the policies decided on, if they have."""
        decided = (state.decided or {}).get("offer")
        now = self.offer_of(challenge)
        if decided is None:
            return True
        same = all(decided.get(k) == now.get(k) for k in ("payTo", "network"))
        return same and (decided["amount"] or {}).get("currency") == (now["amount"] or {}).get("currency")

    def _decide_deposit(
        self, state: BlockState, challenge: ChallengeLike, atomic: int
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, str | None]:
        """Ask the policies, once, about what a deposit moves; return the refusal's reason, or None.

        Runs before a vault signs the deposit, or as it leaves. Yields the arguments for `authorize()` and is sent
        its answer."""
        if state.deposit_decided:
            return None
        state.deposit_decided = True
        symbol, decimals = self.token_of(challenge)
        amount = money(atomic, decimals, symbol)
        offer = self.offer_of(challenge)
        s = state.session or {}
        return (
            yield (
                (state, amount),
                {
                    "rail": RAIL,
                    "signer": self.signer,
                    "url": s.get("url"),
                    "offer": {**offer, "amount": amount},
                    "payee_id": offer["payTo"],
                    "payee_name": challenge.realm or None,
                    "instrument": {"id": str(offer["network"]), "type": RAIL},
                },
            )
        )


def _turned_away(step: dict) -> bool:
    """The seller refused this step outright (a 4xx, not naming the channel as opened): nothing moved."""
    status = step.get("status")
    return status is not None and 400 <= status < 500 and not step.get("channel_named")


def _credential(request: httpx.Request) -> tuple[Credential, SimpleNamespace] | None:
    """(the MPP credential, its challenge) when the request carries a tempo/session one, else None."""
    from mpp import Credential

    for value in request.headers.values():
        if value[:8].lower() != "payment ":
            continue
        try:
            credential = Credential.from_authorization(value)
        except Exception:  # noqa: S112 (not one pympp reads: the next)
            continue
        echo = credential.challenge
        if echo.method == "tempo" and echo.intent == "session" and isinstance(credential.payload, dict):
            request_fields = _b64json(echo.request)
            challenge = SimpleNamespace(
                id=echo.id,
                realm=echo.realm,
                method=echo.method,
                intent=echo.intent,
                expires=echo.expires,
                request=request_fields if isinstance(request_fields, dict) else {},
            )
            return credential, challenge
    return None


def _session_challenge(response: httpx.Response) -> Challenge | None:
    """The tempo/session challenge a 402 asks, or None."""
    from mpp import Challenge

    for header in response.headers.get_list("www-authenticate"):
        for field in _challenges(header):
            try:
                challenge = Challenge.from_www_authenticate(field)
            except Exception:  # noqa: S112 (not one pympp reads: the next)
                continue
            if challenge.method == "tempo" and challenge.intent == "session":
                return challenge
    return None


def _challenges(value: str) -> list[str]:
    """One WWW-Authenticate value's Payment challenges (RFC 9110: several may share a header, comma-separated,
    with commas inside quoted values)."""
    fields, start, quoted, escaped = [], 0, False, False
    for i, ch in enumerate(value):
        if escaped:
            escaped = False
        elif quoted and ch == "\\":
            escaped = True
        elif ch == '"':
            quoted = not quoted
        elif ch == "," and not quoted:
            fields.append(value[start:i])
            start = i + 1
    fields.append(value[start:])
    found, current_one = [], None
    for field in (f.strip() for f in fields):
        scheme, _, rest = field.partition(" ")
        if "=" not in scheme and not rest.lstrip().startswith("="):  # a new challenge starts
            if current_one:
                found.append(", ".join(current_one))
            current_one = [field] if scheme.lower() == "payment" else None
        elif current_one:
            current_one.append(field)
    if current_one:
        found.append(", ".join(current_one))
    return found


MAX_PROBLEM = 64 * 1024  # what Provo reads of a refusal's body (pympp buffers as much)


async def _read_answer(step: dict, response: httpx.Response, request: httpx.Request) -> httpx.Response:
    """Record the seller's answer to a step, and return the response to pass on.

    Records the status, the session receipt (Payment-Receipt), a refusal's problem, and, for a 402, whether the
    fresh challenge names this channel as opened (then the deposit may have moved). A refusal's response is rebuilt
    from the bytes read, so pympp can read it again."""
    import httpx

    if not response.is_success:  # read once, then handed on whole: pympp reads it again
        raw = bytearray()
        try:
            async for chunk in response.aiter_raw():
                raw += chunk
                if len(raw) > MAX_PROBLEM:
                    break
        finally:
            await response.aclose()
        response = httpx.Response(
            response.status_code,
            headers=response.headers,
            content=bytes(raw[:MAX_PROBLEM]),
            request=request,
            extensions=response.extensions,
        )
    try:
        step["status"] = response.status_code
        raw = response.headers.get("payment-receipt")
        answer = _b64json(raw) if raw else None
        if isinstance(answer, dict) and answer.get("intent") == "session":
            step["answer"] = answer
        if response.status_code == 402:
            fresh = _session_challenge(response)
            details = ((fresh.request or {}).get("methodDetails") or {}) if fresh is not None else {}
            snapshot = details.get("sessionSnapshot") if isinstance(details, dict) else None
            channel = str(step["payload"].get("channelId") or "").lower()
            if isinstance(snapshot, dict) and str(snapshot.get("channelId") or "").lower() == channel:
                step["channel_named"] = True
        if not response.is_success:
            await response.aread()
            try:
                body = response.json()
            except ValueError:
                body = {}
            if isinstance(body, dict):
                step["problem"] = {"type": str(body.get("type") or ""), "detail": str(body.get("detail") or "")}
    except Exception:
        log.exception("reading a session answer failed (not raised)")
    return response


def _refusal(request: httpx.Request, reason: Exception) -> httpx.Response:
    """Answer a step Provo didn't send with a 403 problem, marked Provo-Refused.

    Only pympp's top-up POST gets one. An exception there would read to pympp as a top-up whose outcome is unknown,
    and mark the channel's funding uncertain. A 403 reads as a refusal, and the `payment()` block raises
    `PolicyBlocked` or `NoPaymentBlock` for it."""
    import httpx

    body = {"type": "about:blank", "title": "not sent: refused by Provo", "detail": str(reason)}
    headers = {"Content-Type": "application/problem+json", "Provo-Refused": type(reason).__name__}
    return httpx.Response(403, headers=headers, content=json.dumps(body).encode(), request=request)


def _b64json(value: object) -> Any:
    if not isinstance(value, str):
        return None
    try:
        padded = value.replace("+", "-").replace("/", "_").rstrip("=")
        return json.loads(base64.urlsafe_b64decode(padded + "=" * (-len(padded) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
