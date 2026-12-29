"""provo.setup(): every rail's clients from one config (a JSON file, or a dict), its keys read from files, JSON
fields or environment variables, for provo.pay / quote / apay / aquote (rails=rails). Offline, against the stub
sellers."""

import asyncio
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from eth_account import Account
from support.mpp_seller import StubMppSeller, payer
from support.sdks import needs
from support.values import present
from support.x402_seller import OTHER, USDC

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, QuoteStatus, policy, verify

if TYPE_CHECKING:
    from x402.mechanisms.tvm import ClientTvmSigner

SEED = bytes(range(32))
EVM_KEY = "0x" + "4c" * 32
PATH_USD = "0x20c0000000000000000000000000000000000000"
NET = "eip155:84532"


@pytest.fixture
def mpp_seller():
    s = StubMppSeller()
    yield s
    s.close()


def keys(folder):
    """The agent's seed and a payer's key, each in its own file, as a reader keeps them."""
    (folder / "keys").mkdir(exist_ok=True)
    (folder / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    (folder / "keys" / "evm.key").write_text(EVM_KEY + "\n")


def config(**more):
    """A config as a dict, with x402 on Base Sepolia and the keys in files."""
    return {
        "agent": {"name": "trip-agent", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET, "payer_key": "keys/evm.key"}]},
        **more,
    }


def test_a_config_file_sets_up_x402_and_pay_takes_it(seller, tmp_path, monkeypatch):
    keys(tmp_path)
    (tmp_path / "provo.json").write_text(
        """{
  "$schema": "../specs/provo-config.schema.json",
  "agent": {"name": "trip-agent", "receipt_signing_key": "keys/agent.seed"},
  "x402": {"networks": [{"network": "eip155:84532", "payer_key": "keys/evm.key"}]}
}"""
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # its paths are read from the config file's folder, not from here
    rails = provo.setup(tmp_path / "provo.json", policy=NO_POLICY)
    q = provo.quote(seller.url, rails=rails)
    p = provo.pay(seller.url, rails=rails, idempotency_key="k1", prev_hash=None)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert q.status is QuoteStatus.OFFERED and p.rail == "x402" and r["outcome"]["status"] == "settled"
    assert r["agent"]["name"] == "trip-agent" and r["agent"]["keyFingerprint"] == LocalSigner(SEED).fingerprint
    assert verify([r], [LocalSigner(SEED).public_key()]).ok
    assert (
        present(
            provo.pay(seller.url, rails=rails, agent_name="other", idempotency_key="k2", prev_hash=None).receipt
        ).to_dict()["agent"]["name"]
        == "other"
    )  # yours, when you give one
    assert rails.list_rails() == [
        {"rail": "x402", "status": "configured", "networks": [NET], "channels": []},
        {"rail": "mpp", "status": "unconfigured", "networks": [], "channels": []},
        {"rail": "acp", "status": "unconfigured", "networks": []},
        {"rail": "ucp", "status": "unconfigured", "networks": [], "transports": []},
        {"rail": "card", "status": "unconfigured", "networks": [], "issuers": []},
    ]
    assert rails.x402 is not None and seller.paid == 2


def test_keys_come_from_a_file_a_json_field_or_the_environment(seller, tmp_path, monkeypatch):
    (tmp_path / "wallets.json").write_text(json.dumps({"evm_payer": {"key": EVM_KEY, "address": "0x…"}}))
    monkeypatch.setenv("AGENT_SEED", SEED.hex())
    monkeypatch.chdir(tmp_path)  # a dict's relative paths: from the current folder
    rails = provo.setup(
        {
            "agent": {"name": "a", "receipt_signing_key": {"env": "AGENT_SEED"}},
            "x402": {"networks": [{"network": NET, "payer_key": {"file": "wallets.json", "field": "evm_payer.key"}}]},
        },
        policy=NO_POLICY,
    )
    assert rails.signer.fingerprint == LocalSigner(SEED).fingerprint
    assert present(provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None).receipt).status == "settled"


