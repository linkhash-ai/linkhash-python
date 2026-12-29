"""`Rails`: what `setup()` returns, every rail's clients ready for `pay()`, `quote()` and their async forms."""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING, Any, Literal, Self, overload

from ...spec.names import Rail
from ...spec.receipt import as_dict
from .. import _spt
from .._channels import MemoryChannels
from .._install import pip
from .._key_ring import KeyRing, tempo_ref, toncenter_ref
from .._keyed import tempo_account
from .._policy import attached as _policies_given
from ..config._fields import CHECKOUTS, KNOWN, RAILS, TRANSPORTS
from ..config._records import _Issuer, _Tempo, _X402Network
from ..picking._marks import stamp
from ..vault._checks import checking, signs_for_agent
from ..vault._checks import countersigned as countersigned_by
from ._clients import _attach_cards, _batch_scheme, _exact_schemes, _Schemes, _tempo_method
from ._rail_listing import RailListing

if TYPE_CHECKING:  # the extras': requests and the x402 SDK with x402's, httpx with the rails'
    from collections.abc import AsyncIterator, Callable, Collection, Iterable, Sequence

    import httpx
    import mcp
    import requests
    from linkhash.core.signers import KeyedSigner
    from linkhash.core.signing import RecordSigner
    from mpp.client import ClientMethod
    from mpp.methods.tempo.session.client import SessionManager, SessionMethod
    from x402 import SpendControlAsset, SpendControls

    from ...rails.card import Cards
    from ...rails.ucp._ap2 import BusinessKeys
    from ...spec.personal import Personal
    from ...spec.receipt import Receipt
    from .._caps import Cap
    from .._channels import ChannelStore
    from .._connections import SellerConnections
    from .._options import CredentialStep
    from .._policy import Policies
    from ..config._records import _Checkout
    from ..picking._marks import McpSession
    from ..vault._vault import Vault


