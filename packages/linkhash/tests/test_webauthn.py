"""Passkey signatures: checked with the public key alone, in the one string a statement carries."""

import hashlib

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from support.authenticator import Authenticator

from linkhash.core import (
    STATEMENT_RECORD,
    LocalSigner,
    StatementRecord,
    assertion_text,
    fingerprint_of,
    seal,
    sign_statement,
    statement_hash,
    statement_record,
    verify,
    verify_assertion,
    verify_statement_signature,
)

ORIGIN = "https://policy.example.com"
TEXT = "sha256:" + "ab" * 32


@pytest.mark.parametrize("algorithm", ["p256", "ed25519"])
def test_a_passkey_s_signature_verifies_with_its_public_key(algorithm):
    """Catches either of the two kinds of key devices offer being refused, or any key being accepted."""
    device = Authenticator(ORIGIN, algorithm)
    signature = device.sign(TEXT)
    assert signature.startswith("webauthn:") and signature.count(".") == 2
    assert verify_assertion(device.public_key(), TEXT, signature)
    assert verify_assertion(device.public_key(), TEXT, signature, origins=[ORIGIN])
    assert not verify_assertion(Authenticator(ORIGIN, algorithm).public_key(), TEXT, signature)
    assert not verify_assertion(device.public_key(), "sha256:" + "cd" * 32, signature)  # made for another text


@pytest.mark.parametrize(
    "how",
    [
        {"verified": False},  # a touch alone, with no fingerprint, face or PIN
        {"present": False},
        {"kind": "webauthn.create"},  # a registration, replayed as a signature
        {"origin": "https://evil.example.net"},  # made on another site
        {"site": "evil.example.net"},  # a key that belongs to another site
    ],
)
def test_a_signature_made_any_other_way_is_refused(how):
    device = Authenticator(ORIGIN)
    assert not verify_assertion(device.public_key(), TEXT, device.sign(TEXT, **how), origins=[ORIGIN])


def test_a_site_with_a_port_is_named_by_its_host_alone():
    """The key belongs to "localhost"; the site is "http://localhost:8787". Catches the port taken for part of the
    host, which refuses every such signature, and a signature made at another port accepted."""
    device = Authenticator("http://localhost:8787")
    assert verify_assertion(device.public_key(), TEXT, device.sign(TEXT), origins=["http://localhost:8787"])
    assert not verify_assertion(device.public_key(), TEXT, device.sign(TEXT), origins=["http://localhost:8788"])


def test_without_the_sites_given_the_site_isn_t_checked_and_the_rest_is():
    device = Authenticator("https://anywhere.example")
    assert verify_assertion(device.public_key(), TEXT, device.sign(TEXT))
    assert not verify_assertion(device.public_key(), TEXT, device.sign(TEXT, verified=False))


@pytest.mark.parametrize(
    "not_one",
    [None, 7, "", "webauthn:", "webauthn:a.b", "webauthn:!!.!!.!!", "ed25519:" + "00" * 64, "webauthn:e30.e30.e30"],
)
def test_what_isn_t_a_passkey_signature_is_refused_never_raised(not_one):
    assert not verify_assertion(Authenticator(ORIGIN).public_key(), TEXT, not_one)


def test_keys_of_each_kind_are_named_by_their_kind_and_bytes():
    assert fingerprint_of(Authenticator(ORIGIN, "p256").public_key()).startswith("p256:")
    assert fingerprint_of(Authenticator(ORIGIN, "ed25519").public_key()).startswith("ed25519:")
    assert len(fingerprint_of(Authenticator(ORIGIN, "p256").public_key())) == 5 + 64


def test_a_p_256_key_s_fingerprint_never_changes():
    """Records already made name a passkey by it. Catches it taken over another form of the key (its compressed point):
    every record a passkey signed would name a key nobody has. The key is P-256's own base point (SEC 2, 2.4.2)."""
    key = ec.derive_private_key(1, ec.SECP256R1()).public_key()
    x = "6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"  # pragma: allowlist secret (public)
    y = "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5"  # pragma: allowlist secret (public)
    assert fingerprint_of(key) == "p256:" + hashlib.sha256(bytes.fromhex("04" + x + y)).hexdigest()


def test_a_statement_is_signed_either_way_and_each_form_needs_its_own_kind_of_key():
    """Catches a passkey's key accepting a plain signature, or the reverse."""
    file_key, device = LocalSigner.generate(), Authenticator(ORIGIN)
    hashed = statement_hash({"type": "stop.set"})
    plain = sign_statement(file_key, {"type": "stop.set"})["signature"]
    assert verify_statement_signature(file_key.public_key(), hashed, plain)
    assert verify_statement_signature(device.public_key(), hashed, device.sign(hashed), [ORIGIN])
    assert not verify_statement_signature(device.public_key(), hashed, plain)
    assert not verify_statement_signature(file_key.public_key(), hashed, device.sign(hashed))


