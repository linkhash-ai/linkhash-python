"""The test vectors in PRF reproduce exactly: from first principles (plain
SHA-256 and Ed25519) and with the library."""

import hashlib
import json
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from linkhash.core.canonical import canonicalize
from linkhash.core.signing import fingerprint_of, verify_signature
from support.paths import SPECS

from linkhash.provo import LocalSigner, seal, verify

PRF = SPECS / "provo-receipt-format.md"


def _vector(name):
    m = re.search(rf"<!-- prf-test-vector:{name} -->\s*```json\n(.*?)\n```", PRF.read_text(encoding="utf-8"), re.S)
    assert m, f"no {name} vector in {PRF.name}"
    return json.loads(m.group(1))


def test_the_signing_vector():
    v = _vector("receipt")
    canon = canonicalize(v["body"])
    assert canon.decode() == v["canonicalUtf8"]
    assert "sha256:" + hashlib.sha256(v["canonicalUtf8"].encode()).hexdigest() == v["receiptHash"]
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(v["privateKeySeedHex"]))
    assert fingerprint_of(key.public_key()) == v["keyFingerprint"]
    assert "ed25519:" + key.sign(v["receiptHash"].encode()).hex() == v["signature"]  # the hash string, 71 bytes
    assert not verify_signature(key.public_key(), bytes.fromhex(v["receiptHash"][7:]), v["signature"])


def test_the_link_vector_from_first_principles():
    v = _vector("link")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(v["privateKeySeedHex"]))
    a, b = v["receipts"]
    assert a["prevReceiptHash"] == "genesis" and b["prevReceiptHash"] == a["receiptHash"]
    for r in (a, b):
        body = {k: x for k, x in r.items() if k not in ("receiptHash", "signature")}
        assert "sha256:" + hashlib.sha256(canonicalize(body)).hexdigest() == r["receiptHash"]
        assert "ed25519:" + key.sign(r["receiptHash"].encode()).hex() == r["signature"]


def test_the_library_reproduces_the_link_vector():
    v = _vector("link")
    signer = LocalSigner(bytes.fromhex(v["privateKeySeedHex"]))
    a, b = v["receipts"]
    strip = lambda r: {k: x for k, x in r.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}  # noqa: E731
    assert seal(strip(a), None, signer) == a
    assert seal(strip(b), a["receiptHash"], signer) == b
    assert verify([b, a], [signer.public_key()], schema=False).ok  # the vector carries only what linking reads
