"""verify(links=False): each receipt checked on its own (PRF §8.2, signed receipts): integrity and origin for any
receipt presented, apart from its chain, and nothing said of what isn't presented."""

import copy

from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify

KEY = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))


def chain(n: int = 3, key=KEY, keys: str = "k") -> list[dict]:
    rows, prev = [], None
    for i in range(n):
        body = whole(
            {
                "receiptId": f"rcpt_{keys}{i}",
                "idempotencyKey": f"{keys}{i}",
                "agent": {"keyFingerprint": key.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "outcome": {"status": "settled"},
                "amountSettled": {"amount": "0.01", "currency": "USDC"},
                "timestamps": {"createdAt": f"2026-11-02T10:00:0{i}.000Z"},
            }
        )
        rows.append(seal(body, prev, key))
        prev = rows[-1]["receiptHash"]
    return rows


def test_a_receipt_from_the_middle_of_a_chain_checks_on_its_own():
    """Catches a lone receipt taken for a gap: by default the same input is one, as whole histories are asked for."""
    middle = chain()[1]
    assert "its previous receipt is missing" in str(verify([middle], [KEY.public_key()]).error)
    alone = verify([middle], [KEY.public_key()], links=False)
    assert alone.ok and (alone.count, alone.chains, alone.statuses) == (1, 0, {"settled": 1})


def test_receipts_apart_in_any_order_and_from_several_keys_check_each_alone():
    first, _, third = chain()
    theirs = chain(1, OTHER, keys="theirs-")[0]
    found = verify([third, theirs, first], [KEY.public_key(), OTHER.public_key()], links=False)
    assert found.ok and found.count == 3 and found.starts == ()


def test_what_is_wrong_with_one_receipt_is_still_caught():
    """Catches an edit, a forged signature or a stranger's key let through because the links weren't followed."""
    middle = chain()[1]
    edited = copy.deepcopy(middle)
    edited["amountSettled"]["amount"] = "9.99"
    assert verify([edited], [KEY.public_key()], links=False).error == "hash mismatch"
    forged = {**middle, "signature": chain(2, OTHER)[1]["signature"]}
    assert verify([forged], [KEY.public_key()], links=False).error == "invalid signature"
    assert "no public key given" in str(verify([middle], [OTHER.public_key()], links=False).error)
    twice = verify([middle, middle], [KEY.public_key()], links=False)
    assert twice.error == "the same record appears twice" and twice.broken_input == 1


def test_one_chain_for_each_key_can_be_asked_for():
    """PRF §3.2: one agent, one key, one ledger. By default a key may have many chains (an agent's instances), so a
    whole chain left out can't be missed; asked for one chain per key, a second under the same key fails. Catches a
    second history under one key passing when one was asked for, and two agents' chains being taken for that."""
    first, second = chain(2), chain(2, keys="other-")  # two chains from genesis, both signed with KEY
    theirs = chain(2, OTHER, keys="theirs-")
    keys = [KEY.public_key(), OTHER.public_key()]
    assert verify([*first, *theirs], keys, one_chain_per_key=True).ok  # one chain each
    assert verify([*first, *second], keys).chains == 2  # the default: any number of chains for a key
    strict = verify([*first, *second], keys, one_chain_per_key=True)
    assert not strict.ok and "a second chain sealed by" in str(strict.error)
    assert "one chain for each identity was asked for" in str(strict.error)
