"""`setup()`: every rail's clients from one config, attached with one receipt key."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...spec import _principal as principals
from ...spec.personal import check_personal
from ...spec.personal_plain import PlainPersonal
from .._key_ring import Held
from ..config._cards import _card, _issuers
from ..config._checkouts import _acp, _stripe, _ucp
from ..config._fields import _AGENT, _MPP, _TOP, _X402, RAILS, YOURS
from ..config._keys import _auth, _receipt_signer, _signers
from ..config._mpp import _tempo
from ..config._policy import _policy_engine, _raw_purpose
from ..config._reading import _find, _got, _list, _only_keys, _read, _table
from ..config._x402 import _network
from ..vault._checks import recognised, signs_for_agent
from ._clients import _key_ring_of
from ._rails import Rails

if TYPE_CHECKING:  # the extras': requests and the x402 SDK with x402's, httpx with the rails'
    import os
    from collections.abc import Callable, Iterable
    from pathlib import Path

    import httpx
    import mcp
    from linkhash.core.signers import KeyedSigner
    from linkhash.core.signing import RecordSigner
    from mpp.client import ClientMethod

    from ...rails.ucp._ap2 import BusinessKeys
    from ...spec.personal import Personal
    from .._channels import ChannelStore
    from .._connections import SellerConnections
    from .._policy import Policies
    from ..vault._vault import Vault
    from ._clients import X402Signer


def setup(
    config: str | os.PathLike[str] | dict | None = None,
    *,
    policy: Policies,
    signer: RecordSigner | None = None,
    mpp_methods: Callable[[], Iterable[ClientMethod]] | None = None,
    x402_signers: dict[str, X402Signer] | None = None,
    auth: dict[str, httpx.Auth | Callable[[httpx.Request], httpx.Request]] | None = None,
    business_public_keys: Callable[[str], BusinessKeys | None] | None = None,
    mcp_client: Callable[[str], mcp.Client] | None = None,
    vault: Vault | None = None,
    channels: ChannelStore | None = None,
    keyed_signer: KeyedSigner | None = None,
    connections: SellerConnections | None = None,
    principal: str | None = None,
    personal: Personal | None = None,
) -> Rails:
    """Set up every rail a config names, attached to Provo with one receipt key and one policy.

    Pass the result as `rails=` to `provo.pay()`, `provo.quote()`, `apay()` and `aquote()`. The policy given here
    decides every payment made through these rails; `pay()` and `apay()` take none, so no call can leave it out.
    The config's format is specs/provo-config.schema.json; the developer guide walks through it.

    Args:
        config: A JSON config file's path, or the same content as a dict. By default, the file `$PROVO_CONFIG`
            names, else ./provo.json, else ~/.provo/config.json. Relative paths in it are read from the config
            file's folder, or from the current folder for a dict. A path held in an environment variable
            (`{"env": ...}`) is read from the current folder.
        policy: What `provo.policy()` returned, or a list of them in the order they decide. Required: to pay with no
            policy, pass `provo.NO_POLICY`.
        signer: Your own receipt signer, such as a remote one, in place of `agent.receipt_signing_key`.
        mpp_methods: A function that returns your own pympp client methods, in place of `mpp.tempo`. It is called
            for each payment, so the methods are made in that payment's event loop.
        x402_signers: `{network: signer}`, the x402 SDK's signer for a network whose wallet signs elsewhere, such as
            through a vault or a KMS. That network's entry then leaves out `payer_key`.
        auth: `{"ucp": auth, "acp": auth}`, an `httpx.Auth` for that checkout rail's clients, such as request
            signatures or a merchant's API key. It runs from many threads at once, so keep it stateless.
        business_public_keys: A function given a UCP checkout's URL that returns its business's public keys, or None
            for no check. Read once per payment, in place of `ucp.business_public_keys`, so one config can pay many
            businesses.
        mcp_client: A function given a UCP business's MCP endpoint that returns an unopened MCP SDK `Client`, for
            your own transport, headers or auth. Needs "mcp" in the config's `ucp.transports`.
        vault: What `provo.vault()` made. It checks each x402 and MPP payment before it is sent, and countersigns each
            receipt once settled, `resolve()`'s included.
        channels: A `provo.ChannelStore` that processes share, so one process can pay through a channel another
            opened. By default, channels are kept in this process's memory. With a store, x402 pays batch
            settlement through named channels only, and a payment that names none pays `exact`.
        keyed_signer: A signer, such as a KMS's, that holds the keys the config names as `{"signer": "<ref>"}`. The
            config's own keys are held in a `LocalSigner`, so every rail signs through the same interface either way.
        connections: A `provo.SellerConnections` whose connections the async clients share across calls and rails.
            By default, each call opens its own.
        principal: Who the agent acts for, in place of `agent.principal`: an opaque id such as "org:acme", with no
            spaces and at most 200 characters. Never a name or an email, since anyone who reads a receipt sees it.
        personal: How a personal value, such as a payment's purpose, becomes receipt content. Defaults to
            `PlainPersonal`, a plain SHA-256. `provo.SaltedPersonal()` salts it with the receipt key. When given, the
            config's `receipts.purpose` can't be "raw".

    Returns:
        The `Rails`, which also closes the clients it keeps: call `rails.close()` or use it in a `with` block.

    Raises:
        ValueError: The config can't be read, or contradicts an argument. The message names the field, never a
            key's value.
        TypeError: An argument has the wrong type.
        ImportError: A rail's SDK isn't installed. The message says what to install. (The MCP SDK is asked for at
            the first checkout over MCP.)
    """
    recognised(vault)  # refused here, before anything is read, never taken for no vault
    raw, base = _read(_find() if config is None else config)
    _only_keys({k: v for k, v in raw.items() if not str(k).startswith(YOURS)}, _TOP, "the config", yours=True)
    agent = _table(raw.get("agent"), "agent")
    _only_keys(agent, _AGENT, "agent")
    name = _agent_name(agent)
    if principal is not None and "principal" in agent:
        raise ValueError("principal= takes the place of agent.principal: give one or the other")
    principal = principals.check(agent.get("principal", principal), "principal" if principal else "agent.principal")
    personal = _personal_of(personal, raw.get("receipts"))
    from_config = signer is None  # the receipt key is the config's: held with its other keys
    receipt_key: RecordSigner | Held = _receipt_signer(agent, base) if signer is None else signer
    preferred = _preferred(raw)
    networks, cap = _x402_of(raw, base, x402_signers)
    tempo = _tempo_of(raw, base, vault, mpp_methods)
    if "policy" in raw:  # policy(url=...) reads it: checked here, so a config that's wrong says so at setup
        _policy_engine(raw["policy"], base)
    stripe = _stripe(raw["stripe"], base) if "stripe" in raw else None  # the agent's account, for every rail
    checkouts = {}
    if "ucp" in raw:
        checkouts["ucp"] = _ucp(_table(raw["ucp"], "ucp"), base, stripe)
    if "acp" in raw:
        checkouts["acp"] = _acp(_table(raw["acp"], "acp"), stripe)
    issuers = _issuers(stripe, raw.get("lithic"), base)
    card_caps = _card(_table(raw.get("card"), "card"))  # its own fields first; Provo's default cap unless it says
    if "card" in raw and not issuers:
        raise ValueError("card: the card rail pays through an issuer: add stripe.issuing or lithic")
    auth = _auth(auth, checkouts)
    _check_ucp_options(business_public_keys, mcp_client, checkouts)
    if not networks and not tempo and mpp_methods is None and not checkouts and not issuers:
        raise ValueError("the config sets up no rail: add x402.networks, mpp.tempo, ucp, acp, stripe.issuing or lithic")
    ring, signer = _key_ring_of(receipt_key, networks, tempo, keyed_signer, from_config=from_config)
    return Rails(
        agent_name=name.strip(),
        signer=signer,
        preferred=preferred,
        networks=networks,
        cap=cap,
        tempo=tempo,
        mpp_methods=mpp_methods,
        checkouts=checkouts,
        issuers=issuers,
        card_caps=card_caps,
        auth=auth,
        business_keys=business_public_keys,
        mcp_client=mcp_client,
        vault=vault,
        channels=channels,
        keyed_signer=ring,
        connections=connections,
        policy=policy,
        principal=principal,
        personal=personal,
    )


def _agent_name(agent: dict) -> str:
    name = agent.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"agent.name: {_got(name)}: the agent's name, written to each receipt")
    return name


def _personal_of(personal: Personal | None, receipts: Any) -> Personal:
    """Return how a personal value becomes receipt content: the one given, checked, else the library's default as
    the config's receipts section sets it."""
    raw_purpose = _raw_purpose(receipts)
    if personal is None:
        return PlainPersonal(raw=raw_purpose)
    personal = check_personal(personal)
    if raw_purpose:
        raise ValueError('personal= decides what a receipt carries: drop the config\'s receipts.purpose "raw"')
    return personal


