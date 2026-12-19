"""A service's address, as the client takes one: an http(s) URL with a host, and nothing that could be a secret (no
user, password, query or fragment), since the address is logged and kept; and the part of it that is ever shown.

Plain HTTP is taken, since a private network may be set up so, but warned about when the host isn't this machine
(localhost, *.localhost, a loopback address): what the requests carry then crosses the network unencrypted. Once for
each address and what it is the address of, in a process: a service that makes a client for each of its instruments
doesn't repeat it.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import urllib.parse

log = logging.getLogger("linkhash.core")
_warned: set[tuple[str, str]] = set()  # (what of the address is shown, what it is the address of), warned of already
_warning = threading.Lock()


def service_address(url: object, what: str, *, carries: str) -> str:
    """Return a service's address, without a trailing slash, once it is one the client takes.

    Logs a warning when it is plain HTTP to a host that isn't this machine, once in a process for each address. The
    warning names the address's scheme, host and port only.

    Args:
        url: The address given.
        what: What it is the address of, for the error and the warning.
        carries: What its requests and answers carry, for the warning.

    Raises:
        ValueError: It isn't an http(s) URL with a host, or it carries a user, password, query or fragment. The
            error never repeats the address.
    """
    wanted = f"{what} is an http(s) URL with a host and nothing else: no user, password, query or fragment"
    if not isinstance(url, str) or any(c.isspace() for c in url):
        raise ValueError(wanted)
    try:
        parts = urllib.parse.urlsplit(url)
        host, _ = parts.hostname, parts.port  # a port that isn't a number is refused here
    except ValueError:
        raise ValueError(wanted) from None
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError(wanted)
    if "@" in parts.netloc or "?" in url or "#" in url:  # an empty user, query or fragment too
        raise ValueError(wanted)
    if parts.scheme == "http" and not _on_this_machine(host) and _first(shown(url), what):
        log.warning(
            "%s is plain HTTP (%s): %s cross the network unencrypted. Use https anywhere but a machine or a network "
            "of your own.",
            shown(url),
            what,
            carries,
        )
    return url.rstrip("/")


def _first(address: str, what: str) -> bool:
    """Whether this address, as the address of this, is warned of for the first time in this process."""
    with _warning:
        if (address, what) in _warned:
            return False
        _warned.add((address, what))
        return True


def _on_this_machine(host: str) -> bool:
    """Whether a host is this machine itself: localhost by name (a fully qualified one, with its dot, too), or a
    loopback address."""
    host = host.removesuffix(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def shown(url: str) -> str:
    """Return what of an address is logged or shown: its scheme, host and port, never its path."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"