def test_a_key_file_s_path_may_come_from_the_environment(seller, tmp_path, monkeypatch):
    """{"file": {"env": ...}}: the file an environment variable names, with or without a field, so a config you
    share names no path of yours. A relative path there is read as the shell gives it: from the current folder, not
    the config's."""
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "wallets.json").write_text(json.dumps({"evm_payer": {"key": EVM_KEY}}))
    (secrets / "agent.seed").write_text(SEED.hex())
    app = tmp_path / "app"
    app.mkdir()
    payer_key = {"file": {"env": "WALLETS"}, "field": "evm_payer.key"}
    shared = {
        "agent": {"name": "a", "receipt_signing_key": {"file": {"env": "AGENT_SEED_FILE"}}},
        "x402": {"networks": [{"network": NET, "payer_key": payer_key}]},
    }
    (app / "provo.json").write_text(json.dumps(shared))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENT_SEED_FILE", str(secrets / "agent.seed"))
    monkeypatch.setenv("WALLETS", "secrets/wallets.json")  # from the current folder: app/secrets has none
    rails = provo.setup(app / "provo.json", policy=NO_POLICY)
    assert rails.signer.fingerprint == LocalSigner(SEED).fingerprint
    assert present(provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None).receipt).status == "settled"
    monkeypatch.delenv("WALLETS")
    with pytest.raises(
        ValueError, match=r"payer_key: the environment variable WALLETS isn't set \(it names the file\)"
    ):
        provo.setup(app / "provo.json", policy=NO_POLICY)


def test_a_section_of_your_own_is_skipped(tmp_path, monkeypatch):
    """A top-level section named x-... is yours (an app's own settings): setup() reads none of it. Named otherwise,
    or anywhere else, an unknown key is still refused."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    mine = {"shop": {"secret_key": {"env": "PROVO_UNSET_FOR_TEST"}}, "port": 8402}  # never read, so never checked
    rails = provo.setup(config(**{"x-travel-agent": mine, "x-notes": "anything"}), policy=NO_POLICY)
    assert [r["rail"] for r in rails.list_rails() if r["status"] == "configured"] == ["x402"]
    with pytest.raises(ValueError, match="the config: unknown y-travel-agent .*sections of your own named x-"):
        provo.setup(config(**{"y-travel-agent": mine}), policy=NO_POLICY)
    inside = config()
    inside["x402"]["x-notes"] = "here"
    with pytest.raises(ValueError, match="x402: unknown x-notes"):
        provo.setup(inside, policy=NO_POLICY)


def test_your_own_signer_takes_the_place_of_the_receipt_signing_key(tmp_path, monkeypatch):
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    mine = LocalSigner.generate()
    cfg = config()
    del cfg["agent"]["receipt_signing_key"]
    assert provo.setup(cfg, policy=NO_POLICY, signer=mine).signer is mine


SECRET = "0x" + "9e" * 32  # a key that must never show up in an error


@pytest.mark.parametrize(
    "change, raised, says",
    [
        (lambda c: c.update(network="eip155:84532") or c, ValueError, "unknown network"),
        (lambda c: c["agent"].pop("name") and c, ValueError, "agent.name"),
        (lambda c: c.update(preferred_rails=["card"]) or c, ValueError, "preferred_rails"),
        (
            lambda c: c.update(x402={"networks": [{"network": "cosmos:hub", "payer_key": "keys/evm.key"}]}) or c,
            ValueError,
            "eip155 (EVM), solana and tvm",
        ),
        (
            lambda c: c.update(x402={"networks": [{"network": NET}]}) or c,
            ValueError,
            "payer_key: the paying wallet's key",
        ),
        (
            lambda c: c.update(x402={"networks": [{"network": NET, "payer_key": "keys/none.key"}]}) or c,
            ValueError,
            "can't read",
        ),
        (
            lambda c: (
                c.update(x402={"networks": [{"network": NET, "payer_key": {"env": "PROVO_UNSET_FOR_TEST"}}]}) or c
            ),
            ValueError,
            "PROVO_UNSET_FOR_TEST isn't set",
        ),
        (
            lambda c: (
                c.update(
                    x402={"networks": [{"network": NET, "payer_key": {"file": "keys/secret.json", "field": "a.b"}}]}
                )
                or c
            ),
            ValueError,
            "has no a.b",
        ),
        (
            lambda c: c.update(x402={"networks": [{"network": NET, "payer_key": "keys/bad.key"}]}) or c,
            ValueError,
            "isn't an EVM payer's key",
        ),
        (
            lambda c: (
                c.update(x402={"networks": [{"network": NET, "payer_key": "keys/evm.key", "toncenter_api_key": "x"}]})
                or c
            ),
            ValueError,
            "TON networks only",
        ),
        (
            lambda c: c.update(x402={"networks": [{"network": "tvm:-3", "payer_key": "keys/evm.key"}]}) or c,
            ValueError,
            "toncenter",
        ),
        (
            lambda c: c.update(x402={"networks": [{"network": NET, "payer_key": "keys/evm.key"}] * 2}) or c,
            ValueError,
            "each network once",
        ),
        (lambda c: c.update(x402={"networks": []}) or c, ValueError, "sets up no rail"),
        (
            lambda c: c.update(x402={"networks": [{"network": NET, "payer_key": {"file": {"path": "k"}}}]}) or c,
            ValueError,
            'payer_key: a file that holds it ("keys/evm.key")',
        ),
        (lambda c: c["agent"].update(receipt_signing_key="keys/short.seed") or c, ValueError, "32 bytes"),
    ],
)
def test_what_setup_refuses_it_names_never_saying_a_key(tmp_path, monkeypatch, change, raised, says):
    keys(tmp_path)
    (tmp_path / "keys" / "short.seed").write_text("4c" * 31)  # 31 bytes: not a seed
    (tmp_path / "keys" / "bad.key").write_text(SECRET[:-6] + "zzzzzz")  # not hex: no EVM key
    (tmp_path / "keys" / "secret.json").write_text(json.dumps({"a": {"c": SECRET}}))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(raised) as e:
        provo.setup(change(config()), policy=NO_POLICY)
    assert says in str(e.value) and SECRET[2:12] not in str(e.value) and "4c4c4c4c" not in str(e.value)
    assert e.value.__cause__ is None or isinstance(e.value, ImportError)  # nothing chained that could say more


def test_mpp_methods_of_your_own_take_the_place_of_tempo(tmp_path, monkeypatch):
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    tempo = {"tempo": [{"chain_id": 42431, "payer_key": "keys/evm.key", "token_address": PATH_USD}]}
    with pytest.raises(ValueError, match="give one or the other"):
        provo.setup(config(mpp=tempo), policy=NO_POLICY, mpp_methods=lambda: [payer()])
    with pytest.raises(TypeError, match="a function"):
        provo.setup(config(), policy=NO_POLICY, mpp_methods=[payer()])  # pyright: ignore[reportArgumentType]


def test_without_the_x402_sdk_setup_says_to_install_it_as_the_guide_does(tmp_path, monkeypatch):
    """Without the x402 SDK, setup() says what to install for the networks its config names as the guide's install
    line says it: pinned, and with extensions, which each payment's id needs (without it, x402 pays with none).
    Catches a hint left unpinned, or one without an extra the payments need."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "x402", None)  # its import fails, as without it
    hint = r'^x402\.networks needs the x402 SDK: pip install "x402\[httpx,requests,evm,extensions\]==\d+\.\d+\.\d+"$'
    with pytest.raises(ImportError, match=hint):
        provo.setup(config(), policy=NO_POLICY)


