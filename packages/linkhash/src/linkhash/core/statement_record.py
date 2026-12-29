"""The statement record: one signed statement, sealed into a ledger's chain with the signatures on it.

    body = statement_record(ledger="group:research", seq=12, statement=statement,
                            signatures=[sign_statement(ana, statement), sign_statement(ben, statement)],
                            signer=ledger_key, created_at=now_rfc3339())
    record = seal(body, prev_hash, ledger_key, named_key=ledger_key.fingerprint)

The record proves that these keys signed this statement, that the ledger's key recorded it at this place, and that
nothing before it was removed or changed. Whether the right people signed is for whoever defines the statement to
decide. See section 5 of specs/linkhash-linked-records.md.
"""

from collections.abc import Collection, Mapping, Sequence

from .chain import GENESIS, LINK_FIELDS, is_hash
from .ids import new_record_id
from .parse import dict_at
from .signing import RecordSigner, SignerKind
from .statements import signed_by, statement_hash
from .times import parse_rfc3339

__all__ = [
    "FIELDS",
    "SCHEMA",
    "STATEMENT_RECORD",
    "StatementRecord",
    "statement_record",
]

SCHEMA = "linkhash-statement/1.0"
FIELDS = ("schemaVersion", "receiptId", "ledger", "statement", "statementHash", "signatures", "timestamps")
_LEDGER_KEYS = {"id", "seq", "keyFingerprint", "signer"}
_SIGNATURE_KEYS = {"keyFingerprint", "signature"}


def statement_record(
    *, ledger: str, seq: int, statement: dict, signatures: Sequence[Mapping], signer: RecordSigner, created_at: str
) -> dict:
    """Build the unsealed body of a statement record, to pass to `seal()`.

    Args:
        ledger: The ledger's id.
        seq: The statement's number in the ledger, counting from 1.
        statement: The statement, a JSON object.
        signatures: The signatures on it, each as `sign_statement()` returns it. At least one.
        signer: The ledger's key, which will seal the record.
        created_at: When the record was made, as an RFC 3339 timestamp. The library reads no clock.

    Returns:
        The record's body.

    Raises:
        ValueError: An empty ledger id, a `seq` below 1, no signatures, or a `created_at` that isn't an RFC 3339
            time with its offset.
    """
    if not isinstance(ledger, str) or not ledger:
        raise ValueError("a ledger's id is a non-empty string")
    if type(seq) is not int or seq < 1:
        raise ValueError("a statement's number in its ledger is a whole number, from 1")
    if not signatures:
        raise ValueError("a statement record carries at least one signature")
    parse_rfc3339(created_at)
    return {
        "schemaVersion": SCHEMA,
        "receiptId": new_record_id(),
        "ledger": {
            "id": ledger,
            "seq": seq,
            "keyFingerprint": signer.fingerprint,
            "signer": str(getattr(signer, "kind", SignerKind.LOCAL)),
        },
        "statement": statement,
        "statementHash": statement_hash(statement),
        "signatures": [{"keyFingerprint": s["keyFingerprint"], "signature": s["signature"]} for s in signatures],
        "timestamps": {"createdAt": created_at},
    }


