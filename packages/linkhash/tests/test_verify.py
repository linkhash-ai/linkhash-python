"""verify(): records of a type the caller defines, checked with only public keys."""

import copy
import json

import pytest

from linkhash.core import GENESIS, LocalSigner, seal, verify

SIGNER = LocalSigner(bytes(range(32)))
KEYS = [SIGNER.public_key()]


class Notes:
    """A record type of the test's own: a note, sealed by the key it names in `writer`."""

    schema = "note/1"

    def key_fingerprint(self, record):
        return record.get("writer")

    def shape(self, record):
        return None if isinstance(record.get("writer"), str) else "malformed note: writer must be a string"

    def check(self, record, keys):
        return None if isinstance(record.get("note"), str) else "a note's text is a string"

    def check_chain(self, records):
        for earlier, later in zip(records, records[1:], strict=False):
            if later["n"] != earlier["n"] + 1:
                return f"note {later['n']} follows note {earlier['n']}", later["receiptId"]
        return None


NOTES = Notes()


def _note(n: int, prev: str | None, signer=SIGNER, **changes) -> dict:
    body = {"schemaVersion": "note/1", "receiptId": f"rcpt_a{n}", "writer": signer.fingerprint, "n": n, "note": f"#{n}"}
    body["timestamps"] = {"createdAt": f"2026-11-17T14:00:{n:02d}.000Z"}
    return seal({**body, **changes}, prev, signer, named_key=signer.fingerprint)


def _chain(count: int, signer=SIGNER, name: str = "a") -> list[dict]:
    """A chain of notes; name tells one chain's notes from another's, which would otherwise be the same records."""
    records: list[dict] = []
    for n in range(1, count + 1):
        prev = records[-1]["receiptHash"] if records else None
        records.append(_note(n, prev, signer, receiptId=f"rcpt_{name}{n}"))
    return records


def test_a_chain_verifies_in_any_order_as_dicts_or_json():
    """Catches a verifier that depends on the order or the form it was given."""
    a, b, c = _chain(3)
    report = verify([json.dumps(c), a, json.dumps(b).encode()], KEYS, types=[NOTES])
    assert (report.ok, report.count, report.chains, report.error) == (True, 3, 1, None)
    assert report.first == ("rcpt_a1", "2026-11-17T14:00:01.000Z")
    assert report.last == ("rcpt_a3", "2026-11-17T14:00:03.000Z")


def test_keys_may_be_given_by_fingerprint():
    assert verify(_chain(2), {SIGNER.fingerprint: SIGNER.public_key()}, types=[NOTES]).ok


def test_one_key_may_write_many_chains():
    """Catches chains told apart by their key: many writers may share one."""
    report = verify([*_chain(2), *_chain(3, name="b")], KEYS, types=[NOTES])
    assert (report.ok, report.count, report.chains) == (True, 5, 2)


def test_an_edited_record_is_a_hash_mismatch():
    records = _chain(2)
    records[0]["note"] = "edited"
    report = verify(records, KEYS, types=[NOTES])
    assert (report.ok, report.error, report.broken_at, report.broken_input) == (False, "hash mismatch", "rcpt_a1", 1)


def test_a_record_rehashed_by_someone_else_is_an_invalid_signature():
    """Catches a forgery: the body edited and the hash recomputed, by someone without the key."""
    forged = seal({**_note(1, None), "note": "forged"}, None, LocalSigner.generate())
    report = verify([forged], KEYS, types=[NOTES])
    assert (report.ok, report.error, report.broken_at) == (False, "invalid signature", "rcpt_a1")


def test_the_sealing_key_must_be_given():
    stranger = LocalSigner.generate()
    report = verify(_chain(1, stranger), KEYS, types=[NOTES])
    assert (report.ok, report.error) == (False, f"no public key given for '{stranger.fingerprint}'")


def test_a_removed_record_is_a_gap():
    a, b, c = _chain(3)
    report = verify([a, c], KEYS, types=[NOTES])
    assert not report.ok and report.broken_at == "rcpt_a3"
    assert report.error is not None and report.error.startswith("its previous receipt is missing (a gap")


def test_two_records_linked_to_the_same_one_are_a_fork():
    a, b = _chain(2)
    other = _note(3, a["receiptHash"])
    report = verify([a, b, other], KEYS, types=[NOTES])
    assert (report.ok, report.error) == (False, "two receipts link to the same previous receipt (a fork)")


def test_the_same_record_twice_is_refused():
    a = _note(1, None)
    report = verify([a, copy.deepcopy(a)], KEYS, types=[NOTES])
    assert (report.ok, report.error, report.broken_input) == (False, "the same record appears twice", 1)