def _preferred(raw: dict) -> list:
    preferred = raw.get("preferred_rails", list(RAILS))
    if not isinstance(preferred, list) or len(set(preferred)) != len(preferred) or not set(preferred) <= set(RAILS):
        raise ValueError(f"preferred_rails: some of {', '.join(RAILS)}, each once, in the order pay() tries them")
    return preferred


def _x402_of(raw: dict, base: Path, x402_signers: dict[str, X402Signer] | None) -> tuple[list, Any]:
    """The config's x402 networks, each with the signer given for it, and the SDK's cap."""
    x402 = _table(raw.get("x402"), "x402")
    _only_keys(x402, _X402, "x402")
    signers = _signers(x402_signers)
    networks = [_network(n, i, base, signers) for i, n in enumerate(_list(x402.get("networks"), "x402.networks"))]
    unknown = sorted(set(signers) - {n.network for n in networks})
    if unknown:
        raise ValueError(f"x402_signers: {', '.join(unknown)}: not one of x402.networks")
    seen = [n.network for n in networks]
    if len(set(seen)) != len(seen):
        raise ValueError("x402.networks: each network once")
    cap = x402.get("max_amount_per_payment")
    if cap is not None and cap is not False and (not isinstance(cap, str) or not cap):
        raise ValueError(f'x402.max_amount_per_payment: {_got(cap)}: the SDK\'s cap in USD ("$1"), or false for none')
    return networks, cap


