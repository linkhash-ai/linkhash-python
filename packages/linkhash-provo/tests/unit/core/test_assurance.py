"""The receipt's optional assurance field (PRF §8.6): which tiers a receipt declares, read and checked by verify.
Absent means signed; a chain's tier may only go up."""

from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify

KEY = LocalSigner(bytes(range(32)))


def chain(*declares) -> list[dict]:
    """A chain whose receipts declare these (None: no assurance field)."""
    rows, prev = [], None
    for i, said in enumerate(declares):
        body = whole(
            {
                "receiptId": f"rcpt_{i}",
                "idempotencyKey": f"k{i}",
                "agent": {"keyFingerprint": KEY.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "outcome": {"status": "settled"},
                "amountSettled": {"amount": "0.01", "currency": "USDC"},
                "timestamps": {"createdAt": f"2026-11-02T10:00:0{i}.000Z"},
            }
        )
        if said is not None:
            body["assurance"] = said
        rows.append(seal(body, prev, KEY))
        prev = rows[-1]["receiptHash"]
    return rows


def test_what_receipts_declare_is_counted_and_none_declared_is_signed():
    found = verify(chain(None, ["signed"], ["signed", "witnessed"], ["linked"]), [KEY.public_key()])
    assert found.ok, found.error
    assert found.assurance == {"signed": 3, "linked": 1, "witnessed": 1}


def test_the_field_is_inside_the_hash_and_a_malformed_one_is_refused():
    """Catches a tier claimed after the fact (the field is sealed with the receipt), and a made-up tier read as one."""
    [r] = chain(["linked"])
    assert verify([{**r, "assurance": ["signed"]}], [KEY.public_key()]).error == "hash mismatch"
    for bad in ("linked", [], ["gold"], ["linked", "linked"], [3]):
        refused = verify(chain(bad), [KEY.public_key()])
        assert not refused.ok and "assurance" in str(refused.error), bad


def test_a_chain_s_tier_may_only_go_up():
    """§8.6: downconverting a ledger in place is forbidden. Catches a chain that drops from linked to signed."""
    assert verify(chain(None, ["anchored"], ["linked"], ["linked"]), [KEY.public_key()]).ok
    lowered = verify(chain(["linked"], ["anchored"]), [KEY.public_key()])
    assert not lowered.ok and "may only go up" in str(lowered.error) and lowered.broken_at == "rcpt_1"
    assert not verify(chain(["anchored"], ["signed"]), [KEY.public_key()]).ok
    assert not verify(chain(["linked"], None), [KEY.public_key()]).ok  # none declared is signed: lower
    assert verify(chain(["linked"], ["linked", "witnessed"]), [KEY.public_key()]).ok  # witnessed is beside, not below