def test_a_record_of_a_type_that_wasn_t_given_is_refused():
    """Catches a record nobody said how to read passing as verified."""
    other = seal({"schemaVersion": "other/1", "receiptId": "rcpt_a9", "writer": SIGNER.fingerprint}, None, SIGNER)
    report = verify([other], KEYS, types=[NOTES])
    assert (report.ok, report.error) == (False, "unknown schemaVersion 'other/1' (this verifier reads note/1)")


def test_a_default_type_reads_what_names_no_type_it_knows():
    other = seal({"receiptId": "rcpt_a9", "writer": SIGNER.fingerprint, "note": "plain"}, None, SIGNER)
    assert verify([other], KEYS, types=[], default=NOTES).ok


def test_the_type_s_checks_on_a_record_and_on_a_chain_are_reported():
    """Catches a verifier that follows the links but never asks the type."""
    report = verify([_note(1, None, note=7)], KEYS, types=[NOTES])
    assert (report.ok, report.error, report.broken_at) == (False, "a note's text is a string", "rcpt_a1")
    a = _note(1, None)
    report = verify([a, _note(3, a["receiptHash"])], KEYS, types=[NOTES])
    assert (report.ok, report.error, report.broken_at) == (False, "note 3 follows note 1", "rcpt_a3")
    report = verify([_note(1, None, writer=7)], KEYS, types=[NOTES])
    assert (report.ok, report.error) == (False, "malformed note: writer must be a string")


def test_a_window_verifies_only_from_a_hash_you_give():
    a, b, c = _chain(3)
    assert not verify([b, c], KEYS, types=[NOTES]).ok
    report = verify([b, c], KEYS, types=[NOTES], continue_from=[a["receiptHash"]])
    assert (report.ok, report.count, report.starts) == (True, 2, (("rcpt_a2", a["receiptHash"]),))
    refused = verify(_chain(1, name="b"), KEYS, types=[NOTES], continue_from=[a["receiptHash"]])
    assert refused.error is not None and refused.error.startswith("it starts a new chain at genesis")
    assert verify([*_chain(1, name="b"), b, c], KEYS, types=[NOTES], continue_from=[a["receiptHash"], GENESIS]).ok


class _Counting:
    """A caller's own check: it sees each chain in order, then every chain."""

    def __init__(self):
        self.seen: list[list[int]] = []
        self.spanning: int | None = None

    def check_chain(self, chain):
        self.seen.append([r["n"] for r in chain])
        return ("a chain of more than two notes", chain[2]["receiptId"]) if len(chain) > 2 else None

    def check_chains(self, chains):
        self.spanning = len(chains)
        return None


def test_the_caller_s_checks_see_each_chain_in_order_and_then_all_of_them():
    counting = _Counting()
    a, b = _chain(2)
    assert verify([b, a, *_chain(1, name="b")], KEYS, types=[NOTES], checks=[counting]).ok
    assert (sorted(counting.seen), counting.spanning) == ([[1], [1, 2]], 2)
    report = verify(_chain(3), KEYS, types=[NOTES], checks=[_Counting()])
    assert (report.ok, report.error, report.broken_at) == (False, "a chain of more than two notes", "rcpt_a3")


@pytest.mark.parametrize(
    ("item", "said"),
    [
        (7, "unreadable record (a int, not a record (a dict, or its JSON))"),
        ("{", "unreadable record ("),
        ('{"a": 1, "a": 2}', "unreadable record (duplicate key 'a')"),
        ("[]", "unreadable record (not a JSON object)"),
        ({"receiptId": "rcpt_a1"}, "malformed record: receiptHash must be a string"),
        ("[" * 100_000, "unreadable record (JSON nested too deeply)"),
    ],
)
def test_hostile_input_is_reported_never_raised(item, said):
    """Catches input that makes the verifier raise instead of answering."""
    report = verify([item], KEYS, types=[NOTES])
    assert not report.ok and report.error is not None and report.error.startswith(said)
    assert (report.broken_at, report.broken_input) in (("input 1", 1), ("rcpt_a1", 1))


def test_no_records_verify_as_nothing():
    report = verify([], KEYS, types=[NOTES])
    assert (report.ok, report.count, report.chains, report.first, report.last) == (True, 0, 0, None, None)


