"""The Merkle tree (RFC 9162 §2.1): its hash for known inputs, and inclusion proofs for every entry of every size,
which hold only for that entry, that place, that size and that root."""

import hashlib

from linkhash.core.merkle import inclusion_proof, leaf_hash, node_hash, root, tree_hash, verify_inclusion

# RFC 6962's test inputs, which RFC 9162's tree hashes the same way (CT's reference tests use them)
LEAVES = [
    bytes.fromhex(h)
    for h in ("", "00", "10", "2021", "3031", "40414243", "5051525354555657", "606162636465666768696a6b6c6d6e6f")
]
ROOTS = [
    "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
    "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
    "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
    "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
    "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
    "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
    "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
    "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
]


def test_the_tree_hash_is_rfc_9162_s_for_its_known_inputs():
    assert tree_hash([]) == hashlib.sha256(b"").digest()
    for size, expected in enumerate(ROOTS, 1):
        assert tree_hash(LEAVES[:size]).hex() == expected, size
        assert root(LEAVES[:size]) == "sha256:" + expected


def test_a_leaf_and_a_pair_can_t_pass_for_each_other():
    """A leaf is hashed with 0x00 and a pair with 0x01. Catches a tree of two leaves read as one leaf of their
    hashes joined, which would let a list stand for another."""
    a, b = leaf_hash(b"a"), leaf_hash(b"b")
    assert tree_hash([b"a", b"b"]) == node_hash(a, b) != leaf_hash(a + b)
    assert tree_hash([b"a", b"b"]) != tree_hash([b"b", b"a"])  # order is part of it


def test_every_entry_of_every_size_has_a_proof_that_holds_for_it_alone():
    for size in range(1, len(LEAVES) + 1):
        entries, top = LEAVES[:size], tree_hash(LEAVES[:size])
        for index, entry in enumerate(entries):
            path = inclusion_proof(index, entries)
            assert verify_inclusion(entry, index, size, path, top), (size, index)
            assert not verify_inclusion(entry + b"x", index, size, path, top)  # another entry
            assert not verify_inclusion(entry, index, size, path, tree_hash(entries + [b"more"]))  # another root
            if size > 1:
                assert not verify_inclusion(entry, (index + 1) % size, size, path, top)  # another place
                assert not verify_inclusion(entry, index, size, path[:-1], top)  # a path too short
            assert not verify_inclusion(entry, index, size, [*path, b"\x00" * 32], top)  # a path too long
            assert len(path) <= (size - 1).bit_length()


def test_a_proof_for_nothing_is_refused_not_raised():
    top = tree_hash(LEAVES[:3])
    for index, size in ((-1, 3), (3, 3), (0, 0), ("0", 3), (0, None)):
        assert not verify_inclusion(LEAVES[0], index, size, [], top)  # pyright: ignore[reportArgumentType]
