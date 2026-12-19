"""A chain is one identity's, and its keys only go forward (Linked records §4.2): the keys a verifier is given say
whose each is, alone (an identity of its own) or in a list (one identity's, oldest first). No record names a
successor: a chain carries on under the next key."""

import pytest

from linkhash.core import LocalSigner, anchor, check_anchors, seal, verify
from linkhash.core.key_lists import keys_given

OLD, NEW, OTHER = (LocalSigner(bytes(range(n, n + 32))) for n in (0, 1, 2))


class Notes:
    schema = "note/1"

    def key_fingerprint(self, record):
        return record.get("writer")

    def shape(self, record):
        return None

    def check(self, record, keys):
        return None

    def check_chain(self, records):
        return None


NOTES = [Notes()]


def chain(signers, ids: str = "n") -> list[dict]:
    """A chain whose records are sealed by these signers, in turn."""
    rows, prev = [], None
    for n, signer in enumerate(signers):
        body = {"schemaVersion": "note/1", "receiptId": f"{ids}{n}", "writer": signer.fingerprint}
        rows.append(seal(body, prev, signer, named_key=signer.fingerprint))
        prev = rows[-1]["receiptHash"]
    return rows


def test_a_chain_carries_on_under_the_identity_s_next_key():
    """Catches a key change that needs a new chain, or a record naming a successor, to verify."""
    records = chain([OLD, OLD, NEW, NEW])
    found = verify(records, [[OLD.public_key(), NEW.public_key()]], types=NOTES)
    assert found.ok and (found.count, found.chains) == (4, 1)


def test_keys_given_apart_are_two_identities_and_one_s_key_can_t_append_to_another_s_chain():
    """Catches any key the verifier holds being taken for the chain's: another agent's key, however valid, sealing a
    record onto this chain."""
    records = chain([OLD, OLD, OTHER])
    found = verify(records, [OLD.public_key(), OTHER.public_key()], types=NOTES)
    assert (
        not found.ok and "isn't a key of the identity this chain is of" in str(found.error) and found.broken_at == "n2"
    )
    assert not verify(
        chain([OLD, NEW]), [OLD.public_key(), NEW.public_key()], types=NOTES
    ).ok  # given apart: two identities
    assert not verify(
        chain([OLD, NEW]), {OLD.fingerprint: OLD.public_key(), NEW.fingerprint: NEW.public_key()}, types=NOTES
    ).ok


def test_a_key_that_was_replaced_signs_nothing_after():
    """By its place in the chain, not by any clock. Catches a retired key, stolen or kept, sealing a later record."""
    keys = [[OLD.public_key(), NEW.public_key()]]
    back = verify(chain([OLD, NEW, OLD]), keys, types=NOTES)
    assert not back.ok and "a key replaced earlier in this chain" in str(back.error) and back.broken_at == "n2"
    assert not verify(chain([NEW, OLD]), keys, types=NOTES).ok  # the order given is the order they were used in
    assert verify(chain([NEW, NEW]), keys, types=NOTES).ok  # a chain begun after the change


def test_one_chain_for_each_identity_counts_every_key_of_it():
    """Catches a second history started under the new key passing as the identity's one chain."""
    keys = [[OLD.public_key(), NEW.public_key()], OTHER.public_key()]
    continued, restarted, theirs = chain([OLD, NEW]), chain([NEW], ids="again"), chain([OTHER], ids="t")
    assert verify([*continued, *theirs], keys, types=NOTES, one_chain_per_key=True).ok
    both = verify([*continued, *restarted], keys, types=NOTES, one_chain_per_key=True)
    assert not both.ok and "one chain for each identity was asked for" in str(both.error)
    assert verify([*continued, *restarted], keys, types=NOTES).chains == 2  # the default: any number of chains


def test_a_key_is_one_identity_s_at_one_place():
    with pytest.raises(ValueError, match="given twice"):
        keys_given([[OLD.public_key(), NEW.public_key()], NEW.public_key()])
    held = keys_given([[OLD.public_key(), NEW.public_key()], OTHER.public_key()])
    assert held.same_identity(OLD.fingerprint, NEW.fingerprint) and not held.same_identity(
        OLD.fingerprint, OTHER.fingerprint
    )
    assert (held.place(OLD.fingerprint), held.place(NEW.fingerprint), held.place("ed25519:none")) == (0, 1, -1)
    assert held[NEW.fingerprint] is not None and keys_given(held) is held


def test_anchors_carry_on_across_a_key_change():
    """An anchor chain changes key where its records do: the next anchor, signed with the new key, links to the old."""
    records = chain([OLD, OLD, NEW, NEW])
    first = anchor(records[:2], OLD)
    second = anchor(records[2:], NEW, prev=first)
    found = check_anchors(records, [first, second], [[OLD.public_key(), NEW.public_key()]])
    assert found.ok and (found.anchors, found.anchored) == (2, 4)


@pytest.mark.parametrize("named", [[], {}, ["x"], {"a": 1}, None, 7])
def test_a_key_named_by_a_list_or_an_object_is_a_key_not_given(named):
    """A record names its keys; a hostile one names them with a list or an object. Catches the lookup raising
    TypeError (unhashable) instead of answering that no such key was given."""
    keys = keys_given([[OLD.public_key(), NEW.public_key()]])
    assert (keys.identity(named), keys.place(named)) == (None, -1)
    assert not keys.same_identity(named, OLD.fingerprint) and not keys.same_identity(OLD.fingerprint, named)


def test_a_chain_that_ends_under_a_replaced_key_is_refused_unless_allowed():
    """Whoever kept a replaced key can start a new chain under it after the change, and nothing in the records shows
    when. Catches such a chain passing beside the identity's honest one, which moved on to the new key."""
    keys = [[OLD.public_key(), NEW.public_key()]]
    honest, kept = chain([OLD, NEW]), chain([OLD, OLD], ids="s")
    found = verify([*honest, *kept], keys, types=NOTES)
    assert (found.ok, found.broken_at) == (False, "s1")
    assert found.error == (
        f"its chain ends under '{OLD.fingerprint}', a key replaced by a later one: whoever kept the replaced key "
        "could have written it after the change. If it ended before the change (another instance's chain, say), "
        "allow it: chains_ending_under_replaced_keys"
    )
    allowed = verify([*honest, *kept], keys, types=NOTES, chains_ending_under_replaced_keys=True)
    assert (allowed.ok, allowed.chains) == (True, 2)
    assert verify(kept, [OLD.public_key()], types=NOTES).ok  # given alone, the key wasn't replaced


def test_a_key_is_replaced_once_a_later_key_of_its_identity_is_given():
    keys = keys_given([[OLD.public_key(), NEW.public_key()], OTHER.public_key()])
    assert keys.replaced(OLD.fingerprint)
    assert not keys.replaced(NEW.fingerprint) and not keys.replaced(OTHER.fingerprint)
    assert not keys.replaced("ed25519:unknown") and not keys.replaced(["a list"])