def test_apay_makes_its_async_clients_for_each_call(seller, mpp_seller, tmp_path, monkeypatch):
    """Each asyncio.run() is its own event loop, and an httpx client belongs to one: apay(rails=rails) makes the
    async clients for its call, so a sync app may run one payment after another, each in a loop of its own."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    made = []
    rails = provo.setup(config(), policy=NO_POLICY, mpp_methods=lambda: made.append(1) or [payer()])

    def apay(url, key):
        return asyncio.run(provo.apay(url, rails=rails, idempotency_key=key, prev_hash=None))

    first, second, data = apay(mpp_seller.url, "m1"), apay(mpp_seller.url, "m2"), apay(seller.url, "x1")
    assert (first.rail, second.rail, data.rail) == ("mpp", "mpp", "x402")
    assert {present(p.receipt).status for p in (first, second, data)} == {"settled"} and len(made) == 3
    q = asyncio.run(provo.aquote(mpp_seller.url, rails=rails))
    assert q.status is QuoteStatus.OFFERED and q.rail == "mpp"
    assert mpp_seller.paid == 2


def test_pay_given_rails_is_apay_run_to_completion_mpp_among_its_rails(seller, mpp_seller, tmp_path, monkeypatch):
    """pay() given rails runs apay() to completion, so it pays what apay() pays, MPP among
    them: from sync code, and from code that already runs an event loop (on a thread of its own). Catches a pay()
    that turns MPP away, so a sync agent and an async one could pay different rails."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    rails = provo.setup(config(), policy=NO_POLICY, mpp_methods=lambda: [payer()])
    paid = provo.pay(mpp_seller.url, rails=rails, idempotency_key="m1", prev_hash=None)

    async def from_async_code():
        return provo.pay(mpp_seller.url, rails=rails, idempotency_key="m2", prev_hash=None)

    with pytest.warns(RuntimeWarning, match=r"pay\(\) was called on a running event loop"):  # it says to await apay()
        inside = asyncio.run(from_async_code())
    assert (paid.rail, inside.rail) == ("mpp", "mpp")
    assert {present(p.receipt).status for p in (paid, inside)} == {"settled"} and mpp_seller.paid == 2
    assert provo.pay(seller.url, rails=rails, idempotency_key="x1", prev_hash=None).rail == "x402"


