"""Publications over a chain of receipts (PRF §8.5): verify(anchors=…, publications=…) checks a chain's publication
records against its anchors, and says how many receipts are under a published anchor and how many aren't yet."""

import json

import pytest
from support.publications import records
from support.receipts import whole

from linkhash import provo
from linkhash.provo import LocalSigner, seal, verify

KEY = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))
KEYS = [KEY.public_key()]
TRAVEL, BUYING = ("acme", "travel"), ("globex", "buying")


def chain(n: int, key=KEY, ids: str = "rcpt_") -> list[dict]:
    rows, prev = [], None
    for i in range(n):
        body = whole(
            {
                "receiptId": f"{ids}{i}",
                "idempotencyKey": f"{ids}k{i}",
                "agent": {"name": "travel-agent", "keyFingerprint": key.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "outcome": {"status": "settled"},
                "amountSettled": {"amount": "0.01", "currency": "USDC"},
                "timestamps": {"createdAt": f"2026-11-02T10:00:0{i}.000Z"},
            }
        )
        rows.append(seal(body, prev, key))
        prev = rows[-1]["receiptHash"]
    return rows


def kept():
    """Seven receipts, three anchors (over 2, 3 and 1 of them), and three publications: one before the chain had an
    anchor, then one of its first anchor and one of its second. The third anchor isn't published yet."""
    receipts = chain(7)
    first = provo.anchor(receipts[:2], KEY)
    second = provo.anchor(receipts[2:5], KEY, prev=first)
    third = provo.anchor(receipts[5:6], KEY, prev=second)
    theirs = chain(2, OTHER, ids="buy_")
    other = provo.anchor(theirs, OTHER)
    rounds = [
        {"globex": {"buying": other}},
        {"acme": {"travel": first}, "globex": {"buying": other}},
        {"acme": {"travel": second}, "globex": {"buying": other}},
    ]
    return receipts, [first, second, third], theirs, other, records(rounds)


def test_verify_says_how_many_receipts_are_published_and_how_many_aren_t_yet():
    """Catches the receipts under the anchors before the newest published one not counted, an anchor that isn't
    published counted, and a record with no proof (the chain had no anchor yet) refused."""
    receipts, anchors, _, _, published = kept()
    mine = published[TRAVEL]
    assert mine[0]["proof"] is None
    found = verify(receipts, KEYS, anchors=anchors, publications=mine)
    assert found.ok, found.error
    assert (found.anchors, found.anchored, found.unanchored) == (3, 6, 1)
    assert (found.publications, found.published, found.unpublished) == (3, 5, 2)
    as_json = verify(receipts, KEYS, anchors=anchors, publications=[json.dumps(p) for p in mine])
    assert as_json.ok and (as_json.publications, as_json.published, as_json.unpublished) == (3, 5, 2)
    early = verify(receipts, KEYS, anchors=anchors, publications=mine[:2])  # only the first anchor published so far
    assert early.ok and (early.publications, early.published, early.unpublished) == (2, 2, 5)
    none_yet = verify(receipts, KEYS, anchors=anchors, publications=mine[:1])
    assert none_yet.ok and (none_yet.publications, none_yet.published, none_yet.unpublished) == (1, 0, 7)
    plain = verify(receipts, KEYS, anchors=anchors)  # none given: none checked, nothing said
    assert plain.ok and (plain.publications, plain.published, plain.unpublished) == (0, 0, 0)


def test_two_chains_in_one_publication_are_each_checked_from_their_own_records():
    """Catches one chain's records passing for another chain's receipts and anchors."""
    receipts, anchors, theirs, other, published = kept()
    found = verify(theirs, [OTHER.public_key()], anchors=[other], publications=published[BUYING])
    assert found.ok and (found.publications, found.published, found.unpublished) == (3, 2, 0), found.error
    crossed = verify(receipts, KEYS, anchors=anchors, publications=published[BUYING])
    assert not crossed.ok and crossed.broken_at == "publication 1"
    assert crossed.error == "publication: its proof names an anchor that isn't among the anchors given"


def test_the_first_publication_that_doesn_t_hold_is_reported_with_its_position():
    """Catches a tampered proof, a proof under another top hash, a skipped position and a wrong prevTop passing, and
    any of them reported without saying which publication."""
    receipts, anchors, _, _, published = kept()
    mine = published[TRAVEL]

    def broken(publications, given=anchors):
        found = verify(receipts, KEYS, anchors=given, publications=publications)
        assert not found.ok and found.anchors == len(given)  # the anchors themselves hold
        return found.error, found.broken_at

    tampered = {**mine[2], "proof": {**mine[2]["proof"], "blind": "00" * 32}}
    assert broken([*mine[:2], tampered]) == (
        "publication: its proof doesn't hold: the anchor isn't under the top hash it names",
        "publication 3",
    )
    found = verify(receipts, KEYS, anchors=anchors, publications=[*mine[:2], tampered])
    assert (found.publications, found.published, found.unpublished) == (2, 2, 5)  # what held before it
    retold = {**mine[2], "top": "sha256:" + "ee" * 32}
    assert broken([*mine[:2], retold]) == (
        "publication: its proof is for another top hash than the record's",
        "publication 3",
    )
    assert broken([mine[0], mine[2]]) == ("publication: publication 2 is missing", "publication 3")
    relinked = {**mine[1], "prevTop": "sha256:" + "ab" * 32}
    assert broken([mine[0], relinked, mine[2]]) == (
        "publication: its prevTop isn't the top hash of the publication before it",
        "publication 2",
    )
    assert broken(mine, given=anchors[:1]) == (  # the anchor the third publication proves isn't given
        "publication: its proof names an anchor that isn't among the anchors given",
        "publication 3",
    )


def test_publications_since_an_earlier_check_carry_on_from_the_top_hash_recorded_then():
    """A reader who checked before gives what it recorded: the last receipt's hash, the newest anchor's root and the
    newest publication's top hash. Catches a window that can only be checked from the first publication, and one
    that carries on from a top hash the reader never recorded."""
    receipts, anchors, _, _, published = kept()
    mine = published[TRAVEL]
    recorded = [receipts[1]["receiptHash"], anchors[0]["root"], mine[1]["top"]]
    since = verify(receipts[2:], KEYS, continue_from=recorded, anchors=anchors[1:], publications=mine[2:])
    assert since.ok, since.error
    assert (since.publications, since.published, since.unpublished) == (1, 3, 2)
    unrecorded = verify(receipts[2:], KEYS, continue_from=recorded[:2], anchors=anchors[1:], publications=mine[2:])
    assert not unrecorded.ok and unrecorded.broken_at == "publication 3"
    assert "publication: the publications before it are missing" in str(unrecorded.error)


def test_hostile_publication_records_are_reported_never_raised():
    """Catches a record that isn't one raising out of verify, or passing."""
    receipts, anchors, _, _, published = kept()
    good = published[TRAVEL][0]
    for hostile, said in (
        (None, "not a publication record"),
        (7, "not a publication record"),
        ([], "not a publication record"),
        ("{not json", "unreadable publication record"),
        ("[1, 2]", "unreadable publication record"),
        ({**good, "position": "1"}, "position is a whole number"),
        ({**good, "top": 7}, "top is a hash"),
        ({**good, "nonce": 3}, "nonce is its position less one"),
        ({**good, "proof": "none"}, "proof is a publication proof, or null"),
    ):
        found = verify(receipts, KEYS, anchors=anchors, publications=[hostile])  # pyright: ignore[reportArgumentType]
        assert not found.ok and str(found.error).startswith("publication: ") and said in str(found.error), hostile
        assert (found.publications, found.published, found.unpublished) == (0, 0, 7)


def test_publications_need_the_chain_s_anchors():
    """Catches publications passing with nothing to check them against, and the two ways a caller can ask for it:
    with no anchors (reported), and on receipts checked each on its own (refused, as anchors are)."""
    receipts, anchors, _, _, published = kept()
    found = verify(receipts, KEYS, publications=published[TRAVEL])
    assert not found.ok and found.error == "publication: publications are checked against a chain's anchors: give them"
    assert (found.publications, found.published, found.unpublished) == (0, 0, 7)
    with pytest.raises(ValueError, match="publications= cover chains"):
        verify(receipts, KEYS, links=False, publications=published[TRAVEL])
    cut = verify(receipts[:4], KEYS, anchors=anchors, publications=published[TRAVEL])  # the anchors fail first
    assert not cut.ok and str(cut.error).startswith("anchor: ") and cut.publications == 0
