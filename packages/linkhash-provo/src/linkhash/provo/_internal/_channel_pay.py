"""Pay through a named payment channel, and close one: `apay(..., channel=...)` and `rails.aclose_channel()`.

`channel="new"` opens a channel on the first rail, in the preferred order, whose 402 offers one that the config
sets up: x402's batch settlement or an MPP session. A channel id pays through that channel while the store holds it,
then saves its record again. Either way the payment is made in its own block, with its receipts, and `p.channel`
names the channel.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, cast

from ..spec.receipt import as_dict
from . import _channel_mpp, _channel_x402
from ._channel_in_flight import through
from ._channels import CLOSED, NEW, Channel, ChannelRefused, load, origin, payable
from .setting_up._rails import session_method, session_signer, tempo_methods, x402_networks, x402_through
from .vault._checks import remembered

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import httpx

    from ..mandates.ap2 import Mandate
    from ..spec.receipt import Receipt
    from ._ceiling import Ceiling
    from ._channel_in_flight import Naming
    from ._channels import ChannelStore
    from ._options import Http
    from ._policy import Policy
    from ._replay import Answer
    from .block._payment import Payment
    from .config._records import _X402Network
    from .setting_up._rails import Rails


async def apay(
    rails: Rails,
    req: Http,
    channel: str,
    *,
    idempotency_key: str,
    prev_hash: str | None,
    policy: Sequence[Policy | Ceiling] | None,
    mandate: Mandate | list[Mandate] | tuple[Mandate, ...] | None,
    agent_name: str | None,
) -> Payment:
    """Pay through a channel, opening one when `channel` is `"new"`. The payment's `channel` is its id.

    Args:
        rails: What `provo.setup()` returned.
        req: The request to the seller.
        channel: `"new"`, or a channel's id.
        idempotency_key: The payment's idempotency key.
        prev_hash: The hash of the newest receipt, or None to start a chain.
        policy: The policies and ceiling that decide the payment.
        mandate: The user's mandates, if any.
        agent_name: The agent's name for the receipts.

    Raises:
        ChannelRefused: The channel can't pay it. Nothing was signed.
    """
    block = {
        "idempotency_key": idempotency_key,
        "prev_hash": prev_hash,
        "policy": policy,
        "mandate": mandate,
        "agent_name": agent_name,
        "method": req.method,
        **req.options(),
    }
    if channel == NEW:
        return await _open(rails, req, block)
    store = rails.channels
    payable(load(store, channel), req.url)  # refuse before waiting on the channel's lock
    async with _holding(store, channel.lower()):
        record = load(store, channel)  # reread under the lock: another process may have paid or closed it
        payable(record, req.url)
        _remember(rails, record)
        if record.rail == _channel_x402.RAIL:
            p, record = await _x402(rails, req, block, record)
        else:
            p, record = await _mpp(rails, req, block, record)
        store.put(record.id, record.to_json())
    return p


async def aclose(rails: Rails, channel_id: str) -> None:
    """Close a channel at its seller, so it pays nothing more.

    On x402 this is a cooperative refund; on MPP, pympp's close. What comes back to the payer is read from the
    chain later, with `resolve_channel()` or `resolve_session()`.

    Args:
        rails: What `provo.setup()` returned.
        channel_id: The channel's id.

    Raises:
        ChannelRefused: The channel is unknown here or already closed.
        RuntimeError: The seller didn't accept the close; the channel stays open.
    """
    store = rails.channels
    async with _holding(store, channel_id.lower()):
        record = load(store, channel_id)
        if record.state == CLOSED:
            raise ChannelRefused(f"channel {record.id} is closed already", channel=record.id)
        _remember(rails, record)
        if record.rail == _channel_x402.RAIL:
            network = _x402_network(rails, record)
            context = _channel_x402.Context(record.id, record.detail.get("context"))
            if _channel_x402.left(context) > 0:  # a fully spent channel has nothing to refund, so it is closed locally
                scheme = _channel_x402.scheme(network, rails.keyed_signer, record.detail["salt"], context, cited=True)
                await asyncio.to_thread(scheme.refund, record.url)
                record.detail["context"] = context.saved
        else:
            entry = _channel_mpp.Entry(record.detail.get("entry"))
            await _channel_mpp.close(session_signer(rails, **_session_options(rails, record, entry)), record, entry)
        record.state = CLOSED
        store.put(record.id, record.to_json())


async def _open(rails: Rails, req: Http, block: dict) -> Payment:
    rail, chain = await _opens_on(rails, req)
    seller = origin(req.url)
    if rail == _channel_x402.RAIL:
        networks = [n for n in x402_networks(rails) if n.batch is not None]
        context = _channel_x402.Context()
        salts = {n.network: _channel_x402.new_salt() for n in networks}
        schemes = {
            n.network: _channel_x402.scheme(n, rails.keyed_signer, salts[n.network], context, cited=False)
            for n in networks
        }
        async with x402_through(rails, schemes) as client:
            p = await _paid(req, [client], block, _channel_x402.Naming(schemes, context, None))
        record = _channel_x402.made(req.url, seller, salts, context, _dicts(p.receipts))
    else:
        entry = _channel_mpp.Entry()
        async with rails.session(chain_id=chain, channel_store=entry) as manager:
            p = await _paid(req, [manager], block, _channel_mpp.Naming(entry, None))
        record = _channel_mpp.made(req.url, seller, entry, _dicts(p.receipts))
    if record is not None:
        rails.channels.put(record.id, record.to_json())
        p.channel = record.id
    return p


async def _x402(rails: Rails, req: Http, block: dict, record: Channel) -> tuple[Payment, Channel]:
    network = _x402_network(rails, record)
    context = _channel_x402.Context(record.id, record.detail.get("context"))
    schemes = {
        network.network: _channel_x402.scheme(network, rails.keyed_signer, record.detail["salt"], context, cited=True)
    }
    try:
        async with x402_through(rails, schemes) as client:
            p = await _paid(req, [client], block, _channel_x402.Naming(schemes, context, record))
    finally:  # the seller's answer moved the running total, refused or not
        record.detail["context"] = context.saved
    p.channel = record.id
    return p, record


async def _mpp(rails: Rails, req: Http, block: dict, record: Channel) -> tuple[Payment, Channel]:
    entry = _channel_mpp.Entry(record.detail.get("entry"))
    try:
        async with rails.session(**_session_options(rails, record, entry)) as manager:
            p = await _paid(req, [manager], block, _channel_mpp.Naming(entry, record))
    finally:
        record.detail["entry"] = entry.saved
    p.channel = record.id
    return p, record


async def _paid(req: Http, via: list, block: dict, naming: _channel_x402.Naming | _channel_mpp.Naming) -> Payment:
    """Pay through the channel with one rail's client; ChannelRefused, carrying the payment, if the channel refused."""
    from .picking._one import OnePayment
    from .picking._pay_one import _apay_one

    with through(cast("Naming", naming)):  # each rail's Naming reports a refusal in its own terms
        p = await _apay_one(OnePayment(url=req.url, via=via, **block))
    if naming.why is not None:
        cited = getattr(naming, "cited", None)
        raise ChannelRefused(naming.why, channel=cited.id if cited is not None else None, payment=p)
    return p


