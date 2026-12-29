"""Publication records (Linked records §4.3): a run of them checked against a chain's anchors, with nothing read
from any medium."""

import json

from support.publication_tree import publish

from linkhash.core.publication_records import check_publications
from linkhash.core.publications import FIRST


def anchor(n: int) -> dict:
    return {"anchorId": f"anch_{n}", "anchorHash": "sha256:" + f"{n:02x}" * 32}


def run(rounds: list[dict], start: int = 1, prev: str = FIRST) -> dict[tuple[str, str], list[dict]]:
    """Each chain's publication records for these publications, one after the other. rounds: for each publication,
    {tenant: {chain: its newest anchor}}; a chain named in any round gets a record for every round, with no proof
    for a round it isn't in."""
    chains = {(tenant, chain) for tenants in rounds for tenant in tenants for chain in tenants[tenant]}
    records: dict[tuple[str, str], list[dict]] = {key: [] for key in chains}
    for position, tenants in enumerate(rounds, start):
        made = publish(tenants)
        for key in chains:
            records[key].append(
                {
                    "schemaVersion": "linkhash-publication/1.0",  # as the records already made say
                    "position": position,
                    "top": made.top,
                    "prevTop": prev,
                    "medium": "eip155:84532",
                    "from": "0x" + "52" * 20,
                    "transaction": "0x" + f"{position:064x}",
                    "nonce": position - 1,
                    "publishedAt": "2026-11-27T10:00:00.000Z",
                    "proof": made.proofs.get(key),
                }
            )
        prev = made.top
    return records


TRAVEL, BUYING = ("acme", "travel"), ("globex", "buying")
ROUNDS = [
    {"acme": {"ops": anchor(9)}},  # before travel had an anchor
    {"acme": {"ops": anchor(9), "travel": anchor(1)}, "globex": {"buying": anchor(4)}},
    {"acme": {"ops": anchor(9), "travel": anchor(2)}, "globex": {"buying": anchor(4)}},
]
ANCHORS = [anchor(1), anchor(2)]


def test_a_run_of_records_holds_and_says_which_anchors_are_published():
    """Catches a good run refused, a record with no proof (the chain had no anchor yet) refused or counted as
    proving something, and records read only in the order written."""
    records = run(ROUNDS)[TRAVEL]
    assert records[0]["proof"] is None
    found = check_publications(records, ANCHORS)
    assert found.ok and found.publications == 3 and found.proved == {"anch_1", "anch_2"}, found.error
    assert found.error is None and found.broken_at is None
    assert check_publications(records[::-1], ANCHORS).publications == 3  # in any order
    nothing = check_publications([], ANCHORS)
    assert nothing.ok and nothing.publications == 0 and nothing.proved == set()


def test_two_chains_of_one_publication_are_each_checked_from_their_own_records():
    """One top hash, two chains' proofs. Catches a chain's proof passing for another chain's anchors."""
    records = run(ROUNDS)
    assert [r["top"] for r in records[TRAVEL]] == [r["top"] for r in records[BUYING]]
    theirs = check_publications(records[BUYING], [anchor(4)])
    assert theirs.ok and theirs.publications == 3 and theirs.proved == {"anch_4"}
    crossed = check_publications(records[BUYING], ANCHORS)
    assert not crossed.ok and crossed.error == "its proof names an anchor that isn't among the anchors given"
    assert crossed.broken_at == "publication 2" and crossed.publications == 1


def test_a_proof_that_doesn_t_hold_is_the_first_problem():
    """Catches a proof changed, and a proof for another top hash than its record's, passing."""
    records = run(ROUNDS)[TRAVEL]
    proof = records[2]["proof"]
    tampered = [*records[:2], {**records[2], "proof": {**proof, "blind": "00" * 32}}]
    found = check_publications(tampered, ANCHORS)
    assert not found.ok and found.broken_at == "publication 3" and found.publications == 2
    assert found.error == "its proof doesn't hold: the anchor isn't under the top hash it names"
    assert found.proved == {"anch_1"}  # what held before it
    swapped = [*records[:2], {**records[2], "proof": records[1]["proof"]}]  # a good proof, of another publication
    found = check_publications(swapped, ANCHORS)
    assert not found.ok and found.error == "its proof is for another top hash than the record's"
    retold = [*records[:2], {**records[2], "top": "sha256:" + "ee" * 32}]
    assert "another top hash" in str(check_publications(retold, ANCHORS).error)
    edited = [anchor(1), {**anchor(2), "anchorHash": "sha256:" + "77" * 32}]  # the anchor isn't the one published
    assert check_publications(records, edited).error == "its proof doesn't hold: it is for another anchor"