def _ledger(device: Authenticator, file_key: LocalSigner, ledger_key: LocalSigner, **how) -> list[dict]:
    statement = {"v": "policy-trail/1", "type": "rule_set.signed", "body": {"ruleSet": "finance", "version": 2}}
    signatures = [
        {
            "keyFingerprint": fingerprint_of(device.public_key()),
            "signature": device.sign(statement_hash(statement), **how),
        },
        sign_statement(file_key, statement),
    ]
    body = statement_record(
        ledger="group:research",
        seq=1,
        statement=statement,
        signatures=signatures,
        signer=ledger_key,
        created_at="2026-11-18T10:00:00.000Z",
    )
    return [seal(body, None, ledger_key, named_key=ledger_key.fingerprint)]


def test_a_ledger_whose_statements_were_signed_with_passkeys_verifies():
    device, file_key, ledger_key = Authenticator(ORIGIN), LocalSigner.generate(), LocalSigner.generate()
    keys = [device.public_key(), file_key.public_key(), ledger_key.public_key()]
    records = _ledger(device, file_key, ledger_key)
    assert verify(records, keys, types=[STATEMENT_RECORD]).ok
    assert verify(records, keys, types=[StatementRecord(origins=[ORIGIN])]).ok
    elsewhere = verify(records, keys, types=[StatementRecord(origins=["https://another.example"])])
    assert (elsewhere.ok, elsewhere.error) == (
        False,
        f"a signature on the statement wasn't made by '{fingerprint_of(device.public_key())}'",
    )


def test_a_ledger_with_a_passkey_signature_made_without_verifying_the_person_doesn_t():
    device, file_key, ledger_key = Authenticator(ORIGIN), LocalSigner.generate(), LocalSigner.generate()
    report = verify(
        _ledger(device, file_key, ledger_key, verified=False),
        [device.public_key(), file_key.public_key(), ledger_key.public_key()],
        types=[STATEMENT_RECORD],
    )
    assert (
        not report.ok
        and report.error is not None
        and report.error.startswith("a signature on the statement wasn't made by 'p256:")
    )


def test_client_data_nested_too_deeply_to_read_is_refused_never_raised():
    """Catches a RecursionError leaving verify_assertion, which never raises."""
    deep = b"[" * 100_000 + b"]" * 100_000
    signature = assertion_text(bytes(37), deep, b"s")
    assert not verify_assertion(Authenticator(ORIGIN).public_key(), TEXT, signature)


@pytest.mark.parametrize("cross_origin", [True, "false", 1])
def test_a_signature_made_in_another_site_s_frame_is_refused(cross_origin):
    """crossOrigin says the site was framed by another, which then asked for the signature. Catches it unread."""
    device = Authenticator(ORIGIN)
    assert not verify_assertion(device.public_key(), TEXT, device.sign(TEXT, cross_origin=cross_origin))


def test_a_signature_whose_client_data_leaves_out_cross_origin_is_the_site_s_own():
    device = Authenticator(ORIGIN)
    assert verify_assertion(device.public_key(), TEXT, device.sign(TEXT, cross_origin=None), origins=[ORIGIN])


def _respelled(part: str, how: str) -> str:
    """Another spelling of the same bytes as base64url: padded, with a character a lenient decoder skips, or with the
    unused bits at its end set."""
    if how == "padded":
        return part + "=" * (-len(part) % 4)
    if how == "stray-character":
        return part[:4] + "!" + part[4:]
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"  # pragma: allowlist secret
    assert len(part) % 4 in (2, 3)  # its last character carries bits that aren't the data's
    return part[:-1] + alphabet[alphabet.index(part[-1]) ^ 1]


@pytest.mark.parametrize("how", ["padded", "stray-character", "stray-bits"])
def test_another_spelling_of_the_same_bytes_is_refused(how):
    """An assertion has one text, as assertion_text() writes it. Catches a lenient decoder that lets the same
    signature be written many ways, so that two texts of one signature pass as two."""
    import base64

    device = Authenticator(ORIGIN, "ed25519")
    signature = device.sign(TEXT)
    authenticator_data, client_data, raw = signature.removeprefix("webauthn:").split(".")
    respelled = _respelled(authenticator_data, how)
    lenient = base64.urlsafe_b64decode(respelled.replace("!", "") + "=" * (-len(respelled.replace("!", "")) % 4))
    assert lenient == base64.urlsafe_b64decode(authenticator_data + "=" * (-len(authenticator_data) % 4))
    assert verify_assertion(device.public_key(), TEXT, signature)
    assert not verify_assertion(device.public_key(), TEXT, f"webauthn:{respelled}.{client_data}.{raw}")
