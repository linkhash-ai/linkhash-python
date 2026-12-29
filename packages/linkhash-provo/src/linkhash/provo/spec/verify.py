"""Verify payment receipts with only public keys.

Wraps `linkhash.core.verify()`, which follows the links, with the payment checks: each receipt read as the receipt
format spec says, no payment settled twice, no decision token used for two payments, and each rail's own checks,
every rail's unless the caller names them. It never raises on hostile input.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from linkhash.core.anchor_witnesses import problem as anchor_witness_problem
from linkhash.core.anchor_witnesses import uncounted as anchor_uncounted
from linkhash.core.anchor_witnesses import witnessed as anchor_witnessed
from linkhash.core.engine_key_history import Issuers, issuer_keys
from linkhash.core.parse import dict_at, parse_record
from linkhash.core.record_types import RecordType
from linkhash.core.vault import VaultKey
from linkhash.core.verify import ChainChecks
from linkhash.core.verify import Report as LinkReport
from linkhash.core.verify import verify as verify_links

from ._assurance import declared
from ._rail_checks import every_rail_checks
from ._receipt_type import ReceiptType
from ._signed_decisions import unsigned
from ._token_reuse import TokensUsedOnce
from .anchoring import check as check_anchored
from .countersignatures import settled_by_a_vault, uncounted, vault_keys
from .publishing import check as check_published

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from linkhash.core.key_lists import PublicKeys

__all__ = [
    "NOTHING_CHECKED",
    "Report",
    "verify",
]

NOTHING_CHECKED = "no receipts: nothing was checked"  # the error of a verify() given none


@dataclass(frozen=True, kw_only=True)
class Report(LinkReport):
    """What `verify()` found.

    Holds everything `linkhash.core.verify.Report` holds (`ok`, `count`, `chains`, `error`, `broken_at` and the rest),
    plus what the payment checks counted.

    Attributes:
        statuses: How many receipts ended in each outcome status.
        assurance: How many receipts declare each assurance tier. A receipt that declares none counts as "signed".
        anchors: With `anchors=`, how many anchors hold.
        anchored: With `anchors=`, how many receipts the anchors cover.
        unanchored: With `anchors=`, how many receipts no anchor covers yet.
        publications: With `publications=`, how many publication records hold.
        published: How many receipts the newest published anchor covers.
        unpublished: How many receipts are not under a published anchor.
        witnessed: With `anchors=` and `vaults=`, the receipts under anchors a vault countersigned.
        countersigned: With `vaults=`, the settled receipts that carry a checked vault countersignature.
        rail_checks: The checks that ran beside the payment checks, each by its rail's name ("x402", "mpp", "acp",
            "ucp", "card"), or by its class's name for a check that names no rail. Empty with `checks=()`.
        unsigned: By policy id, how many receipts carry a policy service's decision with no decision token.
        uncounted: With `vaults=`, each countersignature left out of `countersigned` and `witnessed`, as
            `{"of": id, "type": ..., "reason": ...}`. These are signed by a retired or leaked vault key, and nothing
            but the agent's own word dates them before that.
    """

    statuses: dict[str, int] = field(default_factory=dict)
    assurance: dict[str, int] = field(default_factory=dict)
    anchors: int = 0
    anchored: int = 0
    unanchored: int = 0
    publications: int = 0
    published: int = 0
    unpublished: int = 0
    witnessed: int = 0
    countersigned: int = 0
    rail_checks: tuple[str, ...] = ()
    unsigned: dict[str, int] = field(default_factory=dict)
    uncounted: tuple[dict[str, str | None], ...] = ()


class _Payments:
    """Across every chain: how many receipts ended in each status, and no idempotency key settled twice."""

    def __init__(
        self, other_schemas: frozenset, vaults: tuple[VaultKey, ...] = (), policy_service_keys: Mapping | None = None
    ) -> None:
        self.statuses: dict = {}
        self.unsigned: dict = {}
        self.uncounted: list = []
        self._vaults, self._policy_service_keys = vaults, policy_service_keys
        self.countersigned = 0
        self.assurance: dict = {}
        self._settled: set = set()
        self._other_schemas = other_schemas

    def receipts(self, chain: Sequence[dict]) -> list[dict]:
        """The chain's payment receipts: everything but the records of the other types the caller gave."""
        if not self._other_schemas:
            return list(chain)
        return [r for r in chain if r.get("schemaVersion") not in self._other_schemas]

    def check_chain(self, chain: Sequence[dict]) -> tuple[str, str | None] | None:
        for receipt in self.receipts(chain):
            for tier in declared(receipt):
                self.assurance[tier] = self.assurance.get(tier, 0) + 1
            for policy_id in unsigned(receipt):
                self.unsigned[policy_id] = self.unsigned.get(policy_id, 0) + 1
            if self._vaults:
                self.uncounted += uncounted(receipt, self._vaults, self._policy_service_keys)
            status = dict_at(receipt, "outcome").get("status", "unknown")
            self.statuses[status] = self.statuses.get(status, 0) + 1
            if status == "settled":
                if self._vaults and settled_by_a_vault(receipt, self._vaults, self._policy_service_keys):
                    self.countersigned += 1
                key = receipt.get("idempotencyKey")
                if not isinstance(key, str) or not key:  # no key: a payment of its own, never merged with another
                    continue
                if key in self._settled:
                    return f"idempotencyKey {key!r} settled twice", receipt["receiptId"]
                self._settled.add(key)
        return None


