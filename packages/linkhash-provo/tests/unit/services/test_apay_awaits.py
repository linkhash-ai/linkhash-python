"""apay() with a policy engine and a vault given by their addresses: the engine's verdict, the vault's check before
the payment is sent and its settled countersignature are awaited, so the event loop the payment is made on goes on with
its other work while each of them takes its time; several payments on one loop wait on the services together, not one
after another. Its receipt is the one pay() makes: decided by the engine, checked and countersigned by the vault.
A receipt key that says how it is awaited (asign: a key in a vault, a KMS) signs each receipt awaited, once its
payment's block has ended and before it is kept; a store that says how it is awaited is awaited too. Against a
stand-in engine and vault over HTTP, each slow to answer."""

import asyncio
import time

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")  # pays over x402

from linkhash.core import record_hash
from linkhash.core.signing import verify_signature
from linkhash.core.vault import check_countersignature
from support.policy_engine_stand_in import PolicyEngine
from support.receipt_store import AwaitedStore
from support.values import present
from support.vault_stand_in import StandInVault

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault

SEED = bytes(range(32))
NET = "eip155:84532"
EARLIER = "sha256:" + "ee" * 32
SLOW = 0.2  # seconds the engine takes over a verdict, and the vault over a check and a countersignature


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


async def turns_while(paying) -> tuple[list, int]:
    """(what the payments made, how many times other work on the same loop got its turn meanwhile)."""
    turns = 0

    async def other_work():
        nonlocal turns
        while True:
            await asyncio.sleep(0.01)
            turns += 1

    working = asyncio.create_task(other_work())
    try:
        return await asyncio.gather(*paying), turns
    finally:
        working.cancel()


def test_its_receipt_is_decided_checked_and_countersigned_as_pay_s_is(rails, seller, engine, stand_in):
    via, limits = rails
    p = asyncio.run(provo.apay(seller.url, rails=via, idempotency_key="k-1", prev_hash=EARLIER))
    r = present(p.receipt).to_dict()
    assert (r["outcome"]["status"], r["prevReceiptHash"]) == ("settled", EARLIER)
    [decision] = [d for d in r["verdict"]["decisions"] if d.get("decisionToken")]
    assert (decision["kind"], decision["policyMode"]) == ("allow", "enforce")
    assert len(engine.evaluated) == len(stand_in.authorized) == len(stand_in.checked) == 1
    [settled] = r["countersignatures"]
    assert check_countersignature(settled, stand_in.public_key, receipt_hash=r["receiptHash"]) is None
    assert record_hash(r) == r["receiptHash"]


def test_the_loop_goes_on_while_the_engine_and_the_vault_take_their_time(rails, seller, engine, stand_in):
    via, limits = rails
    engine.slow = stand_in.slow = SLOW

    async def paid():
        pay = provo.apay(seller.url, rails=via, idempotency_key="k-1", prev_hash=EARLIER)
        return await turns_while([pay])

    [p], turns = asyncio.run(paid())
    assert p.receipt.to_dict()["outcome"]["status"] == "settled"
    # the verdict, the check and the countersignature took 0.6 seconds between them: a loop held for them gives
    # other work no turn in that time
    assert turns >= 30


def test_payments_on_one_loop_wait_on_the_services_together(rails, seller, engine, stand_in):
    via, limits = rails
    engine.slow = stand_in.slow = SLOW

    async def paid():
        began = time.monotonic()
        made, _ = await turns_while(
            [provo.apay(seller.url, rails=via, idempotency_key=f"k-{n}", prev_hash=EARLIER) for n in range(4)]
        )
        return made, time.monotonic() - began

    made, took = asyncio.run(paid())
    assert [p.receipt.to_dict()["outcome"]["status"] for p in made] == ["settled"] * 4
    assert took < 4 * 3 * SLOW * 0.75  # one after another, the four would take 2.4 seconds on the services alone


class KeyElsewhere:
    """A receipt key held somewhere that takes a while to sign (a vault, a KMS): it says how it is awaited. Its
    sign() on an event loop's thread would hold the loop for that while, and says so."""

    kind = "remote"

    def __init__(self, seed: bytes, takes: float):
        self._key, self._takes, self.awaited = LocalSigner(seed), takes, 0
        self.fingerprint = self._key.fingerprint

    def public_key(self):
        return self._key.public_key()

    def sign(self, message: bytes) -> bytes:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return self._key.sign(message)
        raise AssertionError("the receipt key signed on the event loop's thread: it would hold the loop")

    async def asign(self, message: bytes) -> bytes:
        await asyncio.sleep(self._takes)
        self.awaited += 1
        return self._key.sign(message)