def test_max_bytes_reads_at_most_that_much_of_the_seller_s_answer(seller, tmp_path, monkeypatch):
    """provo.http(url, max_bytes=…): the paid answer read up to that much, the rest left unread, and the reply says it
    was cut. Catches a server that pays on others' behalf reading whatever a seller sends."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    rails = provo.setup(config(), policy=NO_POLICY)
    cut = provo.pay(provo.http(seller.url, max_bytes=1), rails=rails, idempotency_key="b1", prev_hash=None)
    whole = provo.pay(provo.http(seller.url, max_bytes=2), rails=rails, idempotency_key="b2", prev_hash=None)
    assert (cut.response.content, cut.response.truncated) == (b"o", True)  # the seller sent "ok"
    assert (whole.response.content, whole.response.truncated) == (b"ok", False)
    assert present(cut.receipt).status == "settled"  # paid: only the reading stops short
    with pytest.raises(ValueError, match="max_bytes"):
        provo.http(seller.url, max_bytes=-1)


def test_a_seller_s_answer_is_read_up_to_64_mib_unless_the_call_asks_for_more(seller, tmp_path, monkeypatch):
    """With no max_bytes, the paid answer is still read only so far: a seller can't make the payer read without end.
    Catches an answer read whole, however long, when the call names no limit."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    rails = provo.setup(config(), policy=NO_POLICY)
    most = 64 * 2**20
    seller.body = b"x" * (most + 10)
    cut = provo.pay(seller.url, rails=rails, idempotency_key="d1", prev_hash=None)
    assert (len(cut.response.content), cut.response.truncated) == (most, True)
    whole = provo.pay(provo.http(seller.url, max_bytes=most + 10), rails=rails, idempotency_key="d2", prev_hash=None)
    assert (len(whole.response.content), whole.response.truncated) == (most + 10, False)


def test_tempo_from_the_config_is_pympp_s_charge_method(mpp_seller, tmp_path, monkeypatch):
    """Catches the config's chain, token, cap or key not reaching pympp's tempo.charge: it signs with the config's key
    against the config's rpc_url (a stand-in Tempo node), and its cap refuses a price over it."""
    from support.mpp_session import TempoNode

    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    node = TempoNode()
    tempo = {"chain_id": 42431, "payer_key": "keys/evm.key", "token_address": PATH_USD, "rpc_url": node.url}
    rails = provo.setup(
        config(mpp={"tempo": [{**tempo, "max_amount_per_payment": "1"}]}), policy=NO_POLICY, signer=LocalSigner(SEED)
    )
    try:
        p = asyncio.run(provo.apay(mpp_seller.url, rails=rails, idempotency_key="m1", prev_hash=None))
        mpp_seller.amount = "2000000"  # 2 pathUSD: over the config's cap of 1
        with pytest.raises(provo.PolicyBlocked, match="refused by pympp before paying") as refused:
            asyncio.run(provo.apay(mpp_seller.url, rails=rails, idempotency_key="m2", prev_hash=None))
        over = refused.value.payment
    finally:
        node.close()
    assert p.receipt is not None
    assert p.rail == "mpp" and p.receipt.status == "settled"
    x = p.receipt.to_dict()["railDetail"]
    assert (x["chainId"], x["currency"]) == (42431, PATH_USD)
    assert x["payer"].lower() == Account.from_key(EVM_KEY).address.lower()  # signed with the config's key
    assert over is not None
    assert over.receipt is not None
    o = over.receipt.to_dict()["outcome"]
    assert (o["status"], o["error"]["code"]) == ("policy_blocked", "policy_denied")
    mpp_row = {"rail": "mpp", "status": "configured", "networks": ["tempo:42431"], "channels": []}  # no session set up
    assert rails.list_rails()[1] == mpp_row


def test_a_token_outside_the_sdk_s_tables_is_paid_as_the_config_allows(seller, tmp_path, monkeypatch):
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    seller.asset = OTHER

    def paid(assets):
        cfg = config()
        cfg["x402"]["networks"][0]["assets"] = assets
        try:
            return present(
                provo.pay(
                    seller.url, rails=provo.setup(cfg, policy=NO_POLICY), idempotency_key="k", prev_hash=None
                ).receipt
            ).to_dict()
        except provo.PolicyBlocked as e:  # the SDK's own cap refuses before signing, as a policy does: it raises
            assert e.payment is not None
            assert e.payment.receipt is not None
            return e.payment.receipt.to_dict()

    r = paid([{"address": OTHER, "symbol": "TOK", "decimals": 6, "max_amount_per_payment": "1"}])
    assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "0.01", "currency": "TOK"}
    assert (
        paid([{"address": OTHER, "symbol": "TOK", "decimals": 6, "max_amount_per_payment": "0.005"}])["outcome"][
            "status"
        ]
        == "policy_blocked"
    )  # over its cap: the SDK refuses before signing
    assert paid([])["outcome"]["status"] == "policy_blocked"  # not in the config: the SDK pays only what it knows
    assert seller.paid == 1


