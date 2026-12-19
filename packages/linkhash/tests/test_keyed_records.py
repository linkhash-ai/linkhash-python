"""record_signer(): a record signer whose key a KeyedSigner holds, by name."""

from linkhash.core import LocalSigner, SignerKind, record_signer, seal, verify_signature

SEED = bytes(range(32))


def test_a_held_key_seals_records_that_verify_as_its_own_and_is_told_what_for():
    """Catches a signer that signs with another key than the one it names, or doesn't tell its holder what for."""

    class Holder:
        """A LocalSigner that records what each signature was for: a holder's policy reads it."""

        def __init__(self) -> None:
            self.inner, self.uses = LocalSigner.keys_only(keys={"records": SEED}), []

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def sign_with(self, ref, algorithm, message, context):
            self.uses.append(context["use"])
            return self.inner.sign_with(ref, algorithm, message, context)

    holder = Holder()
    signer = record_signer(holder, "records", use="receipt")  # pyright: ignore[reportArgumentType]
    assert signer.public_key().public_bytes_raw() == LocalSigner(SEED).public_key().public_bytes_raw()
    assert signer.kind == SignerKind.LOCAL and signer.fingerprint == LocalSigner(SEED).fingerprint
    record = seal({"recordId": "r1"}, None, signer)
    message = record["receiptHash"].encode()
    assert verify_signature(LocalSigner(SEED).public_key(), message, record["signature"]) and holder.uses == ["receipt"]
