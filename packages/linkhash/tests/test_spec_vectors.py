"""PRF's link vector reproduces with the core alone: a payment receipt's links, hash and signature are a
linked record's, byte for byte."""

import json
import re
from pathlib import Path

from linkhash.core import LocalSigner, seal

PRF = Path(__file__).resolve().parents[3] / "specs" / "provo-receipt-format.md"


def _vector(name: str) -> dict:
    m = re.search(rf"<!-- prf-test-vector:{name} -->\s*```json\n(.*?)\n```", PRF.read_text(), re.S)
    assert m, f"no {name} vector in {PRF.name}"
    return json.loads(m.group(1))


def test_core_seals_the_spec_s_receipts_exactly():
    """Catches the core's sealing drifting from the receipts already made: these bytes must never change."""
    v = _vector("link")
    signer = LocalSigner(bytes.fromhex(v["privateKeySeedHex"]))
    a, b = v["receipts"]
    body = lambda r: {k: x for k, x in r.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}  # noqa: E731
    assert seal(body(a), None, signer) == a
    assert seal(body(b), a["receiptHash"], signer) == b
