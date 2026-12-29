"""pay(store=…) and apay(store=…): where a chain several payments add to at once is kept. Each receipt is linked
after the store's newest and kept there, sealed again if the chain moved first, and only then countersigned by its
vault, over its hash as kept. prev_hash or a store, never both."""

import asyncio
import logging
import threading

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")  # pays over x402

from linkhash.core import record_hash
from linkhash.core.signing import verify_signature
from linkhash.core.vault import check_countersignature
from support.policy_engine_stand_in import PolicyEngine
from support.receipt_store import AwaitedStore, MemoryStore
from support.values import present
from support.vault_stand_in import StandInVault
from x402 import x402ClientSync

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault
from linkhash.provo.rails import x402

SEED = bytes(range(32))
NET = "eip155:84532"
EARLIER = "sha256:" + "ee" * 32  # the newest receipt the store holds before the payment


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=LocalSigner(SEED))
    yield e
    e.close()


@pytest.fixture
def stand_in():
    v = StandInVault()
    yield v
    v.close()


@pytest.fixture
def rails(engine, stand_in, tmp_path, monkeypatch):
    """The rails one payment goes over: the engine's policy, the stand-in vault holding the key; and that policy."""
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    monkeypatch.chdir(tmp_path)
    limits = policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )
    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet")
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    return provo.setup(config, x402_signers=keys.x402_signers([NET]), vault=keys, policy=limits), limits


def settled_on(receipt: dict, stand_in) -> None:
    """The receipt carries the vault's settled countersignature, over its own hash, outside it."""
    [settled] = receipt["countersignatures"]
    assert check_countersignature(settled, stand_in.public_key, receipt_hash=receipt["receiptHash"]) is None
    assert record_hash(receipt) == receipt["receiptHash"]


def test_a_payment_takes_prev_hash_or_a_store_never_both(rails, seller):
    via, limits = rails
    with pytest.raises(ValueError, match="prev_hash or store, not both"):
        provo.pay(seller.url, rails=via, idempotency_key="k-1", prev_hash=None, store=MemoryStore())
    with pytest.raises(TypeError, match="prev_hash"):
        provo.pay(seller.url, rails=via, idempotency_key="k-1")
    assert seller.paid == 0


def test_a_store_that_isn_t_one_or_rails_with_no_receipt_key_pay_nothing(rails, seller):
    """Catches money moved whose receipt then can't be kept: found out only once the payment is made."""
    via, limits = rails
    with pytest.raises(TypeError, match="store: a ReceiptStore"):
        provo.pay(seller.url, rails=via, idempotency_key="k-1", store=[])  # pyright: ignore[reportArgumentType]
    client = x402ClientSync()
    session = x402.attach(LocalSigner(SEED), client, policy=limits)
    with pytest.raises(ValueError, match=r"rails from provo.setup\(\)"):
        provo.pay(seller.url, rails=[session], idempotency_key="k-1", store=MemoryStore(), agent_name="a")
    assert seller.paid == 0


def test_its_receipt_is_kept_after_the_store_s_newest_then_countersigned_there(rails, seller, stand_in):
    via, limits = rails
    store = MemoryStore(newest=EARLIER)
    p = provo.pay(seller.url, rails=via, idempotency_key="k-1", store=store)
    [kept] = store.kept()
    assert kept["prevReceiptHash"] == EARLIER and present(p.receipt).to_dict() == kept
    settled_on(kept, stand_in)
    assert [r["receiptId"] for r in store.countersigned_seen] == [kept["receiptId"]]
    assert verify_signature(LocalSigner(SEED).public_key(), kept["receiptHash"].encode(), kept["signature"])


def test_a_chain_that_moved_has_the_receipt_sealed_again_and_the_vault_countersigns_it_as_kept(rails, seller, stand_in):
    via, limits = rails
    store = MemoryStore(newest=EARLIER, moves=2)  # two other payments get onto the chain first
    p = provo.pay(seller.url, rails=via, idempotency_key="k-1", store=store)
    [kept] = store.kept()
    assert kept["prevReceiptHash"] == store.chain[-2]["receiptHash"] != EARLIER  # linked after the others
    [appended] = store.appended  # kept once, linked onto its newest: unsigned, while the store held its lock
    assert appended["receiptHash"] == kept["receiptHash"] and "signature" not in appended
    [signed] = store.signed_seen  # then signed, over the hash it was kept under
    assert verify_signature(LocalSigner(SEED).public_key(), signed["receiptHash"].encode(), signed["signature"])
    settled_on(kept, stand_in)
    [asked] = stand_in.countersign  # once, and for the receipt as kept
    assert asked["receipt"]["receiptHash"] == kept["receiptHash"] == present(p.receipt).receipt_hash


def test_a_receipt_the_store_couldn_t_keep_is_never_answered_as_kept(rails, seller, stand_in):
    via, limits = rails

    class Broken(MemoryStore):
        def append(self, link):
            raise OSError("the database is down")

    with pytest.raises(provo.ReceiptNotKept) as raised:
        provo.pay(seller.url, rails=via, idempotency_key="k-1", store=Broken())
    assert present(present(raised.value.payment).receipt).status == "settled"  # the payment it records stands
    assert stand_in.countersign == []  # nothing kept: nothing countersigned