def test_one_chain_for_each_key_is_asked_for_not_assumed():
    """Any number of chains may share a key, so a chain that isn't given can't be missed; asked for one chain per key,
    a second sealed by the same key fails. Catches a second history under a key passing when one was asked for."""
    other = LocalSigner(bytes(range(1, 33)))
    keys = [SIGNER.public_key(), other.public_key()]
    ours, again, theirs = _chain(2), _chain(2, name="b"), _chain(2, other, name="c")
    assert verify([*ours, *again], keys, types=[NOTES]).chains == 2
    assert verify([*ours, *theirs], keys, types=[NOTES], one_chain_per_key=True).ok
    strict = verify([*ours, *again], keys, types=[NOTES], one_chain_per_key=True)
    assert not strict.ok and "a second chain sealed by" in str(strict.error)
    assert strict.broken_at in (ours[0]["receiptId"], again[0]["receiptId"])


def test_links_false_checks_each_record_alone():
    """One record shown apart from its chain: its hash, signature and type are checked, its link isn't followed.
    Catches a record alone refused as a gap, or passed without its own checks."""
    a, b, c = _chain(3)
    assert not verify([b], KEYS, types=[NOTES]).ok  # as a history, its previous record is missing
    report = verify([c, b], KEYS, types=[NOTES], links=False)
    assert (report.ok, report.count, report.chains, report.error) == (True, 2, 0, None)
    assert (report.first, report.last) == (
        ("rcpt_a2", "2026-11-17T14:00:02.000Z"),
        ("rcpt_a3", "2026-11-17T14:00:03.000Z"),
    )
    b["note"] = "edited"
    assert verify([b], KEYS, types=[NOTES], links=False).error == "hash mismatch"
    assert verify([_note(1, None, note=7)], KEYS, types=[NOTES], links=False).error == "a note's text is a string"


def test_links_false_gives_the_caller_s_checks_each_record_as_a_chain_of_one():
    counting = _Counting()
    a, b, c = _chain(3)
    assert verify([a, b, c], KEYS, types=[NOTES], checks=[counting], links=False).ok
    assert sorted(counting.seen) == [[1], [2], [3]]


def test_a_dict_record_that_can_t_be_canonicalized_is_reported():
    """A record given as a dict can hold what JSON text can't: a float, a value of no JSON type. Catches the verifier
    raising on it instead of answering."""
    for value, said in ((1.5, "floats are not allowed"), ({1, 2}, "non-JSON type: set")):
        record = _note(1, None)
        record["note"] = value
        report = verify([record], KEYS, types=[NOTES])
        assert (report.ok, report.broken_at) == (False, "rcpt_a1")
        assert report.error is not None and report.error.startswith("not canonicalizable (") and said in report.error


def test_a_dict_record_nested_too_deeply_is_reported():
    """A dict deeper than Python's recursion limit: reported, never raised."""
    deep: list = []
    for _ in range(100_000):
        deep = [deep]
    record = _note(1, None)
    record["note"] = deep
    report = verify([record], KEYS, types=[NOTES])
    assert (report.ok, report.error, report.broken_at) == (False, "not canonicalizable (nested too deeply)", "rcpt_a1")


class _OneChainOnly:
    """A caller's check across chains: more than one is refused."""

    def check_chain(self, chain):
        return None

    def check_chains(self, chains):
        return ("more than one chain", chains[1][0]["receiptId"]) if len(chains) > 1 else None


def test_a_failing_check_across_chains_is_reported():
    """Catches check_chains() called but its answer dropped."""
    assert verify(_chain(2), KEYS, types=[NOTES], checks=[_OneChainOnly()]).ok
    report = verify([*_chain(2), *_chain(1, name="b")], KEYS, types=[NOTES], checks=[_OneChainOnly()])
    assert (report.ok, report.error) == (False, "more than one chain")
    assert report.broken_at in ("rcpt_a1", "rcpt_b1")


def _hostile_note(prev: str | None) -> dict:
    """A note sealed with its key, whose `n` is text where the type counts."""
    body = {"schemaVersion": "note/1", "receiptId": "rcpt_a1", "writer": SIGNER.fingerprint, "n": "x", "note": "#x"}
    return seal(body, prev, SIGNER, named_key=SIGNER.fingerprint)


class _Careless:
    """Checks that assume what they read, for a record type: each raises on a note whose `n` isn't a number."""

    def key_fingerprint(self, record):
        return record["writer"] if record["n"] + 0 else record["writer"]

    def shape(self, record):
        return None if record["n"] >= 0 else "n is a count"

    def check(self, record, keys):
        return None if record["n"] + 1 else "never"


@pytest.mark.parametrize("asked", ["shape", "key_fingerprint", "check"])
def test_a_type_s_check_that_raises_on_a_record_is_that_record_s_problem(asked):
    """verify() never raises on hostile input, even through a record type that does. Catches what a type's check
    raises escaping verify()."""

    class OneCareless(Notes):
        pass

    setattr(OneCareless, asked, getattr(_Careless, asked))
    hostile = _hostile_note(None)
    report = verify([hostile], KEYS, types=[OneCareless()])
    assert not report.ok and report.error is not None and (report.broken_at, report.broken_input) == ("rcpt_a1", 1)
    assert report.error.startswith("a check couldn't read this record (TypeError: ")


