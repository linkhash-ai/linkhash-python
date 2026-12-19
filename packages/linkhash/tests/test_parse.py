"""Strict JSON: what is verified can be read only one way."""

import pytest

from linkhash.core import DuplicateKeyError, parse_record, parse_strict


def test_a_record_parses_from_text_or_bytes():
    assert parse_record('{"a": 1}') == parse_record(b'{"a": 1}') == {"a": 1}


def test_a_duplicate_key_is_refused():
    """Catches bytes that two parsers would read as two different records."""
    with pytest.raises(DuplicateKeyError, match="duplicate key 'a'"):
        parse_strict('{"a": 1, "a": 2}')


def test_invalid_utf8_is_a_value_error():
    with pytest.raises(ValueError, match="invalid UTF-8 at byte 7"):
        parse_strict(b'{"a": "\xff"}')


def test_nesting_too_deep_is_a_value_error():
    """Catches hostile input raising anything but ValueError."""
    with pytest.raises(ValueError, match="nested too deeply"):
        parse_strict("[" * 100_000 + "]" * 100_000)


def test_the_nesting_limit_is_the_library_s_own_and_exact():
    """Catches the limit left to the Python that runs it: 3.14 on Linux parses 100,000 levels, 3.13 refuses 10,000."""
    from linkhash.core.parse import MAX_DEPTH

    deepest = "[" * MAX_DEPTH + "]" * MAX_DEPTH
    assert parse_strict(deepest) is not None
    assert parse_strict('{"a":' * MAX_DEPTH + "1" + "}" * MAX_DEPTH) is not None
    for one_more in ("[" + deepest + "]", '{"a":' + deepest + "}", "[" * (MAX_DEPTH + 1)):
        with pytest.raises(ValueError, match="nested too deeply"):
            parse_strict(one_more)
    with pytest.raises(ValueError, match="nested too deeply"):
        parse_strict(("[" + deepest + "]").encode())


def test_brackets_inside_strings_are_not_nesting():
    """Catches a record refused for the brackets in its text."""
    from linkhash.core.parse import MAX_DEPTH

    many = "[{" * (MAX_DEPTH * 4)
    assert parse_strict('{"note": "' + many + '"}') == {"note": many}
    assert parse_strict('["a\\"' + many + '", [[1]]]') == ['a"' + many, [[1]]]  # an escaped quote doesn't end it
    wide = "[" + ",".join(["[1]"] * (MAX_DEPTH * 4)) + "]"  # many brackets, two deep
    parsed = parse_strict(wide)
    assert isinstance(parsed, list) and len(parsed) == MAX_DEPTH * 4


def test_a_record_is_an_object():
    with pytest.raises(ValueError, match="not a JSON object"):
        parse_record("[1, 2]")


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_nan_and_infinity_are_refused(constant):
    """JSON has no such numbers; Python's parser reads them as floats. Catches a record carrying one being read."""
    with pytest.raises(ValueError, match=f"{constant} isn't a JSON number"):
        parse_strict('{"amount": ' + constant + "}")
    with pytest.raises(ValueError, match="isn't a JSON number"):
        parse_record(("[" + constant + "]").encode())
