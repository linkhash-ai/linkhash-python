"""A decision token's form: read back as it was written, and anything else turned away."""

import json

import pytest

from linkhash.core.canonical import canonicalize
from linkhash.core.decision_tokens import HEADER, b64, read
from linkhash.core.ids import new_decision_id


def written(claims: dict, signature: bytes = b"s" * 64) -> str:
    return f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}.{b64(signature)}"


DUPLICATED = b'{"kind":"deny","kind":"allow"}'


def test_a_token_reads_back_as_its_header_claims_signing_input_and_signature():
    token = written({"decisionId": "dec_1", "kind": "allow"})
    header, claims, signing_input, signature = read(token)
    assert header == {"alg": "EdDSA", "typ": "JWT"}
    assert claims == {"decisionId": "dec_1", "kind": "allow"}
    assert signing_input == token.rsplit(".", 1)[0].encode("ascii")
    assert signature == b"s" * 64


@pytest.mark.parametrize(
    "token",
    [
        None,
        "two.parts",
        "a.b.c.d",
        "..",
        written({"kind": "allow"}) + "=",  # padded
        written({"kind": "allow"}).replace(".", ".+", 1),  # not base64url
        f"{b64(b'[]')}.{b64(json.dumps({}).encode())}.{b64(b's')}",  # its header isn't an object
        f"{b64(b'not json')}.{b64(b'{}')}.{b64(b's')}",
        f"{b64(b'{}')}.{b64(b'[' * 100_000 + b']' * 100_000)}.{b64(b's')}",  # nested too deeply to read
        f"{b64(b'{}')}.{b64(DUPLICATED)}.{b64(b's')}",  # a key written twice: readers disagree on which one counts
    ],
)
def test_what_is_not_a_token_is_refused(token):
    with pytest.raises(ValueError):
        read(token)


def test_decision_ids_are_uuid_v7_under_their_prefix():
    one = new_decision_id()
    assert one.startswith("dec_") and len(one) == 4 + 32
    assert one[4 + 12] == "7" and one[4 + 16] in "89ab"
    assert new_decision_id() != one


def test_a_part_is_unpadded_base64url_and_nothing_else():
    """What a token's part may hold, as the format says: unpadded base64url. Catches a check that takes padding, a
    space, a line break or a character outside the alphabet."""
    import pytest

    from linkhash.core.decision_tokens import b64, unb64

    assert unb64(b64(b"\x00\xff payload")) == b"\x00\xff payload"
    for bad in ("", "abc=", "ab c", "abc\n", "\nabc", "ab+c", "ab/c", "é", None):
        with pytest.raises(ValueError):
            unb64(bad)  # pyright: ignore[reportArgumentType]  (None among them: what isn't text is refused too)