class _OnReceipts:
    """A rail's checks, given each chain's payment receipts only."""

    def __init__(self, checks: ChainChecks, payments: _Payments) -> None:
        self._checks, self._payments = checks, payments

    def check_chain(self, chain: list[dict]) -> tuple[str, str | None] | None:
        return self._checks.check_chain(self._payments.receipts(chain))

    def check_chains(self, chains: Sequence[Sequence[dict]]) -> tuple[str, str | None] | None:
        spanning = getattr(self._checks, "check_chains", None)
        return spanning([self._payments.receipts(chain) for chain in chains]) if spanning else None


def verify(
    receipts: Iterable[dict | str | bytes | bytearray],
    public_keys: PublicKeys,
    *,
    checks: Iterable[ChainChecks] | None = None,
    continue_from: str | Iterable[str] | None = (),
    schema: bool = True,
    types: Sequence[RecordType] = (),
    policy_service_keys: Issuers = (),
    vaults: Iterable[str | Ed25519PublicKey | VaultKey | dict] = (),
    links: bool = True,
    anchors: Iterable[dict | str | bytes | bytearray] | None = None,
    one_chain_per_key: bool = False,
    publications: Iterable[dict | str | bytes | bytearray] | None = None,
    unsigned_policies: Iterable[str] = (),
    chains_ending_under_replaced_keys: bool = False,
) -> Report:
    """Check payment receipts, in any order, with only public keys.

    Follows each chain's links as `linkhash.core.verify()` does, and checks what the receipt format spec
    (specs/provo-receipt-format.md) says of each payment: every field present, a known schema version, an outcome
    the outcome vocabulary allows, a verdict that holds, no payment settled twice and no decision token used on two
    payments. Then it runs each rail's own checks. By default the receipts are whole histories, so every chain starts at
    "genesis". Many chains may share one agent name and key, so chains are never told apart by name. No receipts at
    all is no proof of anything, so it fails: "no receipts: nothing was checked".

    Args:
        receipts: The receipts, as dicts or their JSON text.
        public_keys: The agents' public keys. An agent whose key was replaced gives its keys as a list, oldest first.
        checks: The checks beside the payment checks. None, the default, runs every rail's own checks (x402, MPP,
            ACP, UCP and cards). None needs its rail's SDK, except to check a payment channel's vouchers (`x402[evm]`
            for x402's, `pympp[tempo]` for MPP's). Give a list for exactly those, such as
            `[X402Checks(), MandateChecks(...)]`, or `()` for none. Each has `check_chain(chain)` and, optionally,
            `check_chains(chains)` for what spans chains (see `ChainChecks`). `Report.rail_checks` names those that
            ran.
        continue_from: For a window of each chain since your last check: the receipt hashes you recorded then, one
            per chain. Include "genesis" to allow new chains. With `anchors=`, also the root of the newest anchor
            checked then; with `publications=`, also the top hash of the newest publication checked then.
        schema: Whether each receipt must be whole. False checks only the links, hashes and signatures.
        types: Other linked record types the chains may hold beside receipts, such as statement records. The
            payment and rail checks see only the receipts.
        policy_service_keys: The keys of the policy services whose decisions you trust: public keys,
            `{fingerprint: key}`, a policy engine's `GET /v1/jwks` answer, or an `EngineKeyHistory`. Decisions made in
            enforce or shadow mode must carry a token signed by one of these. A retired key's token checks only if
            issued before the key was retired and valid for no more than 300 seconds; a leaked key's token never
            checks.
        vaults: The identity keys of the vaults whose countersignatures you trust (hex or Ed25519 public keys), or a
            vault's key history as the vault's operator publishes it (`{"keys": [...]}`). Given, every countersignature
            on a receipt or anchor must be one of theirs. Without it, countersignatures aren't checked.
        links: False checks each receipt on its own, without following links, for a receipt shown apart from its
            chain. `Report.chains` is then 0.
        anchors: The anchors kept beside the receipts, as dicts or their JSON text. A receipt removed from an
            anchored window, the newest included, is caught.
        one_chain_per_key: Whether to refuse a second chain signed with the same agent's key, so that a pass means
            one whole history per key.
        publications: One chain's publication records, as dicts or their JSON text, with its anchors in `anchors=`.
            This reads no public medium; `check_written()` does that.
        unsigned_policies: The ids of policies known not to sign their decisions. With `policy_service_keys=` given,
            their decisions may carry no token; they are counted in `Report.unsigned`.
        chains_ending_under_replaced_keys: Whether to accept a chain whose newest receipt is signed by an agent's
            key that was replaced (a later key of the agent is given). By default it is refused: whoever kept the
            replaced key could have started it after the change. Allow it for chains that ended before the change.

    Returns:
        A `Report`. `report.ok` is True when every check held; otherwise `error` and `broken_at` name the first
        problem.

    Raises:
        ValueError: `anchors=` or `publications=` is given with `links=False`, or a vault key is given twice.
        ImportError: A check needs a package that isn't installed, which the message says how to install. Nothing is
            said of the receipts.
    """
    vaults_hex = vault_keys(vaults)
    if anchors is not None and not links:
        raise ValueError("anchors= cover chains: they aren't checked with links=False")
    if publications is not None and not links:
        raise ValueError("publications= cover chains: they aren't checked with links=False")
    kept = list(receipts) if anchors is not None else receipts
    services = issuer_keys(policy_service_keys)
    given = list(every_rail_checks() if checks is None else checks)
    receipt_type = ReceiptType(
        whole=schema, policy_service_keys=services, vaults=vaults_hex, unsigned_policies=unsigned_policies
    )
    payments = _Payments(frozenset(t.schema for t in types), vaults=vaults_hex, policy_service_keys=services)
    found = verify_links(
        kept,
        public_keys,
        types=[receipt_type, *types],
        continue_from=continue_from,
        checks=[payments, TokensUsedOnce(payments.receipts), *(_OnReceipts(check, payments) for check in given)],
        default=receipt_type,  # a receipt naming no schema version it knows is still read, and refused, as a receipt
        links=links,
        one_chain_per_key=one_chain_per_key,
        chains_ending_under_replaced_keys=chains_ending_under_replaced_keys,
    )
    report = Report(
        **vars(found),
        statuses=payments.statuses,
        assurance=payments.assurance,
        countersigned=payments.countersigned,
        rail_checks=tuple(getattr(check, "rail", "") or type(check).__name__ for check in given),
        unsigned=payments.unsigned,
        uncounted=tuple(payments.uncounted),
    )
    if report.ok and not report.count:
        return replace(report, ok=False, error=NOTHING_CHECKED)
    # as verify_links reads it: one hash, several, or none (the anchors' and publications' checks take several)
    earlier = (continue_from,) if isinstance(continue_from, str) else continue_from or ()
    held = None
    if anchors is not None and report.ok:
        report, held = _check_anchors(report, kept, anchors, public_keys, earlier, vaults_hex)
    if publications is not None and report.ok:
        report = _check_publications(report, held, publications, earlier)
    return report