def _tempo_of(raw: dict, base: Path, vault: Vault | None, mpp_methods: Any) -> list:
    """The config's MPP Tempo entries; none when your own client methods take their place."""
    mpp = _table(raw.get("mpp"), "mpp")
    _only_keys(mpp, _MPP, "mpp")
    keyless = signs_for_agent(vault)  # the vault holds the paying keys: a Tempo entry names none
    tempo = [_tempo(t, i, base, keyless) for i, t in enumerate(_list(mpp.get("tempo"), "mpp.tempo"))]
    if mpp_methods is not None:
        if not callable(mpp_methods):
            raise TypeError("mpp_methods: a function that returns your pympp client methods")
        if tempo:
            raise ValueError("mpp_methods= takes the place of mpp.tempo: give one or the other")
    return tempo


def _check_ucp_options(business_public_keys: Any, mcp_client: Any, checkouts: dict) -> None:
    """Check the UCP options given in code: each must be a function, and the config must set up what it needs."""
    if business_public_keys is not None:
        if not callable(business_public_keys):
            raise TypeError("business_public_keys: a function that returns the UCP business's keys (or None)")
        if "ucp" not in checkouts:
            raise ValueError("business_public_keys= checks UCP checkouts: the config sets up no ucp")
        if checkouts["ucp"].business_keys is not None:
            raise ValueError("business_public_keys= takes the place of ucp.business_public_keys: give one or the other")
    if mcp_client is not None:
        if not callable(mcp_client):
            raise TypeError("mcp_client: a function that's given a UCP business's MCP endpoint and returns your client")
        if "mcp" not in (checkouts["ucp"].transports if "ucp" in checkouts else ()):
            raise ValueError(
                "mcp_client= checks out over UCP's MCP binding: add \"mcp\" to the config's ucp.transports"
            )
