"""Build a receipt from what happened to one payment, and read a signed one through `Receipt`.

`build()` assembles the unsigned body: what was asked for, the seller's offer, the outcome, the rail's own detail
(only the keys it declares) and the times. `seal()` then links, hashes and signs it. See section 3 of the receipt
spec (specs/provo-receipt-format.md).
"""

import copy
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, overload

from linkhash.core.canonical import i_json
from linkhash.core.ids import new_record_id
from linkhash.core.times import parse_rfc3339, rfc3339

from ._assurance import LINKED
from ._receipt_size import MAX_CANONICAL_BYTES as MAX_CANONICAL_BYTES
from ._receipt_size import ReceiptTooLarge as ReceiptTooLarge
from ._receipt_size import fitted
from .anomalies import compute_anomalies
from .models import holdable
from .outcome import RECONCILE_WINDOW, Outcome, Status

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

__all__ = [
    "Body",
    "FIELDS",
    "Receipt",
    "SCHEMA_VERSION",
    "build",
    "offer_object",
]

SCHEMA_VERSION = "prf/1.0"
# Every field the receipt spec gives a receipt, in order, null when unknown. A receipt without one is malformed.
FIELDS = (
    "schemaVersion",
    "receiptId",
    "idempotencyKey",
    "agent",
    "principal",
    "intent",
    "offer",
    "verdict",
    "attempt",
    "outcome",
    "amountSettled",
    "railReference",
    "amountReported",
    "anomalies",
    "railDetail",
    "timestamps",
    "latencyMs",
    "prevReceiptHash",
    "receiptHash",
    "signature",
)
_OWN_DETAIL_KEYS = frozenset({"dropped", "logged", "omitted", "sha256", "bytes"})
_MAX_DETAIL_CHARS = 256
log = logging.getLogger("linkhash.provo")


class Body(dict):
    """An unsigned receipt body, as `build()` makes it.

    `full_rail_detail` holds the rail's detail when the body names it by its hash alone, because it was over the
    size limit; otherwise None."""

    full_rail_detail: dict | None = None


class Receipt:
    """A signed receipt, with the fields people read most as properties.

    Two things are kept beside the receipt, outside it and its hash. Keep them with it to show them later; a
    `Receipt` made again from its dict has neither.

    Args:
        data: The signed receipt, as a dict.
        full_rail_detail: The rail's detail in full, when the receipt was too large to carry it and names it by its
            hash alone (`railDetail.omitted` is "receipt_size_limit").
        beside: What the personal values' implementation kept beside the receipt, by kind, for example
            `{"purpose": ..., "mandate": the AP2 presentation}` (see `setup(personal=...)`).
    """

    def __init__(self, data: dict, full_rail_detail: dict | None = None, beside: dict | None = None) -> None:
        self._d = data
        self._full_detail = full_rail_detail
        self._beside = beside

    def to_dict(self) -> dict:
        """Return the receipt itself, as JSON writes it (a copy)."""
        return copy.deepcopy(self._d)

    def replaced(self, data: dict) -> "Receipt":
        """Return this receipt with new data (sealed again, signed or countersigned), keeping what is beside it.

        Args:
            data: The receipt as it now is.
        """
        return Receipt(data, self._full_detail, self._beside)

    @property
    def full_rail_detail(self) -> dict | None:
        """The rail's detail in full when the receipt names it by its hash alone (a copy), else None."""
        return copy.deepcopy(self._full_detail)

    @property
    def beside(self) -> dict | None:
        """What the personal values' implementation kept beside the receipt, by kind (a copy), else None."""
        return copy.deepcopy(self._beside)

    @property
    def receipt_id(self) -> str:
        """The receipt's id (`receiptId`)."""
        return self._d["receiptId"]

    @property
    def receipt_hash(self) -> str:
        """The receipt's hash (`receiptHash`), which the next receipt links to."""
        return self._d["receiptHash"]

    @property
    def prev_hash(self) -> str:
        """The hash of the receipt before it (`prevReceiptHash`), or "genesis"."""
        return self._d["prevReceiptHash"]

    @property
    def idempotency_key(self) -> str:
        """The payment's idempotency key."""
        return self._d["idempotencyKey"]

    @property
    def status(self) -> Status:
        """What happened, as a `Status` that equals its string ("settled", "failed", and so on)."""
        return Status(self._d["outcome"]["status"])

    @property
    def outcome(self) -> dict:
        """The outcome object: status, stage, finalityClass, and error, pendingReason and the rest (a copy)."""
        return copy.deepcopy(self._d["outcome"])

    @property
    def error(self) -> dict | None:
        """Why it didn't settle (code, retryable, retryAction, message), or None."""
        return self.outcome.get("error")

    def __eq__(self, other: object) -> bool:
        """Return whether two receipts have the same `receiptHash`.

        The hash covers everything but the signature and what is kept beside the receipt."""
        if not isinstance(other, Receipt):
            return NotImplemented
        return self.receipt_hash == other.receipt_hash

    def __hash__(self) -> int:
        return hash(self.receipt_hash)

    def __repr__(self) -> str:
        code = (self._d["outcome"].get("error") or {}).get("code")
        return f"Receipt({self.receipt_id}, status={self.status}" + (f", error={code})" if code else ")")