class Rails:
    """The rails `provo.setup()` set up, their clients attached to Provo with one receipt key.

    Pass it as `rails=` to `provo.pay()` and `provo.quote()`, for every rail, or to `apay()` and `aquote()`, for
    every rail but cards. They pay over the rails it has, in its preferred order, and
    name the agent as its config does. Close it when you are done with it, or use it as a context manager.

    Attributes:
        agent_name: The config's agent name, written to each receipt.
        signer: The receipt signer.
        vault: The vault given to `setup()`, or None.
        principal: Who the agent acts for, written to every receipt, or None.
        personal: How a personal value becomes receipt content, or None for the library's default.
        connections: The `SellerConnections` the async clients share, or None.
        keyed_signer: The signer every key these rails pay with is held behind, by name: "receipt",
            "x402:<network>" and "tempo:<chain id>". It holds the config's own keys, and reaches those the config
            names as `{"signer": "<ref>"}` through the signer given as `setup(keyed_signer=...)`. `x402_signer()`,
            `tempo_account()` and `receipt_signer()` take it.
        channels: The store of payment channels that payments name by id.
        preferred_rails: The URL rails in the order `pay()` tries them.
        batch_settlement: `{network: scheme}`, the x402 SDK's batch-settlement scheme for each network that sets
            one up. It is registered on every x402 client these rails make, and its `refund(url)` closes a channel.
            Empty when `setup()` was given a channel store.
        x402: The sync x402 client, a `requests.Session`, or None.
        ucp: The sync UCP client, an `httpx.Client`, or None.
        acp: The sync ACP client, an `httpx.Client`, or None.
        cards: `{issuer: cards}`, what each card issuer's `attach()` returns.
    """

    def __init__(
        self,
        *,
        agent_name: str,
        signer: RecordSigner,
        preferred: Collection[str],
        networks: Iterable[_X402Network],
        cap: str | bool | None,
        tempo: Iterable[_Tempo],
        mpp_methods: Callable[[], Iterable[ClientMethod]] | None,
        checkouts: dict[str, _Checkout] | None = None,
        issuers: Sequence[_Issuer] = (),
        card_caps: Cap | None = None,
        auth: dict[str, httpx.Auth | Callable[[httpx.Request], httpx.Request]] | None = None,
        business_keys: Callable[[str], BusinessKeys | None] | None = None,
        mcp_client: Callable[[str], mcp.Client] | None = None,
        vault: Vault | None = None,
        channels: ChannelStore | None = None,
        keyed_signer: KeyedSigner | None = None,
        connections: SellerConnections | None = None,
        policy: Policies,
        principal: str | None = None,
        personal: Personal | None = None,
    ) -> None:
        self.agent_name, self.signer, self.vault = agent_name, signer, vault
        # what every receipt these rails make carries besides the payment: who the agent acts for, and what makes a
        # purpose receipt content (None: the library's default)
        self.principal, self.personal = principal, personal
        # what decides every payment these rails make: given once, here, and to each client they attach
        self.policies, self._policy = _policies_given(policy, "setup"), policy
        # what each call's async clients send to sellers through, or None for a connection per call
        self.connections = connections
        # every key these rails pay with, by name: none of them is held by a rail itself
        self.keyed_signer: KeyedSigner = keyed_signer if keyed_signer is not None else KeyRing(None)
        # the payment channels payments name by id: in this process's memory, unless a store processes share
        self.channels, self._named_only = (channels or MemoryChannels()), channels is not None
        self._networks: tuple[_X402Network, ...] = tuple(networks)
        self._tempo: tuple[_Tempo, ...] = tuple(tempo)
        self._cap, self._mpp_methods = cap, mpp_methods
        self._checkouts, self._auth, self._business_keys = dict(checkouts or {}), dict(auth or {}), business_keys
        if any(c.step is not None for c in self._checkouts.values()):  # each token is issued through stripe-python
            _spt.check_sdk("stripe.shared_payment_tokens")
        if checking(vault) is not None:  # with a vault, what pays is the vault's, or nothing is sent
            if issuers:
                raise ValueError(
                    "with a vault (setup(vault=…)), a card is minted by a vault(url=…): pay with "
                    "Cards(signer, keys.card_issuer(…)) in place of the config's own card issuer key"
                )
            raw = [r for r, c in self._checkouts.items() if c.step is not None and not _spt.through_vault(c.step.key)]
            if raw:
                raise ValueError(
                    f"with a vault (setup(vault=…)), a Stripe token is issued by a vault(url=…): give "
                    f"{', '.join(raw)}'s token step key=keys.stripe_tokens(…) in place of the config's own Stripe key"
                )
        self._mcp_client = mcp_client
        self.preferred_rails = tuple(map(Rail, preferred)) + tuple(r for r in RAILS if r not in preferred)
        for t in self._tempo:  # a key that isn't one fails here, not at the first payment
            _tempo_method(t, vault, self.keyed_signer)
        # One scheme per network, on every x402 client made here. It keeps the channel's running total, so a payment
        # through any of them carries on the same channel. With a channel store, only channels a payment names are
        # used: the scheme's own, in this process, would be a second place for channels.
        batched = () if self._named_only else self._networks
        self.batch_settlement = {
            n.network: _batch_scheme(n, n.batch, self.keyed_signer) for n in batched if n.batch is not None
        }
        self._exact: dict[str, _Schemes] = {}  # each network's exact schemes, made with the first client below
        self.x402 = self._x402(sync=True) if self._networks else None
        self.ucp = self._http("ucp", sync=True) if "ucp" in self._checkouts else None
        self.acp = self._http("acp", sync=True) if "acp" in self._checkouts else None
        self.cards = {i.name: stamp(_attach_cards(signer, i, card_caps, policy), agent_name) for i in issuers}

    def resolve(self, receipt: Receipt | dict, *, prev_hash: str | None) -> Receipt | None:
        """Ask the rail again what happened to an open payment, and return a receipt that resolves it.

        For a receipt whose payment is `settlement_unknown` or `pending`. x402 and MPP read the chain through each
        network's `rpc_url` (Tempo's public RPCs unless you name one; TON through `toncenter_api_key`). The checkouts
        ask the business, and a card asks its issuer. It never pays again. With a vault, a receipt it finds settled
        is countersigned by the vault. A payment channel's receipts resolve together,
        with `x402.resolve_channel()` or `mpp.resolve_session()`.

        Args:
            receipt: The open receipt, as a `Receipt` or a dict.
            prev_hash: The hash of your newest receipt, which the new receipt links after.

        Returns:
            The new receipt, or None when the rail can't tell yet: ask again later.

        Raises:
            ValueError: The receipt is a payment channel's, or its rail or network isn't set up here, or lacks the
                RPC it needs.
        """
        found = self._resolve(receipt, prev_hash=prev_hash)
        if found is None or self.vault is None:
            return found
        from ...spec.receipt import Receipt

        original = as_dict(receipt)
        # a receipt resolve() writes carries no verdict: it is countersigned under the one it resolves
        countersigned = countersigned_by(self.vault, as_dict(found), resolves=original)
        return found.replaced(countersigned) if isinstance(found, Receipt) else Receipt(countersigned)

    def _resolve(self, receipt: Receipt | dict, *, prev_hash: str | None) -> Receipt | None:
        """Resolve the receipt on its rail, without the vault; `resolve()` documents it."""
        from ...rails import acp, mpp, ucp, x402
        from ...rails.card import resolve_with

        d = as_dict(receipt)
        detail: Any = d.get("railDetail") or {}
        rail, signer = detail.get("rail"), self.signer
        if detail.get("channelId"):
            raise ValueError("a payment channel's receipts resolve together: x402.resolve_channel, mpp.resolve_session")
        if rail == "x402":
            network = detail.get("network")
            n = next((n for n in self._networks if n.network == network), None)
            if n is None:
                raise ValueError(f"x402.networks: {network} isn't set up here, so its chain can't be asked")
            config = x402.X402Config(
                rpc={n.network: n.rpc} if n.rpc else {},
                toncenter_api_key=self.keyed_signer.secret(toncenter_ref(n.network))
                if n.toncenter_key is not None
                else None,
                toncenter_url=n.toncenter_url,
            )
            return x402.resolve(d, prev_hash=prev_hash, signer=signer, config=config)
        if rail == "mpp":
            config = mpp.MPPConfig(rpc={t.chain_id: t.rpc for t in self._tempo if t.rpc})
            return mpp.resolve(d, prev_hash=prev_hash, signer=signer, config=config)
        if rail in ("ucp", "acp"):
            http = self.ucp if rail == "ucp" else self.acp
            if http is None:
                raise ValueError(f"{rail}: this config doesn't set it up, so its business can't be asked")
            if rail == "acp":
                return acp.resolve(d, prev_hash=prev_hash, signer=signer, http=http)
            finality = self._checkouts["ucp"].finality
            return ucp.resolve(d, prev_hash=prev_hash, signer=signer, http=http, finality=finality)
        if rail == "card":
            cards = self.cards.get(detail.get("issuer"))
            if cards is None:
                raise ValueError(f"card.{detail.get('issuer')}: this config doesn't set it up")
            return resolve_with(cards.issuer, d, prev_hash=prev_hash, signer=signer)
        raise ValueError(f"a receipt on {rail!r}: not a rail Provo resolves")

    async def aclose_channel(self, channel_id: str) -> None:
        """Close a payment channel at its seller, from asyncio.

        x402 makes a cooperative refund, and MPP closes its session with pympp. From then on the channel pays
        nothing. What comes back is read from the chain later, with `x402.resolve_channel()` or
        `mpp.resolve_session()`.

        Args:
            channel_id: The channel's id, `p.channel` from a payment through it.

        Raises:
            ChannelRefused: The channel is unknown here or already closed.
            RuntimeError: The seller doesn't take the close, so the channel stays open.
        """
        from .._channel_pay import aclose

        await aclose(self, channel_id)

    def close_channel(self, channel_id: str) -> None:
        """Close a payment channel at its seller; `aclose_channel()` run to completion.

        Args:
            channel_id: The channel's id, `p.channel` from a payment through it.

        Raises:
            ChannelRefused: The channel is unknown here or already closed.
            RuntimeError: The seller doesn't take the close, so the channel stays open.
        """
        from .._running import run_to_completion

        run_to_completion(self.aclose_channel(channel_id))

    def close(self) -> None:
        """Close the clients these rails keep, and their connection pools.

        A long-running agent that makes rails as it goes, such as one per shop it finds, closes each when done.
        Using the rails in a `with` block closes them at its end."""
        for client in (self.x402, self.ucp, self.acp, *self.cards.values(), *self._exact.values()):
            close = getattr(client, "close", None)
            if callable(close):
                close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def list_rails(self) -> list[RailListing]:
        """List each rail Provo knows, and whether this config sets it up.

        Returns:
            One `RailListing` per rail, as the vocabulary's `list_rails` has it: `rail`; `status`, "configured" or
            "unconfigured"; and `networks`, the CAIP-2 ids it pays on (none for your own `mpp_methods`, the
            checkouts or cards). x402 and MPP also have `channels`, the networks that pay through a payment
            channel. UCP has `transports`, and the card rail `issuers`.
        """
        networks = {"x402": [n.network for n in self._networks], "mpp": [f"tempo:{t.chain_id}" for t in self._tempo]}
        channels = {
            "x402": [n.network for n in self._networks if n.batch is not None],
            "mpp": [f"tempo:{t.chain_id}" for t in self._tempo if t.session is not None],
        }
        rows: list[RailListing] = []
        for r in KNOWN:
            status: Literal["configured", "unconfigured"] = "configured" if has_rail(self, r) else "unconfigured"
            row: RailListing = {"rail": str(r), "status": status, "networks": networks.get(r, [])}  # plain strings
            if r in channels:
                row["channels"] = channels[r]
            if r == "ucp":
                row["transports"] = list(self._checkouts["ucp"].transports) if "ucp" in self._checkouts else []
            if r == "card":
                row["issuers"] = list(self.cards)
            rows.append(row)
        return rows

    def session(self, *, chain_id: int | None = None, **options: Any) -> SessionManager:
        """Make an MPP session, a Tempo payment channel, from the config's Tempo method.

        Returns pympp's session manager with Provo as its transport, as `mpp.session()` does, paying with the
        method's key on its chain and RPC. Make it in the event loop that pays with it and open it with `async with`.
        Pay each request with `await provo.apay(url, rails=[session], ...)`, one request at a time. Close it with its
        own `close()`; then `mpp.resolve_session()` records what the escrow did.

        Args:
            chain_id: Which Tempo method, when the config sets up several.
            **options: pympp's session manager options, such as `max_deposit`, `top_up_amount` and
                `channel_store`. The method's own `session` settings are the defaults.

        Returns:
            The session manager.
        """
        account, assets, made = self._session_parts(chain_id, options)
        from ...rails import mpp

        return stamp(
            # pympp's TempoAccount is declared, though any account with its address, private_key and sign_hash does
            mpp.session(self.signer, account=account, policy=self._policy, assets=assets, vault=self.vault, **made),  # pyright: ignore[reportArgumentType]
            self.agent_name,
        )

    def _session_parts(self, chain_id: int | None, options: dict) -> tuple[Any, dict | None, dict]:
        """(the payer's account, the assets, pympp's session options) for a session on the config's Tempo method."""
        t = session_method(self, chain_id)
        limits = {}
        if t.session is not None:
            limits["max_deposit"] = str(t.session.max_deposit)
            if t.session.top_up_amount is not None:
                limits["top_up_amount"] = str(t.session.top_up_amount)
        limits.update(options)
        if limits.get("max_deposit") is None:  # pympp's default: the seller's suggested deposit, uncapped
            raise ValueError(
                f"session: give {t.where}.session.max_deposit (the most it locks up in escrow), or max_deposit="
            )
        made = {"decimals": t.decimals, "allowed_chain_ids": [t.chain_id], **({"rpc_url": t.rpc} if t.rpc else {})}
        assets = {t.currency: (t.symbol, t.decimals)} if t.symbol else None
        if self.vault is not None and signs_for_agent(self.vault):  # the vault holds the payer's key
            account = self.vault.tempo_account()
        elif t.key is None:  # only with a vault that holds it, which setup() checked
            raise ValueError(f"{t.where}: no payer_key, and no vault that holds the paying key")
        else:
            account = tempo_account(self.keyed_signer, tempo_ref(t.chain_id))  # its key held by name
        return account, assets, {**made, **limits}

    def __repr__(self) -> str:
        order = (*self.preferred_rails, *(r for r in KNOWN if r not in RAILS))
        return f"Rails(agent={self.agent_name!r}, rails={[str(r) for r in order if has_rail(self, r)]})"

    # ---- the clients pay() and apay() use ---------------------------------------------------

    @asynccontextmanager
    async def _mcp(self, url: str, business: str | None = None) -> AsyncIterator[McpSession]:
        """An MCP session to a business's MCP endpoint at url, attached to Provo with the config's UCP settings:
        whom it pays is business (its URL), else the endpoint's, which a policy's merchant_allowlist matches."""
        c = self._checkouts["ucp"]
        if self._mcp_client is not None:
            client = self._mcp_client(url)
        else:
            try:
                from mcp import Client
            except ImportError as e:
                raise ImportError(f"ucp.transports' mcp needs the MCP SDK: {pip('mcp')}") from e
            client = Client(url, read_timeout_seconds=c.timeout)
        from ...rails import ucp

        source, who = self._business_keys, business or url
        keys = (lambda _: source(who)) if source is not None else c.business_keys  # over MCP: the business's URL
        raised = None
        async with client as session:
            attached = ucp.attach_mcp(
                self.signer,
                session,
                policy=self._policy,
                finality=c.finality,
                business_keys=keys,
                business=who,
                max_amount_per_payment=c.caps,
            )
            try:
                yield stamp(attached, self.agent_name)
            except Exception as e:  # raised once the session is closed: its task group would wrap it in a group
                raised = e
        if raised is not None:
            raise raised

    @overload
    def _x402(self, *, sync: Literal[True], schemes: dict | None = None) -> requests.Session: ...
    @overload
    def _x402(self, *, sync: Literal[False], schemes: dict | None = None) -> httpx.AsyncClient: ...
    def _x402(self, *, sync: bool, schemes: dict | None = None):
        """An x402 client of the config's, attached: each network's exact scheme and its batch settlement; or, with
        schemes ({network: scheme}), those alone (a named channel's)."""
        try:
            from x402 import x402Client, x402ClientSync
        except ImportError as e:
            kinds = [k for k in ("evm", "svm", "tvm") if any(n.kind == k for n in self._networks)]
            # httpx: pay() and apay() pay through the async client; requests: setup()'s rails.x402 is the sync one;
            # extensions: the payment id
            extras = ("httpx", "requests", *kinds, "extensions")
            raise ImportError(f"x402.networks needs the x402 SDK: {pip('x402', *extras)}") from e
        from ...rails import x402

        client: Any = x402ClientSync() if sync else x402Client()  # the SDK's and attach()'s types go by its class
        for n in self._networks:
            if schemes is not None:
                if n.network in schemes:
                    client.register(n.network, schemes[n.network])
                continue
            if n.network not in self._exact:
                self._exact[n.network] = _exact_schemes(n, self.keyed_signer)
            self._exact[n.network].register_on(client)
            if n.network in self.batch_settlement:  # beside exact: the seller's 402 says which it takes
                client.register(n.network, self.batch_settlement[n.network])
        controls: SpendControls = {}
        if self._cap is not None:
            controls["max_amount_per_payment"] = self._cap
        allowed: list[SpendControlAsset] = []
        for n in self._networks:
            for a in n.assets:
                entry: SpendControlAsset = {"network": n.network, "asset": a.address}
                if a.cap:
                    entry["max_amount_per_payment"] = a.atomic_cap()
                allowed.append(entry)
        if allowed:
            controls["allowed_assets"] = allowed
        if controls:
            client.set_spend_controls(controls)
        assets = {a.address: (a.symbol, a.decimals) for n in self._networks for a in n.assets}
        rpc = {n.network: n.rpc for n in self._networks if n.rpc}  # each network's own: a payer's balance, read there
        lent: dict[str, Any] = (
            {"transport": self.connections.lent()} if not sync and self.connections is not None else {}
        )
        return stamp(
            x402.attach(
                self.signer,
                client,
                policy=self._policy,
                assets=assets or None,
                vault=self.vault,
                rpc=rpc or None,
                **lent,
            ),
            self.agent_name,
        )

    def _mpp(self) -> httpx.AsyncClient:
        from ...rails import mpp

        if self._mpp_methods is not None:
            methods = list(self._mpp_methods())
        else:
            methods = [_tempo_method(t, self.vault, self.keyed_signer) for t in self._tempo]
        assets = {t.currency: (t.symbol, t.decimals) for t in self._tempo if t.symbol}
        lent: dict[str, Any] = {"transport": self.connections.lent()} if self.connections is not None else {}
        made = mpp.attach(self.signer, methods, policy=self._policy, assets=assets or None, vault=self.vault, **lent)
        return stamp(made, self.agent_name)

    @overload
    def _http(self, rail: str, *, sync: Literal[True]) -> httpx.Client: ...
    @overload
    def _http(self, rail: str, *, sync: Literal[False]) -> httpx.AsyncClient: ...
    def _http(self, rail: str, *, sync: bool):
        """A checkout rail's client (httpx's), attached: with your profile (UCP-Agent), the timeout, and auth=."""
        from .._install import INSTALL_HTTPX

        try:
            import httpx
        except ImportError as e:
            raise ImportError(f"{rail} needs httpx: {INSTALL_HTTPX}") from e

        from ...rails import acp, ucp

        c = self._checkouts[rail]
        options: dict = {}
        if c.timeout is not None:
            options["timeout"] = c.timeout
        if c.profile:
            options["headers"] = {"UCP-Agent": f'profile="{c.profile}"'}
        if rail in self._auth:
            options["auth"] = self._auth[rail]
        http = httpx.Client(**options) if sync else httpx.AsyncClient(**options)
        if rail == "acp":
            made = acp.attach(self.signer, http, policy=self._policy, max_amount_per_payment=c.caps)
            return stamp(made, self.agent_name)
        keys = self._business_keys or c.business_keys
        attached = ucp.attach(
            self.signer,
            http,
            policy=self._policy,
            finality=c.finality,
            business_keys=keys,
            max_amount_per_payment=c.caps,
        )
        return stamp(attached, self.agent_name)