def test_solana_and_ton_payers_register_their_schemes(seller, tmp_path, monkeypatch):
    """Catches a Solana or TON network set up without its payer's scheme: an offer on it then quotes as one no rail
    pays. And a Solana key that isn't one is refused, never repeated."""
    from solders.keypair import Keypair

    sol, ton = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "tvm:-3"
    (tmp_path / "sol.json").write_text(json.dumps(list(bytes(Keypair()))))  # Solana's own keypair file
    (tmp_path / "sol.json").chmod(0o600)
    monkeypatch.setenv("SOL_B58", str(Keypair()))  # its base58 form
    monkeypatch.setenv("TON_KEY", "ab" * 32)
    monkeypatch.setenv("TONCENTER_KEY", "toncenter-test-key")
    for network, entry in (
        (sol, {"payer_key": str(tmp_path / "sol.json")}),
        (sol, {"payer_key": {"env": "SOL_B58"}}),
        (ton, {"payer_key": {"env": "TON_KEY"}, "toncenter_api_key": {"env": "TONCENTER_KEY"}}),
    ):
        rails = provo.setup(
            {"agent": {"name": "a"}, "x402": {"networks": [{"network": network, **entry}]}},
            policy=NO_POLICY,
            signer=LocalSigner(SEED),
        )
        seller.network = network
        seller.asset = "So11111111111111111111111111111111111111112" if network == sol else "0:" + "ab" * 32
        assert provo.quote(seller.url, rails=rails).status.value == "offered"
        seller.network, seller.asset = NET, USDC  # Base Sepolia: not set up here
        assert provo.quote(seller.url, rails=rails).status.value == "unsupported"
    monkeypatch.setenv("SOL_BAD", "not-a-solana-key-0123456789")
    with pytest.raises(ValueError, match="isn't a Solana payer's key") as e:
        bad = {"network": sol, "payer_key": {"env": "SOL_BAD"}}
        provo.setup({"agent": {"name": "a"}, "x402": {"networks": [bad]}}, policy=NO_POLICY, signer=LocalSigner(SEED))
    assert "0123456789" not in str(e.value)


def test_rails_never_show_their_keys(tmp_path, monkeypatch):
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    rails = provo.setup(config(), policy=NO_POLICY)
    shown = repr(rails) + repr(rails.list_rails())
    assert "4c4c" not in shown and SEED.hex() not in shown and "trip-agent" in repr(rails)


def test_threads_paying_at_once_through_one_config_share_its_policy(seller, tmp_path, monkeypatch):
    """One Rails, its sync client shared by bare threads paying at once, under one policy (a budget of 0.02 USDC):
    the seller answers no paid request until two are in flight, so the third is refused by what they hold."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    limits = policy(policy_id="burst", budget={"USDC": "0.02"}, receipts=[])
    rails = provo.setup(config(), policy=limits)
    seller.gate = threading.Barrier(2, timeout=10)
    start, done = threading.Barrier(3, timeout=10), {}

    def one(key):
        start.wait()
        try:
            done[key] = provo.pay(seller.url, rails=rails, idempotency_key=key, prev_hash=None)
        except PolicyBlocked as e:
            done[key] = e.payment

    threads = [threading.Thread(target=one, args=(f"k{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(p.receipt.status for p in done.values()) == ["policy_blocked", "settled", "settled"]
    assert seller.paid == 2 and limits.spent == {"USDC": "0.02"} and limits.held == {}


def test_payments_at_once_in_one_loop_each_make_their_clients(seller, mpp_seller, tmp_path, monkeypatch):
    """asyncio tasks paying at once through one Rails, x402 and MPP side by side, under one policy."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    limits = policy(policy_id="trip", budget={"USDC": "0.02", "pathUSD": "0.01"}, receipts=[])
    rails = provo.setup(config(), policy=limits, mpp_methods=lambda: [payer()])

    async def one(url, key):
        try:
            return await provo.apay(url, rails=rails, idempotency_key=key, prev_hash=None)
        except PolicyBlocked as e:
            return e.payment

    async def go():
        urls = [seller.url] * 3 + [mpp_seller.url] * 2
        return await asyncio.gather(*(one(u, f"k{i}") for i, u in enumerate(urls)))

    done = asyncio.run(go())
    statuses = sorted((present(p).rail, present(present(p).receipt).status) for p in done)
    assert (
        statuses
        == [("mpp", "policy_blocked"), ("mpp", "settled")] + [("x402", "policy_blocked")] + [("x402", "settled")] * 2
    )
    assert limits.spent == {"USDC": "0.02", "pathUSD": "0.01"} and limits.held == {}


