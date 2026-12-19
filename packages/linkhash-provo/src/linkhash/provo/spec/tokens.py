"""Decision tokens: the signed, short-lived record of one allow.

A token is a compact JWS signed with Ed25519, its header and claims in canonical JSON (RFC 8785). Its `intentHash`
binds it to one payment: the SHA-256 of the canonical `{"intent", "offer"}` as the receipt carries them, without the
intent's mandate, so anyone can compute it again from the receipt.

In local mode the library issues the token itself with the agent's own key, so it proves no more than the receipt
does. A token binds a payment only where a vault, outside the agent's control, refuses to sign without one from an
issuer it trusts. See section 3.8 of the receipt spec (specs/provo-receipt-format.md).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from cryptography.exceptions import InvalidSignature
from linkhash.core.canonical import canonicalize, sha256_hex_prefixed
from linkhash.core.decision_tokens import HEADER, read
from linkhash.core.decision_tokens import b64 as _b64
from linkhash.core.engine_key_history import EngineKeyHistory
from linkhash.core.engine_keys import LONGEST_SECONDS
from linkhash.core.errors import LinkHashError
from linkhash.core.key_lists import Keys
from linkhash.core.parse import dict_at
from linkhash.core.times import parse_rfc3339

from ._timestamps import handed_to_the_rail

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

__all__ = [
    "CLAIMS",
    "CLOCK_SKEW_SECONDS",
    "DecisionTokenFailed",
    "MANDATE_FIELDS",
    "TOKEN_SECONDS",
    "check",
    "intent_hash",
]

TOKEN_SECONDS = 60  # from the decision to the payment's submission
# How far past a token's exp the payment may be submitted, for clocks that differ: the issuer's clock sets exp, and
# the agent's sets the receipt's railSubmittedAt.
CLOCK_SKEW_SECONDS = 10
CLAIMS = ("iss", "decisionId", "org", "intentHash", "agentFp", "policyId", "policyVer", "kind", "iat", "exp", "jti")


class DecisionTokenFailed(LinkHashError):
    """Raised when the agent's key signs a decision token whose signature doesn't verify. The payment isn't made."""


MANDATE_FIELDS = ("mandateRef", "mandate")  # the intent's mandate, which a decision token doesn't bind


def intent_hash(intent: object, offer: object) -> str:
    """Return the SHA-256 of the canonical `{"intent", "offer"}` as a receipt carries them, without the mandate.

    Args:
        intent: The payment's intent.
        offer: The offer it pays.
    """
    if isinstance(intent, dict):
        intent = {k: v for k, v in intent.items() if k not in MANDATE_FIELDS}
    return sha256_hex_prefixed(canonicalize({"intent": intent, "offer": offer}))


def issue(
    signer: RecordSigner,
    *,
    decision_id: str,
    policy_id: str | None,
    policy_version: int | str | None,
    intent: object,
    offer: object,
    now: float,
    org: str | None = None,
) -> str:
    """Issue a decision token for one allow, signed with the agent's key (local mode).

    The signature is checked against the signer's own public key before the token is used.

    Raises:
        DecisionTokenFailed: The signer is broken or hostile and its signature doesn't verify.
    """
    iat = int(now)  # the caller's clock, in Unix seconds: this code reads none
    claims = {
        "iss": signer.fingerprint,
        "decisionId": decision_id,
        "org": org,
        "intentHash": intent_hash(intent, offer),
        "agentFp": signer.fingerprint,
        "policyId": policy_id,
        "policyVer": policy_version,
        "kind": "allow",
        "iat": iat,
        "exp": iat + TOKEN_SECONDS,
        "jti": uuid.uuid4().hex,
    }
    signing_input = f"{_b64(canonicalize(HEADER))}.{_b64(canonicalize(claims))}".encode("ascii")
    raw = signer.sign(signing_input)
    try:
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != 64:
            raise InvalidSignature()
        signer.public_key().verify(bytes(raw), signing_input)
    except InvalidSignature:
        raise DecisionTokenFailed(
            f"signer {signer.fingerprint} returned a decision token signature that doesn't verify"
        ) from None
    return f"{signing_input.decode('ascii')}.{_b64(bytes(raw))}"


def _for_the_receipt_s_agent(keys: Mapping, approved_for: str | None, sealed_by: str | None) -> bool:
    """Return whether a token approved for one key is for the agent whose key sealed the receipt.

    Either the same key, or an earlier key of the same agent, replaced between the approval and the receipt."""
    if approved_for is None or sealed_by is None:
        return False
    if approved_for == sealed_by:
        return True
    return (
        isinstance(keys, Keys)
        and keys.same_identity(approved_for, sealed_by)
        and keys.place(approved_for) <= keys.place(sealed_by)
    )


def check(token: object, *, keys: Mapping, receipt: dict, decision: dict, issuers: Mapping | None = None) -> str | None:
    """Return what is wrong with one decision's token, or None.

    The signature must check against the issuer's key. The token must match its decision (decisionId, kind,
    policyId, policyVer), the receipt's agent key, intent and offer, and the payment must have been submitted before
    it expired; the token must last no longer than 300 seconds (`LONGEST_SECONDS`), and must have been issued before
    the payment was submitted and, for the first decision, before its `policyAt`, give or take `CLOCK_SKEW_SECONDS`.

    A local decision's token is issued with the receipt's own key. A policy service's (enforce or shadow) must be
    issued by one of `issuers`; the agent's own key never stands for a policy service. Issuers given with their
    history (an `EngineKeyHistory`) hold each key to it: a retired key's token counts only when issued before the
    retirement and valid for no more than 300 seconds, and a leaked key's never counts.

    Args:
        token: The decision token.
        keys: The agents' public keys, by fingerprint.
        receipt: The receipt the decision is on.
        decision: The decision the token is for.
        issuers: The policy services' keys the checker trusts, `{fingerprint: public key}` or an `EngineKeyHistory`.
    """
    try:
        header, claims, signing_input, signature = read(token)
    except ValueError as e:
        return f"unreadable decision token ({e})"
    if header.get("alg") != "EdDSA":
        return "a decision token is signed with EdDSA"
    key, problem = _issuer_key(claims.get("iss"), keys=keys, receipt=receipt, decision=decision, issuers=issuers)
    if problem:
        return problem
    try:
        key.verify(signature, signing_input)
    except (InvalidSignature, ValueError, TypeError):
        return "the decision token's signature doesn't verify against its issuer's key"
    return (
        _by_a_key_still_good(claims, decision, issuers)
        or _against_decision(claims, keys, receipt, decision)
        or _in_time(claims, receipt, decision)
    )