def _check_anchors(
    report: Report,
    receipts: Iterable,
    anchors: Iterable[dict | str | bytes | bytearray],
    public_keys: PublicKeys,
    continue_from: Iterable[object] = (),
    vaults: tuple[VaultKey, ...] = (),
) -> tuple[Report, list[dict] | None]:
    """Check the anchors against the receipts `verify()` just checked.

    Returns the report with what the anchors cover (or the first one that doesn't hold), and the anchors as read."""
    try:
        given = [a if isinstance(a, dict) else parse_record(a) for a in anchors]
    except (ValueError, TypeError) as e:
        return replace(report, ok=False, error=f"unreadable anchor ({e})"), None
    records = [r if isinstance(r, dict) else parse_record(r) for r in receipts]
    found = check_anchored(records, given, public_keys, continue_from)
    report = replace(report, anchors=found.anchors, anchored=found.anchored, unanchored=found.unanchored)
    if not found.ok:
        return replace(report, ok=False, error=f"anchor: {found.error}", broken_at=found.broken_at), given
    if vaults:  # each anchor's vault countersignatures, and how many receipts the countersigned anchors cover
        for a in given:
            wrong = anchor_witness_problem(a, vaults)
            if wrong:
                return replace(report, ok=False, error=f"anchor: {wrong}", broken_at=a.get("anchorId")), given
        uncounted = [  # each witness left out of witnessed, and why
            {"of": a.get("anchorId"), "type": "vault.anchored", "reason": why}
            for a in given
            for why in anchor_uncounted(a, vaults)
        ]
        report = replace(
            report,
            witnessed=sum(a["window"]["count"] for a in given if anchor_witnessed(a, vaults)),
            uncounted=(*report.uncounted, *uncounted),
        )
    return report, given


def _check_publications(
    report: Report,
    anchors: list[dict] | None,
    publications: Iterable[dict | str | bytes | bytearray],
    continue_from: Iterable[object] = (),
) -> Report:
    """Check the publication records against the anchors `verify()` just checked.

    Returns the report with how many receipts they cover, or the first record that doesn't hold."""
    report = replace(report, unpublished=report.count)
    if anchors is None:
        return replace(
            report, ok=False, error="publication: publications are checked against a chain's anchors: give them"
        )
    try:
        given = [parse_record(p) if isinstance(p, str | bytes | bytearray) else p for p in publications]
    except (ValueError, TypeError) as e:
        return replace(report, ok=False, error=f"publication: unreadable publication record ({e})")
    found = check_published(anchors, given, continue_from)
    report = replace(
        report,
        publications=found.publications,
        published=found.published,
        unpublished=report.count - found.published,
    )
    if not found.ok:
        return replace(report, ok=False, error=f"publication: {found.error}", broken_at=found.broken_at)
    return report