@needs("ucp_sdk")
def test_with_no_config_given_setup_finds_one(tmp_path, monkeypatch, caplog):
    """Code, then the environment, then a file: setup() takes the config it's given; else the file $PROVO_CONFIG
    names; else ./provo.json; else ~/.provo/config.json. Its relative paths are read from the file's own folder, and
    the file it found is logged at INFO."""
    home, here, named = tmp_path / "home", tmp_path / "here", tmp_path / "named"

    def config_in(folder: Path, name: str, at: str = "provo.json") -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "agent.seed").write_text(SEED.hex())
        path = folder / at
        body = {
            "$schema": "provo-config.schema.json",
            "agent": {"name": name, "receipt_signing_key": "agent.seed"},
            "ucp": {},
        }
        path.write_text(json.dumps(body))
        return path

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows finds ~ here
    monkeypatch.delenv("PROVO_CONFIG", raising=False)
    here.mkdir()
    monkeypatch.chdir(here)
    with pytest.raises(ValueError, match="no config: pass one to setup\\(\\), set PROVO_CONFIG"):
        provo.setup(policy=NO_POLICY)
    config_in(home / ".provo", "from-home", "config.json")
    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        assert provo.setup(policy=NO_POLICY).agent_name == "from-home"
    assert f"config: {home / '.provo' / 'config.json'}, found as ~/.provo/config.json" in caplog.messages
    config_in(here, "from-here")
    assert provo.setup(policy=NO_POLICY).agent_name == "from-here"
    monkeypatch.setenv("PROVO_CONFIG", str(config_in(named, "from-the-environment", "agent.json")))
    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        assert provo.setup(policy=NO_POLICY).agent_name == "from-the-environment"
    assert f"config: {named / 'agent.json'}, as $PROVO_CONFIG names it" in caplog.messages
    code = {"agent": {"name": "from-code"}, "ucp": {}}
    assert provo.setup(code, policy=NO_POLICY, signer=LocalSigner(SEED)).agent_name == "from-code"
    monkeypatch.setenv("PROVO_CONFIG", str(named / "gone.json"))
    with pytest.raises(ValueError, match="can't read"):  # named, so it's that one or none
        provo.setup(policy=NO_POLICY)


def test_a_config_file_is_json(tmp_path):
    (tmp_path / "provo.toml").write_text('[agent]\nname = "a"\n')
    (tmp_path / "broken.json").write_text('{"agent": {"name": "a"},}')
    (tmp_path / "list.json").write_text("[]")
    with pytest.raises(ValueError, match="a JSON file \\(provo.json\\), not TOML"):
        provo.setup(tmp_path / "provo.toml", policy=NO_POLICY)
    with pytest.raises(ValueError, match="isn't JSON"):
        provo.setup(tmp_path / "broken.json", policy=NO_POLICY)
    with pytest.raises(ValueError, match="an object"):
        provo.setup(tmp_path / "list.json", policy=NO_POLICY)
    tempo = {
        "chain_id": 1,
        "payer_key": "k",
        "token_address": "c",
        "max_amount_per_payment": 1,
    }  # a number, not a string
    with pytest.raises(
        ValueError, match='mpp.tempo\\[0\\].max_amount_per_payment: got 1: an amount, as a string \\("5"\\)'
    ):
        provo.setup({"agent": {"name": "a"}, "mpp": {"tempo": [tempo]}}, policy=NO_POLICY, signer=LocalSigner(SEED))


def test_read_key_reads_a_reference_as_setup_reads_the_config_s_keys(tmp_path, monkeypatch):
    """For a section of your own, or a tool reading your config: every form a key can be written in."""
    from linkhash.provo import read_key

    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "app.key").write_text("from-a-file\n")
    (tmp_path / "keys.json").write_text('{"shop": {"token": " from-a-field "}}')
    monkeypatch.setenv("APP_TOKEN", "from-the-environment")
    monkeypatch.setenv("APP_KEY_FILE", str(tmp_path / "keys" / "app.key"))
    assert read_key("keys/app.key", base=tmp_path) == "from-a-file"
    assert read_key({"file": "keys/app.key"}, base=tmp_path) == "from-a-file"
    assert read_key({"file": "keys.json", "field": "shop.token"}, base=tmp_path) == "from-a-field"
    assert read_key({"env": "APP_TOKEN"}) == "from-the-environment"
    assert read_key({"file": {"env": "APP_KEY_FILE"}}) == "from-a-file"
    monkeypatch.chdir(tmp_path)
    assert read_key("keys/app.key") == "from-a-file"  # no base: the current folder


