import re

import pytest

from linkhash.core import canonicalize, sha256_hex_prefixed


def test_key_sort_and_no_whitespace():
    assert canonicalize({"b": 1, "a": 2}) == b'{"a":2,"b":1}'


def test_nested_sorted():
    assert canonicalize({"z": {"y": 1, "x": 2}, "a": [{"b": 1, "a": 0}]}) == (
        b'{"a":[{"a":0,"b":1}],"z":{"x":2,"y":1}}'
    )


def test_utf16_sort_order():
    # U+1D400 (UTF-16 surrogate pair, lead unit D800) sorts before U+E000
    b1 = canonicalize({"\U0001d400": 1, "\ue000": 2})
    assert b1.index("\U0001d400".encode("utf-8")) < b1.index("\ue000".encode("utf-8"))


def test_unicode_unescaped():
    assert canonicalize({"k": "café"}) == '{"k":"café"}'.encode()


def test_float_rejected():
    with pytest.raises(TypeError):
        canonicalize({"a": 1.5})


def test_non_json_rejected():
    with pytest.raises(TypeError):
        canonicalize({"a": object()})


def test_sha256_prefixed():
    assert sha256_hex_prefixed(b"") == ("sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")


def test_integers_within_i_json_s_range_and_none_beyond():
    """Catches an integer canonicalized past ±(2^53-1), where a Python int and an RFC 8785 number can differ: one
    record, two hashes."""
    limit = 2**53 - 1
    assert canonicalize({"n": [limit, -limit, 0]}) == b'{"n":[9007199254740991,-9007199254740991,0]}'
    for beyond in (limit + 1, -limit - 1, 10**30):
        with pytest.raises(ValueError, match="outside the I-JSON range"):
            canonicalize({"n": beyond})


def test_booleans_and_null_are_written_as_json_s():
    assert canonicalize({"t": True, "f": False, "n": None}) == b'{"f":false,"n":null,"t":true}'


@pytest.mark.parametrize("key", [1, None, ("a",), b"a"])
def test_a_key_that_isn_t_a_string_is_refused(key):
    """Catches a key json.dumps would have turned into a string, so two records would share one form."""
    with pytest.raises(TypeError, match="non-string key"):
        canonicalize({"outer": {key: 1}})


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("lone \ud800", "U+D800"),
        ("\udfff", "U+DFFF"),
        ("﷐", "U+FDD0"),
        ("x﷯", "U+FDEF"),
        ("￾", "U+FFFE"),
        ("\U0001ffff", "U+1FFFF"),
        ("\U0010ffff", "U+10FFFF"),
    ],
)
def test_a_surrogate_or_noncharacter_is_refused_in_a_value_or_a_key(text, named):
    """RFC 7493 §2.1: I-JSON strings carry no surrogates and no noncharacters. Catches one reaching a hash."""
    with pytest.raises(ValueError, match=re.escape(f"{named} is not allowed")):
        canonicalize({"v": [text]})
    with pytest.raises(ValueError, match=re.escape(f"{named} is not allowed")):
        canonicalize({text: 1})


def test_the_code_points_beside_the_forbidden_ones_are_allowed():
    allowed = "﷏ﷰ�\U0001fffd\U00100000"
    assert canonicalize({"v": allowed}) == ('{"v":"' + allowed + '"}').encode()


def test_a_tuple_is_an_array():
    assert canonicalize({"a": (1, "b", [2])}) == b'{"a":[1,"b",[2]]}'