def as_dict(receipt: "Receipt | dict") -> dict:
    """Return a receipt as a dict: a dict as given (not a copy), or a `Receipt`'s `to_dict()`."""
    return receipt.to_dict() if isinstance(receipt, Receipt) else receipt


def _not_tried(outcome: Outcome) -> bool:
    """Return whether it was refused, or is waiting for a person, before anything was signed."""
    status = outcome.status
    return status == "policy_blocked" or (status == "pending" and outcome.pending_reason == "human_approval")


def offer_object(offer: dict | None, rail: str) -> dict | None:
    """Return the offer object a receipt or a quote carries, from a rail's offer.

    Args:
        offer: The rail's offer, or None.
        rail: The rail it is on, as the receipt names it.
    """
    if offer is None:
        return None
    made = {
        "amount": holdable(offer["amount"]),
        "rail": rail,
        "offerRef": offer.get("offerRef"),
        "expires": offer.get("expires"),
        "network": offer.get("network"),
        "payTo": offer.get("payTo"),
    }
    if offer.get(
        "stripeProfile"
    ):  # a UCP checkout's: whom a Stripe token may pay; a vault issues the token to that profile alone
        made["stripeProfile"] = offer["stripeProfile"]
    if offer.get("transferMethod"):  # x402: how the seller has the token moved, when it isn't the token's own way
        made["transferMethod"] = offer["transferMethod"]
    return made


@overload
def allowed_detail(
    detail: None, keys: frozenset, debug_keys: frozenset = ..., *, id_lists: frozenset = ...
) -> tuple[None, dict]: ...
@overload
def allowed_detail(
    detail: dict, keys: frozenset, debug_keys: frozenset = ..., *, id_lists: frozenset = ...
) -> tuple[dict, dict]: ...
def allowed_detail(
    detail, keys: frozenset, debug_keys: frozenset = frozenset(), *, id_lists: frozenset = frozenset()
) -> tuple[dict | None, dict]:
    """Return (railDetail as it may be signed, debug fields for the log).

    Only the rail's declared keys with plain, short values are kept. Debug keys go to the log and are named in
    "logged". Anything else is dropped and named in "dropped", never by value. A key in id_lists holds a list of ids,
    which may be as long as the receipt's size allows: cut, it would name too few."""
    if detail is None:
        return None, {}
    allowed = (keys | {"rail"}) - _OWN_DETAIL_KEYS
    debug_keys = debug_keys - _OWN_DETAIL_KEYS - allowed
    kept, dropped, debug = {}, [], {}
    for k, v in detail.items():
        if k in debug_keys:
            debug[k] = v
            continue
        plain = (
            v is None
            or isinstance(v, bool)
            or (isinstance(v, int) and abs(v) <= 2**53 - 1)
            or (isinstance(v, str) and (len(v) <= _MAX_DETAIL_CHARS or k in id_lists))
        )
        if k in allowed and plain:
            kept[k] = v
        else:
            dropped.append(str(k)[:64])
    if dropped:
        kept["dropped"] = sorted(dropped)
    if debug:
        kept["logged"] = sorted(debug)
    return kept, debug


