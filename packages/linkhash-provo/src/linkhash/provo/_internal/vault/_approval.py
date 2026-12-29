"""The payment a vault is asked to authorize, and the vault's word on it, kept on the receipt.

- approved(): the payment running here, and the engine's allow of it, sent to the vault as it is.
- kept(): the vault's approved countersignature (the intent and the verdict), put on the decision it countersigns,
  inside the receipt; and the settled countersignature armed for the block, asked once the receipt is settled.
- checked(): a payment already signed, before it is sent: the vault's approved countersignature, or the payment
  isn't sent. No approved countersignature, no payment, whoever signed it.
- countersigned(): the settled countersignature of a receipt (the intent, the verdict and the payment as it landed),
  kept with the receipt outside its hash ("countersignatures"), or the vault's mismatch, marked as so (a receipt not
  signed with a key the approval allows too: the vault's last word, never asked again); or, on a rail
  the vault doesn't countersign (a Stripe token's), marked "unsupported", which says nothing either way. Never fails the
  payment: a vault that can't be reached, or can't tell yet, leaves nothing, and is asked again later.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING

from linkhash.core.decision_tokens import read as read_token
from linkhash.core.errors import EngineUnavailable, PolicyServiceError
from linkhash.core.services.protocol import (
    NotCountersigned,
    OutcomeMismatch,
    OutcomeNotSettledYet,
    OutcomeUncheckable,
    ReceiptNotApproved,
)

from ..block._state import decided
from ._payment import NotSent, being_made

if TYPE_CHECKING:
    from linkhash.core.services.protocol import RemoteVault

    from ..block._state import Decided

log = logging.getLogger("linkhash.provo")
APPROVED, SETTLED = "vault.approved", "vault.settled"


def approved() -> tuple[str, dict, Decided]:
    """Return (the token of the engine's enforced allow of the payment being made, its claims, the payment as decided).

    The token is sent to the vault as it is, unchanged.

    Raises:
        PolicyServiceError: Nothing has decided the payment, or the engine hasn't approved it.
    """
    found = decided()
    if found is None or found.verdict is None:
        raise PolicyServiceError(
            "nothing has decided this payment: the vault authorizes only a payment the policy engine approved"
        )
    for decision in reversed(found.verdict.get("decisions") or ()):
        token = decision.get("decisionToken")
        if not token or decision.get("policyMode") != "enforce" or decision.get("kind") != "allow":
            continue
        try:
            claims = read_token(token)[1]
        except ValueError:
            continue
        return token, claims, found
    raise PolicyServiceError(
        "the policy engine hasn't approved this payment: the vault authorizes only what the engine approved"
    )


def kept(remote: RemoteVault, kind: str, token: str, claims: dict, answer: dict) -> None:
    """The vault's approved countersignature, on the decision it countersigns (or why it is missing); and, for the
    block, the settled one to ask for once its receipt is settled."""
    if being_made() is None:
        return
    found = answer.get("countersignature")
    _mark(
        claims,
        found
        if isinstance(found, dict)
        else {"missing": str(answer.get("countersignatureMissing") or "the vault gave none")},
    )
    arm(remote, kind, token, claims)


def approval(within: tuple | None = None) -> tuple[str, dict, dict, dict]:
    """(token, claims, intent, offer) of what a vault is asked about: the payment being made, as the engine approved
    it; or, for a use inside what an earlier approval set aside (a channel's voucher), that approval (within)."""
    if within is not None:
        return within
    token, claims, found = approved()  # the vault takes the engine's word alone, and checks it
    return token, claims, found.intent or {}, found.offer or {}


def checked(
    remote: RemoteVault,
    kind: str,
    payload: dict,
    *,
    pay_when_unreachable: bool = False,
    within: tuple[str, dict, dict, dict] | None = None,
) -> None:
    """The payment being made, signed (payload: what was signed, for the vault to read whole), checked by the vault
    before it is sent: its approved countersignature goes on the decision, and its settled one is armed. Raises NotSent
    when the vault refuses it, or can't be reached; pay_when_unreachable (an agent that keeps its own key): a
    vault that can't be reached leaves the decision marked as so, with a warning, and the payment goes. within: for a
    use of what an earlier approval set aside (a channel's voucher), that approval."""
    token, claims, body = _to_check(kind, payload, within)
    try:
        answer = remote.check(body, claims)
    except (NotCountersigned, EngineUnavailable, PolicyServiceError) as e:
        return _unchecked(remote, claims, e, pay_when_unreachable)
    kept(remote, kind, token, claims, answer)


async def achecked(
    remote: RemoteVault,
    kind: str,
    payload: dict,
    *,
    pay_when_unreachable: bool = False,
    within: tuple[str, dict, dict, dict] | None = None,
) -> None:
    """checked(), the vault awaited: for a payment made on an event loop (apay)."""
    token, claims, body = _to_check(kind, payload, within)
    try:
        answer = await remote.acheck(body, claims)  # who it is is asked first, as check() asks it
    except (NotCountersigned, EngineUnavailable, PolicyServiceError) as e:
        return _unchecked(remote, claims, e, pay_when_unreachable)
    kept(remote, kind, token, claims, answer)


def _to_check(kind: str, payload: dict, within: tuple[str, dict, dict, dict] | None) -> tuple[str, dict, dict]:
    """(the approval's token, its claims, what the vault is sent) for the signed payment being made."""
    try:
        token, claims, intent, offer = approval(within)
    except PolicyServiceError as e:
        raise NotSent(
            f"the vault countersigns only a payment the policy engine approved: it isn't sent ({e})"
        ) from None
    return token, claims, {"kind": kind, "token": token, "intent": intent, "offer": offer, **payload}


def _unchecked(remote: RemoteVault, claims: dict, e: Exception, pay_when_unreachable: bool) -> None:
    """The vault didn't countersign the payment: NotSent, unless it only couldn't be reached (no answer, 429 or 5xx,
    from it or from the engine it needed) and the agent pays then. A refusal is never "unreachable"."""
    if isinstance(e, NotCountersigned):
        raise NotSent(
            f"the vault didn't countersign this payment, so it isn't sent: {e}. Pay through the signer the vault "
            "gives (provo.vault(…).x402_signers(…)), from the instrument the engine approved"
        ) from None
    if not isinstance(e, EngineUnavailable):
        raise NotSent(f"the vault wasn't able to countersign this payment, so it isn't sent ({e})") from None
    if not pay_when_unreachable:
        raise NotSent(f"the vault couldn't be asked to countersign this payment, so it isn't sent ({e})") from None
    log.warning("paying without the vault's countersignature: it couldn't be reached (%s)", e)
    _mark(claims, {"type": APPROVED, "by": _vault_id(remote), "unreachable": str(e)})


def _mark(claims: dict, mark: dict) -> None:
    payment = being_made()
    if payment is not None:
        payment.mark_decision(claims.get("decisionId"), mark)


def arm(remote: RemoteVault, kind: str, token: str, claims: dict) -> None:
    """For the block: the vault's settled countersignature, asked for once its receipt is settled. The ask has an
    awaited twin, which a payment made on an event loop uses."""
    payment = being_made()
    if payment is None:
        return

    def ask(receipt: dict) -> dict | None:
        return countersigned(remote, kind, token, claims, receipt)

    async def awaited(receipt: dict) -> dict | None:
        return await acountersigned(remote, kind, token, claims, receipt)

    payment.countersign_when_settled(ask, awaited)


def countersigned(
    remote: RemoteVault, kind: str, token: str, claims: dict, receipt: dict, resolves: dict | None = None
) -> dict | None:
    """The receipt, with the vault's settled countersignature (or its mismatch) added to its countersignatures; None
    when there is nothing to add (it isn't settled, the vault can't tell yet, or can't be reached). resolves: the
    receipt that carries the approval, when this one doesn't (one resolve() wrote; a channel's claim, under its
    deposit's)."""
    body = _to_countersign(remote, kind, token, receipt, resolves)
    if body is None:
        return None
    try:
        found = remote.countersign(body, claims)
    except Exception as e:
        found = _not_countersigned(remote, receipt, e)
    return _with(remote, receipt, found)


async def acountersigned(
    remote: RemoteVault, kind: str, token: str, claims: dict, receipt: dict, resolves: dict | None = None
) -> dict | None:
    """countersigned(), the vault awaited."""
    with contextlib.suppress(Exception):  # who it is, asked once and kept: a failure is met again, and handled, below
        await remote.aidentity()
    body = _to_countersign(remote, kind, token, receipt, resolves)
    if body is None:
        return None
    try:
        found = await remote.acountersign(body, claims)
    except Exception as e:
        found = _not_countersigned(remote, receipt, e)
    return _with(remote, receipt, found)


def _to_countersign(remote: RemoteVault, kind: str, token: str, receipt: dict, resolves: dict | None) -> dict | None:
    """What the vault is sent to countersign a settled receipt; None when there is nothing to ask."""
    if (receipt.get("outcome") or {}).get("status") != "settled":
        return None
    if answered(remote, receipt):  # countersigned, or marked, by this vault already: its answer stands
        return None
    body = {"kind": kind, "token": token, "receipt": _bare(receipt)}
    if resolves is not None:
        body["resolves"] = _bare(resolves)
    return body


def _not_countersigned(remote: RemoteVault, receipt: dict, e: Exception) -> dict | None:
    """What goes on the receipt in place of a countersignature the vault didn't give: its mark, or None (ask later)."""
    if isinstance(e, OutcomeMismatch):  # the rail isn't what was approved: no countersignature, and marked as so
        log.warning("the vault didn't countersign receipt %s: %s", receipt.get("receiptId"), e)
        return {"type": SETTLED, "by": _vault_id(remote), "receiptHash": receipt.get("receiptHash"), "mismatch": str(e)}
    if isinstance(e, ReceiptNotApproved):  # the vault's last word: the receipt isn't signed as the approval allows
        log.warning(
            "the vault won't countersign receipt %s: it isn't signed with a key the approval allows (%s): %s. "
            "Sign receipts with the agent's receipt key the policy engine has for its group",
            receipt.get("receiptId"),
            e.code,
            e,
        )
        return {
            "type": SETTLED,
            "by": _vault_id(remote),
            "receiptHash": receipt.get("receiptHash"),
            "mismatch": f"{e} ({e.code})",
        }
    if isinstance(
        e, OutcomeUncheckable
    ):  # the vault can't read this rail: it says nothing either way, and isn't asked again
        log.info("the vault can't check receipt %s on its rail: %s", receipt.get("receiptId"), e)
        return {
            "type": SETTLED,
            "by": _vault_id(remote),
            "receiptHash": receipt.get("receiptHash"),
            "unsupported": str(e),
        }
    if isinstance(e, OutcomeNotSettledYet):
        log.info("the vault can't countersign receipt %s yet: %s", receipt.get("receiptId"), e)
        return None
    if isinstance(e, NotCountersigned):  # its answer doesn't check: nothing of it is kept
        log.warning("the vault's answer for receipt %s is left off it: %s", receipt.get("receiptId"), e)
        return None
    log.warning(
        "the vault couldn't be asked to countersign receipt %s (%s): ask again later",
        receipt.get("receiptId"),
        type(e).__name__,
    )
    return None


def _with(remote: RemoteVault, receipt: dict, found: dict | None) -> dict | None:
    """The receipt with this vault's settled word added, in place of any it had: which vault said it is the vault's
    identity's to say, never its answer's."""
    mine = _vault_id(remote)
    if found is None or mine is None:
        return None
    others = [c for c in receipt.get("countersignatures") or () if _kind_of(c) != SETTLED or _by(c) != mine]
    return {**receipt, "countersignatures": [*others, found]}


def _bare(receipt: dict) -> dict:
    """The receipt as it was sealed: its countersignatures are kept outside its hash."""
    return {k: v for k, v in receipt.items() if k != "countersignatures"}


def answered(remote: RemoteVault, receipt: dict) -> bool:
    """Whether this vault's settled word (its countersignature, or its mark) is on the receipt already."""
    mine = _vault_id(remote)
    return mine is not None and any(
        _kind_of(c) == SETTLED and _by(c) == mine for c in receipt.get("countersignatures") or ()
    )


def _kind_of(c: object) -> str | None:
    return ((c.get("statement") or c) if isinstance(c, dict) else {}).get("type")


def _by(c: object) -> str | None:
    return ((c.get("statement") or c) if isinstance(c, dict) else {}).get("by")


def _vault_id(remote: RemoteVault) -> str | None:
    try:
        return remote.identity().get("vaultId")
    except Exception:
        return None