class StatementRecord:
    """The record type `verify()` reads statement records with.

    `STATEMENT_RECORD` is an instance that doesn't check passkeys' sites.

    Args:
        origins: The sites a passkey's signature on a statement may have been made on, that is, the address people
            sign at. None doesn't check the site.
    """

    schema = SCHEMA

    def __init__(self, origins: Collection[str] | None = None) -> None:
        self._origins = origins

    def key_fingerprint(self, record: dict) -> object:
        """Return the ledger key's fingerprint the record names (`ledger.keyFingerprint`).

        Args:
            record: A statement record.
        """
        return dict_at(record, "ledger").get("keyFingerprint")

    def shape(self, record: dict) -> str | None:
        """Check that `ledger.keyFingerprint` is a string, before the record's hash is checked.

        Args:
            record: A statement record, not yet checked.

        Returns:
            What is wrong, or None.
        """
        ledger = record.get("ledger")
        if not isinstance(ledger, dict) or not isinstance(ledger.get("keyFingerprint"), str):
            return "malformed statement record: ledger.keyFingerprint must be a string"
        return None

    def check(self, record: dict, keys: Mapping) -> str | None:
        """Check one record's fields, its statement hash and every signature on the statement.

        Args:
            record: A statement record whose own hash and signature hold.
            keys: Public keys by fingerprint. Every signer of the statement must be among them.

        Returns:
            What is wrong, or None.
        """
        return _malformed(record) or _unsigned(record, keys, self._origins)

    def check_chain(self, records: Sequence[dict]) -> tuple[str, str | None] | None:
        """Check that a chain keeps to one ledger and that statement numbers rise by one, from 1 at its start.

        The ledger's key may be replaced along the chain. `verify()` checks the key changes, given the ledger's keys
        as one list, oldest first.

        Args:
            records: The statement records of one chain, in chain order.

        Returns:
            A pair of the problem and the `receiptId` where it is, or None.
        """
        previous: dict | None = None
        for record in records:
            ledger = record["ledger"]
            if previous is None:
                if record["prevReceiptHash"] == GENESIS and ledger["seq"] != 1:
                    return f"a ledger's first statement is number 1, not {ledger['seq']}", record["receiptId"]
            else:
                if ledger["id"] != previous["id"]:
                    return "its ledger isn't the one the statement before it was recorded in", record["receiptId"]
                if ledger["seq"] != previous["seq"] + 1:
                    return (
                        f"statement {ledger['seq']} follows statement {previous['seq']} in its ledger",
                        record["receiptId"],
                    )
            previous = ledger
        return None


STATEMENT_RECORD = StatementRecord()


def _malformed(record: dict) -> str | None:
    """Return what is wrong with the record's fields, or None."""
    if set(record) != {*FIELDS, *LINK_FIELDS}:
        return f"malformed statement record: it has exactly {', '.join((*FIELDS, *LINK_FIELDS))}"
    ledger = record["ledger"]
    if set(ledger) != _LEDGER_KEYS:
        return "malformed statement record: ledger has exactly id, seq, keyFingerprint, signer"
    if not isinstance(ledger["id"], str) or not ledger["id"]:
        return "malformed statement record: ledger.id is a non-empty string"
    if type(ledger["seq"]) is not int or ledger["seq"] < 1:
        return "malformed statement record: ledger.seq is a whole number, from 1"
    if ledger["signer"] not in tuple(SignerKind):
        return "malformed statement record: ledger.signer is local or remote"
    if not isinstance(record["statement"], dict):
        return "malformed statement record: statement is an object"
    created = record["timestamps"]
    if not isinstance(created, dict) or set(created) != {"createdAt"} or not isinstance(created["createdAt"], str):
        return "malformed statement record: timestamps has exactly createdAt, a string"
    try:
        parse_rfc3339(created["createdAt"])
    except ValueError:
        return "malformed statement record: createdAt is an RFC 3339 time with its offset"
    signatures = record["signatures"]
    if not isinstance(signatures, list) or not signatures:
        return "malformed statement record: signatures is a non-empty list"
    for signature in signatures:
        if not isinstance(signature, dict) or set(signature) != _SIGNATURE_KEYS:
            return "malformed statement record: a signature has exactly keyFingerprint and signature"
        if not all(isinstance(signature[k], str) for k in _SIGNATURE_KEYS):
            return "malformed statement record: a signature's keyFingerprint and signature are strings"
    return None


def _unsigned(record: dict, keys: Mapping, origins: Collection[str] | None = None) -> str | None:
    """What is wrong with the statement's hash and the signatures on it, or None."""
    hash_text = record["statementHash"]
    if not is_hash(hash_text) or hash_text != statement_hash(record["statement"]):
        return "statementHash isn't the statement's hash"  # the record's own hash already proved it canonicalizes
    seen: set = set()
    for signature in record["signatures"]:
        fingerprint = signature["keyFingerprint"]
        if fingerprint in seen:
            return "the same key signed the statement twice"
        seen.add(fingerprint)
        if fingerprint not in keys:
            return f"no public key given for the statement's signer {fingerprint[:80]!r}"
        if not signed_by(hash_text, signature, keys, origins):
            return f"a signature on the statement wasn't made by {fingerprint[:80]!r}"
    return None
