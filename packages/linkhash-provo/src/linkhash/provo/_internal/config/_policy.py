"""Read the config's policy section (the engine `policy(url=...)` asks, and what it knows the agent by), the
receipts section, and each rail's cap per payment."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from ._fields import _RECEIPTS, PURPOSE_FORMS
from ._reading import _decimal, _got, _only_keys, _table
from ._records import _PolicyEngine

if TYPE_CHECKING:
    from .._caps import Cap


log = logging.getLogger("linkhash.provo")


def _raw_purpose(value: object) -> bool:
    """Return whether receipts carry each payment's purpose as written, beside its hash (`receipts.purpose: "raw"`).

    Logs a warning when they do, since every receipt then shows the purpose to anyone who reads it."""
    receipts = _table(value, "receipts")
    _only_keys(receipts, _RECEIPTS, "receipts")
    form = receipts.get("purpose", "hash")
    if form not in PURPOSE_FORMS:
        raise ValueError(f'receipts.purpose: {_got(form)}: "hash" (the default) or "raw"')
    if form == "raw":
        log.warning(
            'receipts.purpose is "raw": each receipt carries the payment\'s purpose as written, beside its hash, for '
            'anyone who reads it. Keep personal data out of purposes, or use "hash"'
        )
    return form == "raw"


def _engine_url(value: object, where: str) -> str:
    """Return a policy engine's address, normalized: its host in lowercase, with no trailing slash.

    The address is logged and names the policy on a receipt until the engine names its own, so a user, password,
    query or fragment in it is refused, without repeating it."""
    wanted = f"{where}: the policy engine's address, as a full URL and nothing else (https://policy.example.com)"
    if not isinstance(value, str) or not value.startswith(("https://", "http://")) or any(c.isspace() for c in value):
        raise ValueError(wanted)
    try:
        parts = urlsplit(value)
        host, _ = parts.hostname, parts.port  # a port that isn't a number is refused here
    except ValueError:
        raise ValueError(wanted) from None
    if not host or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError(wanted)
    if "?" in value or "#" in value:  # an empty query or fragment: still not the address alone
        raise ValueError(wanted)
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


POLICY_SETTINGS = ("enrollment_token", "instance_key", "instrument")  # what policy(url=...) reads beside the url


def shown(url: str) -> str:
    """Return what of a service's address is logged or shown: its scheme, host and port, never a user, password,
    path or query, any of which may hold a secret."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"


def _policy_engine(value: object, base: Path) -> _PolicyEngine:
    """The policy section: the policy engine's address, checked, and the rest kept as written for `policy(url=...)`.

    Nothing it points to is read, and the engine isn't asked."""
    t = _table(value, "policy")
    _only_keys(t, {"url", *POLICY_SETTINGS}, "policy")
    settings = {k: v for k, v in t.items() if k != "url"}
    return _PolicyEngine(_engine_url(t.get("url"), "policy.url"), settings, base)


def _caps(t: dict, where: str) -> Cap | None:
    """Read a rail's own cap per payment, `max_amount_per_payment`.

    It is `{currency: amount}` with string amounts, and maybe `"default"`: an amount for any currency it doesn't name
    (logged with the currency each time it is used). Left out, Provo's default applies to every currency; `false`
    means no cap."""
    from .._caps import DEFAULT, Cap

    value = t.get("max_amount_per_payment")
    if value is None:
        return Cap({}, DEFAULT)
    if value is False:
        return None
    if not isinstance(value, dict) or not value:
        raise ValueError(
            f'{where}.max_amount_per_payment: {{currency: amount}}, e.g. {{"USD": "100"}}, maybe with "default": '
            "an amount for any other currency; or false for no cap"
        )
    per, default = {}, DEFAULT
    for currency, amount in value.items():
        if currency == "default":
            default = _decimal(amount, f"{where}.max_amount_per_payment.default")
            continue
        if not isinstance(currency, str) or not currency.strip() or currency != currency.strip():
            raise ValueError(f"{where}.max_amount_per_payment: each currency is a non-empty string (USD)")
        per[currency] = _decimal(amount, f"{where}.max_amount_per_payment.{currency}")
    return Cap(per, default)