# ---- what pay(), quote() and the payment channels read of a Rails: the package's, not the API's ----------------


def x402_networks(rails: Rails) -> tuple[_X402Network, ...]:
    """The x402 networks the config sets up."""
    return rails._networks


def tempo_methods(rails: Rails) -> tuple[_Tempo, ...]:
    """The MPP Tempo methods the config sets up."""
    return rails._tempo


def checkout_settings(rails: Rails, rail: str) -> _Checkout:
    """The config's settings for a checkout rail it sets up (ucp, acp)."""
    return rails._checkouts[rail]


def x402_through(rails: Rails, schemes: dict) -> httpx.AsyncClient:
    """An async x402 client paying only through these schemes ({network: scheme}): a named channel's."""
    return rails._x402(sync=False, schemes=schemes)


def session_signer(rails: Rails, *, chain_id: int | None = None, **options: Any) -> SessionMethod:
    """Return pympp's session method alone, as session()'s manager would make it.

    It signs a session's steps, such as a channel's close from a process that never paid through it."""
    from mpp.methods.tempo.session.client import SessionMethod

    account, _, made = rails._session_parts(chain_id, options)
    kept = ("max_deposit", "top_up_amount", "decimals", "allowed_chain_ids", "rpc_url", "channel_store")
    # pympp declares account as its own TempoAccount, though it takes any account with its address,
    # private_key and sign_hash (a vault's, or a KeyedTempoAccount)
    return SessionMethod(account=account, **{k: v for k, v in made.items() if k in kept})  # pyright: ignore[reportArgumentType]


