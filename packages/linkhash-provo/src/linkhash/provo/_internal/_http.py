"""The HTTP clients `attach()` builds for x402 and MPP, and the unpaid copy of a client used to ask a seller first."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # each comes with an extra: requests with x402's, httpx with the rails'
    from collections.abc import Callable

    import httpx
    import requests

# What httpx.AsyncHTTPTransport takes. Once a client is given a transport, httpx ignores these
# client options, so attach builds the transport under the payment's with them.
TRANSPORT_OPTIONS = frozenset(
    {
        "verify",
        "cert",
        "trust_env",
        "http1",
        "http2",
        "limits",
        "proxy",
        "uds",
        "local_address",
        "retries",
        "socket_options",
    }
)

_SETTINGS = "_provo_transport_options"  # on the client: what its transport was built with


def paying_client(
    wrap: Callable[[httpx.AsyncBaseTransport], httpx.AsyncBaseTransport], options: dict
) -> httpx.AsyncClient:
    """Return an httpx.AsyncClient that sends every request through the payment transport, `wrap(inner)`.

    `options` are httpx.AsyncClient's, plus the httpx.AsyncHTTPTransport options (verify, cert, http2, limits,
    proxy, ...) that build `inner`, or your own `transport=`, which is wrapped as is. `mounts=` is refused, since it
    would send requests around the payment. Like any httpx client given a transport, it reads no proxy from the
    environment; pass `proxy=`.
    """
    import httpx

    options = dict(options)
    if options.pop("mounts", None):
        raise TypeError("mounts= would send requests around the payment: pass proxy=, or your own transport=")
    inner = options.pop("transport", None)
    settings = {k: options.pop(k) for k in TRANSPORT_OPTIONS & options.keys()}
    if inner is not None and settings.keys() - {"trust_env"}:
        raise TypeError(f"{', '.join(sorted(settings))}: set these on your transport=, not on attach")
    if "trust_env" in settings:
        options["trust_env"] = settings["trust_env"]  # the client reads .netrc by it too
    from ._replay import replay_transport  # a 402 already in hand can answer the payment transport's first request

    http = httpx.AsyncClient(transport=wrap(replay_transport(inner or httpx.AsyncHTTPTransport(**settings))), **options)
    setattr(http, _SETTINGS, {"transport": inner} if inner is not None else settings)
    return http


def unpaid_session(client: requests.Session) -> requests.Session:
    """Return a plain requests.Session with the client's settings, to ask the seller unpaid as this client.

    Copies headers, auth, cookies (into a new jar), params, TLS and proxies, so the seller answers as it would
    this client.
    """
    import copy

    import requests
    from requests.structures import CaseInsensitiveDict

    s = requests.Session()
    s.headers, s.cookies = CaseInsensitiveDict(client.headers), client.cookies.copy()
    s.auth, s.verify, s.cert, s.trust_env = client.auth, client.verify, client.cert, client.trust_env
    s.proxies, s.params, s.max_redirects = dict(client.proxies), copy.copy(client.params), client.max_redirects
    return s


def unpaid_async_client(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """Return a plain httpx.AsyncClient with the client's settings, to ask the seller unpaid, as `unpaid_session()`."""
    import httpx

    return httpx.AsyncClient(
        headers=client.headers,
        cookies=client.cookies,
        auth=client.auth,
        params=client.params,
        timeout=client.timeout,
        follow_redirects=client.follow_redirects,
        max_redirects=client.max_redirects,
        base_url=client.base_url,
        trust_env=client.trust_env,
        **{k: v for k, v in getattr(client, _SETTINGS, {}).items() if k != "trust_env"},
    )


LOCAL = ("localhost", "127.0.0.1", "::1")


def business_endpoint(endpoint: object, business: str, *, same_host: bool = True) -> str | None:
    """Return an endpoint a UCP business's profile names, if Provo may call it with your clients, else None.

    Your clients carry your `auth=`, so a profile mustn't be able to send them elsewhere. The endpoint must be https
    (or http on this machine) and, with `same_host`, on the business's host or a subdomain of it.
    """
    from urllib.parse import urlsplit

    if not isinstance(endpoint, str) or not endpoint:
        return None
    to, home = urlsplit(endpoint), urlsplit(business or "")
    host, owner = (to.hostname or "").lower(), (home.hostname or "").lower()
    if to.scheme not in ("https", "http") or not host or (to.scheme == "http" and host not in LOCAL):
        return None
    if same_host and not (host == owner or host.endswith("." + owner)):
        return None
    return endpoint