def build(
    *,
    idempotency_key: str,
    signer: "RecordSigner",
    agent_name: str,
    url: str | None,
    max_money: dict | None,
    offer: dict | None,
    verdict: dict | None,
    outcome: Outcome,
    rail: str,
    rail_detail: dict | None,
    created_at: str,
    final_at: str,
    policy_at: str | None = None,
    rail_submitted_at: str | None = None,
    amount_reported: dict | None = None,
    to: dict | None = None,
    mandate_ref: str | None = None,
    mandate: str | None = None,
    principal: str | None = None,
    purpose: dict | None = None,
    attempt_no: int = 1,
) -> Body:
    """Return the unsigned receipt body, with every field the receipt spec gives it (null when unknown).

    The caller gives every time, since this code reads no clock. Over the size limit, `railDetail` is named by its
    hash alone and the body's `full_rail_detail` holds it.

    Args:
        idempotency_key: The payment's idempotency key.
        signer: The receipt signer, for its fingerprint and kind.
        agent_name: The agent's name.
        url: What the caller requested. `to` wins over it.
        max_money: The most the payer authorized (the signed amount), or None before anything was signed.
        offer: The seller's offer (`amount`, `offerRef`, `expires`, `network`, `payTo`), or None.
        verdict: The policy's verdict, or None.
        outcome: What happened.
        rail: The rail.
        rail_detail: The rail's own detail, already filtered by `allowed_detail()`.
        created_at: When the payment began.
        final_at: When it ended. An unknown settlement's `reconcileBy` defaults to this plus `RECONCILE_WINDOW`.
        policy_at: When the policy decided.
        rail_submitted_at: When it was sent to the rail.
        amount_reported: The amount the rail reported, when it differs from what moved.
        to: The counterparty (`url`, `merchantId`, `walletAddress`, `name`).
        mandate_ref: The user's authority for the payment (`intent.mandateRef`).
        mandate: That authority as signed: an AP2 presentation, whose mandates `mandate_ref` hashes.
        principal: Who the agent acts for, an opaque id.
        purpose: The intent's fields for the payment's purpose, as the personal values' implementation made them.
        attempt_no: Which try of the payment this is, from 1.
    """
    o = outcome.to_dict()
    if o["status"] == Status.SETTLEMENT_UNKNOWN.value and "reconcileBy" not in o:
        o["reconcileBy"] = rfc3339(parse_rfc3339(final_at) + RECONCILE_WINDOW)
    body = {
        "schemaVersion": SCHEMA_VERSION,
        "receiptId": new_record_id(),
        "idempotencyKey": idempotency_key,
        "agent": {
            "name": agent_name,
            "keyFingerprint": signer.fingerprint,
            "signer": str(getattr(signer, "kind", "local")),
        },
        "principal": principal,
        "intent": {
            "to": dict(to) if to is not None else {"url": url},
            "maxMoney": holdable(max_money),
            "purposeHash": None,
            "mandateRef": mandate_ref,
            "mandate": mandate,
            **(purpose or {}),  # the purpose's fields: purposeHash, and purpose when the config asks for it raw
        },
        "offer": offer_object(offer, rail),
        "verdict": verdict,
        # no rail was tried when it was refused, or asked a person first, before signing
        "attempt": {"attemptNo": attempt_no, "rail": None if _not_tried(outcome) else rail},
        "outcome": o,
        "amountSettled": outcome.amount_settled.to_dict() if outcome.amount_settled else None,
        "railReference": outcome.rail_reference,
        "amountReported": holdable(amount_reported),
        "anomalies": None,
        "railDetail": rail_detail,
        "timestamps": {
            "createdAt": created_at,
            "policyAt": policy_at,
            "railSubmittedAt": rail_submitted_at,
            "finalAt": final_at,
        },
        "latencyMs": (parse_rfc3339(final_at) - parse_rfc3339(created_at)) // timedelta(milliseconds=1),
        # the assurance tiers: every receipt the library writes is linked to the one before it
        "assurance": [LINKED],
    }
    body = i_json(body)  # the counterparty's text (its references, messages, names) can't break the receipt
    body["anomalies"] = compute_anomalies(body)
    body, full_detail = fitted(body)
    made = Body(body)
    made.full_rail_detail = full_detail
    return made


def carried(d: dict) -> dict:
    """Return what a receipt that resolves `d` keeps of it, as `build()` takes it.

    That is its principal, its purpose's fields (every intent field but the intent's own), and its attempt number."""
    intent, attempt = d.get("intent") or {}, d.get("attempt") or {}
    own = ("to", "maxMoney", "mandateRef", "mandate")
    return {
        "principal": d.get("principal"),
        "purpose": {k: v for k, v in intent.items() if k not in own},
        "attempt_no": attempt.get("attemptNo") or 1,
    }
