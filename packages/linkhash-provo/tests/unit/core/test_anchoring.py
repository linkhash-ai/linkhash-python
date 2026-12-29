"""Anchors over a chain of receipts (PRF §8.3): provo.anchor() closes a window, and verify(anchors=…) checks them:
a receipt removed from an anchored window is caught, the newest included, and the report says what no anchor
covers."""

import pytest
from support.receipts import whole

from linkhash import provo
from linkhash.provo import LocalSigner, Receipt, seal, verify

KEY = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))
KEYS = [KEY.public_key()]


def chain(n: int, key=KEY, ids: str = "rcpt_") -> list[dict]:
    rows, prev = [], None
    for i in range(n):
        body = whole(
            {
                "receiptId": f"{ids}{i}",
                "idempotencyKey": f"{ids}k{i}",
                "agent": {"name": "briefing-agent", "keyFingerprint": key.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "outcome": {"status": "settled"},
                "amountSettled": {"amount": "0.01", "currency": "USDC"},
                "timestamps": {"createdAt": f"2026-11-02T10:00:0{i}.000Z"},
            }
        )
        rows.append(seal(body, prev, key))
        prev = rows[-1]["receiptHash"]
    return rows


def test_verify_says_what_the_anchors_cover_and_what_they_don_t():
    receipts = chain(6)
    first = provo.anchor(receipts[:2], KEY)
    second = provo.anchor([Receipt(r) for r in receipts[2:5]], KEY, prev=first)  # Receipts, or their dicts
    assert first["agent"] == {"name": "briefing-agent", "keyFingerprint": KEY.fingerprint}
    found = verify(receipts, KEYS, anchors=[first, second])
    assert found.ok and (found.anchors, found.anchored, found.unanchored) == (2, 5, 1)
    plain = verify(receipts, KEYS)
    assert plain.ok and (plain.anchors, plain.anchored, plain.unanchored) == (0, 0, 0)  # none given: none checked


def test_the_newest_receipts_of_an_anchored_window_can_t_be_removed_unseen():
    """A chain cut at its end still verifies by its links. Catches that cut passing when its anchors are given."""
    receipts = chain(5)
    anchors = [provo.anchor(receipts[:2], KEY)]
    anchors.append(provo.anchor(receipts[2:5], KEY, prev=anchors[0]))
    assert verify(receipts[:4], KEYS).ok  # the links alone can't tell
    cut = verify(receipts[:4], KEYS, anchors=anchors)
    assert not cut.ok and cut.error == "anchor: records it covers are missing: 2 of 3 are there"
    assert cut.broken_at == anchors[1]["anchorId"] and (cut.anchors, cut.anchored) == (1, 2)
    import json

    assert verify([json.dumps(r) for r in receipts], KEYS, anchors=[json.dumps(a) for a in anchors]).ok  # as JSON too
    assert "unreadable anchor" in str(verify(receipts, KEYS, anchors=["{not json"]).error)


def test_an_anchor_is_its_chain_s_own():
    """Signed with the key that signed its window's last receipt. Catches another agent's key, however valid,
    anchoring this chain, and an anchor made with a key the window's last receipt wasn't signed with."""
    receipts = chain(3)
    with pytest.raises(ValueError, match="wasn't signed with this key"):
        provo.anchor(receipts, OTHER)
    from linkhash.core import anchor as any_anchor

    theirs = any_anchor(receipts, OTHER)  # the core signs with whatever key it is given
    found = verify(receipts, [KEY.public_key(), OTHER.public_key()], anchors=[theirs])
    assert not found.ok and found.error == "anchor: it is signed with another key than its window's last receipt"
    both = [*receipts, *chain(2, OTHER, "rcpt_other_")]  # the other agent's own receipts beside them change nothing
    found = verify(both, [KEY.public_key(), OTHER.public_key()], anchors=[theirs])
    assert not found.ok and found.error == "anchor: it is signed with another key than its window's last receipt"


def test_anchors_cover_chains_so_they_aren_t_checked_on_receipts_alone():
    receipts = chain(2)
    with pytest.raises(ValueError, match="links=False"):
        verify(receipts, KEYS, links=False, anchors=[provo.anchor(receipts, KEY)])


def test_anchors_since_an_earlier_check_carry_on_from_the_root_recorded_then():
    """A reader who checked before gives what it recorded: the last receipt's hash and the newest anchor's root.
    Catches anchors that can only be checked with a chain's whole history, a window whose first anchor skips
    receipts, and one that carries on from a root the reader never recorded."""
    receipts = chain(5)
    first = provo.anchor(receipts[:2], KEY)
    second = provo.anchor(receipts[2:4], KEY, prev=first)
    recorded = [receipts[1]["receiptHash"], first["root"]]
    since = verify(receipts[2:], KEYS, continue_from=recorded, anchors=[second])
    assert since.ok and (since.anchors, since.anchored, since.unanchored) == (1, 2, 1), since.error
    assert "the anchor before it is missing" in str(
        verify(receipts[2:], KEYS, continue_from=recorded[:1], anchors=[second]).error
    )
    skipping = provo.anchor(receipts[3:4], KEY, prev=first)  # carries on from the recorded root, a receipt late
    late = verify(receipts[2:], KEYS, continue_from=recorded, anchors=[skipping])
    assert not late.ok and "doesn't start where the anchor before it ended" in str(late.error)
    cut = verify(receipts[2:3], KEYS, continue_from=recorded, anchors=[second])  # a receipt of the window left out
    assert not cut.ok and "missing" in str(cut.error)


def _witnessed(anchor: dict, vault, position: int, **changed) -> dict:
    """The anchor with a vault's countersignature beside it, as a vault makes one."""
    from linkhash.core.canonical import canonicalize, sha256_hex_prefixed
    from linkhash.core.signing import fingerprint_of

    statement = {
        "v": "vault-countersignature/1",
        "type": "vault.anchored",
        "by": "vault-1",
        "keyFingerprint": fingerprint_of(vault.public_key()),
        "chain": "research",
        "position": position,
        "anchorId": anchor["anchorId"],
        "anchorHash": anchor["anchorHash"],
        "root": anchor["root"],
        "prevAnchorRoot": anchor["prevAnchorRoot"],
        "count": anchor["window"]["count"],
        **changed,
    }
    signature = "ed25519:" + vault.sign(sha256_hex_prefixed(canonicalize(statement)).encode()).hex()
    return {**anchor, "countersignatures": [{"statement": statement, "signature": signature}]}


def test_a_vault_s_countersignature_of_an_anchor_is_checked_and_counted():
    """A second party's word that it saw the anchor (PRF §8.5). It is beside the anchor, outside its hash: the anchor
    still holds with it, and without it. Catches a countersignature for another anchor, one by a vault the checker
    wasn't given, one whose statement was changed, and uncountersigned anchors counted as witnessed."""
    vault, another = LocalSigner(bytes(range(7, 39))), LocalSigner(bytes(range(8, 40)))
    hexed = [v.public_key().public_bytes_raw().hex() for v in (vault, another)]
    receipts = chain(5)
    first = provo.anchor(receipts[:2], KEY)
    second = provo.anchor(receipts[2:], KEY, prev=first)
    seen = _witnessed(first, vault, 1)
    found = verify(receipts, KEYS, anchors=[seen, second], vaults=hexed[:1])
    assert found.ok and (found.anchors, found.anchored, found.witnessed) == (2, 5, 2), found.error
    assert verify(receipts, KEYS, anchors=[seen, second]).witnessed == 0  # no vault given: not checked, not counted
    assert verify(receipts, KEYS, anchors=[first, second], vaults=hexed[:1]).witnessed == 0
    both = verify(receipts, KEYS, anchors=[seen, _witnessed(second, vault, 2)], vaults=hexed)
    assert both.ok and both.witnessed == 5
    stranger = verify(receipts, KEYS, anchors=[seen, second], vaults=hexed[1:])
    assert (
        not stranger.ok
        and "no vault key given (vaults)" in str(stranger.error)
        and stranger.broken_at == first["anchorId"]
    )
    moved = {**second, "countersignatures": seen["countersignatures"]}  # the first's, put beside the second
    other = verify(receipts, KEYS, anchors=[first, moved], vaults=hexed[:1])
    assert not other.ok and "it is for another anchorHash" in str(other.error)
    edited = _witnessed(first, vault, 1)
    edited["countersignatures"][0]["statement"]["count"] = 99
    assert "its signature isn't the vault's" in str(
        verify(receipts, KEYS, anchors=[edited, second], vaults=hexed[:1]).error
    )
    lying = _witnessed(first, vault, 1, root="sha256:" + "ee" * 32)  # signed, and saying another root
    assert "names another root" in str(verify(receipts, KEYS, anchors=[lying, second], vaults=hexed[:1]).error)


def test_a_retired_vault_key_s_anchor_countersignatures_still_verify_uncounted():
    """A vault replaces its key in routine and gives its history: nothing but the agent dates an anchor, so the old
    key's countersignatures aren't counted as witnessed, and the report says why; the anchors still hold. Catches an
    honest chain failed by a vault's key rotation, and an old key's witness counted with nothing to date it."""
    vault = LocalSigner(bytes(range(7, 39)))
    history = {
        "keys": [
            {
                "key": vault.public_key().public_bytes_raw().hex(),
                "installedAt": "2026-11-01T00:00:00Z",
                "retiredAt": "2026-11-03T00:00:00Z",
            }
        ]
    }
    receipts = chain(5)
    first = provo.anchor(receipts[:2], KEY)
    second = provo.anchor(receipts[2:], KEY, prev=first)
    anchors = [_witnessed(first, vault, 1), _witnessed(second, vault, 2)]
    found = verify(receipts, KEYS, anchors=anchors, vaults=[history])
    assert found.ok and (found.anchored, found.witnessed) == (5, 0), found.error
    why = "the vault's key that signed it was retired, and nothing but the agent dates it before then"
    assert list(found.uncounted) == [
        {"of": first["anchorId"], "type": "vault.anchored", "reason": why},
        {"of": second["anchorId"], "type": "vault.anchored", "reason": why},
    ]
    plain = verify(receipts, KEYS, anchors=anchors, vaults=[vault.public_key()])
    assert plain.ok and plain.witnessed == 5 and list(plain.uncounted) == []  # no history given: counted, as before
