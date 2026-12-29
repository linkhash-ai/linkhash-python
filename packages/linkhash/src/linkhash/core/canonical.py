"""Canonical JSON (RFC 8785, the JSON Canonicalization Scheme) and the SHA-256 form records write hashes in."""

import hashlib
import json
import re
from decimal import Decimal, localcontext
from typing import cast

__all__ = [
    "canonicalize",
    "i_json",
    "sha256_hex_prefixed",
]

# RFC 7493 §2.1: I-JSON strings MUST NOT include surrogates or noncharacters
# (U+FDD0..U+FDEF, and the last two code points of every plane).
_FORBIDDEN = re.compile(
    "[\ud800-\udfff\ufdd0-\ufdef"
    + "".join(f"{chr(p * 0x10000 + 0xFFFE)}{chr(p * 0x10000 + 0xFFFF)}" for p in range(17))
    + "]"
)


def _check_str(s: str) -> None:
    if s.isascii():  # every forbidden code point is outside ASCII
        return
    m = _FORBIDDEN.search(s)
    if m:
        raise ValueError(f"U+{ord(m.group()):04X} is not allowed in I-JSON strings (RFC 7493 §2.1)")


def i_json[T](obj: T) -> T:
    """Return `obj` with every surrogate and noncharacter in its strings and keys replaced by U+FFFD.

    I-JSON (RFC 7493, section 2.1) forbids them, so this makes a counterparty's text safe to write into a record.

    Args:
        obj: Any JSON value, such as a dict read from a counterparty's answer.
    """
    return cast(T, _i_json(obj))


def _i_json(obj: object) -> object:
    if isinstance(obj, str):
        return obj if obj.isascii() else _FORBIDDEN.sub("\ufffd", obj)
    if isinstance(obj, dict):
        return {_i_json(k) if isinstance(k, str) else k: _i_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_i_json(v) for v in obj]
    return obj


def _utf16_units(s: str) -> bytes:
    return s.encode("utf-16-be", "surrogatepass")


def _sort_keys(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _sort_keys(obj[k]) for k in sorted(obj, key=_utf16_units)}
    if isinstance(obj, (list, tuple)):
        return [_sort_keys(v) for v in obj]
    return obj


def _check(obj: object) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise TypeError(f"non-string key: {k!r}")
            _check_str(k)
            _check(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _check(v)
    elif isinstance(obj, str):
        _check_str(obj)
    elif isinstance(obj, bool) or obj is None:
        pass
    elif isinstance(obj, int):
        # RFC 8785 requires I-JSON, whose integers are in [-(2^53)+1, 2^53-1]
        # (RFC 7493 §2.2); outside it a Python int and a JCS number can differ.
        if abs(obj) > 2**53 - 1:
            raise ValueError(f"integer {obj} is outside the I-JSON range ±(2^53-1) that RFC 8785 requires")
    elif isinstance(obj, float):
        raise TypeError("floats are not allowed in canonical documents; use decimal strings")
    else:
        raise TypeError(f"non-JSON type: {type(obj).__name__}")


def canonicalize(obj: object, *, allow_floats: bool = False) -> bytes:
    """Return `obj` as RFC 8785 canonical JSON: keys sorted by UTF-16 code units, no whitespace, UTF-8 bytes.

    By default the value must be I-JSON, as a record's own fields are: no floats, no integers beyond 2**53 - 1 in
    size, no surrogates or noncharacters. With `allow_floats=True`, any JSON value is taken and numbers are written as
    ECMAScript writes them. Use that for what a counterparty sent, such as a seller's terms, which may carry floats.

    Args:
        obj: A JSON value: dicts with string keys, lists, tuples, strings, integers, booleans and None.
        allow_floats: Accept floats and large integers, written as ECMAScript writes numbers.

    Returns:
        The canonical form, as UTF-8 bytes.

    Raises:
        TypeError: A float (unless `allow_floats`), a non-string key, or a value JSON can't carry.
        ValueError: An integer out of I-JSON's range, a forbidden code point, NaN or infinity.
    """
    if allow_floats:
        return _any_json(obj)
    _check(obj)
    obj = _sort_keys(obj)
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, sort_keys=False).encode("utf-8")


def sha256_hex_prefixed(data: bytes) -> str:
    """Return the SHA-256 of `data` as records write a hash: "sha256:" and 64 lowercase hex digits.

    Args:
        data: The bytes to hash, usually the output of `canonicalize()`.

    Returns:
        The prefixed hex digest.
    """
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _any_json(obj: object) -> bytes:
    """canonicalize(obj, allow_floats=True): RFC 8785 for any JSON value, numbers included."""
    if isinstance(obj, dict):
        for key in obj:
            if not isinstance(key, str):
                raise TypeError(f"non-string key: {key!r}")
        items = sorted(obj.items(), key=lambda kv: kv[0].encode("utf-16-be"))
        return b"{" + b",".join(_any_json(k) + b":" + _any_json(v) for k, v in items) + b"}"
    if isinstance(obj, (list, tuple)):
        return b"[" + b",".join(_any_json(v) for v in obj) + b"]"
    if obj is True:
        return b"true"
    if obj is False:
        return b"false"
    if obj is None:
        return b"null"
    if isinstance(obj, str):
        return json.dumps(obj, ensure_ascii=False).encode()
    if isinstance(obj, int):  # beyond 2^53, a JSON number is the nearest double, as ECMAScript reads it
        return (str(obj) if abs(obj) <= 2**53 else _es_number(float(obj))).encode()
    if isinstance(obj, float):
        return _es_number(obj).encode()
    raise TypeError(f"not JSON: {type(obj).__name__}")


def _es_number(f: float) -> str:
    """A float as ECMAScript's Number.prototype.toString writes it (RFC 8785 §3.2.2.3)."""
    if f == 0:
        return "0"
    with localcontext(prec=17):  # a double's digits, whatever precision the host set
        _, digits, exp = Decimal(repr(abs(f))).normalize().as_tuple()
    if not isinstance(exp, int):  # NaN ("n") and Infinity ("F")
        raise ValueError("NaN and Infinity aren't JSON")
    ds = "".join(map(str, digits))
    k, n = len(ds), len(ds) + exp
    if k <= n <= 21:
        out = ds + "0" * (n - k)
    elif 0 < n <= 21:
        out = ds[:n] + "." + ds[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + ds
    else:
        e = n - 1
        out = (ds if k == 1 else ds[0] + "." + ds[1:]) + "e" + ("+" if e >= 0 else "-") + str(abs(e))
    return ("-" if f < 0 else "") + out
