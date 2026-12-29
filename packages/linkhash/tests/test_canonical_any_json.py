"""canonicalize(obj, allow_floats=True): RFC 8785 for any JSON a counterparty sends, numbers included, and i_json(): a
counterparty's text made fit for a record. The number vectors are RFC 8785's own (Appendix B), each an IEEE 754 double
given by its bits."""

import decimal
import json
import struct

import pytest

from linkhash.core import canonicalize
from linkhash.core.canonical import i_json


def jcs(obj: object) -> bytes:
    """Any JSON value, floats included, as RFC 8785 writes it."""
    return canonicalize(obj, allow_floats=True)


def _double(bits: int) -> float:
    return struct.unpack(">d", bits.to_bytes(8, "big"))[0]


@pytest.mark.parametrize(
    ("bits", "written"),
    [
        (0x0000000000000000, "0"),
        (0x8000000000000000, "0"),  # minus zero
        (0x0000000000000001, "5e-324"),
        (0x8000000000000001, "-5e-324"),
        (0x7FEFFFFFFFFFFFFF, "1.7976931348623157e+308"),
        (0xFFEFFFFFFFFFFFFF, "-1.7976931348623157e+308"),
        (0x4340000000000000, "9007199254740992"),
        (0xC340000000000000, "-9007199254740992"),
        (0x4430000000000000, "295147905179352830000"),
        (0x44B52D02C7E14AF5, "9.999999999999997e+22"),
        (0x44B52D02C7E14AF6, "1e+23"),
        (0x44B52D02C7E14AF7, "1.0000000000000001e+23"),
        (0x444B1AE4D6E2EF4E, "999999999999999700000"),
        (0x444B1AE4D6E2EF4F, "999999999999999900000"),
        (0x444B1AE4D6E2EF50, "1e+21"),
        (0x3EB0C6F7A0B5ED8C, "9.999999999999997e-7"),
        (0x3EB0C6F7A0B5ED8D, "0.000001"),
        (0x41B3DE4355555553, "333333333.3333332"),
        (0x41B3DE4355555554, "333333333.33333325"),
        (0x41B3DE4355555555, "333333333.3333333"),
        (0x41B3DE4355555556, "333333333.3333334"),
        (0x41B3DE4355555557, "333333333.33333343"),
        (0xBECBF647612F3696, "-0.0000033333333333333333"),
        (0x43143FF3C1CB0959, "1424953923781206.2"),
    ],
)
def test_a_number_is_written_as_rfc_8785_s_vectors_say(bits, written):
    """Catches a number written as Python writes it (1e+23 as 1e23, 0.000001 as 1e-06) instead of as ECMAScript
    does, which would hash a counterparty's signed terms differently from the counterparty."""
    assert jcs(_double(bits)) == written.encode()


@pytest.mark.parametrize("bits", [0x7FFFFFFFFFFFFFFF, 0x7FF0000000000000, 0xFFF0000000000000])
def test_nan_and_infinity_are_not_json(bits):
    with pytest.raises(ValueError, match="NaN and Infinity"):
        jcs(_double(bits))


def test_rfc_8785_s_example_is_written_as_the_rfc_writes_it():
    """RFC 8785 §3.2.4's example, parsed as a counterparty's JSON would be: keys sorted, numbers and strings written as
    the RFC says."""
    sent = (
        '{"numbers": [333333333.33333329, 1E30, 4.50, 2e-3, 0.000000000000000000000000001],'
        ' "string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/",'
        ' "literals": [null, true, false]}'
    )
    assert (
        jcs(json.loads(sent))
        == (
            '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
            '"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}'
        ).encode()
    )


def test_integers_are_written_whole_up_to_2_53_and_as_the_nearest_double_beyond():
    """Catches a large integer written with digits a reader of JSON as doubles (ECMAScript) would not see."""
    assert jcs(2**53) == b"9007199254740992"
    assert jcs(-(2**53)) == b"-9007199254740992"
    assert jcs(2**53 + 1) == b"9007199254740992"
    assert jcs(10**21) == b"1e+21"


def test_keys_sort_by_utf_16_code_units_and_tuples_are_arrays():
    """U+1D400 (a surrogate pair, D835 DC00) sorts before U+E000 by UTF-16 units, after it by code point."""
    assert jcs({"": 1, "\U0001d400": 2, "a": (1, 2.5)}) == '{"a":[1,2.5],"\U0001d400":2,"":1}'.encode()


def test_with_floats_allowed_or_not_a_record_without_any_has_one_form():
    """allow_floats changes what is taken, never how: the same bytes for any record that has no float."""
    record = {"z": [1, -7, "ü", None, True], "a": {"y": False, "x": "text"}, "\U0001d400": 2**53 - 1}
    assert jcs(record) == canonicalize(record)


def test_what_isn_t_json_is_refused_with_floats_allowed_too():
    with pytest.raises(TypeError, match="not JSON: set"):
        jcs({"a": {1, 2}})


def test_i_json_replaces_forbidden_code_points_in_values_and_keys():
    """Catches a counterparty's text that canonicalize() would refuse reaching a record unchanged: each surrogate and
    noncharacter becomes U+FFFD, everything else is left as it was."""
    sent = {"name﷐": ["ok", "lone \ud800", "end \U0010ffff"], "n": 7, 3: "￾", "plain": "café"}
    assert i_json(sent) == {"name�": ["ok", "lone �", "end �"], "n": 7, 3: "�", "plain": "café"}
    cleaned = i_json({"k﷯": "v\U0001fffe"})
    assert canonicalize(cleaned) == '{"k�":"v�"}'.encode()


def test_i_json_leaves_ascii_and_allowed_text_as_it_is():
    allowed = {"text": "ascii", "emoji": "\U0001f600", "private": "", "edge": "﷏ﷰ"}
    assert i_json(allowed) == allowed


@pytest.mark.parametrize("obj", [{1: 2}, {"a": 1, 2: 3}, {"terms": [{None: "x"}]}])
def test_a_key_that_isn_t_text_is_refused(obj):
    with pytest.raises(TypeError, match="non-string key"):
        canonicalize(obj, allow_floats=True)


def test_a_number_is_written_whole_whatever_precision_the_host_set():
    """Catches a float's digits rounded to the host's decimal precision, which would change what is hashed."""
    with decimal.localcontext(prec=4):
        assert canonicalize([1.23456789], allow_floats=True) == b"[1.23456789]"
