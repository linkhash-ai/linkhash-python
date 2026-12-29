"""Finding and reading the config, and checking each value's shape as it's read."""

from __future__ import annotations

import json
import logging
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from ._fields import _AMOUNT, DEFAULTS, ENV, YOURS

if TYPE_CHECKING:
    pass

log = logging.getLogger("linkhash.provo")


def _find() -> Path:
    """The config file, when setup() is given none: the one $PROVO_CONFIG names; else ./provo.json; else
    ~/.provo/config.json. Which one is logged at INFO, since nothing in the call names it."""
    named = os.environ.get(ENV, "").strip()
    if named:
        path = Path(named).expanduser()  # one that isn't there says so, when it's read
        log.info("config: %s, as $%s names it", path.absolute(), ENV)
        return path
    for place in DEFAULTS:
        path = Path(place).expanduser()
        if path.is_file():
            log.info("config: %s, found as %s", path.absolute(), place)
            return path
    raise ValueError(
        f"no config: pass one to setup(), set {ENV} to its path, or write ./provo.json or ~/.provo/config.json"
    )


def _read(config: str | os.PathLike[str] | dict) -> tuple[dict, Path]:
    if isinstance(config, dict):
        return config, Path.cwd()
    if not isinstance(config, (str, os.PathLike)):
        raise TypeError("config: a JSON file's path, or the same as a dict")
    path = Path(config).expanduser()
    if path.suffix == ".toml":
        raise ValueError(f"config: {path}: a JSON file (provo.json), not TOML")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise ValueError(f"config: can't read {path}") from None
    except ValueError as e:  # where it broke, never what it holds
        raise ValueError(f"config: {path} isn't JSON ({e})") from None
    if not isinstance(raw, dict):
        raise ValueError(f"config: {path}: an object, with agent and the rails it sets up")
    return raw, path.resolve().parent


def _only_keys(table: dict, allowed: set, where: str, *, yours: bool = False) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        also = f", and sections of your own named {YOURS}..." if yours else ""
        raise ValueError(f"{where}: unknown {', '.join(unknown)} (it takes {', '.join(sorted(allowed))}{also})")


def _table(value: object, where: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{where}: an object")
    return value


def _list(value: object, where: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
        raise ValueError(f"{where}: a list of objects")
    return value


def _path(value: object, base: Path, where: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{where}: a file's path")
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path


def _decimal(value: object, where: str) -> Decimal:
    if not isinstance(value, str):  # never a JSON number: a float can't hold every amount
        raise ValueError(f'{where}: {_got(value)}: an amount, as a string ("5")')
    if not _AMOUNT.fullmatch(value):  # the schema's own pattern: digits, more than 0
        raise ValueError(f'{where}: {_got(value)}: an amount more than 0, as a string of digits ("5", "0.25")')
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError(f'{where}: not a number: an amount, as a string ("5")') from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError(f"{where}: {value}: more than 0")
    return amount


def _whole(value: object, where: str, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{where}: {_got(value)}: {what}, a whole number more than 0")
    return value


def _got(value: object) -> str:
    """What a field was given, for its error: "missing", or its type and, for a plain number or a short word, the
    value. Never a string of key length: a config holds none, but a mistake might put one in a field."""
    if value is None:
        return "missing"
    if isinstance(value, (bool, int, float)):
        return f"got {value!r}"
    if isinstance(value, str) and len(value) <= 16 and value.isprintable():
        return f"got {value!r}"
    return f"got a {type(value).__name__}"


def _url(value: object, where: str, what: str) -> str:
    if not isinstance(value, str) or not value.startswith(("https://", "http://")):
        raise ValueError(f"{where}: {_got(value)}: {what}, as a full URL (https://...)")
    return value


def _is_env(ref: object) -> bool:
    return isinstance(ref, dict) and set(ref) == {"env"} and isinstance(ref["env"], str) and bool(ref["env"])


def _is_reference(ref: object) -> bool:
    """Whether ref has the shape of a key reference (_secret reads it): a file, a file's field, or a variable."""
    if isinstance(ref, str):
        return bool(ref)
    if _is_env(ref):
        return True
    if not isinstance(ref, dict) or "file" not in ref or not set(ref) <= {"file", "field"}:
        return False
    file, field = ref["file"], ref.get("field")
    return ((isinstance(file, str) and bool(file)) or _is_env(file)) and (
        field is None or (isinstance(field, str) and bool(field))
    )


def _timeout(t: dict, where: str) -> float | None:
    value = t.get("timeout_seconds")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{where}.timeout_seconds: seconds per call, more than 0")
    return float(value)


def _base_url(t: dict, where: str) -> str | None:
    """base_url: the API's URL in place of the provider's own (a stand-in's, say), http(s)."""
    url = t.get("base_url")
    if url is None:
        return None
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise ValueError(f"{where}.base_url: the API's http(s) URL, in place of the provider's own")
    return url


def _seconds(t: dict, where: str) -> int:
    """expires_in_seconds: a token's lifetime (900 unless you say)."""
    return _whole(t.get("expires_in_seconds", 900), f"{where}.expires_in_seconds", "the token's lifetime in seconds")