@pytest.fixture
def rails_with_a_key_elsewhere(engine, stand_in, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    limits = policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )
    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet")
    key = KeyElsewhere(SEED, SLOW)
    config = {"agent": {"name": "a"}, "x402": {"networks": [{"network": NET}]}}
    rails = provo.setup(config, signer=key, x402_signers=keys.x402_signers([NET]), vault=keys, policy=limits)
    return rails, limits, key


def test_a_receipt_key_and_a_store_that_say_how_they_are_awaited_are_awaited(
    rails_with_a_key_elsewhere, seller, stand_in
):
    via, limits, key = rails_with_a_key_elsewhere
    store = AwaitedStore(moves=1)  # the chain moves under the payment: its receipt is linked again, and signed again

    async def paid():
        return await turns_while([provo.apay(seller.url, rails=via, idempotency_key="k-1", store=store)])

    [p], turns = asyncio.run(paid())
    [kept] = store.kept()
    assert kept["receiptHash"] == p.receipt.receipt_hash and kept["prevReceiptHash"] == store.chain[0]["receiptHash"]
    assert verify_signature(key.public_key(), kept["receiptHash"].encode(), kept["signature"])
    assert record_hash(kept) == kept["receiptHash"]
    [settled] = kept["countersignatures"]
    assert check_countersignature(settled, stand_in.public_key, receipt_hash=kept["receiptHash"]) is None
    assert key.awaited == 2  # as its block ended, and again once linked onto the chain that had moved
    assert turns >= 2 * SLOW / 0.01 * 0.5  # the loop went on while the key took its time


def test_without_a_store_a_receipt_key_that_says_how_it_is_awaited_is_awaited(rails_with_a_key_elsewhere, seller):
    via, limits, key = rails_with_a_key_elsewhere
    p = asyncio.run(provo.apay(seller.url, rails=via, idempotency_key="k-1", prev_hash=EARLIER))
    r = present(p.receipt).to_dict()
    assert (r["outcome"]["status"], r["prevReceiptHash"], key.awaited) == ("settled", EARLIER, 1)
    assert verify_signature(key.public_key(), r["receiptHash"].encode(), r["signature"])
    assert len(r["countersignatures"]) == 1


def test_a_seller_that_can_t_be_reached_is_no_payment_and_says_why(rails, engine, stand_in):
    """Nothing answered, so nothing was asked to be paid: no decision, no receipt, nothing signed. The payment says
    what ended it (error), isn't ok, and raise_for_status() raises that error, so a caller that reads only the receipt
    is the one that hears nothing. Catches a receipt made, or an engine or vault asked, for a seller nobody reached."""
    import socket

    via, limits = rails
    with socket.socket() as taken:  # a port nothing listens on
        taken.bind(("127.0.0.1", 0))
        nowhere = f"http://127.0.0.1:{taken.getsockname()[1]}/data"
    for paying in (provo.pay, lambda *a, **k: asyncio.run(provo.apay(*a, **k))):
        p = paying(nowhere, rails=via, idempotency_key="k-1", prev_hash=EARLIER)
        assert (p.receipt, p.receipts, p.ok) == (None, [], False) and p.error is not None
        with pytest.raises(type(p.error)):
            p.raise_for_status()
    assert engine.evaluated == [] and stand_in.authorized == [] and stand_in.checked == []


def test_an_engine_that_can_t_answer_is_no_decision_and_the_same_key_pays_once_it_can(rails, seller, engine, stand_in):
    """Awaited as pay() asks it: the engine down is policy_unavailable (failed, retry_later), nothing signed and no
    decision of the engine's on the receipt; up again, the same idempotency key pays. Catches an outage recorded as a
    policy's refusal on the awaited path, or a vault asked for a payment nobody decided."""
    via, limits = rails
    engine.down = True
    with pytest.raises(provo.PolicyUnavailable) as stopped:  # raised as a refusal is, the payment on it
        asyncio.run(provo.apay(seller.url, rails=via, idempotency_key="k-1", prev_hash=EARLIER))
    r = present(present(stopped.value.payment).receipt).to_dict()
    assert (r["outcome"]["status"], r["outcome"]["error"]["code"]) == ("failed", "policy_unavailable")
    assert r["outcome"]["error"]["retryAction"] == "retry_later"
    assert not [d for d in (r["verdict"] or {}).get("decisions") or () if d.get("policyMode") == "enforce"]
    assert stand_in.authorized == [] and limits.held == {}
    engine.down = False
    again = asyncio.run(provo.apay(seller.url, rails=via, idempotency_key="k-1", prev_hash=r["receiptHash"]))
    assert present(again.receipt).to_dict()["outcome"]["status"] == "settled" and len(stand_in.authorized) == 1
