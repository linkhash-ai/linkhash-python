"""Publications (Linked records §4.3): a chain's proof that its anchor is under a top hash, checked; and what is
written to the medium for one. The publications are made by the tests' own tree (support.publication_tree): making
them is a publishing service's, not the library's."""

import hashlib

import pytest
from support.publication_tree import publish

from linkhash.core.publications import FIRST, payload, proof_problem, read_payload


def anchor(n: int) -> dict:
    return {"anchorId": f"anch_{n}", "anchorHash": "sha256:" + f"{n:02x}" * 32}


TENANTS = {"acme": {"research": anchor(1), "travel": anchor(2), "ops": anchor(3)}, "globex": {"buying": anchor(4)}}


def test_every_chain_s_anchor_is_shown_to_be_under_the_one_top_hash():
    """Catches a chain whose proof doesn't reach the top, at any place in either tree."""
    made = publish(TENANTS)
    assert set(made.proofs) == {("acme", "research"), ("acme", "travel"), ("acme", "ops"), ("globex", "buying")}
    for (tenant, chain), proof in made.proofs.items():
        assert proof["top"] == made.top and proof_problem(TENANTS[tenant][chain], proof) is None, (tenant, chain)
    one = publish({"acme": {"research": anchor(1)}})  # one chain: both paths are empty
    assert (
        one.proofs["acme", "research"]["inTenant"]["path"] == []
        and proof_problem(anchor(1), one.proofs["acme", "research"]) is None
    )
    with pytest.raises(ValueError, match="at least one chain"):
        publish({"acme": {}})


def test_a_proof_holds_for_its_own_anchor_alone_and_only_as_it_was_made():
    """Catches another anchor passing under a proof, and a proof changed anywhere still passing."""
    made = publish(TENANTS)
    proof = made.proofs["acme", "travel"]
    assert proof_problem(anchor(3), proof) == "it is for another anchor"
    assert "isn't under the top hash" in str(proof_problem(anchor(2), {**proof, "blind": "00" * 32}))
    assert "isn't under the top hash" in str(proof_problem(anchor(2), {**proof, "top": "sha256:" + "ee" * 32}))
    moved = {**proof, "inTenant": {**proof["inTenant"], "index": 0}}
    assert "isn't under the top hash" in str(proof_problem(anchor(2), moved))
    other_tenant = {**proof, "inAll": made.proofs["globex", "buying"]["inAll"]}
    assert "isn't under the top hash" in str(proof_problem(anchor(2), other_tenant))
    for hostile in (
        None,
        7,
        {},
        {**proof, "blind": "zz"},
        {**proof, "inAll": None},
        {**proof, "inTenant": {"index": 5, "size": 3, "path": []}},
        {**proof, "top": "sha256:short"},
        {**proof, "inTenant": {**proof["inTenant"], "path": [7]}},
    ):
        assert proof_problem(anchor(2), hostile) is not None  # reported, never raised


def test_an_entry_can_t_be_recognized_from_one_publication_to_the_next():
    """The same anchors, published again: every entry is blinded anew, so the top hash and the hashes beside a chain
    differ, and an idle chain's neighbors can't tell it was idle."""
    first, second = publish(TENANTS), publish(TENANTS)
    assert first.top != second.top
    assert first.proofs["acme", "research"]["inTenant"]["path"] != second.proofs["acme", "research"]["inTenant"]["path"]
    fixed = publish(TENANTS, blind=lambda n: bytes(n))  # the blind given: the same tree each time
    assert fixed.top == publish(TENANTS, blind=lambda n: bytes(n)).top


def test_what_is_written_names_the_top_hash_and_the_one_before():
    first, second = publish(TENANTS), publish(TENANTS)
    assert read_payload(payload(first.top)) == (first.top, FIRST)
    written = payload(second.top, first.top)
    assert len(written) == 68 and read_payload(written) == (second.top, first.top)
    assert (
        read_payload(written[:-1]) is None
        and read_payload(b"XXXX" + written[4:]) is None
        and read_payload(b"0x") is None
    )
    with pytest.raises(ValueError):
        payload("not a hash")
    with pytest.raises(ValueError, match="and the one before it"):
        payload(first.top, "not a hash")


def test_a_publication_already_made_still_checks_and_is_written_the_same():
    """One publication of two chains, computed here with plain SHA-256 as the specification says (Linked records §4.3,
    RFC 9162's tree), using none of the library. Catches an entry, a proof's schema or the bytes written drifting from
    what is already on a public chain, which nothing can write again."""

    def sha(data: bytes) -> bytes:
        return hashlib.sha256(data).digest()

    ours, theirs = "sha256:" + "11" * 32, "sha256:" + "22" * 32
    entries = [
        sha(b"linkhash-publication-entry/1\n" + hashed.encode() + b"\n" + blind)
        for hashed, blind in ((ours, b"\xaa" * 32), (theirs, b"\xbb" * 32))
    ]
    leaves = [sha(b"\x00" + entry) for entry in entries]
    tenant = sha(b"\x01" + leaves[0] + leaves[1])
    top = sha(b"\x00" + tenant)  # one tenant: the tree over all of them has one leaf
    proof = {
        "schemaVersion": "linkhash-publication-proof/1.0",
        "anchorId": "anch_1",
        "anchorHash": ours,
        "blind": "aa" * 32,
        "inTenant": {"index": 0, "size": 2, "path": [leaves[1].hex()]},
        "inAll": {"index": 0, "size": 1, "path": []},
        "top": "sha256:" + top.hex(),
    }
    assert proof_problem({"anchorId": "anch_1", "anchorHash": ours}, proof) is None
    before = "sha256:" + "33" * 32
    assert payload(proof["top"], before) == b"LHP1" + top + b"\x33" * 32
    assert payload(proof["top"]) == b"LHP1" + top + bytes(32)


@pytest.mark.parametrize("length", [0, 31, 33])
def test_a_blind_of_another_length_than_32_bytes_is_refused(length):
    """Catches a proof whose entry is right but whose blind is shorter than the format's, down to none at all: a
    chain's neighbors could then guess its entry."""
    made = publish(TENANTS, blind=lambda n: bytes(length))
    assert proof_problem(anchor(1), made.proofs["acme", "research"]) == "malformed publication proof"
