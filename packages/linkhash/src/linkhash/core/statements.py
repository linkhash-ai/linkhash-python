"""Statements: JSON objects that people sign, then seal into a chain (section 5 of specs/linkhash-linked-records.md).

People sign the statement's hash, never its place in a chain, so several people can sign it at different times
before it is sealed. A signature is made the same way as a record's, or with a passkey.
"""

from collections.abc import Collection, Mapping

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .canonical import canonicalize, sha256_hex_prefixed
from .signing import RecordSigner, checked_signature, verify_signature
from .webauthn import PublicKey, is_assertion, verify_assertion

__all__ = [
    "sign_statement",
    "signed_by",
    "statement_hash",
    "verify_statement_signature",
]


def statement_hash(statement: dict) -> str:
    """Return the hash of a statement's canonical form, as "sha256:" and 64 hex digits.

    Args:
        statement: The statement, a JSON object.

    Returns:
        The statement's hash.

    Raises:
        TypeError: The statement holds a float, a non-string key, or a value JSON can't carry.
        ValueError: The statement holds a value canonical JSON refuses.
    """
    return sha256_hex_prefixed(canonicalize(statement))


def sign_statement(signer: RecordSigner, statement: dict) -> dict:
    """Sign a statement's hash.

    Args:
        signer: The signer's key.
        statement: The statement, a JSON object.

    Returns:
        The signature entry a statement record carries: `{"keyFingerprint": ..., "signature": ...}`.

    Raises:
        InvalidRecordSignature: The signer's signature doesn't verify against its own key.
    """
    return {
        "keyFingerprint": signer.fingerprint,
        "signature": checked_signature(signer, statement_hash(statement).encode("utf-8")),
    }


def verify_statement_signature(
    public_key: PublicKey, hash_text: str, signature: object, origins: Collection[str] | None = None
) -> bool:
    """Return whether a signature is this key's over a statement's hash.

    Takes either form a person signs in: an Ed25519 signature ("ed25519:" and hex) over the hash's text, or a
    passkey assertion ("webauthn:..."), as `verify_assertion()` checks it.

    Args:
        public_key: The signer's Ed25519 or P-256 public key.
        hash_text: The statement's hash, as `statement_hash()` returns it.
        signature: The signature to check.
        origins: The sites a passkey's signature may have been made on. None doesn't check the site.

    Returns:
        True if the signature verifies.
    """
    if is_assertion(signature):
        return verify_assertion(public_key, hash_text, signature, origins)
    return isinstance(public_key, Ed25519PublicKey) and verify_signature(
        public_key, hash_text.encode("utf-8"), signature
    )


def signed_by(hash_text: str, signature: Mapping, keys: Mapping, origins: Collection[str] | None = None) -> bool:
    """Return whether a signature entry is a valid signature, by the key it names, over a statement's hash.

    Args:
        hash_text: The statement's hash, as `statement_hash()` returns it.
        signature: A signature entry, `{"keyFingerprint": ..., "signature": ...}`.
        keys: Public keys by fingerprint. A key that isn't here has signed nothing.
        origins: The sites a passkey's signature may have been made on. None doesn't check the site.

    Returns:
        True if the named key is given and its signature verifies.
    """
    key = keys.get(signature.get("keyFingerprint"))
    return key is not None and verify_statement_signature(key, hash_text, signature.get("signature"), origins)
