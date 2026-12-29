"""`attach()`: hook into pympp's payment transport and record each step of a payment in the `payment()` block.

pympp's events say which challenge was chosen, which credential was sent and what came back."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from linkhash.core.times import now_rfc3339

from ..._internal._http import paying_client
from ..._internal._policy import attached
from ..._internal._reply import http_reply
from ..._internal.block._deciding import aauthorize
from ..._internal.block._errors import NO_BLOCK, ONE_ATTEMPT, NoPaymentBlock, OnePaymentPerBlock
from ..._internal.block._state import claim, current
from ..._internal.picking._marks import mark
from ..._internal.vault._checks import checking
from ._common import MODES, RAIL, log
from ._outcome import fresh_challenge
from ._receipt import _Receipts

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Iterable, Sequence

    import httpx
    from linkhash.core.signing import RecordSigner
    from mpp import Credential
    from mpp.client import ChallengeCandidate, ClientMethod

    from ..._internal._policy import Policies
    from ..._internal.block._block_state import BlockState
    from ..._internal.vault._checks import VaultChecks
    from ..._internal.vault._vault import Vault

# pympp's order_challenges: given the candidates, those to try, in order; sync or async
type OrderChallenges = Callable[
    [list[ChallengeCandidate]], Iterable[ChallengeCandidate] | Awaitable[Iterable[ChallengeCandidate]]
]


def attach(
    signer: RecordSigner,
    methods: Sequence[ClientMethod],
    *,
    policy: Policies,
    assets: dict | None = None,
    order_challenges: OrderChallenges | None = None,
    allowed_origins: Sequence[str] | None = None,
    vault: Vault | None = None,
    **http_options: Any,
) -> httpx.AsyncClient:
    """Return an `httpx.AsyncClient` that pays through pympp and records a receipt for each payment.

    Each paid request must run inside a `payment()` block, which turns what pympp did into one signed receipt.
    pympp is imported only when this runs.

    Args:
        signer: The agent's receipt key.
        methods: pympp client methods, for example `[tempo.charge(account=...)]`, `evm.charge(...)` or
            `stripe.charge(...)`. Not an `Mpp` object, and not a session method (use `session()` for those).
        policy: What decides every payment made through the client: what `provo.policy()` returned, a list of
            them in the order they decide, or `provo.NO_POLICY` to pay with none.
        assets: Tokens outside the built-in table, as `{address: (symbol, decimals)}`. A challenge in a token
            whose decimals are unknown is not paid, since Provo can't record an amount it can't read.
        order_challenges: pympp's own option, passed through. It runs before Provo's own ordering.
        allowed_origins: pympp's own option, passed through.
        vault: What `provo.vault()` made. The vault checks each Tempo payment before pympp sends it, and the
            payment is not sent unless the vault countersigns it. MPP's other methods may pay beside a vault only
            through it, for example `evm.charge(account=vault.mpp_evm_account())`.
        **http_options: Options for the `httpx.AsyncClient` (for example `timeout=60`) and for the transport
            under pympp's (`verify`, `cert`, `http2`, `limits`, `proxy`), or your own `transport=`.

    Returns:
        The client to send your requests through.

    Raises:
        TypeError: `methods` is an `Mpp` object or holds a session method, `policy` is not a policy, `vault` is not a
            vault, or transport settings are given beside your own `transport=`.
        ValueError: A vault is given and a non-Tempo method doesn't pay through it.
    """
    from mpp.client import PaymentTransport

    if hasattr(methods, "payment_transport"):
        raise TypeError(
            "pass the client methods (e.g. [tempo.charge(account=...)]), not an Mpp: attach builds the transport"
        )
    if any(getattr(m, "intent", None) == "session" for m in methods):
        raise TypeError(
            "a session pays through pympp's session manager: "
            "tempo.session_manager(account=..., transport=linkhash.provo.rails.mpp.session_transport(signer))"
        )
    checks = checking(vault)
    if checks is not None:
        from ..._internal._tempo_signing import install_tempo_signing

        install_tempo_signing()
        checks.prepare("mpp")
        others = [m for m in methods if getattr(m, "name", "tempo") != "tempo" and not checks.pays_through(m)]
        if others:
            raise ValueError(
                "with a vault, MPP's "
                + ", ".join(str(getattr(m, "name", m)) for m in others)
                + " method pays only through it: evm.charge(account=keys.mpp_evm_account(), …), "
                "stripe.charge(create_token=keys.mpp_stripe_token(…), …)"
            )
    a = _Attachment(signer, assets, checks)
    a.policies = attached(policy, "mpp.attach")

    async def order(candidates: Sequence[ChallengeCandidate]) -> list[ChallengeCandidate]:
        ordered = list(candidates)
        if order_challenges is not None:
            ordered = order_challenges(ordered)
            if hasattr(ordered, "__await__"):
                ordered = await cast("Awaitable[Iterable[ChallengeCandidate]]", ordered)
            ordered = list(cast("Iterable[ChallengeCandidate]", ordered))
        return await a._aorder(ordered)

    def paying(inner: httpx.AsyncBaseTransport) -> PaymentTransport:
        transport = PaymentTransport(
            methods=list(methods), inner=inner, order_challenges=order, allowed_origins=allowed_origins
        )
        transport.on_challenge_received(a._challenge)
        transport.on_credential_created(a._credential)
        transport.on_payment_response(a._paid)
        transport.on_payment_failed(a._failed)
        return transport

    options = dict(http_options)
    hooks = dict(options.pop("event_hooks", None) or {})
    hooks["request"] = [*hooks.get("request", []), a._requested]
    hooks["response"] = [*hooks.get("response", []), a._read]
    http = paying_client(paying, {**options, "event_hooks": hooks})
    mark(http, RAIL, sync=False)
    return http


class _Attachment(_Receipts):
    policies: tuple = ()  # what decides every payment made through it (attach(policy=…))

    def __init__(self, signer: RecordSigner, assets: dict | None, vault: VaultChecks | None = None) -> None:
        self.vault = vault
        self.signer = signer
        self.assets = {k.lower(): v for k, v in (assets or {}).items()}

    async def _aorder(self, candidates: list[ChallengeCandidate]) -> list[ChallengeCandidate]:
        """Pick the challenge pympp may pay, after the policies decide on it.

        One payment per block, in a token Provo can read. pympp pays the first challenge it's given, so it gets only
        the one the policies checked. The policies' engines are awaited."""
        steps = self._order_steps(candidates)
        try:
            asked = next(steps)
            while True:
                try:
                    answer = await aauthorize(*asked[0], **asked[1], asker=self)
                except BaseException as stopped:
                    steps.throw(stopped)
                    raise
                asked = steps.send(answer)
        except StopIteration as done:
            return done.value

    def _order_steps(
        self, candidates: list[ChallengeCandidate]
    ) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, list[ChallengeCandidate]]:
        """The steps of `_aorder()`.

        Yields the arguments for `authorize()` as `((state, amount), keywords)`, is sent its answer, and returns
        the challenges pympp may pay."""
        state = current()
        if state is None:  # no block where this runs (a worker thread, say): not paid unrecorded
            raise NoPaymentBlock(NO_BLOCK)
        if state.owner not in (None, self) or (state.sent and state.ended):
            raise OnePaymentPerBlock("one paid request per payment() block")  # its paid request has ended
        if state.sent:
            return []  # the seller asks again within the paid request: pympp returns its 402, nothing paid twice
        if state.denied or state.asked or state.aborted is not None or state.failure is not None:
            raise OnePaymentPerBlock(ONE_ATTEMPT)  # its receipt says refused: a retry needs its own block
        mine = object()  # claimed before signing, so a concurrent second request can't pay too
        if state.paying is None:
            state.paying = mine
        if state.paying is not mine:
            raise OnePaymentPerBlock("one paid request per payment() block")
        readable = [c for c in candidates if self._payable(c.challenge)]
        if candidates and not readable:
            claim(state, self)
            state.aborted = self._unreadable(candidates[0].challenge)
            if state.challenge is None:
                state.challenge = candidates[0].challenge
        if readable:  # the policies, at the challenge's amount (a session's: its deposit)
            readable = readable[:1]  # pympp gets only the one the policies check: nothing else is paid
            c = readable[0].challenge
            offer = self.offer_of(c)
            refused = yield (
                (state, offer["amount"]),
                {
                    "rail": RAIL,
                    "signer": self.signer,
                    "url": state.url,
                    "offer": offer,
                    "payee_id": offer["payTo"],
                    "payee_name": c.realm or None,
                    "instrument": {"id": str(offer["network"]), "type": RAIL},
                },
            )
            if refused:
                claim(state, self)
                state.challenge = c
                return []  # not paid: pympp raises NoMethodFoundError, payment() names the refusal
            if state.quote:  # a quote stops here: the challenge is known, nothing is signed
                claim(state, self)
                state.challenge, state.quoted = c, True
                return []
            if self.vault is not None:  # what pympp signs next is checked by the vault before it is sent
                state.tempo_vault = self.vault
        return readable

    def _challenge(self, payload: dict[str, Any]) -> None:
        state = current()
        try:
            if claim(state, self):
                state.challenge = payload["challenge"]
                state.method_obj = payload.get("method")
                state.url = str(payload["request"].url)
        except Exception:
            log.exception("challenge hook failed (not raised)")

    def _credential(self, payload: dict[str, Any]) -> None:
        state = current()
        try:
            if state is None or state.owner is not self:
                return
            state.sent, state.submitted_at = True, now_rfc3339()
            state.challenge = payload["challenge"]
            credential = payload.get("credential")
            state.lookup = self._lookup(payload.get("method"), credential)
        except Exception:
            log.exception("credential hook failed (payment continues)")

    def _paid(self, payload: dict[str, Any]) -> None:
        state = current()
        try:
            if state is None or state.owner is not self:
                return
            response = payload["response"]
            state.paid = True
            raw = response.headers.get("Payment-Receipt")
            if raw:
                from mpp import Receipt as MppReceipt

                r = MppReceipt.from_payment_receipt(raw)
                state.receipt = {"reference": r.reference, "method": r.method, "payer": r.payer}
            else:  # an x402 offer pympp paid answers with x402's own PAYMENT-RESPONSE
                from mpp.x402 import payment_response

                settle = payment_response(response)
                if settle and settle.get("success") and settle.get("transaction"):
                    state.receipt = {
                        "reference": settle["transaction"],
                        "method": "x402",
                        "payer": settle.get("payer"),
                    }
        except Exception:
            log.exception("payment-response hook failed (not raised)")

    def _failed(self, payload: dict[str, Any]) -> None:
        state = current()
        try:
            if state is None or state.owner not in (None, self):
                return
            claim(state, self)
            if payload.get("credential") is not None:  # after a credential, pympp's paid request ends here
                state.ended = True
            offered = payload.get("challenge") or next(iter(payload.get("challenges") or []), None)
            if state.challenge is None and offered is not None:
                state.challenge = offered  # what was asked, even if nothing paid it
            state.failure = payload["error"]
            if payload.get("credential") is not None and not state.sent:
                state.sent, state.submitted_at = True, now_rfc3339()
                state.lookup = self._lookup(payload.get("method"), payload["credential"])
            elif type(payload["error"]).__name__ == "PaymentOutcomeUnknownError" and not state.sent:
                # pympp lost the node's reply to its own broadcast, before any credential:
                # the transfer may have gone through, so it counts at the challenge's amount
                state.sent, state.submitted_at = True, now_rfc3339()
        except Exception:
            log.exception("payment-failed hook failed (not raised)")

    async def _requested(self, request: httpx.Request) -> None:
        """Record each request's URL as it leaves, so the payment's `intent.to.url` is known before it's decided."""
        state = current()
        if state is not None and state.owner in (None, self) and not state.sent:
            state.url = str(request.url)

    async def _read(self, response: httpx.Response) -> None:
        """Record the final response the caller gets, and the problem it carries after a paid request."""
        state = current()
        try:
            if state is None or state.owner is not self:
                return
            if state.url is None:
                state.url = str(response.request.url)
            state.status_code, state.ended = response.status_code, True  # the request's final answer
            state.reply = http_reply(response)  # the reply, for your own block too
            if state.sent and not response.is_success and state.problem is None:
                await response.aread()
                try:
                    body = response.json()
                except ValueError:
                    body = {}
                if isinstance(body, dict):
                    state.problem = {"type": str(body.get("type") or ""), "detail": str(body.get("detail") or "")}
                if response.status_code == 402:  # the fresh challenge to pay (outcome vocabulary, section 10.2)
                    state.fresh_challenge = fresh_challenge(response.headers.get_list("www-authenticate"))
        except Exception:
            log.exception("response reader failed (not raised)")

    @staticmethod
    def _lookup(method: ClientMethod | None, credential: Credential | None) -> dict:
        """What finds this payment on its rail later, from the credential."""
        found: dict = {}
        kind = (getattr(credential, "payload", None) or {}).get("type")
        if kind in MODES:  # Tempo's: who broadcast the transfer (push: the payer, before asking; pull: the seller)
            found["mode"] = MODES[kind]
        derive = getattr(method, "transaction_hash", None)
        if derive is not None and credential is not None:
            try:
                tx = derive(credential)
            except Exception:
                tx = None
            if tx:
                found["txHash"] = tx
        source = str(getattr(credential, "source", None) or "")
        if source.startswith("did:pkh:") and source.count(":") >= 4:  # MPP's own field: who paid
            found["payer"] = source.rsplit(":", 1)[1]
        p = getattr(credential, "payload", None) or {}
        if isinstance(p.get("payload"), dict):  # an x402 offer: pympp's credential is the whole x402 payload
            p = p["payload"]
        auth = p.get("authorization") if isinstance(p.get("authorization"), dict) else p
        if isinstance(auth, dict) and auth.get("nonce") and auth.get("from"):  # EIP-3009 (evm, or x402 exact)
            found.update(
                transferMethod="eip3009",
                payer=auth["from"],
                nonce=auth["nonce"],
                validBefore=int(auth.get("validBefore") or auth.get("valid_before") or 0),
            )
        return found
