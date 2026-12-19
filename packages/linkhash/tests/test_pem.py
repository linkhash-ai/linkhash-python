"""A public key written as PEM reads back as the same key, from a file or from its text; anything else is refused
with a plain ValueError."""

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from linkhash.core import LocalSigner, fingerprint_of, load_public_key, public_key_pem


def test_a_key_written_as_pem_reads_back_from_its_file_and_from_its_text(tmp_path):
    key = LocalSigner.generate().public_key()
    pem = public_key_pem(key)
    assert pem.startswith("-----BEGIN PUBLIC KEY-----\n") and pem.endswith("-----END PUBLIC KEY-----\n")
    (tmp_path / "agent.pub").write_text(pem, encoding="ascii")
    for given in (tmp_path / "agent.pub", str(tmp_path / "agent.pub"), pem, pem.encode()):
        assert fingerprint_of(load_public_key(given)) == fingerprint_of(key)


def test_what_isn_t_an_ed25519_public_key_in_pem_is_refused_saying_what_it_is(tmp_path):
    with pytest.raises(ValueError, match="can't read the public key .*missing.pub"):
        load_public_key(tmp_path / "missing.pub")
    (tmp_path / "junk.pub").write_text("not a key", encoding="ascii")
    with pytest.raises(ValueError, match="junk.pub isn't a PEM public key"):
        load_public_key(tmp_path / "junk.pub")
    p256 = ec.generate_private_key(ec.SECP256R1()).public_key()
    with pytest.raises(ValueError, match="isn't an Ed25519 public key"):
        load_public_key(p256.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    with pytest.raises(ValueError, match="the PEM given isn't a PEM public key"):
        load_public_key("-----BEGIN PUBLIC KEY-----\nnot base64\n-----END PUBLIC KEY-----\n")
