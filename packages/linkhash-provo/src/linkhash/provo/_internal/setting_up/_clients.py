"""Making the payment SDKs' clients from the config: each rail's signer, key ring, scheme and cards."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .._install import pip
from .._key_ring import RECEIPT, Held, KeyRing, tempo_ref, toncenter_ref, x402_ref
from .._keyed import receipt_signer, tempo_account, x402_signer
from ..config._records import _Batch, _Issuer, _Tempo, _X402Network
from ..vault._checks import signs_for_agent

if TYPE_CHECKING:  # the extras': requests and the x402 SDK with x402's, httpx with the rails'
    from collections.abc import Iterable

    from linkhash.core.signers import KeyedSigner
    from linkhash.core.signing import RecordSigner
    from mpp.client import ClientMethod
    from x402 import x402Client, x402ClientSync
    from x402.mechanisms.evm import ClientEvmSigner
    from x402.mechanisms.evm.batch_settlement.client import BatchSettlementEvmScheme
    from x402.mechanisms.svm import ClientSvmSigner
    from x402.mechanisms.tvm import ClientTvmSigner

    from ...rails.card import Cards
    from .._caps import Cap
    from .._policy import Policies
    from ..vault._vault import Vault


# The x402 SDK's signer for a network, by its family (EVM, Solana, TON)
type X402Signer = ClientEvmSigner | ClientSvmSigner | ClientTvmSigner


class _Schemes:
    """The x402 SDK's exact schemes for one network, made once and registered on every x402 client the rails make.

    Its Solana and TON schemes read the chain through a client they keep (one connection, and what they know of each
    token), so a scheme made for each payment would open a connection for each and leave it for Python to close. The
    SDK's own helpers fill this as they would a client: it takes what they register, for x402's versions 1 and 2."""

    def __init__(self) -> None:
        self._v2: list[tuple[str, Any]] = []
        self._v1: list[tuple[str, Any]] = []

    def register(self, network: str, scheme: Any) -> None:
        self._v2.append((network, scheme))

    def register_v1(self, network: str, scheme: Any) -> None:
        self._v1.append((network, scheme))

    def register_on(self, client: x402Client | x402ClientSync) -> None:
        for network, scheme in self._v2:
            client.register(network, scheme)
        for network, scheme in self._v1:
            client.register_v1(network, scheme)

    def close(self) -> None:
        """Close the connections of the schemes that can: the SDK's TON scheme, which opens others if it pays again.

        Its Solana schemes have no close(): theirs is closed when they are collected."""
        for _, scheme in self._v2:
            close = getattr(scheme, "close", None)
            if callable(close):
                close()


def _exact_schemes(n: _X402Network, keys: KeyedSigner) -> _Schemes:
    """Make network n's exact schemes, signing with your signer for it, else with its key.

    A malformed key raises ValueError, whose message doesn't repeat the key."""
    schemes = _Schemes()
    client: Any = schemes  # the SDK's helpers only register on it
    try:
        signer = _signer(n, keys)
        if n.kind == "evm":
            from x402.mechanisms.evm.exact import register_exact_evm_client

            register_exact_evm_client(client, signer, networks=n.network)
        elif n.kind == "svm":
            from x402.mechanisms.svm.exact import register_exact_svm_client

            register_exact_svm_client(client, signer, networks=n.network, rpc_url=n.rpc)
        else:
            from x402.mechanisms.tvm.exact import ExactTvmClientScheme

            # a vault's TON wallet brings its own scheme: the vault signs the settlement it reads whole. It reads the
            # chain through toncenter as the SDK's signer does, so it takes the network's key and URL from the config
            if getattr(signer, "takes_provider", False):
                signer.api_key = signer.api_key or _toncenter_key(n, keys)
                if n.toncenter_url and not signer.provider_base_url:
                    signer.provider_base_url = n.toncenter_url.removesuffix("/").removesuffix("/api/v3")
            scheme = signer.scheme() if callable(getattr(signer, "scheme", None)) else ExactTvmClientScheme(signer)
            schemes.register(n.network, scheme)
    except ImportError as e:
        raise ImportError(f"{n.where} ({n.network}) needs the x402 SDK's {n.kind}: {pip('x402', n.kind)}") from e
    return schemes


def _signer(n: _X402Network, keys: KeyedSigner) -> Any:
    """Return the network's signer, of the x402 SDK's type for its family (EVM, SVM, TVM).

    Yours from x402_signers, else one that signs with the key held by name in the rails' keys."""
    if n.signer is not None:
        # a vault's EVM wallet reads the chain through the network's RPC, as a wallet made from a payer_key does
        reading = getattr(n.signer, "reading", None)
        return reading(n.rpc) if n.rpc and callable(reading) else n.signer
    return x402_signer(
        keys,
        x402_ref(n.network),
        n.network,
        rpc_url=n.rpc,
        toncenter_api_key=_toncenter_key(n, keys),
        toncenter_url=n.toncenter_url,
    )


def _toncenter_key(n: _X402Network, keys: KeyedSigner) -> str | None:
    """Return the API key the config gives the TON network for toncenter, wherever it's held; None without one."""
    return keys.secret(toncenter_ref(n.network)) if n.toncenter_key is not None else None