def test_a_receipt_linked_but_not_signed_is_never_answered_as_kept(rails, seller, stand_in):
    via, limits = rails

    class SignedNotKept(MemoryStore):
        def signed(self, receipt):
            raise OSError("the database is down")

    store = SignedNotKept(newest=EARLIER, moves=1)
    with pytest.raises(provo.ReceiptNotKept):
        provo.pay(seller.url, rails=via, idempotency_key="k-1", store=store)
    [linked] = store.kept()  # kept unsigned, linked: the store's to sign later, its hash standing
    assert "signature" not in linked and linked["receiptHash"] == record_hash(linked)
    assert stand_in.countersign == []


def test_apay_keeps_then_countersigns_the_same_way(rails, seller, stand_in):
    via, limits = rails
    store = MemoryStore(moves=1)
    p = asyncio.run(provo.apay(seller.url, rails=via, idempotency_key="k-1", store=store))
    [kept] = store.kept()
    assert kept["prevReceiptHash"] == store.chain[0]["receiptHash"]
    settled_on(kept, stand_in)
    assert (
        [a["receipt"]["receiptHash"] for a in stand_in.countersign]
        == [kept["receiptHash"]]
        == [present(p.receipt).receipt_hash]
    )


def cancelled_once_sent(seller, paying, cancel) -> None:
    """Run the apay() call as a task, and cancel it (as cancel does) once the seller holds its paid request."""
    seller.gate = threading.Barrier(2)

    async def run():
        task = asyncio.create_task(paying())
        while not seller.paid:
            await asyncio.sleep(0.01)
        with pytest.raises(asyncio.CancelledError):
            await cancel(task)

    try:
        asyncio.run(run())
    finally:
        seller.gate.wait(5)  # the seller's held request goes on


async def cancel_now(task) -> None:
    task.cancel()
    await task


def test_apay_cancelled_once_the_payment_is_sent_still_signs_and_keeps_its_receipt(rails, seller, stand_in):
    """The caller's task is cancelled while the seller holds the paid request: the receipt its block made is
    linked after the store's newest, kept and signed there, and the cancellation is what the caller gets. Catches a
    receipt of a sent payment that only a returned or failed call would finish."""
    via, limits = rails
    store = AwaitedStore(newest=EARLIER, moves=1)
    cancelled_once_sent(
        seller, lambda: provo.apay(seller.url, rails=via, idempotency_key="k-1", store=store), cancel_now
    )
    assert seller.paid == 1
    [kept] = store.kept()
    assert kept["outcome"]["status"] == "settlement_unknown"  # sent, and no reply seen: resolve it, never pay again
    assert kept["prevReceiptHash"] == store.chain[-2]["receiptHash"] and record_hash(kept) == kept["receiptHash"]
    assert verify_signature(LocalSigner(SEED).public_key(), kept["receiptHash"].encode(), kept["signature"])
    assert [r["receiptId"] for r in store.signed_seen] == [kept["receiptId"]]


def test_a_store_that_fails_a_cancelled_payment_leaves_the_cancellation_raised(rails, seller, stand_in, caplog):
    """Catches ReceiptNotKept (or the store's own error) raised in place of the CancelledError the caller awaits."""
    via, limits = rails

    class Broken(MemoryStore):
        def append(self, link):
            raise OSError("the database is down")

    store = Broken()
    with caplog.at_level(logging.ERROR, logger="linkhash.provo"):
        cancelled_once_sent(
            seller, lambda: provo.apay(seller.url, rails=via, idempotency_key="k-1", store=store), cancel_now
        )
    assert store.kept() == [] and "couldn't finish the receipts" in caplog.text


def test_apay_cancelled_while_its_receipt_is_being_kept_keeps_and_countersigns_it_first(rails, seller, stand_in):
    """The payment settled, and the caller's task is cancelled while the store is appending its receipt: the receipt
    is kept, signed and countersigned all the same, and then the cancellation is raised. Catches finishing that a
    cancellation can itself stop, leaving a settled payment with no receipt, or one kept unsigned."""
    via, limits = rails

    class Slow(AwaitedStore):
        appending = False

        async def aappend(self, link):
            self.appending = True
            await asyncio.sleep(0.1)
            return await super().aappend(link)

    store = Slow(moves=1)

    async def cancelled_while_appending():
        task = asyncio.create_task(provo.apay(seller.url, rails=via, idempotency_key="k-1", store=store))
        while not store.appending:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled_while_appending())
    [kept] = store.kept()
    assert kept["outcome"]["status"] == "settled"
    assert [r["receiptId"] for r in store.signed_seen] == [kept["receiptId"]]
    settled_on(kept, stand_in)
    assert [a["receipt"]["receiptHash"] for a in stand_in.countersign] == [kept["receiptHash"]]


def test_without_a_store_the_receipt_is_countersigned_as_sealed(rails, seller, stand_in):
    via, limits = rails
    p = provo.pay(seller.url, rails=via, idempotency_key="k-1", prev_hash=EARLIER)
    r = present(p.receipt).to_dict()
    assert r["prevReceiptHash"] == EARLIER
    settled_on(r, stand_in)
