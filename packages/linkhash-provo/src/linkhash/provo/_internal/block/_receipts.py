"""A block's receipt: amounts in a currency's smallest unit, the check that a receipt is your own, the vault's
countersignature, and the receipt that resolves an open outcome."""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Any

from linkhash.core.chain import record_hash
from linkhash.core.signing import verify_signature
from linkhash.core.times import now_rfc3339

from ...spec.models import EXACT
from ...spec.outcome import Outcome, Status
from ...spec.receipt import Receipt, build, carried
from ...spec.sealing import seal
from ...spec.verdicts import combine
from .._receipt_store import deferred, sealed
from ._fields import _attempt_no, _mandate_field, _purpose_fields

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

    from ._block_state import BlockState


log = logging.getLogger("linkhash.provo")


def check_own_receipt(d: dict, signer: RecordSigner) -> None:
    """Raise ValueError unless the receipt is unedited and was signed by this signer's key."""
    if record_hash(d) != d.get("receiptHash"):
        raise ValueError("this receipt was edited: its hash doesn't match")
    if (d.get("agent") or {}).get("keyFingerprint") != signer.fingerprint:
        raise ValueError("this receipt wasn't signed by this signer's key")
    if not verify_signature(signer.public_key(), str(d["receiptHash"]).encode("utf-8"), d.get("signature")):
        raise ValueError("this receipt's signature doesn't check out")


def money(atomic: int | str, decimals: int | None, currency: str) -> dict:
    """Return an amount given in the currency's smallest unit as a receipt Money dict.

    With no known decimals, the atomic amount is kept as is."""
    atomic = int(atomic)
    if decimals is None:
        return {"amount": str(atomic), "currency": currency}
    with localcontext(EXACT):  # whatever precision the host set
        return {"amount": format(Decimal(atomic).scaleb(-decimals).normalize(), "f"), "currency": currency}


# ISO 4217's currencies, from its maintenance agency's List One (SIX, published 2026-09-17): every code with a
# minor unit that isn't a fund (List One's IsFund: BOV, CLF, XAD, ...). Its units with none (XAU, XDR, XTS, ...)
# aren't what a payment is priced in, and a token (USDC, ETH) isn't a currency here, however many letters it has.
_LIST_ONE = (
    "aed afn all amd aoa ars aud awg azn bam bbd bdt bhd bif bmd bnd bob brl bsd btn bwp byn bzd cad cdf chf clp",
    "cny cop crc cup cve czk djf dkk dop dzd egp ern etb eur fjd fkp gbp gel ghs gip gmd gnf gtq gyd hkd hnl htg",
    "huf idr ils inr iqd irr isk jmd jod jpy kes kgs khr kmf kpw krw kwd kyd kzt lak lbp lkr lrd lsl lyd mad mdl",
    "mga mkd mmk mnt mop mru mur mvr mwk mxn myr mzn nad ngn nio nok npr nzd omr pab pen pgk php pkr pln pyg qar",
    "ron rsd rub rwf sar sbd scr sdg sek sgd shp sle sos srd ssp stn svc syp szl thb tjs tmt tnd top try ttd twd",
    "tzs uah ugx usd uyu uzs ved ves vnd vuv wst xaf xcd xcg xof xpf yer zar zmw zwg",
)


ISO_4217 = frozenset(code for line in _LIST_ONE for code in line.split())


# ISO 4217 currencies whose smallest unit isn't 1/100 (as Stripe lists them).
ZERO_DECIMAL = frozenset(
    ["bif", "clp", "djf", "gnf", "jpy", "kmf", "krw", "mga", "pyg", "rwf", "ugx", "vnd", "vuv", "xaf", "xof", "xpf"]
)


THREE_DECIMAL = frozenset(["bhd", "jod", "kwd", "omr", "tnd"])


def iso_decimals(currency: str) -> int | None:
    """Return the number of decimals in an ISO 4217 currency's smallest unit.

    Args:
        currency: A currency code, in any case, such as "USD" or "jpy".

    Returns:
        2 for most currencies, 0 for ones like JPY, 3 for ones like KWD, and None for anything that isn't an ISO
        4217 currency, such as a token like USDC or ETH.
    """
    if not isinstance(currency, str) or currency.lower() not in ISO_4217:
        return None
    c = currency.lower()
    return 0 if c in ZERO_DECIMAL else 3 if c in THREE_DECIMAL else 2


def fiat(minor: int | str, currency: str) -> dict:
    """Return an amount given in a fiat currency's minor units, such as cents, as a receipt Money dict."""
    return money(minor, iso_decimals(currency), currency.upper())