def _key_ring_of(
    receipt: RecordSigner | Held,
    networks: Iterable[_X402Network],
    tempo: Iterable[_Tempo],
    given: KeyedSigner | None,
    *,
    from_config: bool,
) -> tuple[KeyRing, RecordSigner]:
    """Return (the keys every rail signs through, the receipt signer).

    The config's own keys, its payer keys and its receipt key, are held in one LocalSigner. The keys it names as
    {"signer": "<ref>"} are held by the signer given to setup(keyed_signer=...). A malformed key fails here, before
    anything is paid."""
    from linkhash.core.signing import LocalSigner

    from .. import _key_material as material

    held, named, secrets = {}, {}, {}
    for n in networks:
        if isinstance(n.toncenter_key, Held):
            named[toncenter_ref(n.network)] = n.toncenter_key.ref
        elif n.toncenter_key is not None:
            secrets[toncenter_ref(n.network)] = n.toncenter_key
        if n.signer is not None:  # yours (x402_signers) or a vault's: the SDK's signer, as it was made
            continue
        ref, where = x402_ref(n.network), f"{n.where}.payer_key"
        if isinstance(n.key, Held):
            named[ref] = n.key.ref
        elif n.kind == "evm":
            held[ref] = material.evm_key(n.key, where)
        elif n.kind == "svm":
            held[ref] = material.svm_key(n.key, where)
        else:
            held[ref] = material.tvm_key(n.key, n.network, where)
    for t in tempo:
        if t.key is None:  # a vault holds it
            continue
        ref = tempo_ref(t.chain_id)
        if isinstance(t.key, Held):
            named[ref] = t.key.ref
        else:
            held[ref] = material.evm_key(t.key, f"{t.where}.payer_key")
    if isinstance(receipt, Held):
        named[RECEIPT] = receipt.ref
        ring = KeyRing(LocalSigner.keys_only(keys=held, secrets=secrets), given, named)
        return ring, receipt_signer(ring, RECEIPT)
    if from_config and isinstance(receipt, LocalSigner):  # held with the config's other keys
        local = LocalSigner(receipt.seed(), keys=held, secrets=secrets)
        return KeyRing(local, given, named), local
    return KeyRing(LocalSigner.keys_only(keys=held, secrets=secrets), given, named), receipt


def _batch_scheme(n: _X402Network, b: _Batch, keys: KeyedSigner) -> BatchSettlementEvmScheme:
    """Make the x402 SDK's batch-settlement scheme for network n, signing with n's signer.

    Made once and registered on each x402 client Rails makes, so the channels' running totals carry across them."""
    try:
        from x402.mechanisms.evm.batch_settlement.client import (
            BatchSettlementDepositPolicy,
            BatchSettlementEvmScheme,
            FileChannelStorageOptions,
            FileClientChannelStorage,
        )
        from x402.mechanisms.evm.batch_settlement.client.config import BatchSettlementEvmSchemeOptions
    except ImportError as e:
        raise ImportError(f"{n.where}.batch_settlement needs the x402 SDK's evm: {pip('x402', 'evm')}") from e
    signer = _signer(n, keys)
    policy = BatchSettlementDepositPolicy(deposit_multiplier=b.deposit_multiplier) if b.deposit_multiplier else None
    storage = None
    if b.storage is not None:
        storage = FileClientChannelStorage(FileChannelStorageOptions(directory=str(b.storage)))
    options = BatchSettlementEvmSchemeOptions(deposit_policy=policy, storage=storage, salt=b.salt, rpc_url=n.rpc)
    return BatchSettlementEvmScheme(signer, options)


def _tempo_method(t: _Tempo, vault: Vault | None = None, keys: KeyedSigner | None = None) -> ClientMethod:
    try:
        from mpp.methods.tempo import client as tempo
    except ImportError as e:
        raise ImportError(f"mpp.tempo needs pympp: {pip('pympp', 'tempo')}") from e
    if vault is not None and signs_for_agent(vault):  # the vault holds the payer's key: the account here holds none
        account = vault.tempo_account()
    elif t.key is None or keys is None:  # only with a vault that holds it, which setup() checked
        raise ValueError(f"{t.where}: no payer_key, and no vault that holds the paying key")
    else:
        account = tempo_account(keys, tempo_ref(t.chain_id))  # its key held by name in the key ring
    options: dict = {"account": account, "chain_id": t.chain_id, "currency": t.currency}
    if t.max_amount is not None:
        options.update(max_amount=str(t.max_amount), max_amount_decimals=t.decimals)
    if t.rpc:
        options["rpc_url"] = t.rpc
    return tempo.charge(**options)


def _attach_cards(signer: RecordSigner, issuer: _Issuer, caps: Cap | None, policy: Policies) -> Cards:
    """The issuer's SDK client, from its key, attached to Provo: what card.<issuer>.attach() returns."""
    if issuer.name == "stripe":
        try:
            import stripe as sdk
        except ImportError as e:
            raise ImportError(f"stripe.issuing needs Stripe's SDK: {pip('stripe')}") from e
        from ...rails.card import stripe as adapter

        if issuer.base_url:  # Stripe's API somewhere else (a stand-in's, say)
            client = sdk.StripeClient(issuer.key, base_addresses={"api": issuer.base_url})
        else:
            client = sdk.StripeClient(issuer.key)
        return adapter.attach(signer, client, policy=policy, **issuer.options, max_amount_per_payment=caps)
    try:
        import lithic as sdk
    except ImportError as e:
        raise ImportError(f"lithic needs Lithic's SDK: {pip('lithic')}") from e
    from ...rails.card import lithic as adapter

    if issuer.base_url:  # Lithic's API somewhere else (a stand-in's, say), in place of its environment's
        client = sdk.Lithic(api_key=issuer.key, base_url=issuer.base_url)
    elif issuer.options["environment"] == "sandbox":
        client = sdk.Lithic(api_key=issuer.key, environment="sandbox")
    else:
        client = sdk.Lithic(api_key=issuer.key, environment="production")
    options = issuer.options
    return adapter.attach(
        signer,
        client,
        policy=policy,
        issuing=options["issuing"],
        account=options["account"],
        max_amount_per_payment=caps,
    )