async def _opens_on(rails: Rails, req: Http) -> tuple[str, int | None]:
    """Return the first rail, in preferred order, that the seller's 402 offers a channel on and the config sets up,
    and, for an MPP session, the Tempo chain it opens on.

    Raises ChannelRefused when there is none; nothing is paid.
    """
    from .picking._asking import aask

    response, error = await aask(rails, req.url, req.method, req.options())
    if response is None:
        raise ChannelRefused(f"the seller couldn't be asked what it takes: {error}")
    chain = _mpp_session_chain(rails, response)
    offered = {_channel_x402.RAIL: _x402_offers_a_channel(rails, response), _channel_mpp.RAIL: chain is not None}
    for rail in rails.preferred_rails:
        if offered.get(str(rail)):
            return str(rail), chain
    raise ChannelRefused(
        "the seller offers no channel this config pays through: x402's batch settlement on a network "
        "with batch_settlement, or an MPP session on a Tempo method with a session"
    )


def _x402_offers_a_channel(rails: Rails, response: httpx.Response | Answer) -> bool:
    if response.status_code != 402:
        return False
    networks = [n.network for n in x402_networks(rails) if n.batch is not None]
    header = response.headers.get("payment-required")
    if not header or not networks:
        return False
    try:
        from x402.http.utils import decode_payment_required_header

        asked = decode_payment_required_header(header)
    except Exception:
        return False
    return any(
        a.scheme == _channel_x402.SCHEME and any(_channel_x402.matches(n, str(a.network)) for n in networks)
        for a in asked.accepts
    )


def _mpp_session_chain(rails: Rails, response: httpx.Response | Answer) -> int | None:
    """The Tempo chain a session with this seller opens on: the one its challenge names, or, when it names none, the
    config's first with a session. None when it offers no session the config sets up."""
    chains = [t.chain_id for t in tempo_methods(rails) if t.session is not None]
    if response.status_code != 402 or not chains:
        return None
    from ..rails.mpp._session import _session_challenge

    challenge = _session_challenge(cast("httpx.Response", response))  # reads only headers, which an Answer has
    if challenge is None:
        return None
    details = challenge.request.get("methodDetails") if isinstance(challenge.request, dict) else None
    asked = (details or {}).get("chainId")
    return next((chain for chain in chains if asked is None or int(asked) == chain), None)


def _x402_network(rails: Rails, record: Channel) -> _X402Network:
    batched = [n for n in x402_networks(rails) if n.batch is not None]
    found = next((n for n in batched if _channel_x402.matches(n.network, record.network)), None)
    if found is None:
        raise ChannelRefused(
            f"channel {record.id} is on {record.network}: this config pays no batch settlement there", channel=record.id
        )
    return found


def _session_options(rails: Rails, record: Channel, entry: _channel_mpp.Entry) -> dict:
    """Return `rails.session()`'s options for an existing channel: its chain and the record as pympp's store.

    `max_deposit` is its deposit, so nothing is topped up.
    """
    chain = int(record.network.removeprefix("tempo:"))
    method = session_method(rails, chain)
    return {
        "chain_id": chain,
        "channel_store": entry,
        "max_deposit": _channel_mpp.max_deposit(entry, method.decimals),
        "top_up_amount": None,
    }


def _remember(rails: Rails, record: Channel) -> None:
    """Tell the vault, if any, about the channel's deposit, since its vouchers are signed under that approval."""
    if record.deposit is not None:
        remembered(rails.vault, record.deposit)


@asynccontextmanager
async def _holding(store: ChannelStore, channel_id: str) -> AsyncIterator[None]:
    """Hold the store's lock on the channel, acquired on a thread since another process may hold it a while."""
    held = store.holding(channel_id)
    await asyncio.to_thread(held.__enter__)
    try:
        yield
    finally:
        await asyncio.to_thread(held.__exit__, None, None, None)


def _dicts(receipts: Iterable[Receipt | dict]) -> list[dict]:
    return [as_dict(r) for r in receipts]


__all__ = ["aclose", "apay"]
