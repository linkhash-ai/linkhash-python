"""LinkHash core: signed JSON records, each linked to the one before it, checkable with only public keys.

A record's hash is the SHA-256 of its canonical JSON (RFC 8785), and its signature is Ed25519 over that hash, so anyone
with the public key can tell whether a record was edited, removed or reordered. What else a record says belongs to its
type (a `RecordType`). Anchors close windows of a chain under a Merkle root. The library keeps no state: you keep the
records.

    from linkhash.core import LocalSigner, STATEMENT_RECORD, anchor, check_anchors, seal, verify

    record = seal(body, prev_hash, signer)          # adds prevReceiptHash, receiptHash and signature
    report = verify(records, [signer.public_key()], types=[STATEMENT_RECORD])
    closing = anchor(records_since_last_anchor, signer, prev=last_anchor)
    found = check_anchors(records, anchors, [signer.public_key()])
"""

from importlib.metadata import version

from .anchors import AnchorReport, anchor, check_anchors, included, prove_inclusion
from .canonical import canonicalize, sha256_hex_prefixed
from .chain import GENESIS, LINK_FIELDS, UNSEALED, check_prev_hash, is_hash, record_hash, seal
from .engine_key_history import Issuers
from .errors import LinkHashError
from .ids import new_record_id
from .key_lists import PublicKeys
from .keyed_records import KeyedRecordSigner, record_signer
from .parse import DuplicateKeyError, parse_record, parse_strict
from .pem import load_public_key, public_key_pem
from .record_types import RecordType
from .signers import KeyedSigner, SignerRefused, SignerUnavailable
from .signing import (
    InvalidRecordSignature,
    LocalSigner,
    RecordSigner,
    SignerKind,
    fingerprint_of,
    verify_signature,
)
from .statement_record import STATEMENT_RECORD, StatementRecord, statement_record
from .statements import sign_statement, signed_by, statement_hash, verify_statement_signature
from .times import now_rfc3339, parse_rfc3339, rfc3339
from .verify import Report, verify
from .webauthn import assertion_text, verify_assertion

__version__ = version("linkhash")  # the installed distribution's

__all__ = [
    "GENESIS",
    "LINK_FIELDS",
    "STATEMENT_RECORD",
    "UNSEALED",
    "AnchorReport",
    "DuplicateKeyError",
    "InvalidRecordSignature",
    "Issuers",
    "KeyedRecordSigner",
    "KeyedSigner",
    "LinkHashError",
    "LocalSigner",
    "PublicKeys",
    "RecordSigner",
    "RecordType",
    "Report",
    "SignerKind",
    "SignerRefused",
    "SignerUnavailable",
    "StatementRecord",
    "__version__",
    "anchor",
    "assertion_text",
    "canonicalize",
    "check_anchors",
    "check_prev_hash",
    "fingerprint_of",
    "included",
    "is_hash",
    "load_public_key",
    "new_record_id",
    "now_rfc3339",
    "parse_record",
    "parse_rfc3339",
    "parse_strict",
    "prove_inclusion",
    "public_key_pem",
    "record_hash",
    "record_signer",
    "rfc3339",
    "seal",
    "sha256_hex_prefixed",
    "sign_statement",
    "signed_by",
    "statement_hash",
    "statement_record",
    "verify",
    "verify_assertion",
    "verify_signature",
    "verify_statement_signature",
]