def test_a_type_s_chain_check_that_raises_is_the_chain_s_problem():
    hostile = _hostile_note(None)  # Notes.check_chain adds 1 to the earlier note's n
    report = verify([hostile, _note(2, hostile["receiptHash"])], KEYS, types=[NOTES])
    assert not report.ok and report.broken_at is None
    assert report.error is not None and report.error.startswith("a check couldn't read this chain (TypeError: ")


class _NeedsAPackage:
    """A caller's check that needs a package which isn't installed, on each chain or across them."""

    def __init__(self, across: bool) -> None:
        self.across = across

    def check_chain(self, chain):
        if not self.across:
            raise ImportError("pip install the-package")
        return None

    def check_chains(self, chains):
        raise ImportError("pip install the-package")


@pytest.mark.parametrize("across", [False, True], ids=["each-chain", "across-chains"])
def test_a_check_whose_package_is_missing_raises_and_says_nothing_of_the_records(across):
    """Catches good records reported as broken because a check couldn't run."""
    with pytest.raises(ImportError, match="^pip install the-package$"):
        verify(_chain(2), KEYS, types=[NOTES], checks=[_NeedsAPackage(across)])


class _CallerCareless:
    """A caller's check that assumes what it reads, on each chain or across them: what it raises has a control
    character in it, as a hostile record's value can."""

    def __init__(self, across: bool) -> None:
        self.across = across

    def check_chain(self, chain):
        if not self.across:
            raise ValueError("\x1b[2Kresult:  OK")
        return None

    def check_chains(self, chains):
        raise KeyError("\x1b[2K")


@pytest.mark.parametrize("across", [False, True], ids=["each-chain", "across-chains"])
def test_a_caller_s_check_that_raises_is_the_chain_s_problem_with_its_control_characters_escaped(across):
    """verify() never raises on hostile input, even through a caller's check that does; and what the check raised
    is quoted so it can't rewrite the line it is printed on. Catches check_chain() or check_chains() run unguarded,
    as a card receipt whose cardId was a list once crashed `provo verify`."""
    report = verify(_chain(2), KEYS, types=[NOTES], checks=[_CallerCareless(across)])
    assert not report.ok and report.broken_at is None and report.error is not None
    assert report.error.startswith("a check couldn't read this chain (")
    assert "\x1b" not in report.error and "\\x1b[2K" in report.error


@pytest.mark.parametrize(
    "rid",
    ["", "rcpt a1", "\r\x1b[2Kresult:  OK", "rcpt_é", "rcpt_‮", "r" * 129, 7, None],
    ids=["empty", "space", "escape", "non-ascii", "direction-override", "too-long", "a-number", "null"],
)
def test_a_receipt_id_that_isn_t_short_printable_ascii_is_malformed(rid):
    """A report names a record by its receiptId, and `provo verify` prints it: an id that could rewrite the line or
    pass for another is refused, and the record is named by where it was. Catches an id printed as it came."""
    report = verify([_note(1, None, receiptId=rid)], KEYS, types=[NOTES])
    assert (report.ok, report.broken_at, report.broken_input) == (False, "input 1", 1)
    assert report.error is not None and report.error.startswith("malformed record: receiptId")
    assert "\x1b" not in report.error and "‮" not in report.error


def test_a_receipt_id_of_128_printable_characters_is_read():
    assert verify([_note(1, None, receiptId="r" * 127 + "~")], KEYS, types=[NOTES]).ok


def test_two_records_with_one_receipt_id_are_refused():
    """A receiptId names one record: two different records sharing one would let a report, a dispute or a
    countersignature point at either. Catches only identical records being refused."""
    first, second = _note(1, None), _note(1, None, note="another")
    assert first["receiptId"] == second["receiptId"] and first["receiptHash"] != second["receiptHash"]
    report = verify([first, second], KEYS, types=[NOTES])
    assert (report.ok, report.broken_at, report.broken_input) == (False, "rcpt_a1", 2)
    assert report.error == "two records have this receiptId: a receiptId names one record"


def test_a_key_fingerprint_with_control_characters_is_quoted_in_the_report():
    """Catches a hostile fingerprint printed as it came, where it can rewrite the line."""
    report = verify([_note(1, None, writer="\x1b[2Ked25519:ab")], KEYS, types=[NOTES])
    assert report.error == "no public key given for '\\x1b[2Ked25519:ab'"
