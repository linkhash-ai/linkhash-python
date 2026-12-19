"""What apay()'s clients send to sellers through (setup(…, connections=…), _connections.py): given connections that
keep a pool, the calls on one event loop reuse their connections to a seller, the unpaid first request's included,
and a call's clients closing leaves the pool open; given none, each call opens its own. Against the
stand-in seller over HTTP/1.1, which keeps a connection open as a real seller's server does and counts them."""

import asyncio

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")  # pays over x402, with its httpx

import httpx
from support.policy_engine_stand_in import PolicyEngine
from support.values import present
from support.vault_stand_in import StandInVault
from support.x402_seller import StubSeller

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault

SEED = bytes(range(32))
NET = "eip155:84532"


class Kept:
    """The least a pool can be: one transport for the loop, lent to each client, never closed by one."""

    def __init__(self):
        self.pool, self.lent_times = httpx.AsyncHTTPTransport(), 0

    def lent(self):
        self.lent_times += 1
        pool = self.pool

        class Lent(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return await pool.handle_async_request(request)

            async def aclose(self):
                return None

        return Lent()


@pytest.fixture
def seller():
    s = StubSeller(keep_alive=True)
    yield s
    s.server.shutdown()
    s.server.server_close()  # shutdown() alone leaves its listening socket open (and its port taken) until collected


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


def rails_with(engine, stand_in, tmp_path, monkeypatch, connections=None):
    (tmp_path / "keys").mkdir(exist_ok=True)
    (tmp_path / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    monkeypatch.chdir(tmp_path)
    limits = policy(url=engine.url, enrollment_token=engine.token(), instance_key=tmp_path / "instance.json",
                    instrument="research-wallet")  # fmt: skip
    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet")
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    signers = keys.x402_signers([NET])
    rails = provo.setup(config, x402_signers=signers, vault=keys, connections=connections, policy=limits)
    return rails, limits


def paid(rails, limits, seller, times: int, kept: Kept | None = None) -> list[str]:
    """The statuses of times payments to the seller, made one after another on one event loop; kept: the pool they
    were lent, closed on that loop once they are done (its connections with it)."""

    async def all_of_them():
        made = []
        for n in range(times):
            p = await provo.apay(seller.url, rails=rails, idempotency_key=f"k-{n}", prev_hash=None)
            made.append(present(p.receipt).to_dict()["outcome"]["status"])
        if kept is not None:
            await kept.pool.aclose()
        return made

    return asyncio.run(all_of_them())


def test_calls_on_one_loop_reuse_their_connections_to_a_seller(engine, stand_in, seller, tmp_path, monkeypatch):
    kept = Kept()
    rails, limits = rails_with(engine, stand_in, tmp_path, monkeypatch, connections=kept)
    assert paid(rails, limits, seller, 3, kept) == ["settled"] * 3
    assert seller.connections == 1  # the unpaid request and the paid one, three times: one connection
    assert kept.lent_times >= 3  # each call's clients were lent the pool, and none closed it


def test_without_connections_each_call_opens_its_own(engine, stand_in, seller, tmp_path, monkeypatch):
    rails, limits = rails_with(engine, stand_in, tmp_path, monkeypatch)
    assert paid(rails, limits, seller, 3) == ["settled"] * 3
    assert seller.connections >= 3
