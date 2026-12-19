"""Merkle trees over SHA-256, as RFC 9162 (Certificate Transparency v2), section 2.1, defines them.

A root commits to every entry and its place. An inclusion proof, about log2(n) hashes, shows that one entry is in a
tree with that root without revealing the others.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

__all__ = [
    "inclusion_proof",
    "leaf_hash",
    "node_hash",
    "root",
    "root_from_inclusion",
    "tree_hash",
    "verify_inclusion",
]


def _h(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def leaf_hash(entry: bytes) -> bytes:
    """Return an entry's leaf hash: the SHA-256 of a 0x00 byte and the entry.

    Args:
        entry: The entry's bytes.
    """
    return _h(b"\x00" + entry)


def node_hash(left: bytes, right: bytes) -> bytes:
    """Return an inner node's hash: the SHA-256 of a 0x01 byte and its two children's hashes.

    Args:
        left: The left child's hash.
        right: The right child's hash.
    """
    return _h(b"\x01" + left + right)


def _split(n: int) -> int:
    """The largest power of two strictly smaller than n (n >= 2)."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def tree_hash(entries: Sequence[bytes]) -> bytes:
    """Return the Merkle Tree Hash of the entries, in order. An empty tree's is the SHA-256 of nothing.

    Args:
        entries: The entries, as bytes, in order.
    """
    n = len(entries)
    if n == 0:
        return _h(b"")
    if n == 1:
        return leaf_hash(entries[0])
    k = _split(n)
    return node_hash(tree_hash(entries[:k]), tree_hash(entries[k:]))


def root(entries: Sequence[bytes]) -> str:
    """Return `tree_hash()` as records write hashes: "sha256:" and hex.

    Args:
        entries: The entries, as bytes, in order.
    """
    return "sha256:" + tree_hash(entries).hex()


def inclusion_proof(index: int, entries: Sequence[bytes]) -> list[bytes]:
    """Return the audit path for `entries[index]`: the sibling hashes from its leaf up to the root.

    Args:
        index: The entry's place, from 0.
        entries: Every entry of the tree, in order.
    """
    n = len(entries)
    if not 0 <= index < n:
        raise IndexError(f"index {index} is outside a tree of {n} entries")
    if n == 1:
        return []
    k = _split(n)
    if index < k:
        return [*inclusion_proof(index, entries[:k]), tree_hash(entries[k:])]
    return [*inclusion_proof(index - k, entries[k:]), tree_hash(entries[:k])]


def root_from_inclusion(entry: bytes, index: int, size: int, path: Sequence[bytes]) -> bytes | None:
    """Return the root of a tree of `size` entries that has `entry` at `index` with this audit path.

    Returns None for an index outside the tree, or a path of the wrong length. Never raises.

    Args:
        entry: The entry's bytes.
        index: Its place in the tree, from 0.
        size: How many entries the tree has.
        path: The audit path, from the leaf up.
    """
    if type(index) is not int or type(size) is not int or not 0 <= index < size:
        return None
    fn, sn = index, size - 1
    r = leaf_hash(entry)
    for p in path:
        if sn == 0:
            return None
        if fn & 1 or fn == sn:
            r = node_hash(p, r)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = node_hash(r, p)
        fn >>= 1
        sn >>= 1
    return r if sn == 0 else None


def verify_inclusion(entry: bytes, index: int, size: int, path: Sequence[bytes], root_hash: bytes) -> bool:
    """Return whether `path` shows `entry` at `index` in a tree of `size` entries whose root is `root_hash`.

    Never raises.

    Args:
        entry: The entry's bytes.
        index: Its place in the tree, from 0.
        size: How many entries the tree has.
        path: The audit path, from the leaf up.
        root_hash: The tree's root, as bytes.
    """
    found = root_from_inclusion(entry, index, size, path)
    return found is not None and found == root_hash