def block_receipt(
    state: BlockState,
    signer: RecordSigner,
    *,
    rail: str,
    outcome: Outcome,
    prev_hash: str | None = None,
    decided: bool = True,
    **fields: Any,
) -> Receipt:
    """Return the block's receipt, signed and linked after the block's prev_hash, or after `prev_hash` if given.

    The block supplies what every rail records the same way: the key, agent, mandate, verdict and times. `fields`
    holds what the rail says, such as url or to, max_money, offer, rail_detail and amount_reported. When a policy or
    the mandate decided the payment, the receipt carries the intent and offer they decided on, which the decision
    tokens hash. Pass `decided=False` for a receipt nothing decided, such as an MPP session's request beside its
    deposit."""
    if state.unreadable and outcome.error is not None and outcome.status is Status.SETTLEMENT_UNKNOWN:
        outcome = replace(outcome, error=replace(outcome.error, message=state.unreadable))
    decisions = state.decisions if decided else None
    common = {
        "idempotency_key": state.key,
        "signer": signer,
        "agent_name": state.agent,
        "url": None,
        "mandate_ref": state.mandate_ref,
        "mandate": _mandate_field(state, signer),
        "created_at": state.created_at,
        "policy_at": state.policy_at if decisions else None,
        "rail_submitted_at": state.submitted_at,
        "principal": state.principal,
        "attempt_no": _attempt_no(state),
    }
    common["purpose"] = _purpose_fields(state, signer)
    chosen = state.decided if decided else None
    if chosen is not None and chosen["intent"].get("mandate") is not None:  # decided under the presentation it holds,
        # which the receipt carries inside or keeps beside (decision tokens don't bind it)
        chosen = {**chosen, "intent": {**chosen["intent"], "mandate": common["mandate"]}}
    if chosen is not None:
        fields = {
            **fields,
            "to": chosen["intent"]["to"],
            "url": None,
            "max_money": chosen["intent"]["maxMoney"],
            "offer": chosen["offer"],
        }
    body = build(**{**common, **fields}, verdict=combine(decisions), rail=rail, outcome=outcome, final_at=now_rfc3339())
    if chosen is not None and (body["intent"] != chosen["intent"] or body["offer"] != chosen["offer"]):
        log.error(  # its decision tokens won't verify against it: a bug in the rail's adapter, not the payment
            "receipt %s doesn't carry the intent and offer its payment was decided on", body["receiptId"]
        )
    return Receipt(sealed(body, prev_hash or state.prev_hash, signer), body.full_rail_detail, state.beside)


def countersigned(state: BlockState, receipt: Receipt) -> Receipt:
    """Return the receipt with the vault's settled countersignature kept beside it, outside its hash.

    Only for a payment a vault-backed signer authorized; otherwise the receipt is returned as it is. A failure to
    countersign is logged and never fails the receipt."""
    ask = state.countersign
    if ask is None:
        return receipt
    if deferred(receipt.receipt_id, ask):  # pay(store=…): asked once the receipt is kept, over its hash as kept
        return receipt
    try:
        added = ask.ask(receipt.to_dict())
    except Exception:
        log.exception("couldn't ask the vault to countersign receipt %s", receipt.to_dict().get("receiptId"))
        return receipt
    return receipt.replaced(added) if added else receipt


def resolving_receipt(
    d: dict,
    outcome: Outcome,
    *,
    rail: str,
    via: str,
    prev_hash: str | None,
    signer: RecordSigner,
    detail: dict | None = None,
) -> Receipt:
    """Make a new receipt that resolves an open one, with what the rail now says.

    The new receipt names the open one in `railDetail.resolvesReceiptId` (section 3.3 of the receipt format spec,
    specs/provo-receipt-format.md), and keeps its intent, offer, principal, purpose and attempt number.

    Args:
        d: The open receipt, as a dict.
        outcome: What the rail now says happened.
        rail: The receipt's rail.
        via: How the outcome was learned, written to `railDetail.resolvesVia`.
        prev_hash: The hash of your newest receipt, which the new receipt links after.
        signer: The receipt signer.
        detail: More rail detail to merge over the open receipt's.

    Returns:
        The new, signed receipt.
    """
    rail_detail = {**(d.get("railDetail") or {}), **(detail or {}), "resolvesReceiptId": d["receiptId"]}
    rail_detail["resolvesVia"] = via
    body = build(
        idempotency_key=d["idempotencyKey"],
        signer=signer,
        agent_name=d["agent"]["name"],
        url=None,
        to=d["intent"]["to"],
        mandate_ref=d["intent"].get("mandateRef"),
        mandate=d["intent"].get("mandate"),
        max_money=d["intent"]["maxMoney"],
        offer=d["offer"],
        verdict=None,
        outcome=outcome,
        rail=rail,
        rail_detail=rail_detail,
        created_at=d["timestamps"]["createdAt"],
        final_at=now_rfc3339(),  # when it was resolved: the block's clock, never core's
        rail_submitted_at=d["timestamps"]["railSubmittedAt"],
        **carried(d),
    )
    return Receipt(seal(body, prev_hash, signer), body.full_rail_detail)