def session_method(rails: Rails, chain_id: int | None) -> _Tempo:
    """The Tempo method a session pays with: the one chain_id names, or the only one. Raises before anything is
    made."""
    if not rails._tempo:
        why = " (a session needs a Tempo key: mpp_methods= can't make one)" if rails._mpp_methods else ""
        raise ValueError(f"session: the config sets up no mpp.tempo method to pay one with{why}")
    if chain_id is None:
        only, *others = rails._tempo
        if others:
            raise ValueError("session: the config sets up several Tempo methods: say which, chain_id=")
        return only
    t = next((t for t in rails._tempo if t.chain_id == chain_id), None)
    if t is None:
        raise ValueError(f"session: no mpp.tempo method on chain {chain_id}")
    return t


def has_rail(rails: Rails, rail: str) -> bool:
    """Whether the config sets this rail up."""
    if rail == "x402":
        return bool(rails._networks)
    if rail == "mpp":
        return bool(rails._tempo) or rails._mpp_methods is not None
    if rail in CHECKOUTS:
        return rail in rails._checkouts
    return rail == "card" and bool(rails.cards)


@asynccontextmanager
async def async_clients(rails: Rails) -> AsyncIterator[dict[str, httpx.AsyncClient]]:
    """{rail: client}: async clients a 402 picks between, made for one call, in the preferred order, closed
    when it ends."""
    async with AsyncExitStack() as stack:
        made = {}
        for rail in rails.preferred_rails:
            if rail == "x402" and has_rail(rails, "x402"):
                made["x402"] = await stack.enter_async_context(rails._x402(sync=False))
            elif rail == "mpp" and has_rail(rails, "mpp"):
                made["mpp"] = await stack.enter_async_context(rails._mpp())
        yield made