def test_a_publication_left_out_or_out_of_line_is_caught():
    """Catches a skipped position, a position given twice, a prevTop that isn't the one before's top, and a run that
    doesn't start at the first publication."""
    records = run(ROUNDS)[TRAVEL]
    skipped = check_publications([records[0], records[2]], ANCHORS)
    assert not skipped.ok and skipped.error == "publication 2 is missing" and skipped.broken_at == "publication 3"
    twice = check_publications([*records, records[1]], ANCHORS)
    assert not twice.ok and twice.error == "two records are given for this position"
    relinked = [records[0], {**records[1], "prevTop": "sha256:" + "ab" * 32}, records[2]]
    found = check_publications(relinked, ANCHORS)
    assert not found.ok and found.broken_at == "publication 2"
    assert found.error == "its prevTop isn't the top hash of the publication before it"
    late = check_publications(records[1:], ANCHORS)
    assert not late.ok and "the publications before it are missing" in str(late.error)
    assert late.broken_at == "publication 2"
    unrooted = check_publications([{**records[0], "prevTop": records[1]["top"]}], ANCHORS)
    assert not unrooted.ok and unrooted.error == 'the first publication names "genesis" as the one before it'


def test_records_since_an_earlier_check_carry_on_from_the_top_hash_recorded_then():
    """Catches a later window that can only be checked with every record since the first, and one that carries on
    from a top hash the checker never recorded."""
    records = run(ROUNDS)[TRAVEL]
    recorded = records[0]["top"]
    since = check_publications(records[1:], ANCHORS, continue_from=["sha256:" + "11" * 32, recorded])
    assert since.ok and since.publications == 2 and since.proved == {"anch_1", "anch_2"}, since.error
    other = check_publications(records[1:], ANCHORS, continue_from=["sha256:" + "11" * 32])
    assert not other.ok and "the publications before it are missing" in str(other.error)
    assert not check_publications(records[2:], ANCHORS, continue_from=[recorded]).ok  # it skips publication 2
    assert not check_publications([{**records[1], "prevTop": FIRST}], ANCHORS, continue_from=[FIRST]).ok


def test_hostile_records_are_reported_never_raised():
    """Catches a record of the wrong form passing, or raising instead of being reported."""
    good = run(ROUNDS)[TRAVEL][1]
    for hostile, said in (
        (None, "not a publication record"),
        (7, "not a publication record"),
        (json.dumps(good), "not a publication record"),  # its JSON isn't read here: the caller parses
        ({**good, "schemaVersion": "linkhash-publication/9"}, "not a publication record"),
        ({**good, "position": "2"}, "position is a whole number"),
        ({**good, "position": True}, "position is a whole number"),
        ({**good, "position": 0, "nonce": -1}, "position is a whole number"),
        ({**good, "top": "sha256:short"}, "top is a hash"),
        ({**good, "top": None}, "top is a hash"),
        ({**good, "prevTop": 7}, "prevTop is a hash"),
        ({**good, "nonce": 5}, "nonce is its position less one"),
        ({**good, "nonce": None}, "nonce is its position less one"),
        ({**good, "proof": [1]}, "proof is a publication proof, or null"),
    ):
        found = check_publications([hostile], ANCHORS, continue_from=[good["prevTop"]])
        assert not found.ok and said in str(found.error) and found.publications == 0, hostile
    unplaced = check_publications([good, {**good, "position": []}], ANCHORS, continue_from=[good["prevTop"]])
    assert unplaced.broken_at is None and "(the record given at place 2)" in str(unplaced.error)
    placed = check_publications([{**good, "top": 1}], ANCHORS, continue_from=[good["prevTop"]])
    assert placed.broken_at == "publication 2"
    for proof in ({}, {"top": good["top"]}, {**good["proof"], "anchorId": ["x"]}, {**good["proof"], "inAll": None}):
        found = check_publications([{**good, "proof": proof}], ANCHORS, continue_from=[good["prevTop"]])
        assert not found.ok and found.broken_at == "publication 2", proof
    odd = check_publications([good], [None, {"anchorId": ["x"]}, *ANCHORS], continue_from=[good["prevTop"]])
    assert odd.ok  # anchors that can't be named are passed over, not raised on
