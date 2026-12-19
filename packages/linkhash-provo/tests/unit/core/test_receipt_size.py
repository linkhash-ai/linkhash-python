"""PRF §3.1's size limit: a receipt over 64 KiB carries its railDetail behind a hash reference (its SHA-256 and size),
and the full detail comes back beside the receipt, outside its hash."""

import hashlib

from linkhash.core.canonical import canonicalize

from linkhash.provo import LocalSigner, Money, Outcome, Receipt, seal, verify
from linkhash.provo.spec.receipt import build

KEY = LocalSigner(bytes(range(32)))


def body(detail: dict):
    return build(
        idempotency_key="k",
        signer=KEY,
        agent_name="a",
        url="https://x.example",
        max_money={"amount": "1", "currency": "USDC"},
        offer=None,
        verdict=None,
        outcome=Outcome.settled("0xabc", Money(amount="1", currency="USDC")),
        rail="x402",
        rail_detail=detail,
        created_at="2026-11-28T09:00:00.000Z",
        rail_submitted_at="2026-11-28T09:00:00.500Z",
        final_at="2026-11-28T09:00:01.000Z",
    )


def test_an_oversized_rail_detail_is_named_by_its_hash_and_given_back_in_full():
    """Catches the detail dropped with nothing to check it by, or the full detail lost to the caller."""
    detail = {"rail": "x402", **{f"field{i}": "x" * 200 for i in range(400)}}
    made = body(detail)
    canonical = canonicalize(detail)
    assert made["railDetail"] == {
        "omitted": "receipt_size_limit",
        "sha256": "sha256:" + hashlib.sha256(canonical).hexdigest(),
        "bytes": len(canonical),
    }
    assert made.full_rail_detail == detail
    sealed = seal(made, None, KEY)
    assert len(canonicalize(sealed)) <= 64 * 1024
    assert verify([sealed], [KEY.public_key()]).ok  # the reference is inside the hash, the full detail isn't
    receipt = Receipt(sealed, made.full_rail_detail)
    assert receipt.full_rail_detail == detail and "field0" not in receipt.to_dict()["railDetail"]
    again = receipt.replaced({**sealed, "countersignatures": []})
    assert again.full_rail_detail == detail  # kept when the receipt is countersigned or kept again


def test_a_receipt_within_the_limit_keeps_its_detail_and_has_nothing_beside():
    made = body({"rail": "x402", "network": "eip155:84532"})
    assert made["railDetail"] == {"rail": "x402", "network": "eip155:84532"} and made.full_rail_detail is None
    assert Receipt(seal(made, None, KEY)).full_rail_detail is None
