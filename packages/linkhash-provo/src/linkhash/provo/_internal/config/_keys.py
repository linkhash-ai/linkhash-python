"""Read a key from where the config says it is (never from the config itself), and warn when one is shared, live
or sent in plain text."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._key_ring import Held
from ._fields import _HELD_FIELDS, _JSON_FORMS, _KEY_FORMS, CHECKOUTS
from ._reading import _path

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    from linkhash.core.signing import LocalSigner

    from ..setting_up._clients import X402Signer


log = logging.getLogger("linkhash.provo")


# Where a key is: a file's path, or {"file": ...}, {"file": ..., "field": ...}, {"env": ...}, {"file": {"env": ...}}
type KeyRef = str | dict


def read_key(ref: KeyRef, *, base: str | os.PathLike[str] | None = None, where: str = "the key") -> Any:
    """Read a key, or any secret, from where a reference says it is, as `provo.setup()` reads the config's own keys.

    Use it for a config section of your own (`x-...`), or a tool that reads your config.

    Args:
        ref: Where the key is: a file that holds it (`"keys/my.key"` or `{"file": ...}`), a field of a JSON file
            (`{"file": ..., "field": "a.b"}`), an environment variable (`{"env": ...}`), or a file an environment
            variable names (`{"file": {"env": ...}}`).
        base: The folder a relative path is read from, usually your config file's folder. The current folder by
            default.
        where: The field's name, for error messages.

    Returns:
        The key: text, or the JSON value of a field.

    Raises:
        ValueError: The key can't be read or is empty. The message names where it looked, never what it found.
    """
    return _secret(ref, where, Path(base).expanduser() if base is not None else Path.cwd())


def _secret(ref: object, where: str, base: Path, *, held: bool = False) -> Any:
    """Read a key from where the config says it is (see `read_key()`).

    With `held`, also accept `{"signer": "<ref>"}`: a key held by the signer given to `setup(keyed_signer=...)`
    under that name, returned as `Held` for `setup()` to resolve. Only the fields in `_HELD_FIELDS` take one. An
    error names where it looked, never what it found."""
    if isinstance(ref, dict) and set(ref) == {"signer"}:
        if not held:
            raise ValueError(f'{where}: {{"signer": …}} is for {_HELD_FIELDS}; this one is {_KEY_FORMS}')
        if not isinstance(ref["signer"], str) or not ref["signer"]:
            raise ValueError(
                f'{where}: {{"signer": "<ref>"}}: the name the signer given as setup(keyed_signer=…) holds it by'
            )
        return Held(ref["signer"])
    if isinstance(ref, dict) and set(ref) == {"env"}:
        value = (os.environ.get(str(ref["env"])) or "").strip()
        if not value:
            raise ValueError(f"{where}: the environment variable {ref['env']} isn't set")
    elif isinstance(ref, str) or (isinstance(ref, dict) and "file" in ref and set(ref) <= {"file", "field"}):
        file, field = (ref, None) if isinstance(ref, str) else (ref["file"], ref.get("field"))
        path = _key_file(file, base, where)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            raise ValueError(f"{where}: can't read {path}") from None
        _warn_if_shared(path, where)
        if field is None:
            value = text.strip()
        else:
            try:
                value = json.loads(text)
            except ValueError:
                raise ValueError(f"{where}: {path} isn't JSON") from None
            for part in str(field).split("."):
                if not isinstance(value, dict) or part not in value:
                    raise ValueError(f"{where}: {path} has no {field}")
                value = value[part]
            value = value.strip() if isinstance(value, str) else value
    else:
        also = ', or {"signer": "<ref>"} for one the signer given as setup(keyed_signer=…) holds' if held else ""
        raise ValueError(f"{where}: {_KEY_FORMS}{also}")
    if value in ("", None, [], {}):
        raise ValueError(f"{where}: it's empty")
    return value


def _warn_if_shared(path: Path, where: str) -> None:
    """Warn, as ssh does, about a key file others on the machine can read or change. Not refused: a container's
    mounted secret may be so. The fix is chmod 600."""
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        return
    if os.name == "posix" and mode & 0o077:
        log.warning("%s: %s can be read or changed by others (mode %s): chmod 600 it", where, path, oct(mode))


def _key_file(file: object, base: Path, where: str) -> Path:
    """A key file: its path as the config writes it (relative: from the config file's folder), or {"env": ...}, the
    environment variable that holds its path, read as the shell gives it (relative: from the current folder)."""
    if isinstance(file, dict) and set(file) == {"env"}:
        named = (os.environ.get(str(file["env"])) or "").strip()
        if not named:
            raise ValueError(f"{where}: the environment variable {file['env']} isn't set (it names the file)")
        return Path(named).expanduser()
    if not isinstance(file, str):
        raise ValueError(f"{where}: {_KEY_FORMS}")
    return _path(file, base, where)


def _json(ref: object, where: str, base: Path, kinds: tuple = (dict,)) -> Any:
    """Read a JSON value that may hold a secret (a card's details) from where the config says it is.

    The file, field or variable holds JSON. An error never repeats what it found."""
    if not isinstance(ref, (str, dict)):
        raise ValueError(f"{where}: {_JSON_FORMS}")
    value = _secret(ref, where, base)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError(f"{where}: it isn't JSON ({_JSON_FORMS})") from None
    if not isinstance(value, kinds):
        raise ValueError(f"{where}: {'a JSON object' if kinds == (dict,) else 'a JSON list or object'}")
    return value


def _receipt_signer(agent: dict, base: Path) -> Held | LocalSigner:
    from linkhash.core.signing import LocalSigner

    if "receipt_signing_key" not in agent:
        raise ValueError("agent.receipt_signing_key: Provo's own key (32 bytes, hex), or pass signer=")
    seed = _secret(agent["receipt_signing_key"], "agent.receipt_signing_key", base, held=True)
    if isinstance(seed, Held):  # held by the signer given as setup(keyed_signer=…)
        return seed
    try:
        return LocalSigner(bytes.fromhex(str(seed).removeprefix("0x")))
    except ValueError:
        raise ValueError("agent.receipt_signing_key: 32 bytes, in hex (64 characters)") from None


def _say_if_live(key: str, where: str) -> None:
    """Log a warning, once, when a Stripe key is a live one: it moves real money.

    So a test setup that picked up a live key by mistake shows it. The key itself is never logged."""
    if key.startswith(("sk_live_", "rk_live_")):
        log.warning("%s is a live Stripe key: these rails move real money", where)


def _signers(given: dict[str, X402Signer] | None) -> dict[str, X402Signer]:
    """x402_signers, checked: {a network's CAIP-2 id: its signer}."""
    if given is None:
        return {}
    if not isinstance(given, dict) or not all(isinstance(k, str) and v is not None for k, v in given.items()):
        raise TypeError("x402_signers: {network: the x402 SDK's signer for it}, e.g. {'eip155:84532': signer}")
    return dict(given)


def _api_key(t: dict, where: str, base: Path, name: str = "api_key") -> str | None:
    """The key at t[name] (an API key, or Stripe's secret key), as text; None when there's none."""
    if name not in t:
        return None
    key = _secret(t[name], f"{where}.{name}", base)
    if not isinstance(key, str):
        raise ValueError(f"{where}.{name}: a key, as text")
    return key


def _auth(
    auth: dict[str, httpx.Auth | Callable[[httpx.Request], httpx.Request]] | None, checkouts: dict
) -> dict[str, httpx.Auth | Callable[[httpx.Request], httpx.Request]]:
    if auth is None:
        return {}
    if not isinstance(auth, dict) or not set(auth) <= set(CHECKOUTS):
        raise TypeError("auth: {rail: httpx.Auth} for the checkout rails' clients (ucp, acp)")
    import httpx

    for rail, a in auth.items():
        if rail not in checkouts:
            raise ValueError(f"auth: {rail}: the config sets up no {rail}")
        if not isinstance(a, httpx.Auth) and not callable(a):
            raise TypeError(f"auth: {rail}: an httpx.Auth, or a function that takes the request and returns it")
    return dict(auth)
