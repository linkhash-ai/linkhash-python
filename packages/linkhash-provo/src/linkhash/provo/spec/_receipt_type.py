"""The payment receipt as a `linkhash.core` record type: what the verifier asks of a receipt beyond its links.

A whole receipt carries every field the receipt spec gives it, in a schema version this verifier knows, with an
outcome the outcome vocabulary allows. Its anomalies are the ones its amounts show, its verdict holds, and each
decision token checks against its issuer's key: a policy service's against the policy services' keys given, a local
one against the receipt's own key.
"""

from collections.abc import Iterable, Mapping, Sequence

from linkhash.core.engine_key_history import issuer_keys
from linkhash.core.parse import dict_at
from linkhash.core.vault import VaultKey

from ._assurance import lowered as assurance_lowered
from ._assurance import problem as assurance_problem
from ._receipt_size import problem as size_problem
from ._signed_decisions import problem as unsigned_problem
from ._signed_decisions import unsigned_policies_given
from ._timestamps import problem as times_problem
from .anomalies import check_anomalies
from .completeness import problem as incomplete
from .countersignatures import problem as countersignature_problem
from .outcome import Outcome
from .receipt import FIELDS, SCHEMA_VERSION
from .tokens import check as check_token
from .verdicts import deciding
from .verdicts import problem as verdict_problem

KNOWN_SCHEMAS = (SCHEMA_VERSION,)
# Strings when present. Anything else is reported as a malformed receipt, never a crash.
_IF_PRESENT = (
    (None, "idempotencyKey"),
    ("agent", "keyFingerprint"),
    ("outcome", "status"),
    ("timestamps", "createdAt"),
)


class ReceiptType:
    """The payment receipt's record type, for `linkhash.core.verify()`.

    Args:
        whole: Whether a receipt must carry every field. False checks only the links, hashes and signatures, as for
            the spec's own link vectors.
        policy_service_keys: The policy services' keys (`{fingerprint: public key}` or an `EngineKeyHistory`) that
            must have issued each enforce or shadow decision's token.
        vaults: The vaults' identity keys every countersignature must be one of. None given: not checked.
        unsigned_policies: With `policy_service_keys` given, the policies known not to sign, whose decisions may
            carry no token.
    """

    schema = SCHEMA_VERSION

    def __init__(
        self,
        whole: bool = True,
        policy_service_keys: Mapping | None = None,
        vaults: Sequence[str | VaultKey] = (),
        unsigned_policies: Iterable[str] = (),
    ) -> None:
        self._whole, self._vaults = whole, vaults
        self._services = issuer_keys(policy_service_keys)
        self._unsigned_policies = unsigned_policies_given(unsigned_policies)

    def key_fingerprint(self, record: dict) -> object:
        """Return the fingerprint of the key the receipt names (`agent.keyFingerprint`)."""
        return dict_at(record, "agent").get("keyFingerprint")

    def shape(self, record: dict) -> str | None:
        """Return what is wrong with the fields every check reads, or None."""
        for outer, key in _IF_PRESENT:
            value = (record if outer is None else dict_at(record, outer)).get(key)
            if value is not None and not isinstance(value, str):
                return f"malformed receipt: {key if outer is None else outer + '.' + key} must be a string"
        return None

    def check(self, record: dict, keys: Mapping) -> str | None:
        """Return what is wrong with one receipt beyond its links, hash and signature, or None."""
        return (
            (self._whole and _not_whole(record))
            or _inconsistent(record)
            or _verdict_error(record, keys, self._services)
            or unsigned_problem(record, self._services, self._unsigned_policies)
            or (countersignature_problem(record, self._vaults, self._services) if self._vaults else None)
        )

    def check_chain(self, records: Sequence[dict]) -> tuple[str, str | None] | None:
        """Return (error, receiptId) for a receipt that lowers the chain's assurance tier, or None."""
        # what spans a chain's payments is checked across every chain, in verify()
        return assurance_lowered(records)


def problem_alone(record: dict) -> str | None:
    """Return what a receipt's own fields show is wrong with it, or None. No key is at hand, and its signature may
    still be to come."""
    return _not_whole({"signature": None, **record}) or _inconsistent(record)


def _inconsistent(record: dict) -> str | None:
    return assurance_problem(record) or check_anomalies(record)


def _not_whole(r: dict) -> str | None:
    """Return why a receipt isn't whole, or None.

    It needs every field (null when unknown), a known schema version, and an outcome the vocabulary allows. A
    receipt that isn't whole is malformed even when signed: whoever made it can sign anything."""
    missing = [k for k in FIELDS if k not in r]
    if missing:
        return f"malformed receipt: no {', '.join(missing)} (PRF §3: every field, null when unknown)"
    if r["schemaVersion"] not in KNOWN_SCHEMAS:
        known = ", ".join(KNOWN_SCHEMAS)
        return f"unknown schemaVersion {r['schemaVersion']!r} (this verifier reads {known})"
    found = incomplete(r) or times_problem(r) or size_problem(r)  # every key of its objects too, its times, its size
    if found:
        return found
    if not isinstance(r["idempotencyKey"], str) or not r["idempotencyKey"]:
        return "malformed receipt: idempotencyKey is the payment's key, a non-empty string (PRF §3)"
    outcome = r["outcome"]
    if not isinstance(outcome, dict):
        return "malformed receipt: outcome must be an object"
    try:
        Outcome.from_dict({**outcome, "railReference": r["railReference"], "amountSettled": r["amountSettled"]})
    except (ValueError, KeyError, TypeError) as e:
        return f"an outcome POV doesn't allow: {e}"
    return None


def _verdict_error(r: dict, keys: Mapping, issuers: Mapping) -> str | None:
    """Return what is wrong with the receipt's verdict, or None.

    The verdict must be well formed and agree with the outcome: a payment stopped before signing names the decision
    that stopped it. Each decision token must check against its issuer's key and this receipt."""
    verdict = r.get("verdict")
    found = verdict_problem(verdict)
    if found:
        return found
    outcome = dict_at(r, "outcome")
    status, kind = outcome.get("status"), (verdict or {}).get("kind")
    stopped = (deciding(verdict) or {}).get("decisionId")  # a deny's or an ask's: problem() checked there is one
    if status == "policy_blocked" and (kind != "deny" or outcome.get("decisionId") != stopped):
        return "a policy_blocked receipt's verdict denies it, and its outcome names that decision (decisionId)"
    if kind == "deny" and status != "policy_blocked":
        return f"its verdict denied the payment, but its outcome is {status}"
    if kind == "ask" and not (
        status == "pending"
        and outcome.get("pendingReason") == "human_approval"
        and outcome.get("decisionId") == stopped
    ):
        return "its verdict asked for approval: the outcome is pending (human_approval), naming that decision"
    for d in (verdict or {}).get("decisions") or ():
        if d.get("decisionToken") is not None:
            found = check_token(d["decisionToken"], keys=keys, issuers=issuers, receipt=r, decision=d)
            if found:
                return found
    return None