def _issuer_key(iss: Any, *, keys: Mapping, receipt: dict, decision: dict, issuers: Mapping | None) -> tuple[Any, str]:
    """(the key the token's issuer signs with, "") or (None, why it has none it may sign with)."""
    if not isinstance(iss, str):
        return None, "the decision token's iss is its issuer's key fingerprint, a string"
    if decision.get("policyMode") == "local":
        if iss != (receipt.get("agent") or {}).get("keyFingerprint"):
            return None, "a local decision's token is issued with the receipt's own key"
        key = keys.get(iss)
    else:
        key = (issuers or {}).get(iss)
        if key is None:
            return None, (
                f"no policy service key given (policy_service_keys) for the decision token's issuer {str(iss)[:80]}: "
                f"a {decision.get('policyMode')} decision is a policy service's"
            )
    if key is None:
        return None, f"no public key given for the decision token's issuer {str(iss)[:80]}"
    return key, ""


def _by_a_key_still_good(claims: dict, decision: dict, issuers: Mapping | None) -> str | None:
    """Return why a policy service's key no longer vouches for this token, or None.

    Applies only to issuers given with their history (an `EngineKeyHistory`). Plain keys have no history."""
    if decision.get("policyMode") == "local" or not isinstance(issuers, EngineKeyHistory):
        return None
    return issuers.refuses_token(claims.get("iss"), claims.get("iat"), claims.get("exp"))


def _against_decision(claims: dict, keys: Mapping, receipt: dict, decision: dict) -> str | None:
    """What in the token isn't its decision's, or its receipt's agent, intent and offer."""
    expected = {
        "decisionId": decision.get("decisionId"),
        "kind": decision.get("kind"),
        "policyId": decision.get("policyId"),
        "policyVer": decision.get("policyVersion"),
    }
    for claim, value in expected.items():
        if claims.get(claim) != value or claim not in claims:
            return f"the decision token's {claim} isn't its decision's"
    if not _for_the_receipt_s_agent(keys, claims.get("agentFp"), (receipt.get("agent") or {}).get("keyFingerprint")):
        return "the decision token's agentFp isn't its decision's"
    try:
        recomputed = intent_hash(receipt.get("intent"), receipt.get("offer"))
    except (TypeError, ValueError, RecursionError):
        return "the receipt's intent and offer can't be canonicalized"
    if claims.get("intentHash") != recomputed:
        return "the decision token's intentHash isn't the receipt's intent and offer"
    return None


def _in_time(claims: dict, receipt: dict, decision: dict) -> str | None:
    """Return why the token's times don't fit its payment, or None.

    A token lasts at most `LONGEST_SECONDS`, whoever issued it. It was issued before the payment was submitted
    (`railSubmittedAt`), and the first decision's before the policies' time (`policyAt`), give or take
    `CLOCK_SKEW_SECONDS`; and the payment was submitted before it expired. A payment handed to its rail says when, in
    `railSubmittedAt`. One that wasn't sent (a refusal, an ask, or a failure before it was sent) has no such time."""
    iat, exp = claims.get("iat"), claims.get("exp")
    if type(iat) is not int or type(exp) is not int or exp < iat:
        return "the decision token's iat and exp aren't times"
    if exp - iat > LONGEST_SECONDS:
        return f"the decision token lasts longer than {LONGEST_SECONDS} s"
    times = dict_at(receipt, "timestamps")
    decisions = dict_at(receipt, "verdict").get("decisions")
    first = isinstance(decisions, list) and bool(decisions) and decisions[0] is decision
    if first and times.get("policyAt") is not None:  # when the first decision was recorded: after its token
        decided = _seconds(times["policyAt"])
        if decided is None:
            return "unreadable policyAt"
        if iat > decided + CLOCK_SKEW_SECONDS:
            return f"the decision token was issued after its policy decided (more than {CLOCK_SKEW_SECONDS} s after)"
    submitted = times.get("railSubmittedAt")
    if submitted is None:
        if handed_to_the_rail(receipt):
            return (
                "a payment handed to its rail says when (railSubmittedAt): its decision token's expiry is "
                "checked against it"
            )
        return None
    when = _seconds(submitted)
    if when is None:
        return "unreadable railSubmittedAt"
    if iat > when + CLOCK_SKEW_SECONDS:
        return f"the decision token was issued after the payment was submitted (more than {CLOCK_SKEW_SECONDS} s after)"
    if when > exp + CLOCK_SKEW_SECONDS:
        return f"the payment was submitted after its decision token expired (more than {CLOCK_SKEW_SECONDS} s after)"
    return None


def _seconds(when: object) -> float | None:
    """An RFC 3339 time in seconds since 1970, or None when it isn't one."""
    try:
        return parse_rfc3339(when).timestamp()  # type: ignore[arg-type]
    except (TypeError, ValueError, AttributeError):
        return None
