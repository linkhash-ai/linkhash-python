"""x402's payment-identifier extension: where the seller declares it, each payment's id is its idempotency key (or,
for a key x402 won't take as an id, provo_ and the key's SHA-256), so a seller that drops repeated ids can't be paid
twice for one payment. Nothing is added where the seller declares nothing, a client's own extension stays, and
without the SDK's extensions extra payments go with no id. Offline, against the stub seller, with the SDK's client."""

import asyncio
import hashlib
import sys

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from x402 import x402Client, x402ClientSync
from x402.extensions.payment_identifier import (
    PAYMENT_IDENTIFIER,
    append_payment_identifier_to_extensions,
    declare_payment_identifier_extension,
)
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, verify
from linkhash.provo.rails.x402 import attach, payment

SIGNER = LocalSigner(bytes(range(32)))
FLAVOURS = pytest.mark.parametrize("flavour", ["requests", "httpx"])  # the sync client, and the async one


def client_for(flavour) -> x402Client | x402ClientSync:
    signer = EthAccountSigner(Account.create())
    if flavour == "httpx":
        return register_exact_evm_client(x402Client(), signer)
    return register_exact_evm_client(x402ClientSync(), signer)


def pay(url, key, flavour, client=None):
    client = client or client_for(flavour)
    if isinstance(client, x402ClientSync):  # requests: the sync client
        http = attach(SIGNER, client, policy=NO_POLICY)
        with payment(agent_name="test-agent", idempotency_key=key, prev_hash=None) as p:
            p.response = http.get(url)
        return p

    async_client = client  # httpx: the async one

    async def main():
        http = attach(SIGNER, async_client, policy=NO_POLICY, timeout=60)
        async with http:
            with payment(agent_name="test-agent", idempotency_key=key, prev_hash=None) as p:
                p.response = await http.get(url)
        return p

    return asyncio.run(main())


def declared(seller):
    seller.extensions = {PAYMENT_IDENTIFIER: declare_payment_identifier_extension()}


def sent_id(seller):
    extensions = seller.payloads[-1].extensions or {}
    return ((extensions.get(PAYMENT_IDENTIFIER) or {}).get("info") or {}).get("id")


@FLAVOURS
def test_a_seller_that_declares_it_gets_the_payment_s_key_as_its_id(seller, flavour):
    declared(seller)
    p = pay(seller.url, "trip-42_flight-out", flavour)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and seller.paid == 1
    assert sent_id(seller) == "trip-42_flight-out"  # the key itself: x402 takes it as an id
    assert verify([p.receipt.to_dict()], [SIGNER.public_key()]).ok


@FLAVOURS
def test_a_key_x402_won_t_take_as_an_id_goes_as_its_hash(seller, flavour):
    declared(seller)
    for key in ("k1", "trip-42/flight:out"):  # too short; characters an id can't have
        pay(seller.url, key, flavour)
        assert sent_id(seller) == "provo_" + hashlib.sha256(key.encode()).hexdigest()


def test_a_seller_that_declares_nothing_gets_no_id(seller):
    p = pay(seller.url, "trip-42_flight-out", "requests")
    assert p.receipt is not None
    assert p.receipt.status == "settled" and sent_id(seller) is None


def test_your_own_payment_identifier_extension_stays(seller):
    class Yours:  # an extension as the SDK declares one (ClientExtension): no hooks of its own
        key, hooks, transport_hooks = PAYMENT_IDENTIFIER, None, None

        def enrich_payment_payload(self, payment_payload, payment_required):
            payload = payment_payload
            extensions = dict(payload.extensions or {})
            extensions.setdefault(PAYMENT_IDENTIFIER, payment_required.extensions[PAYMENT_IDENTIFIER])
            append_payment_identifier_to_extensions(extensions, "yours_0123456789abcdef")
            return payload.model_copy(update={"extensions": extensions})

    declared(seller)
    client = client_for("requests")
    client.register_extension(Yours())
    pay(seller.url, "trip-42_flight-out", "requests", client)
    assert sent_id(seller) == "yours_0123456789abcdef"


def test_without_the_sdk_s_extensions_extra_payments_go_with_no_id(seller, monkeypatch):
    monkeypatch.setitem(sys.modules, "x402.extensions.payment_identifier", None)  # its import fails, as without it
    seller.extensions = {PAYMENT_IDENTIFIER: {"info": {"required": False}}}
    client = client_for("requests")
    p = pay(seller.url, "trip-42_flight-out", "requests", client)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and sent_id(seller) is None
    assert client.get_extensions() == []