def test_read_key_says_where_it_looked_never_what_it_found(tmp_path, monkeypatch):
    from linkhash.provo import read_key

    (tmp_path / "keys.json").write_text('{"token": "secret-value"}')
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    for ref, said in [
        ({"env": "NOT_SET_ANYWHERE"}, "x-my-app.token: the environment variable NOT_SET_ANYWHERE isn't set"),
        ({"file": "keys.json", "field": "other"}, "has no other"),
        ({"file": "missing.key"}, "can't read"),
        (42, "x-my-app.token: a file that holds it"),
        ({"signer": "app-token"}, "x-my-app.token: .* is for agent.receipt_signing_key, a payer_key and a toncenter"),
    ]:
        with pytest.raises(ValueError, match=said) as e:
            read_key(ref, base=tmp_path, where="x-my-app.token")
        assert "secret-value" not in str(e.value)


class Counting:
    """An x402 SDK signer of yours (a vault's, a KMS's): here the SDK's own, counting what it signs."""

    def __init__(self, inner):
        self.inner, self.signed = inner, 0

    @property
    def address(self):
        return self.inner.address

    def sign_typed_data(self, *args, **kwargs):
        self.signed += 1
        return self.inner.sign_typed_data(*args, **kwargs)


def test_a_network_signs_with_a_signer_of_yours_in_place_of_its_key(seller, tmp_path, monkeypatch):
    from x402.mechanisms.evm.signers import EthAccountSigner

    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    mine = Counting(EthAccountSigner(Account.create()))
    keyless = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    rails = provo.setup(keyless, policy=NO_POLICY, x402_signers={NET: mine})
    p = provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and mine.signed == 1
    assert seller.payloads[0].payload["authorization"]["from"].lower() == mine.address.lower()  # yours paid


def test_a_network_takes_its_key_or_a_signer_of_yours_not_both(tmp_path, monkeypatch):
    from x402.mechanisms.evm.signers import EthAccountSigner

    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    mine = EthAccountSigner(Account.create())
    keyless = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    with pytest.raises(
        ValueError, match=r"x402.networks\[0\].payer_key: .*or leave it out and pass the network's signer"
    ):
        provo.setup(keyless, policy=NO_POLICY)
    with pytest.raises(ValueError, match=r"x402.networks\[0\]: payer_key, and a signer of yours for eip155:84532"):
        provo.setup(config(), policy=NO_POLICY, x402_signers={NET: mine})
    with pytest.raises(ValueError, match="x402_signers: eip155:8453: not one of x402.networks"):
        provo.setup(config(), policy=NO_POLICY, x402_signers={"eip155:8453": mine})
    with pytest.raises(TypeError, match="x402_signers"):
        provo.setup(keyless, policy=NO_POLICY, x402_signers=[mine])  # pyright: ignore[reportArgumentType]
    ton = {**keyless, "x402": {"networks": [{"network": "tvm:-3"}]}}
    provo.setup(
        ton, policy=NO_POLICY, x402_signers={"tvm:-3": cast("ClientTvmSigner", object())}
    )  # toncenter's key is for the signer Provo makes: not yours
    ton["x402"]["networks"][0]["toncenter_api_key"] = "keys/evm.key"
    with pytest.raises(ValueError, match=r"x402.networks\[0\].toncenter_api_key: .*yours .* reads the chain itself"):
        provo.setup(ton, policy=NO_POLICY, x402_signers={"tvm:-3": cast("ClientTvmSigner", object())})


def test_rails_close_their_clients_and_work_as_a_context_manager(tmp_path, monkeypatch):
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    with provo.setup(config(), policy=NO_POLICY) as rails:
        session = rails.x402
        closed = []
        assert session is not None
        session.close = lambda: closed.append("x402")
    assert closed == ["x402"]  # leaving the block closed what the rails keep


