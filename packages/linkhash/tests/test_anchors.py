"""Anchors over a chain (the anchored tier): each closes a window of consecutive records under a Merkle root, signed
with the chain's key and linked to the anchor before it. A window an anchor covers can't lose or change a record,
the last ones included; records after the newest anchor aren't covered, and the report says how many."""

import copy

import pytest

from linkhash.core import LocalSigner, anchor, check_anchors, included, prove_inclusion, seal
from linkhash.core.anchors import SCHEMA, anchor_hash
from linkhash.core.signing import checked_signature

KEY = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))
KEYS = [KEY.public_key()]


def chain(n: int, key=KEY, ids: str = "r") -> list[dict]:
    rows, prev = [], None
    for i in range(n):
        rows.append(seal({"receiptId": f"{ids}{i}", "n": i}, prev, key))
        prev = rows[-1]["receiptHash"]
    return rows


def resigned(doc: dict, key=KEY) -> dict:
    """doc, its hash and signature made again: what whoever holds the key could write."""
    doc = {k: v for k, v in doc.items() if k not in ("anchorHash", "signature")}
    doc["anchorHash"] = anchor_hash(doc)
    doc["signature"] = checked_signature(key, doc["anchorHash"].encode("utf-8"))
    return doc


def test_anchors_close_windows_one_after_another_and_say_what_they_don_t_cover():
    records = chain(7)
    first = anchor(records[:3], KEY, name="briefing-agent")
    second = anchor(records[3:5], KEY, prev=first, name="briefing-agent")
    assert (
        first["schemaVersion"] == "linkhash-anchor/1.0"  # as the anchors already made say
        and first["prevAnchorRoot"] == "genesis"
        and second["prevAnchorRoot"] == first["root"]
    )
    assert first["window"]["fromReceipt"] == "r0" and (first["window"]["toReceipt"], first["window"]["count"]) == (
        "r2",
        3,
    )
    assert first["agent"] == {"name": "briefing-agent", "keyFingerprint": KEY.fingerprint}
    found = check_anchors(records, [second, first], KEYS)  # in any order
    assert found.ok and (found.anchors, found.anchored, found.unanchored) == (2, 5, 2)
    assert check_anchors(records, [], KEYS).unanchored == 7  # no anchors: nothing covered, and it says so


def test_a_record_removed_from_an_anchored_window_is_caught_the_last_ones_included():
    """What linking can't show: a chain cut at its end is still a valid chain. Catches the newest records of an
    anchored window removed, one removed from its middle, and one changed and sealed again."""
    records = chain(6)
    anchors = [anchor(records[:3], KEY), None]
    anchors[1] = anchor(records[3:6], KEY, prev=anchors[0])
    cut = check_anchors(records[:5], anchors, KEYS)
    assert (
        not cut.ok
        and "records it covers are missing: 2 of 3" in str(cut.error)
        and cut.broken_at == anchors[1]["anchorId"]
    )
    assert "a record it covers is missing" in str(check_anchors(records[1:], anchors, KEYS).error)
    rewritten = [*records[:1], *chain(6, ids="x")[1:]]  # another history after the first record, validly sealed
    assert not check_anchors(rewritten, anchors, KEYS).ok
    assert check_anchors(records[:3], anchors[:1], KEYS).ok  # cut after the newest anchor given: not covered


def test_an_anchor_edited_forged_missing_or_out_of_place_is_caught():
    records = chain(6)
    first = anchor(records[:2], KEY)
    second = anchor(records[2:4], KEY, prev=first)
    third = anchor(records[4:6], KEY, prev=second)

    def error(anchors, keys=KEYS, of=records) -> str:
        found = check_anchors(of, anchors, keys)
        assert not found.ok
        return str(found.error)

    edited = copy.deepcopy(second)
    edited["window"]["count"] = 1
    assert "anchorHash isn't the anchor's hash" in error([first, edited, third])
    assert "invalid signature" in error([first, {**second, "signature": third["signature"]}, third])
    assert "no public key given" in error([first, second, third], keys=[OTHER.public_key()])
    assert "the anchor before it is missing" in error([first, third])
    shrunk = resigned({**second, "window": {**second["window"], "toReceipt": "r2", "count": 1}})  # by the key holder
    assert "its root isn't its window's" in error([first, shrunk])
    skipping = anchor(records[4:6], KEY, prev=first)  # a window that leaves records out between anchors
    assert "doesn't start where the anchor before it ended" in error([first, skipping])
    late = anchor(records[1:3], KEY)  # a first anchor that doesn't start at the chain's start
    assert "doesn't start where the anchor before it ended (or at the chain's start)" in error([late])
    assert "two anchors link to the same one" in error([first, second, anchor(records[2:5], KEY, prev=first)])
    for junk in ({}, {"schemaVersion": SCHEMA}, "anchor", None, {**first, "window": {"count": 0}}):
        assert not check_anchors(records, [junk], KEYS).ok  # pyright: ignore[reportArgumentType]  (refused, never raised)


def test_records_since_an_earlier_check_carry_on_from_what_was_recorded_then():
    """Catches a later window that can only be checked with every record since the first, and one accepted that
    carries on from an anchor, or a record, the checker never recorded."""
    records = chain(5)
    first = anchor(records[:2], KEY)
    second = anchor(records[2:], KEY, prev=first)
    ended = records[1]["receiptHash"]
    assert check_anchors(records[2:], [second], KEYS, continue_from=[first["root"], ended]).ok
    for recorded in ([], [first["root"]], [ended], [first["root"], records[0]["receiptHash"]]):
        assert not check_anchors(records[2:], [second], KEYS, continue_from=recorded).ok, recorded