def checkout_rail(rails: Rails, rail: str | None) -> str:
    """The checkout rail that pays: rail=, or the one the config sets up. Raises before anything is sent."""
    if rail is not None:
        if rail not in CHECKOUTS:
            raise ValueError(f"rail: a checkout pays over ucp or acp, not {rail!r}")
        if rail not in rails._checkouts:
            raise ValueError(f"rail={rail!r}, but the config sets up no {rail}")
        return rail
    set_up = [r for r in CHECKOUTS if r in rails._checkouts]
    if not set_up:
        raise ValueError("rails: these rails set up no checkout: add ucp or acp to the config")
    if len(set_up) > 1:
        raise ValueError("rails: these set up both ucp and acp: name which pays, provo.ucp(...) or provo.acp(...)")
    return set_up[0]


def checkout_transport(rails: Rails, rail: str, transport: str | None) -> str:
    """Return the transport a checkout on rail goes over: the one given, or the first the config lists.

    ACP's is always REST. Raises before anything is sent."""
    if transport is not None and transport not in TRANSPORTS:
        raise ValueError(f"transport: {' or '.join(TRANSPORTS)}, not {transport!r}")
    if rail != "ucp":
        if transport not in (None, "rest"):
            raise ValueError(f"transport={transport!r}, but {rail} checks out over REST")
        return "rest"
    listed = rails._checkouts["ucp"].transports
    if transport is None:
        return "rest" if "rest" in listed else listed[0]
    if transport not in listed:
        raise ValueError(f"transport=\"{transport}\", but the config's ucp.transports doesn't list it")
    return transport


