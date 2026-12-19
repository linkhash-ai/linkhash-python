"""LocalSigner as a signer of the interface every key is held behind (linkhash.core.signers):
its seed is the key "receipt", keys= holds others by name, secrets= API keys; and it stays the receipt signer it was."""

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from eth_keys.datatypes import Signature

from linkhash.core.signers import ED25519, SECP256K1, KeyedSigner, SignerRefused
from linkhash.core.signing import LocalSigner, RecordSigner

SEED, WALLET = bytes(range(32)), bytes([7] * 32)
HALF_ORDER = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0  # secp256k1's order, halved


def held() -> LocalSigner:
    return LocalSigner(SEED, keys={"wallet": WALLET, "solana": bytes([9] * 32)}, secrets={"stripe": "sk_test_x"})


def test_it_is_still_the_receipt_signer_it_was():
    signer = held()
    assert isinstance(signer, RecordSigner)
    signer.public_key().verify(signer.sign(b"a receipt"), b"a receipt")
    assert signer.sign(message=b"a receipt") == signer.sign(b"a receipt")
    assert signer.public_key().public_bytes_raw() == LocalSigner(SEED).public_key().public_bytes_raw()


def test_its_keys_sign_by_name_on_either_curve():
    signer: KeyedSigner = held()
    receipt = signer.sign_with("receipt", ED25519, b"m", {})
    assert receipt == LocalSigner(SEED).sign(b"m")  # the receipt key, by its name
    other = signer.sign_with("solana", ED25519, b"m", {"use": "x402"})
    Ed25519PublicKey.from_public_bytes(signer.public_key_of("solana", ED25519)).verify(other, b"m")

    digest = bytes(range(32, 64))
    made = signer.sign_with("wallet", SECP256K1, digest, {})
    assert len(made) == 65 and made[64] in (27, 28)
    recovered = Signature(vrs=(made[64] - 27, int.from_bytes(made[:32], "big"), int.from_bytes(made[32:64], "big")))
    assert recovered.recover_public_key_from_msg_hash(digest).to_bytes() == signer.public_key_of("wallet", SECP256K1)
    assert int.from_bytes(made[32:64], "big") <= HALF_ORDER  # s in the lower half
    assert signer.secret("stripe") == "sk_test_x" and signer.backend_of("wallet") == "local"


def test_what_it_doesn_t_hold_is_refused():
    signer = held()
    with pytest.raises(SignerRefused, match="no key 'elsewhere'"):
        signer.sign_with("elsewhere", ED25519, b"m", {})
    with pytest.raises(SignerRefused, match="curve 'p256'"):
        signer.sign_with("wallet", "p256", b"m", {})
    with pytest.raises(SignerRefused, match="no secret 'lithic'"):
        signer.secret("lithic")
    with pytest.raises(ValueError, match="a secp256k1 signature is over a 32-byte digest"):
        signer.sign_with("wallet", SECP256K1, b"short", {})
    with pytest.raises(ValueError, match="32 private bytes"):
        LocalSigner(SEED, keys={"short": b"x"})


def test_one_made_with_keys_only_holds_no_receipt_key():
    signer = LocalSigner.keys_only(keys={"wallet": WALLET})
    assert len(signer.sign_with("wallet", SECP256K1, bytes(32), {})) == 65
    with pytest.raises(SignerRefused, match="no record key"):
        signer.sign(b"a receipt")
