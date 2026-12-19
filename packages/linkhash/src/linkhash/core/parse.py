"""Strict JSON for linked records: UTF-8, no duplicate keys, no NaN or Infinity."""

import json
import re

from .errors import LinkHashError

__all__ = [
    "MAX_DEPTH",
    "DuplicateKeyError",
    "dict_at",
    "parse_record",
    "parse_strict",
]

# The deepest nesting of arrays and objects a record may have. No real record comes near it. The library sets its
# own limit because Python's varies: up to 3.13 the parser refused a fixed depth, and from 3.14 it parses as deep as
# the machine's stack allows, so the same input could be refused on one machine and read on another.
MAX_DEPTH = 128
_STRING_OR_BRACKET = re.compile(r'"(?:[^"\\]|\\.)*"|[\[{\]}]', re.DOTALL)


def dict_at(d: dict, key: str) -> dict:
    """Return `d[key]` if it is a dict, else an empty dict. For reading a record that may be malformed.

    Args:
        d: The record, or a part of it, as parsed.
        key: The field to read.
    """
    value = d.get(key)
    return value if isinstance(value, dict) else {}


class DuplicateKeyError(LinkHashError, ValueError):
    """Raised for a JSON object with the same key twice. Parsers disagree on which value counts, so it is refused."""


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object, refusing duplicate keys (an `object_pairs_hook` for `json.loads`)."""
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise DuplicateKeyError(f"duplicate key {k!r}")
        obj[k] = v
    return obj


def _no_constant(name: str) -> object:
    """Refuse NaN, Infinity and -Infinity (a `parse_constant` for `json.loads`): JSON has no such numbers."""
    raise ValueError(f"{name} isn't a JSON number")


def _too_deep(text: str) -> bool:
    """True when the text nests arrays and objects more than MAX_DEPTH deep. Brackets inside strings don't count."""
    if text.count("[") + text.count("{") <= MAX_DEPTH:  # nearly every input: no scan
        return False
    depth = 0
    for m in _STRING_OR_BRACKET.finditer(text):
        token = m.group()
        if token in "[{":  # noqa: S105 (a JSON token, not a password)
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif token in "]}":  # noqa: S105 (a JSON token, not a password)
            depth -= 1
    return False


def parse_strict(text: str | bytes | bytearray) -> object:
    """Parse JSON strictly: UTF-8 only, no duplicate keys, no NaN or Infinity, nesting at most `MAX_DEPTH` deep.

    Hostile input raises ValueError and nothing else, the same on every Python version and every machine.

    Args:
        text: JSON text, or its UTF-8 bytes.

    Returns:
        The parsed value.

    Raises:
        ValueError: Invalid JSON or UTF-8, a duplicate key (`DuplicateKeyError`), NaN or Infinity, or nesting too
            deep.
    """
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(f"invalid UTF-8 at byte {e.start}") from None
    if isinstance(text, str) and _too_deep(text):
        raise ValueError("JSON nested too deeply")
    try:
        return json.loads(text, object_pairs_hook=_strict_object, parse_constant=_no_constant)
    except RecursionError:  # not reached with the limit above; kept so nothing but ValueError ever leaves
        raise ValueError("JSON nested too deeply") from None


def parse_record(text: str | bytes | bytearray) -> dict:
    """Parse one linked record strictly, as `parse_strict()` does.

    Args:
        text: The record's JSON text, or its UTF-8 bytes.

    Returns:
        The record.

    Raises:
        ValueError: The text isn't strict JSON, or isn't a JSON object.
    """
    r = parse_strict(text)
    if not isinstance(r, dict):
        raise ValueError("not a JSON object")
    return r
