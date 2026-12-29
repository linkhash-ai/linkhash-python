"""The settings of policy(url=...): what the engine knows this agent's instance by, read from the call and from the
config's policy section (only when its url is this engine's).

    policy(url=…, instance_key="keys/instance.json", instrument="research-wallet", enrollment_token=…)
    policy(url=…, instance_key=my_kms_store, …)     # a store of the instance's keys (an InstanceKeys), in code only
    "policy": {"url": …, "enrollment_token": {"env": "PROVO_ENROLLMENT_TOKEN"}, "instance_key": "keys/instance.json",
               "instrument": "research-wallet"}

A setting given to policy() wins over the config's. The token is read only if the instance has to enroll: the config's
is read then, from where it says it is (a key reference, as linkhash.provo.read_key reads it).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from linkhash.core.errors import IntegrationError
from linkhash.core.services import InstanceKeys

from ...spec.names import Rail
from ..config._keys import read_key

if TYPE_CHECKING:
    from .._policy import DecisionRequest

WALLET = {"address", "network"}
RAILS = tuple(str(r) for r in Rail)
SECTION = '"policy": {"url": ..., "enrollment_token": ..., "instance_key": ..., "instrument": ...}'

type Instrument = str | dict | Callable[[DecisionRequest], str | dict]


@dataclass(frozen=True)
class Settings:
    """What the engine knows this instance by: its key file or store, what pays, and how to read its enrollment
    token."""

    instance_key: Path | InstanceKeys
    instrument: Instrument
    enrollment_token: str | Callable[[], str] | None


def settings_of(
    url: str, settings: Mapping[str, Any], config: Mapping[str, Any] | None, config_dir: Path | None
) -> Settings:
    """Read the settings from policy()'s keywords, then the config's policy section.

    Args:
        url: The engine's address.
        settings: What policy() was given; None for a setting not given.
        config: The config's policy section without its url, when its url is this engine's; else None.
        config_dir: The folder a relative path in the section is read from.

    Raises:
        ValueError: A setting it can't read, or no instance_key or instrument anywhere.
    """
    given = {k: v for k, v in settings.items() if v is not None}  # None: not given
    section, base = dict(config or {}), config_dir or Path.cwd()
    key = _key_path(given["instance_key"]) if "instance_key" in given else _section_key(section, base)
    pays = _pays(given["instrument"]) if "instrument" in given else None
    if pays is None and "instrument" in section:
        pays = _instruments(section["instrument"], "policy.instrument")
    token = _token(given["enrollment_token"]) if "enrollment_token" in given else _section_token(section, base)
    missing = [name for name, value in (("instance_key", key), ("instrument", pays)) if value is None]
    if missing:
        unused = "" if config is not None else " No config's policy section is for this engine."
        raise ValueError(
            f"policy(url={url!r}) needs {' and '.join(missing)}: instance_key is the file this instance "
            "makes and keeps its key in (or a store of its keys), and instrument is what pays, as the engine names "
            f"it. Give them to policy(), or write them in the config: {SECTION}.{unused}"
        )
    assert key is not None and pays is not None
    return Settings(instance_key=key, instrument=_chosen(pays), enrollment_token=token)


def _key_path(value: object) -> Path | InstanceKeys:
    """instance_key= as given in code: a file's path, or a store of the instance's keys (a KMS's, say)."""
    if is_key_store(value):
        return value  # pyright: ignore[reportReturnType]
    if not isinstance(value, (str, os.PathLike)) or not str(value):
        raise ValueError(
            'instance_key: the file this instance keeps its key in ("keys/instance.json"), or a store of its keys '
            "(a linkhash.core.services.InstanceKeys, such as a KMS's)"
        )
    return Path(value).expanduser()


def is_key_store(value: object) -> bool:
    """Whether `value` is a store of an instance's keys: what linkhash.core.services.InstanceKeys asks of one."""
    methods = ("key", "next_key", "has_next", "promote")
    return isinstance(getattr(value, "name", None), str) and all(callable(getattr(value, m, None)) for m in methods)


def _section_key(section: Mapping[str, Any], base: Path) -> Path | None:
    """policy.instance_key: a path (relative: from the config file's folder), or {"env": NAME} naming one."""
    value = section.get("instance_key")
    if value is None:
        return None
    if isinstance(value, dict) and set(value) == {"env"}:
        named = (os.environ.get(str(value["env"])) or "").strip()
        if not named:
            raise ValueError(
                f"policy.instance_key: the environment variable {value['env']} isn't set (it names the file)"
            )
        return Path(named).expanduser()
    if isinstance(value, str) and value:
        path = Path(value).expanduser()
        return path if path.is_absolute() else base / path
    raise ValueError(
        'policy.instance_key: the file this instance keeps its key in ("keys/instance.json"), or {"env": ...} for an '
        "environment variable that names it"
    )


def _token(value: object) -> str | Callable[[], str]:
    if callable(value):
        return value  # pyright: ignore[reportReturnType]
    if isinstance(value, str) and value.strip():
        return value
    raise ValueError("enrollment_token: the token an operator issued for this agent, or a function that returns it")


def _section_token(section: Mapping[str, Any], base: Path) -> Callable[[], str] | None:
    """The config's token, as a function: read only if the instance has to enroll."""
    ref = section.get("enrollment_token")
    if ref is None:
        return None
    if not isinstance(ref, (str, dict)) or (isinstance(ref, dict) and "signer" in ref):
        raise ValueError(
            'policy.enrollment_token: where the token is: a file, {"file": ...}, {"env": ...} or {"file": {"env": ...}}'
        )
    return lambda: str(read_key(ref, base=base, where="policy.enrollment_token"))


def _instrument(value: object, where: str) -> str | dict:
    """What pays, as the policy engine names it: an instrument's id, or a wallet by its address and network."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    if (
        isinstance(value, dict)
        and set(value) == WALLET
        and all(isinstance(v, str) and v.strip() for v in value.values())
    ):
        return {k: v.strip() for k, v in value.items()}
    raise ValueError(
        f'{where}: {_got(value)}: an instrument\'s id at the policy engine ("research-wallet"), or a wallet as '
        '{"address": ..., "network": ...}'
    )


def _got(value: object) -> str:
    """What a setting was given, for its error: its type, and the value only when it is a number or a short word."""
    if isinstance(value, (bool, int, float)) or (isinstance(value, str) and len(value) <= 16 and value.isprintable()):
        return f"got {value!r}"
    return f"got a {type(value).__name__}"


def _instruments(value: object, where: str) -> str | dict:
    """One instrument for every payment, or one for each rail ({"x402": ..., "card": ...})."""
    if not isinstance(value, dict) or set(value) & WALLET:
        return _instrument(value, where)
    unknown = sorted(str(k) for k in set(value) - set(RAILS))
    if unknown or not value:
        named = f"unknown {', '.join(unknown)}" if unknown else "got none"
        raise ValueError(f"{where}: {named}: an instrument, or one for each rail it pays on ({', '.join(RAILS)})")
    return {str(rail): _instrument(v, f"{where}.{rail}") for rail, v in value.items()}


def _pays(value: object) -> Instrument:
    """instrument= as given in code: a function of the request, or what the config's instrument takes."""
    return value if callable(value) else _instruments(value, "instrument")  # pyright: ignore[reportReturnType]


def _chosen(pays: Instrument) -> Instrument:
    """The instrument, or a function of the request that picks one by rail (IntegrationError for a rail with none)."""
    if callable(pays) or isinstance(pays, str) or set(pays) == WALLET:
        return pays
    by_rail_table = dict(pays)

    def by_rail(request: DecisionRequest) -> str | dict:
        rail = str(request.rail)
        if rail not in by_rail_table:
            raise IntegrationError(
                f"no instrument is named for {rail} payments: policy.instrument names one for "
                f"{', '.join(sorted(by_rail_table))}"
            )
        return by_rail_table[rail]

    return by_rail
