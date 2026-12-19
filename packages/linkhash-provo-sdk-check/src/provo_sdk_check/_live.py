"""Live checks: what the servers Provo talks to actually send, read-only and with test credentials only.

Servers may send values their SDKs don't declare. For example, Stripe's test mode still sends
`authorization_controls`, which stripe-python doesn't list. Every credential is checked to be a test one before any
client is made. UCP businesses need no key.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from linkhash.core.errors import LinkHashError

from . import _lithic, _stripe, _ucp
from ._report import LiveReport

TEST_KEYS = ("sk_test_", "rk_test_")  # Stripe's test-mode secret and restricted keys
LITHIC_SANDBOX = "sandbox.lithic.com"
THIS_MACHINE = ("localhost", "127.0.0.1", "::1")  # where a stand-in for an issuer's API runs
LOCAL_NAMES = (".localhost", ".test")  # names that never leave this machine or its test network (RFC 6761)


class NotTestCredentials(LinkHashError, ValueError):
    """Raised when a live check is given a credential that isn't a test one."""


def _sandbox_or_local(url: str) -> bool:
    """Return whether a Lithic base_url is its sandbox (over https) or a stand-in on this machine.

    Lithic's keys carry no test prefix; only the address tells sandbox from production.
    """
    try:
        to = urlsplit(url)
        host = (to.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if host == LITHIC_SANDBOX:
        return to.scheme == "https"
    return host in THIS_MACHINE or host.endswith(LOCAL_NAMES)


def card_clients(config: str | os.PathLike[str]) -> dict[str, object]:
    """Make an SDK client for each card issuer the config sets up (Stripe Issuing, Lithic), with test credentials only.

    Raises NotTestCredentials, before any client is made, for a Stripe key that isn't a test-mode key, Lithic set to
    anything but "sandbox", or a Lithic base_url that is neither its sandbox nor this machine. Raises ValueError for a
    config it can't read, naming the field but never a key.
    """
    path = Path(config).expanduser()
    raw = _config(path)
    providers: dict[str, Any] = {name: raw.get(name) or {} for name in ("stripe", "lithic") if name in raw}
    if "issuing" not in providers.get("stripe", {"issuing": None}):  # Stripe's account, but not Issuing: no cards
        providers.pop("stripe")
    keys = _test_keys(providers, path.resolve().parent)
    at = _addresses(providers, keys)
    return _clients(keys, at)


def _config(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise ValueError(f"config: can't read {path}") from None
    except ValueError as e:
        raise ValueError(f"config: {path} isn't JSON ({e})") from None
    return raw if isinstance(raw, dict) else {}


def _test_keys(providers: dict[str, Any], base: Path) -> dict[str, str]:
    """Read each issuer's key, raising NotTestCredentials for one that isn't a test key."""
    from linkhash.provo import read_key

    keys: dict[str, str] = {}
    if "stripe" in providers:
        key = read_key(providers["stripe"].get("secret_key"), base=base, where="stripe.secret_key")
        if not isinstance(key, str) or not key.startswith(TEST_KEYS):
            raise NotTestCredentials(
                "stripe.secret_key isn't a test-mode key (sk_test_... or rk_test_...): "
                "live checks use test credentials only"
            )
        keys["stripe"] = key
    if "lithic" in providers:
        if providers["lithic"].get("environment") != "sandbox":
            raise NotTestCredentials(
                "lithic.environment isn't \"sandbox\": live checks use test credentials only, on Lithic's sandbox"
            )
        key = read_key(providers["lithic"].get("api_key"), base=base, where="lithic.api_key")
        if not isinstance(key, str):
            raise NotTestCredentials("lithic.api_key isn't a key read as text: live checks use the sandbox's API key")
        keys["lithic"] = key
    return keys


def _addresses(providers: dict[str, Any], keys: dict[str, str]) -> dict[str, Any]:
    """Return each issuer's API address override, or None. Lithic's may only be its sandbox or this machine."""
    at = {name: providers[name].get("base_url") for name in keys}  # an API in place of the issuer's own
    for name, url in at.items():
        if url is not None and (not isinstance(url, str) or not url.startswith(("https://", "http://"))):
            raise ValueError(f"{name}.base_url: the API's http(s) URL, in place of the issuer's own")
    lithic_url = at.get("lithic")
    if (
        isinstance(lithic_url, str) and lithic_url and not _sandbox_or_local(lithic_url)
    ):  # Stripe needs no such check: a test key reads test data wherever it is sent
        raise NotTestCredentials(
            "lithic.base_url is neither Lithic's sandbox nor this machine (localhost, 127.0.0.1, a .localhost or "
            ".test name): live checks use test credentials only, and Lithic's address is what makes a key a test one"
        )
    return at


def _clients(keys: dict[str, str], at: dict[str, Any]) -> dict[str, object]:
    clients: dict[str, object] = {}
    if "stripe" in keys:
        import stripe

        if at["stripe"]:
            clients["stripe"] = stripe.StripeClient(keys["stripe"], base_addresses={"api": at["stripe"]})
        else:
            clients["stripe"] = stripe.StripeClient(keys["stripe"])
    if "lithic" in keys:
        import lithic

        if at["lithic"]:
            clients["lithic"] = lithic.Lithic(api_key=keys["lithic"], base_url=at["lithic"])
        else:
            clients["lithic"] = lithic.Lithic(api_key=keys["lithic"], environment="sandbox")
    return clients


SCANS: dict[str, Callable[[Any, int], LiveReport]] = {"stripe": _stripe.live, "lithic": _lithic.live}


def live(
    config: str | os.PathLike[str] | None = None, *, ucp: Iterable[str] = (), limit: int = 100
) -> list[LiveReport]:
    """Read what servers actually send, read-only and with test credentials only.

    For each card issuer the config sets up, reads the newest objects of each kind. For each UCP business, reads
    its profile's version. A config that can't be used is reported, not raised.

    Args:
        config: A config file in provo.json's format, holding test credentials. Only its card issuers (`stripe`
            with `stripe.issuing`, and `lithic`) are read. Stripe keys must be test-mode keys (sk_test_ or
            rk_test_), and Lithic must be set to its sandbox.
        ucp: URLs of UCP businesses whose profiles to read.
        limit: How many of each kind of object to read per issuer, newest first.

    Returns:
        One `LiveReport` per issuer and per business.

    Raises:
        ValueError: `limit` is less than 1.
    """
    if limit < 1:
        raise ValueError("limit: at least 1")
    reports = []
    if config is not None:
        try:
            clients = card_clients(config)
        except (ValueError, ImportError) as e:
            reports.append(LiveReport(source="config", account=str(config), error=str(e)))
        else:
            if not clients:
                reports.append(
                    LiveReport(
                        source="config", account=str(config), error="it sets up no card issuer (stripe.issuing, lithic)"
                    )
                )
            reports += [SCANS[name](client, limit) for name, client in clients.items()]
    reports += [_ucp.live(url) for url in ucp]
    return reports
