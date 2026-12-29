"""Pay or quote one checkout option (`provo.ucp()`, `provo.acp()`): pick its client and credential step, then run the
checkout steps in one `payment()` block (for `pay()`) or with nothing held (for `quote()`).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from ..spec.outcome import ErrorCode
from ..spec.quote import Quote
from ._quote import unreachable
from .picking._asking import _deciding
from .picking._pay_one import _raise_a_mandate_s_refusal
from .picking._steps import _block, _done
from .picking._via import _rails
from .setting_up._rails import checkout_clients, checkout_rail, checkout_settings, checkout_transport, credential_step

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from ._options import CredentialStep
    from .block._payment import Payment
    from .picking._marks import AttachedClient, RailsGiven
    from .picking._one import OnePayment, OneQuote


def _listed(via: RailsGiven) -> list[AttachedClient]:
    """Return the attached clients in `via`, when it is a list of them."""
    if isinstance(via, dict) or not isinstance(via, (list, tuple)):
        raise TypeError("rails: what provo.setup() returned, or a list of the clients attach() returned, in order")
    return list(via)


def _transport_for_checkouts(transport: str | None, cart: dict | None, checkout: str | Quote | None) -> None:
    """Raise, before anything is sent, for `transport=` on a payment that isn't a checkout."""
    if transport is not None and cart is None and checkout is None:
        raise TypeError("transport: a checkout's, with cart= (or checkout=): UCP's rest or mcp")


def _given_transport(chosen: str, used: str | None, transport: str | None) -> None:
    """Raise when `transport=` isn't the one your attached client checks out over."""
    if transport is not None and transport != (used or "rest"):
        raise ValueError(f"transport={transport!r}, but your {chosen} client checks out over {used or 'rest'}")


def _checkout_for(via: RailsGiven, rail: str | None, transport: str | None = None) -> tuple[str, Any, str | None]:
    """Return `(rail, client, transport)` for a sync checkout: `setup()`'s kept client, or the first attached one."""
    from ._checkouts import checkout_client

    rails = _rails(via)
    if rails is None:
        chosen, client, used = checkout_client(_listed(via), rail, sync=True)
        _given_transport(chosen, used, transport)
        return chosen, client, used
    chosen = checkout_rail(rails, rail)
    if checkout_transport(rails, chosen, transport) == "mcp":
        said = 'transport="mcp"' if transport else "the config's ucp.transports checks out over mcp only, and"
        raise TypeError(f"{said}: UCP's MCP binding is async: await provo.apay / provo.aquote")
    return chosen, getattr(rails, chosen), "rest"


@asynccontextmanager
async def _acheckout_for(
    via: RailsGiven, rail: str | None, transport: str | None, url: str, merchant: str | None = None
) -> AsyncIterator[tuple[str, Any, str | None, Any]]:
    """Return `(rail, client, transport, http)` for an async checkout.

    With rails from `setup()`, the client is made for this call and closed when it ends (over MCP, a session to the
    business's endpoint). Otherwise it is the first UCP or ACP client attached. `http` is the client the config's
    credential step uses; UCP's handlers are REST even when the checkout is over MCP.
    """
    from ._checkouts import checkout_client

    rails = _rails(via)
    if rails is None:
        chosen, client, used = checkout_client(_listed(via), rail, sync=False)
        _given_transport(chosen, used, transport)
        yield chosen, client, used, client
        return
    chosen = checkout_rail(rails, rail)
    used = checkout_transport(rails, chosen, transport)
    async with checkout_clients(rails, chosen, used, url, merchant if used == "mcp" else None) as (client, http):
        yield chosen, client, used, http


def _credential_for(
    via: RailsGiven, chosen: str, http: Any, credential: CredentialStep | None, merchant: str | None
) -> CredentialStep | None:
    """Return your credential step, or the config's Stripe shared payment token step through `http`."""
    rails = _rails(via)
    if credential is not None or rails is None:
        return credential
    return credential_step(rails, chosen, http, merchant)


def _profile_for(via: RailsGiven, chosen: str, profile: str | None) -> str | None:
    """Return your UCP profile's URL, or the config's `ucp.platform_profile_url` with rails from `setup()`."""
    rails = _rails(via)
    if profile is not None or rails is None or chosen != "ucp":
        return profile
    return checkout_settings(rails, "ucp").profile


def _checkout_args(
    cart: dict | None, checkout: str | Quote | None, credential: CredentialStep | None, *, paying: bool
) -> None:
    """Raise, before anything is sent, for a checkout requested the wrong way.

    With `checkout=`, `cart=` is read only for its instrument (on UCP); the checkout isn't opened again.
    """
    if cart is not None and not isinstance(cart, dict):
        raise TypeError("cart: the checkout to open, as a dict (the protocol's create request)")
    if paying and not callable(credential):
        raise TypeError(
            "credential: your step that gets the payment credential (given the checkout: ucp.tokenize, "
            "acp.delegate_payment, or your own), or, with rails from provo.setup(), the agent's Stripe account "
            "(the config's stripe.shared_payment_tokens)"
        )