@asynccontextmanager
async def checkout_clients(
    rails: Rails, rail: str, transport: str, url: str, business: str | None = None
) -> AsyncIterator[tuple[httpx.AsyncClient | McpSession, httpx.AsyncClient]]:
    """Yield (the client the checkout goes through, the HTTP client for the credential step) for one call.

    Over REST both are the checkout rail's async client. Over MCP the first is an MCP session to the business's
    endpoint at url, and the second an HTTP client for the tokenizer, since UCP's handlers are REST."""
    http = rails._http(rail, sync=False)
    try:
        if transport == "mcp":
            async with rails._mcp(url, business) as session:
                yield session, http
        else:
            yield http, http
    finally:
        await http.aclose()


def credential_step(
    rails: Rails, rail: str, http: httpx.Client | httpx.AsyncClient, merchant: str | None
) -> CredentialStep | None:
    """Return the config's credential step for a checkout on rail, or None when the config gives none.

    The step issues a Stripe shared payment token from the agent's Stripe account, through http. ACP's needs
    merchant=, the merchant's Stripe profile. Raises before anything is sent."""
    step = rails._checkouts[rail].step
    if step is None:
        return None
    from ...rails import acp, ucp

    options: dict = {"key": step.key, "payment_method": step.payment_method, "expires_in": step.expires_in}
    if step.base_url:
        options["base_url"] = step.base_url
    if rail == "ucp":
        return ucp.issue_shared_payment_token(http, **options)
    if not isinstance(merchant, str) or not merchant.startswith("profile_"):
        raise TypeError(
            "merchant: the merchant's Stripe profile (profile_...), which the agent's Stripe token is issued to"
        )
    return acp.issue_shared_payment_token(http, merchant=merchant, **options)


def cards_for(rails: Rails, card: str | None) -> Cards:
    """Return the cards that pay: the issuer whose card ids look like card, or, with no card, the one that issues.

    Raises before anything is read."""
    if not rails.cards:
        raise ValueError("rails: these rails set up no card issuer: add stripe.issuing or lithic to the config")
    if len(rails.cards) == 1:
        return next(iter(rails.cards.values()))  # its own checks say what's wrong with the card
    if card is not None:
        for cards in rails.cards.values():
            try:
                cards.issuer.check_card_id(card)
            except ValueError:
                continue
            return cards
        raise ValueError(f"card: not a card of any issuer set up ({', '.join(rails.cards)})")
    able = [c for c in rails.cards.values() if c.issuer.holder is not None]
    if len(able) != 1:
        raise ValueError(
            "provo.card(limit=...): say which issuer issues the card: only one may issue "
            "(stripe.issuing.can_issue_cards, lithic.can_issue_cards), or pass rails=[rails.cards[issuer]]"
        )
    return able[0]