@pytest.mark.skipif(os.name != "posix", reason="who may read a file is a POSIX mode here; Windows keeps it in ACLs")
def test_a_key_file_others_can_read_is_warned_about(tmp_path, monkeypatch, caplog):
    import logging

    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "keys" / "agent.seed").chmod(0o644)
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        provo.setup(config(), policy=NO_POLICY)
    assert "can be read or changed by others (mode 0o644): chmod 600 it" in caplog.text
    assert "agent.seed" in caplog.text and (tmp_path / "keys" / "agent.seed").read_text().strip() not in caplog.text


def test_rails_resolve_asks_the_chain_through_the_config_s_rpc(seller, tmp_path, monkeypatch):
    """rails.resolve() resolves a lost reply with what the config set up: the network's rpc_url. Without one it
    raises, saying so; with one, the chain is asked there (here a port nobody listens on: can't tell yet, None)."""
    import socket

    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    seller.mode = "lost"
    rails = provo.setup(config(), policy=NO_POLICY)
    p = provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None)
    assert p.receipt is not None
    assert p.receipt.status == "settlement_unknown"
    with pytest.raises(ValueError, match="no RPC for eip155:84532"):
        rails.resolve(p.receipt, prev_hash=p.receipt.receipt_hash)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = config()
    cfg["x402"]["networks"][0]["rpc_url"] = f"http://127.0.0.1:{port}"
    assert provo.setup(cfg, policy=NO_POLICY).resolve(p.receipt, prev_hash=p.receipt.receipt_hash) is None
    with pytest.raises(ValueError, match="channel"):
        rails.resolve({**p.receipt.to_dict(), "railDetail": {"rail": "x402", "channelId": "0x1"}}, prev_hash=None)


def test_a_field_s_error_says_what_it_got():
    """It says what's wrong, not only what the field is: missing, or what it was given (a number, a short word),
    never a string as long as a key."""
    for cfg, said in (
        ({}, "agent.name: missing: the agent's name"),
        ({"agent": {"name": 7}}, "agent.name: got 7"),
        (
            {"agent": {"name": "a"}, "x402": {"max_amount_per_payment": 1, "networks": []}},
            "max_amount_per_payment: got 1",
        ),
        (
            {"agent": {"name": "a"}, "x402": {"max_amount_per_payment": "", "networks": []}},
            "x402.max_amount_per_payment: got ''",
        ),
    ):
        with pytest.raises(ValueError, match=said):
            provo.setup(cfg, policy=NO_POLICY, signer=provo.LocalSigner(bytes(32)))
    secret = "sk_test_" + "x" * 40  # a string as long as a key, in a field that wants a URL: named, never shown
    with pytest.raises(ValueError, match="ucp.platform_profile_url: got a str: ") as e:
        provo.setup(
            {"agent": {"name": "a"}, "ucp": {"platform_profile_url": secret}},
            policy=NO_POLICY,
            signer=provo.LocalSigner(bytes(32)),
        )
    assert secret not in str(e.value)


@pytest.mark.parametrize(("cap", "paid"), [("$0.005", 0), ("$0.01", 1)])
def test_x402_s_cap_from_the_config_holds_each_payment(seller, tmp_path, monkeypatch, cap, paid):
    """x402.max_amount_per_payment: 0.01 USDC is refused over the cap, before anything is signed, and paid at it.
    Catches the config's cap read, and never given to the client that pays."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = config()
    cfg["x402"]["max_amount_per_payment"] = cap
    rails = provo.setup(cfg, policy=NO_POLICY)
    if paid:
        p = provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None)
        assert present(p.receipt).status == "settled"
    else:
        with pytest.raises(PolicyBlocked) as refused:
            provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None)
        assert present(present(refused.value.payment).receipt).status == "policy_blocked"
    assert seller.paid == paid


def test_a_seller_that_speaks_x402_version_1_is_paid_from_the_config(seller, tmp_path, monkeypatch):
    """A version-1 seller names its network as version 1 does (base-sepolia) and takes X-PAYMENT: the config's network
    pays it too, through pay() and through rails.x402. Catches clients made with the version-2 schemes alone."""
    keys(tmp_path)
    monkeypatch.chdir(tmp_path)
    seller.version = 1
    rails = provo.setup(config(), policy=NO_POLICY)
    p = provo.pay(seller.url, rails=rails, idempotency_key="v1", prev_hash=None)
    with provo.payment(agent_name="a", idempotency_key="v1-block", prev_hash=None) as block:
        assert present(rails.x402).get(seller.url).status_code == 200
    for r in (present(p.receipt).to_dict(), present(block.receipt).to_dict()):
        assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "0.01", "currency": "USDC"}
        assert r["offer"]["network"] == "base-sepolia"
    assert seller.paid == 2 and "X-PAYMENT" in seller.headers_seen[-1]