def test_two_anchors_carrying_on_from_one_recorded_root_are_a_fork():
    """Catches a fork right after an earlier check passing the later one, as it never would with every anchor there."""
    records = chain(5)
    first = anchor(records[:2], KEY)
    one, other = anchor(records[2:4], KEY, prev=first), anchor(records[4:], KEY, prev=first)
    ended = [first["root"], records[1]["receiptHash"], records[3]["receiptHash"]]  # each window's start, recorded
    report = check_anchors(records[2:], [one, other], KEYS, continue_from=ended)
    assert not report.ok and "two anchors link to the same one" in str(report.error)


def test_a_window_is_consecutive_records_and_never_empty():
    records = chain(4)
    with pytest.raises(ValueError, match="at least one record"):
        anchor([], KEY)
    with pytest.raises(ValueError, match="aren't consecutive"):
        anchor([records[0], records[2]], KEY)


def test_each_chain_has_its_own_anchors():
    """Several chains, one key or several: each chain's anchors start at its own first record."""
    ours, theirs = chain(3), chain(2, OTHER, ids="t")
    anchors = [anchor(ours, KEY), anchor(theirs, OTHER)]
    found = check_anchors([*theirs, *ours], anchors, [KEY.public_key(), OTHER.public_key()])
    assert found.ok and (found.anchors, found.anchored, found.unanchored) == (2, 5, 0)


def test_one_record_is_shown_to_be_in_its_window_with_a_short_proof():
    """For someone given only the record, the proof, the anchor and the public key. Catches a proof accepted for
    another record, another anchor, or an anchor that was edited."""
    records = chain(9)
    closing = anchor(records, KEY)
    proof = prove_inclusion(records, closing, "r5")
    assert included(records[5], proof, closing, KEYS) and len(proof["path"]) == 4  # about log2(9) hashes
    assert not included(records[4], proof, closing, KEYS)
    assert not included(records[5], proof, anchor(records[:8], KEY), KEYS)
    assert not included(records[5], proof, {**closing, "root": "sha256:" + "0" * 64}, KEYS)
    assert not included(records[5], proof, closing, [OTHER.public_key()])
    assert not included(records[5], {**proof, "index": 4}, closing, KEYS)
    # one thing it says changed, and nothing else: a size its path would fit too, another anchor's id, another record's
    for changed in ({"size": 16}, {"anchorId": "anch_other"}, {"receiptId": "r4"}):
        assert not included(records[5], {**proof, **changed}, closing, KEYS), changed
    assert not included(records[5], {}, closing, KEYS) and not included({}, proof, closing, KEYS)
    with pytest.raises(LookupError):
        prove_inclusion(records, closing, "r99")


def test_anchors_that_link_in_a_circle_are_caught_and_never_walked_for_ever():
    """Whoever holds the key can sign an anchor whose root is one already passed: the walk from the first anchor
    then comes back round. Catches a check that follows the links without noticing, and never returns."""
    records = chain(6)
    first = anchor(records[:2], KEY)
    second = anchor(records[2:4], KEY, prev=first)
    third = anchor(records[4:6], KEY, prev=second)

    itself = resigned({**second, "root": first["root"]})  # the anchor after it is itself
    found = check_anchors(records, [first, itself], KEYS)
    assert not found.ok and "link in a circle" in str(found.error) and found.broken_at == itself["anchorId"]

    back = resigned({**third, "root": first["root"]})  # the anchor after the third is the second again
    found = check_anchors(records, [first, second, back], KEYS)
    assert not found.ok and "link in a circle" in str(found.error) and found.broken_at == second["anchorId"]


def test_a_record_is_covered_by_one_chain_of_anchors_only():
    """Catches two anchors that both start from "genesis" over the same records accepted, and each record counted
    twice: more anchored than there are records."""
    records = chain(4)
    found = check_anchors(records, [anchor(records, KEY), anchor(records[:2], KEY)], KEYS)
    assert not found.ok and "another anchor already covers" in str(found.error)
    assert found.anchored <= len(records) and found.unanchored >= 0


def test_text_from_an_anchor_can_t_rewrite_a_terminal_s_line():
    """Catches an anchor's own text put in the error as it is: control characters, or a thousand characters."""
    records = chain(2)
    closing = anchor(records, KEY)
    for hostile in ("\x1b[2K\rok: 2 anchored\n", "r" * 1000):
        elsewhere = resigned({**closing, "window": {**closing["window"], "fromReceipt": hostile}})
        stranger = resigned({**closing, "agent": {**closing["agent"], "keyFingerprint": hostile}})
        for doc in (elsewhere, stranger):
            error = str(check_anchors(records, [doc], KEYS).error)
            assert error.isprintable() and len(error) < 200, error


@pytest.mark.parametrize("member", ["receiptId", "receiptHash", "prevReceiptHash"])
@pytest.mark.parametrize("value", [["x"], {"a": 1}])
def test_a_record_whose_ids_aren_t_text_is_reported_not_raised(member, value):
    records = chain(2)
    closing = anchor(records, KEY)
    records[0] = {**records[0], member: value}
    report = check_anchors(records, [closing], KEYS)
    assert not report.ok and report.error
