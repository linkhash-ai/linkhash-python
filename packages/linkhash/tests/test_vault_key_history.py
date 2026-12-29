"""A vault's countersignatures checked against its key history: a vault's key replaced is retired, and what it
signed still checks only where what it answers is dated before its retirement by another party (evidenced_at), never by
the countersignature's own time; a leaked key is held to leakedFrom; a revoked key's countersignatures never check; a
key given as plain hex checks any, as before. Nothing dates an anchor's countersignature but the anchor's own key and
the vault's: by a retired or leaked key, it isn't counted, and the anchor still holds."""

from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.anchor_witnesses import problem as anchor_problem
from linkhash.core.anchor_witnesses import uncounted, witnessed
from linkhash.core.signing import fingerprint_of
from linkhash.core.vault import VaultKey, by_one_of, distinct, undated, vault_key_history

RECEIPT = "sha256:" + "ab" * 32
OLD, NEW = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
INSTALLED, RETIRED = "2026-12-01T10:00:00Z", "2026-12-01T12:00:30Z"
BEFORE, AT = datetime(2026, 12, 1, 12, 0, 29, 999000, UTC), datetime(2026, 12, 1, 12, 0, 30, tzinfo=UTC)


def hex_of(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes_raw().hex()


def countersigned(key: Ed25519PrivateKey, at: str | None, **more) -> dict:
    """A vault's settled countersignature over RECEIPT, made at `at` (None: one that doesn't say), naming its key."""
    statement = {
        "v": "vault-countersignature/1",
        "type": "vault.settled",
        "by": "vault-1",
        "receiptHash": RECEIPT,
        "keyFingerprint": fingerprint_of(key.public_key()),
        **({"at": at} if at is not None else {}),
        **more,
    }
    signature = key.sign(sha256_hex_prefixed(canonicalize(statement)).encode())
    return {"statement": statement, "signature": "ed25519:" + signature.hex()}


def history(old_ended: str = "retiredAt") -> dict:
    """The vault's keys as its registry publishes them: the first replaced (retired, or revoked), the second its own."""
    return {
        "service": "vault-1",
        "keys": [
            {"key": hex_of(OLD), "fingerprint": "…", "installedAt": INSTALLED, old_ended: RETIRED},
            {"key": hex_of(NEW), "fingerprint": "…", "installedAt": "2026-12-01T12:00:00Z"},
        ],
    }


def test_a_retired_key_checks_what_is_dated_before_its_retirement_by_what_it_answers_not_by_itself():
    keys = vault_key_history(history())
    assert keys[0] == VaultKey(hex_of(OLD), retired_at=keys[0].retired_at) and keys[0].retired_at is not None
    early = countersigned(OLD, "2026-12-01T11:00:00Z")
    assert by_one_of(early, keys, evidenced_at=BEFORE, receipt_hash=RECEIPT) is None
    assert (
        by_one_of(early, keys, evidenced_at=AT, receipt_hash=RECEIPT)
        == "what it answers is dated after the vault's key that signed it was retired"
    )
    # the thief's case: a countersignature that says it was made long before, with nothing else to date it
    assert (
        by_one_of(early, keys, receipt_hash=RECEIPT)
        == "the vault's key that signed it was retired, and nothing but its own word dates it before then"
    )
    assert by_one_of(countersigned(NEW, "2026-12-02T00:00:00Z"), keys, receipt_hash=RECEIPT) is None  # the key now


def test_a_leaked_key_is_held_to_when_it_leaked_not_to_its_retirement():
    leaked = history()
    leaked["keys"][0]["leakedFrom"] = "2026-12-01T11:00:00Z"
    keys = vault_key_history(leaked)
    assert keys[0].leaked_from == datetime(2026, 12, 1, 11, tzinfo=UTC)
    made = countersigned(OLD, "2026-12-01T10:30:00Z")
    assert by_one_of(made, keys, evidenced_at=datetime(2026, 12, 1, 10, 59, tzinfo=UTC), receipt_hash=RECEIPT) is None
    assert (
        by_one_of(made, keys, evidenced_at=BEFORE, receipt_hash=RECEIPT)
        == "what it answers is dated after the vault's key that signed it leaked"
    )  # before its retirement, but after it leaked
    assert by_one_of(made, keys, receipt_hash=RECEIPT) == (
        "the vault's key that signed it leaked, and nothing but its own word dates it before then"
    )


def test_a_revoked_key_checks_nothing_and_a_plain_key_checks_anything():
    keys = vault_key_history(history("revokedAt"))
    early = countersigned(OLD, "2026-12-01T11:00:00Z")
    assert by_one_of(early, keys, evidenced_at=BEFORE, receipt_hash=RECEIPT) == (
        "the vault's key that signed it was revoked"
    )
    late = countersigned(OLD, "2027-01-01T00:00:00Z")
    assert by_one_of(late, [hex_of(OLD)], receipt_hash=RECEIPT) is None  # given as hex: no history, as it always was
    # what is wrong with the signature is said first, whatever the key's history
    forged = {**early, "statement": {**early["statement"], "receiptHash": "sha256:" + "00" * 32}}
    assert by_one_of(forged, keys, receipt_hash=RECEIPT) == "its signature isn't the vault's"


def test_a_countersignature_that_names_no_key_is_checked_against_each_key_given_with_its_history():
    unnamed = countersigned(OLD, "2026-12-01T11:00:00Z")
    del unnamed["statement"]["keyFingerprint"]
    signature = OLD.sign(sha256_hex_prefixed(canonicalize(unnamed["statement"])).encode())
    unnamed["signature"] = "ed25519:" + signature.hex()
    keys = vault_key_history(history())
    assert (
        by_one_of(unnamed, keys, evidenced_at=AT, receipt_hash=RECEIPT) == "its signature isn't the vault's"
    )  # the last key tried: the new one, which didn't sign it
    assert by_one_of(unnamed, keys[:1], evidenced_at=AT, receipt_hash=RECEIPT) == (
        "what it answers is dated after the vault's key that signed it was retired"
    )
    assert by_one_of(unnamed, keys, evidenced_at=BEFORE, receipt_hash=RECEIPT) is None


def test_nothing_dates_an_anchor_s_countersignature_by_a_retired_or_leaked_key():
    """An anchor is signed with its chain's key alone: its window's closing time is that key holder's word, as the
    countersignature's own time is the vault's. So a retired or leaked vault key's countersignature isn't counted, and
    says why; the anchor still holds, since the countersignature could be removed anyway. Catches an anchor backdated by
    whoever holds the chain's key (and a leaked vault key) counted as witnessed by the vault in time, and a vault's
    routine key rotation failing the honest anchors its old key witnessed."""

    def signed_by(key: Ed25519PrivateKey, closed: str, at: str) -> dict:
        anchor = {
            "anchorHash": "sha256:" + "cd" * 32,
            "anchorId": "a-1",
            "root": "r",
            "prevAnchorRoot": "genesis",
            "window": {"closedAt": closed},
        }
        found = countersigned(key, at, type="vault.anchored", anchorHash=anchor["anchorHash"], anchorId="a-1")
        del found["statement"]["receiptHash"]
        found["signature"] = "ed25519:" + key.sign(sha256_hex_prefixed(canonicalize(found["statement"])).encode()).hex()
        return {**anchor, "countersignatures": [found]}

    retired = vault_key_history(history())
    leaked = history()
    leaked["keys"][0]["leakedFrom"] = "2026-12-01T11:00:00Z"
    early = signed_by(OLD, "2026-12-01T10:30:00Z", "2026-12-01T10:30:01Z")  # closed, it says, before either
    assert anchor_problem(early, retired) is None  # a routine retirement: the anchor holds
    assert not witnessed(early, retired)
    assert uncounted(early, retired) == [
        "the vault's key that signed it was retired, and nothing but the agent dates it before then"
    ]
    assert anchor_problem(early, vault_key_history(leaked)) is None
    assert uncounted(early, vault_key_history(leaked)) == [
        "the vault's key that signed it leaked, and nothing but the agent dates it before then"
    ]
    now = signed_by(NEW, "2026-12-02T00:00:00Z", "2026-12-02T00:00:01Z")
    assert anchor_problem(now, retired) is None and witnessed(now, retired) and uncounted(now, retired) == []
    assert witnessed(early, [hex_of(OLD)]) and uncounted(early, [hex_of(OLD)]) == []  # no history: counts, as before


def test_an_anchor_s_countersignature_by_a_revoked_or_unknown_key_or_forged_still_fails():
    """Only a retired or leaked key's countersignature, checked over the anchor, is left uncounted. Catches the anchor
    passed with a countersignature by a revoked key, by a key not given, or that doesn't verify."""
    anchor = {"anchorHash": "sha256:" + "cd" * 32, "anchorId": "a-1", "window": {"closedAt": "2026-12-01T10:30:00Z"}}
    found = countersigned(OLD, "2026-12-01T10:30:01Z", type="vault.anchored", anchorHash=anchor["anchorHash"])
    del found["statement"]["receiptHash"]
    found["signature"] = "ed25519:" + OLD.sign(sha256_hex_prefixed(canonicalize(found["statement"])).encode()).hex()
    signed = {**anchor, "countersignatures": [found]}
    assert anchor_problem(signed, vault_key_history(history("revokedAt"))) == (
        "a countersignature beside the anchor: the vault's key that signed it was revoked"
    )
    both = history("revokedAt")
    both["keys"][0]["leakedFrom"] = "2026-12-01T11:00:00Z"  # it leaked, and was revoked for it: revoked counts first
    assert (
        anchor_problem(signed, vault_key_history(both)) is not None and uncounted(signed, vault_key_history(both)) == []
    )
    assert "no vault key given" in str(anchor_problem(signed, [hex_of(NEW)]))
    forged = {**found, "signature": "ed25519:" + NEW.sign(b"something else").hex()}
    assert anchor_problem({**anchor, "countersignatures": [forged]}, vault_key_history(history())) == (
        "a countersignature beside the anchor: its signature isn't the vault's"
    )


def test_a_key_given_twice_is_refused():
    """Plain and in its history, or in two histories: which of them held depended on the order given. Catches the
    first one given winning."""
    keys = vault_key_history(history("revokedAt"))
    early = countersigned(OLD, "2026-12-01T11:00:00Z")
    for given in ([hex_of(OLD), *keys], [*keys, hex_of(OLD).upper()], [*keys, *keys]):
        with pytest.raises(ValueError, match="given twice"):
            by_one_of(early, given, evidenced_at=BEFORE, receipt_hash=RECEIPT)
    assert distinct([hex_of(OLD), hex_of(NEW)]) == (VaultKey(hex_of(OLD)), VaultKey(hex_of(NEW)))


@pytest.mark.parametrize(
    "given",
    [
        "not a history",
        {"keys": "abc"},
        {"keys": [{"key": "zz" * 32}]},
        {"keys": [{"key": hex_of(OLD), "retiredAt": "yesterday"}]},
        [7],
    ],
)
def test_what_isn_t_a_key_history_is_refused(given):
    with pytest.raises(ValueError, match="key history"):
        vault_key_history(given)


def test_a_key_retired_then_leaked_is_held_to_its_retirement():
    """Catches a key retired and then leaked vouching for more than a key only retired: what is dated between its
    retirement and the leak."""
    keys = vault_key_history(
        {"keys": [{"key": hex_of(OLD), "retiredAt": "2026-12-01T00:00:00Z", "leakedFrom": "2026-12-10T00:00:00Z"}]}
    )
    made = countersigned(OLD, "2026-11-30T00:00:00Z")
    assert by_one_of(made, keys, evidenced_at=datetime(2026, 12, 5, tzinfo=UTC), receipt_hash=RECEIPT) == (
        "what it answers is dated after the vault's key that signed it was retired"
    )
    assert by_one_of(made, keys, evidenced_at=datetime(2026, 11, 30, tzinfo=UTC), receipt_hash=RECEIPT) is None
    assert keys[0].end == (datetime(2026, 12, 1, tzinfo=UTC), "was retired")
    assert undated(made, keys, receipt_hash=RECEIPT) == (
        "the vault's key that signed it was retired, and nothing but the agent dates it before then"
    )