def _pay_checkout(one: OnePayment, agent_name: str) -> Payment:
    from ._checkouts import Run, checkout_id, rest_calls, run, steps, takes_mandate
    from .block._mandate import _mandates

    _checkout_args(one.cart, one.checkout, None, paying=False)
    chosen, client, _ = _checkout_for(one.via, one.rail, one.transport)
    credential = _credential_for(one.via, chosen, client, one.credential, one.merchant)
    _checkout_args(one.cart, one.checkout, credential, paying=True)
    assert credential is not None  # _checkout_args raised otherwise
    sid = checkout_id(one.checkout) if one.checkout is not None else None
    state = Run()
    with _deciding(one.policy, one.mandate, one.mandate_ref), _block(one, agent_name) as p:
        p.rail = chosen
        try:
            mandated, provider = bool(_mandates.get()), one.credential_provider
            gen = steps(chosen, client, one.cart, sid, mandated, provider, takes_mandate(credential))
            run(gen, rest_calls(chosen, client, one.url, one.profile, one.request_options), credential, state)
        except (TypeError, ValueError):
            raise
        except Exception as e:  # a lost reply or the business's refusal: the receipt is set anyway
            _raise_a_mandate_s_refusal()
            state.error = e
        finally:
            p.response, p.checkout, p.error = state.response, state.checkout, state.error
    return _done(p)


async def _apay_checkout(one: OnePayment, agent_name: str) -> Payment:
    from ._checkouts import Run, arest_calls, arun, checkout_id, mcp_calls, steps, takes_mandate
    from .block._mandate import _mandates

    _checkout_args(one.cart, one.checkout, None, paying=False)
    async with _acheckout_for(one.via, one.rail, one.transport, one.url, one.merchant) as (chosen, client, used, http):
        credential = _credential_for(one.via, chosen, http, one.credential, one.merchant)
        _checkout_args(one.cart, one.checkout, credential, paying=True)
        assert credential is not None  # _checkout_args raised otherwise
        sid = checkout_id(one.checkout) if one.checkout is not None else None
        if used == "mcp":
            calls = mcp_calls(client, _profile_for(one.via, chosen, one.profile))
        else:
            calls = arest_calls(chosen, client, one.url, one.profile, one.request_options)
        state = Run()
        with _deciding(one.policy, one.mandate, one.mandate_ref), _block(one, agent_name) as p:
            p.rail = chosen
            try:
                mandated, provider = bool(_mandates.get()), one.credential_provider
                gen = steps(chosen, client, one.cart, sid, mandated, provider, takes_mandate(credential))
                await arun(gen, calls, credential, state)
            except (TypeError, ValueError):
                raise
            except Exception as e:
                _raise_a_mandate_s_refusal()
                state.error = e
            finally:
                p.response, p.checkout, p.error = state.response, state.checkout, state.error
    return _done(p)


def _quote_checkout(one: OneQuote) -> Quote:
    import importlib
    from dataclasses import replace

    from ._checkouts import checkout_id, checkout_url, opened, rest_calls

    _checkout_args(one.cart, one.checkout, None, paying=False)
    chosen, client, _ = _checkout_for(one.via, one.rail, one.transport)
    if one.cart is not None:  # opening a checkout pays nothing, so it's outside any block: no receipt
        try:
            _, c = rest_calls(chosen, client, one.url, one.profile, one.request_options)(("create", one.cart))
        except Exception as e:
            return unreachable(chosen, e)
        if not opened(c, chosen):
            return Quote.unavailable(chosen, ErrorCode.COUNTERPARTY_REJECTED, "the business opened no checkout")
        sid = c["id"]
    else:
        sid = checkout_id(one.checkout)
    rail_quote = importlib.import_module(f"linkhash.provo.rails.{chosen}").quote
    with _deciding(one.policy, one.mandate):
        q = rail_quote(client, checkout_url(chosen, one.url, sid), payee=one.payee, instrument=one.instrument)
    return replace(q, checkout=sid)


async def _aquote_checkout(one: OneQuote) -> Quote:
    import importlib
    from dataclasses import replace

    from ._checkouts import arest_calls, checkout_id, checkout_url, opened

    _checkout_args(one.cart, one.checkout, None, paying=False)
    async with _acheckout_for(one.via, one.rail, one.transport, one.url, one.merchant) as (chosen, client, used, _):
        if used == "mcp":
            return await _aquote_mcp(one, chosen, client)
        if one.cart is not None:
            try:
                _, c = await arest_calls(chosen, client, one.url, one.profile, one.request_options)(
                    ("create", one.cart)
                )
            except Exception as e:
                return unreachable(chosen, e)
            if not opened(c, chosen):
                return Quote.unavailable(chosen, ErrorCode.COUNTERPARTY_REJECTED, "the business opened no checkout")
            sid = c["id"]
        else:
            sid = checkout_id(one.checkout)
        rail_quote = importlib.import_module(f"linkhash.provo.rails.{chosen}").aquote
        with _deciding(one.policy, one.mandate):
            q = await rail_quote(client, checkout_url(chosen, one.url, sid), payee=one.payee, instrument=one.instrument)
    return replace(q, checkout=sid)


async def _aquote_mcp(one: OneQuote, chosen: str, session: Any) -> Quote:
    """Quote a checkout over UCP's MCP binding: open it outside any block (no receipt), then read it to quote it."""
    from dataclasses import replace

    from ..rails import ucp
    from ._checkouts import checkout_id, mcp_calls, opened
    from ._quote import mcp_failed

    profile = _profile_for(one.via, chosen, one.profile)
    if one.cart is not None:
        try:
            _, c = await mcp_calls(session, profile)(("create", one.cart))
        except Exception as e:
            return mcp_failed(chosen, e)
        if not opened(c, chosen):
            return Quote.unavailable(chosen, ErrorCode.COUNTERPARTY_REJECTED, "the business opened no checkout")
        sid = c["id"]
    else:
        sid = checkout_id(one.checkout)
    agent = {"profile": profile} if profile else None
    with _deciding(one.policy, one.mandate):
        q = await ucp.aquote_mcp(session, sid, ucp_agent=agent, payee=one.payee, instrument=one.instrument)
    return replace(q, checkout=sid)
