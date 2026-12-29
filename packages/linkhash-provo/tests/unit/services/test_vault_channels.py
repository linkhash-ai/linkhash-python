"""Payment channels through a vault: x402's batch settlement, and MPP's sessions. The policy decides a deposit before
the vault signs it; the channel's vouchers are signed and checked under that deposit's approval; and nothing goes to the
seller that the vault refused."""

import asyncio
import contextlib
import copy

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("pytempo", reason="install with: uv run --group mpp ...")

from eth_account import Account
from linkhash.core.errors import PolicyServiceError
from mpp.methods.tempo import TempoAccount
from support.mpp_session import SessionSeller, TempoNode
from support.mpp_vault import MppVault
from support.policy_engine_stand_in import PolicyEngine
from support.x402_batch import NET, BatchNode, BatchSeller
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm import EthAccountSigner
from x402.mechanisms.evm.batch_settlement.client import BatchSettlementEvmScheme
from x402.mechanisms.evm.batch_settlement.constants import VOUCHER_TYPES
from x402.mechanisms.evm.batch_settlement.utils import get_batch_settlement_eip712_domain

from linkhash.provo import LocalSigner, payment, policy, vault, verify
from linkhash.provo.rails import mpp, x402

SIGNER = LocalSigner(bytes(range(32)))
OWN_KEY = "0x" + "5b" * 32


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=SIGNER, instruments={"wallet": {"rails": ["x402", "mpp"], "reference": None}})
    yield e
    e.close()


@pytest.fixture
def stand_in():
    v = MppVault()
    yield v
    v.close()


@pytest.fixture
def limits(engine, tmp_path):
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="wallet",
    )


@pytest.fixture
def keys(limits, stand_in):
    return vault(url=stand_in.url, policy=limits, instrument="wallet")


class Batch:
    """x402's batch settlement: one channel, a voucher for each request."""

    signed_by = ("typedData", "ReceiveWithAuthorization"), ("typedData", "Voucher")

    def __init__(self, keys, account=None):
        self.node = BatchNode()
        self.seller = BatchSeller(self.node)
        self.scheme = BatchSettlementEvmScheme(EthAccountSigner(account) if account else keys.x402_signers([NET])[NET])
        self.attach(keys)

    def attach(self, keys):
        client = x402ClientSync()
        client.register(NET, self.scheme)
        self.http = x402.attach(SIGNER, client, policy=keys.policy, vault=keys)

    def pay(self, key: str) -> list[dict]:
        with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p, contextlib.suppress(Exception):
            self.http.get(self.seller.url)
        return [r.to_dict() for r in p.receipts]

    @property
    def taken(self) -> int:
        """How many requests the seller was paid for."""
        return sum(book["charged"] for book in self.seller.channels.values()) // int(self.seller.price)

    def close(self):
        self.seller.close()
        self.node.close()


class AsyncBatch(Batch):
    """The same through the async client."""

    def attach(self, keys):
        self.loop = asyncio.new_event_loop()
        client = x402Client()
        client.register(NET, self.scheme)
        self.http = x402.attach(SIGNER, client, policy=keys.policy, vault=keys)

    def pay(self, key: str) -> list[dict]:
        async def go():
            with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p, contextlib.suppress(Exception):
                await self.http.get(self.seller.url)
            return [r.to_dict() for r in p.receipts]

        return self.loop.run_until_complete(go())

    def close(self):
        self.loop.run_until_complete(self.http.aclose())
        self.loop.close()
        super().close()


class Session:
    """An MPP session: a Tempo channel, a voucher for each request."""

    signed_by = ("transaction", None), ("voucher", None)

    def __init__(self, keys, account=None):
        self.node = TempoNode()
        self.seller = SessionSeller(self.node)
        self.loop = asyncio.new_event_loop()
        self.manager = mpp.session(
            SIGNER,
            account=account or keys.tempo_account(),
            policy=keys.policy,
            vault=keys,
            max_deposit="0.1",
            rpc_url=self.node.url,
        )

    def pay(self, key: str) -> list[dict]:
        async def go():
            with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p, contextlib.suppress(Exception):
                await self.manager.fetch(self.seller.url)
            return [r.to_dict() for r in p.receipts]

        return self.loop.run_until_complete(go())

    @property
    def taken(self) -> int:
        return self.seller.served

    def close(self):
        self.loop.close()
        self.seller.close()
        self.node.close()


@pytest.fixture(
    params=[Batch, AsyncBatch, Session], ids=["x402 batch settlement", "x402 batch settlement, async", "MPP session"]
)
def channel(request, keys):
    c = request.param(keys)
    yield c
    c.close()


def kinds(asked: list[dict]) -> list[tuple]:
    """What each request to the vault was for."""
    return [
        (what, (body[what].get("primaryType") if what == "typedData" else None))
        for body in asked
        for what in ("typedData", "transaction", "voucher")
        if what in body
    ]


def not_sent(receipts: list[dict], limits) -> bool:
    """Whether the receipts say, in a form that verifies, that the payment never left: one failed one, whose message
    says so. A payment that may have been taken is settlement_unknown."""
    [r] = receipts
    report = verify(receipts, [SIGNER.public_key()], policy_service_keys=limits.engine.decision_keys())
    assert report.ok, report.error
    said = r["outcome"]["error"]["message"]
    return r["outcome"]["status"] == "failed" and ("not sent: " in said or "no payment was sent" in said)


def test_a_channel_s_deposit_and_vouchers_are_signed_and_checked_under_the_deposit_s_approval(channel, stand_in):
    """Catches a deposit's first voucher, or a later one, sent without the vault's check, or put to the vault under
    another approval than the money it draws on."""
    deposit, first = channel.pay("k-1")
    assert (deposit["outcome"]["status"], first["outcome"]["status"]) == ("escrowed", "pending")
    opening, voucher = channel.signed_by
    assert kinds(stand_in.authorized) == kinds(stand_in.checked) == [opening, voucher]
    [second] = channel.pay("k-2")
    assert second["outcome"]["status"] == "pending" and channel.taken == 2
    assert kinds(stand_in.authorized) == kinds(stand_in.checked) == [opening, voucher, voucher]
    approval = deposit["verdict"]["decisions"][-1]["decisionToken"]
    assert {body["token"] for body in [*stand_in.authorized, *stand_in.checked]} == {approval}


def test_a_deposit_the_policy_refuses_is_never_signed(channel, stand_in, engine):
    """Catches a deposit the vault signed before the policy decided it: a signature that moves money, made for a
    payment that was refused."""
    engine.refuse = "per_payment_cap"
    assert [r["outcome"]["status"] for r in channel.pay("k-1")] == ["policy_blocked"]
    assert stand_in.authorized == [] and channel.seller.channels == {}


@pytest.mark.parametrize("opened", [False, True], ids=["the deposit", "a later voucher"])
def test_what_the_vault_refuses_never_reaches_the_seller(channel, stand_in, limits, opened):
    if opened:
        channel.pay("k-1")
    stand_in.checks = "refused"
    assert not_sent(channel.pay("k-2"), limits) and channel.taken == int(opened)
    assert stand_in.checked


@pytest.mark.parametrize("channel", [Batch], indirect=True, ids=["x402 batch settlement"])
def test_another_process_s_channel_is_drawn_on_once_its_deposit_s_receipt_is_given(channel, keys, stand_in):
    """A voucher for a channel this process didn't open is signed under its deposit's approval, learned from the
    deposit's receipt; until then it isn't signed. Catches remember_channel() learning nothing, or from any receipt."""
    deposit, request = channel.pay("k-1")
    elsewhere = copy.deepcopy(deposit)
    elsewhere["railDetail"]["channelId"] = other = "0x" + "c4" * 32
    wallet = keys.x402_signers([NET])[NET]

    def sign():
        message = {"channelId": bytes.fromhex(other[2:]), "maxClaimableAmount": 20000}
        domain = dict(get_batch_settlement_eip712_domain(84532))
        return wallet.sign_typed_data(domain, VOUCHER_TYPES, "Voucher", message)

    before = len(stand_in.authorized)
    assert keys.remember_channel(request) is False
    with pytest.raises(PolicyServiceError, match="remember_channel"):
        sign()
    assert len(stand_in.authorized) == before
    assert keys.remember_channel(elsewhere) is True
    sign()
    assert stand_in.authorized[-1]["token"] == deposit["verdict"]["decisions"][-1]["decisionToken"]


@pytest.fixture
def own(limits, stand_in):
    """An MPP session paid with the agent's own key, the vault only checking it."""
    yield from paid_with_its_own_key(Session, TempoAccount.from_key(OWN_KEY), limits, stand_in)


@pytest.fixture(params=[Batch, AsyncBatch, Session], ids=["x402", "x402, async", "MPP session"])
def any_own(request, limits, stand_in):
    """Any of the channels paid with the agent's own key, the vault only checking it."""
    account = TempoAccount.from_key(OWN_KEY) if request.param is Session else Account.from_key(OWN_KEY)
    yield from paid_with_its_own_key(request.param, account, limits, stand_in)


def paid_with_its_own_key(kind, account, limits, stand_in):
    stand_in.own = {account.address}
    c = kind(vault(countersign_url=stand_in.url, policy=limits, instrument="wallet"), account)
    yield c
    c.close()


def test_a_channel_paid_with_the_agent_s_own_key_is_checked_under_the_deposit_s_approval(any_own, stand_in):
    """Catches a deposit put to the vault before a policy decided it (it then refuses every channel), a voucher under
    another approval than the deposit's, or a channel that pays once and never again: its deposit's approval lost."""
    deposit, first = any_own.pay("k-1")
    assert (deposit["outcome"]["status"], first["outcome"]["status"]) == ("escrowed", "pending")
    [second] = any_own.pay("k-2")
    assert second["outcome"]["status"] == "pending" and any_own.taken == 2
    opening, voucher = any_own.signed_by
    assert stand_in.authorized == [] and kinds(stand_in.checked) == [opening, voucher, voucher]
    approval = deposit["verdict"]["decisions"][-1]["decisionToken"]
    assert {body["token"] for body in stand_in.checked} == {approval}


def test_a_top_up_with_the_agent_s_own_key_is_checked_under_its_own_approval(own, stand_in):
    """A deposit of 5 requests is spent, so the sixth tops the channel up. Catches the vouchers on the new money put to
    the vault under the approval of the old."""
    receipts = [r for n in range(7) for r in own.pay(f"k-{n}")]
    opened, topped = [r for r in receipts if r["outcome"]["status"] == "escrowed"]
    assert own.taken == 7
    tokens = [r["verdict"]["decisions"][-1]["decisionToken"] for r in (opened, topped)]
    assert [tokens.index(body["token"]) for body in stand_in.checked] == [0] * 6 + [1] * 3


def test_a_deposit_with_the_agent_s_own_key_that_the_policy_refuses_isn_t_sent(own, stand_in, engine):
    engine.refuse = "per_payment_cap"
    assert [r["outcome"]["status"] for r in own.pay("k-1")] == ["policy_blocked"]
    assert stand_in.checked == [] and own.seller.channels == {}


@pytest.mark.parametrize("opened", [False, True], ids=["the deposit", "a later voucher"])
def test_what_the_vault_refuses_of_the_agent_s_own_key_never_reaches_the_seller(any_own, stand_in, limits, opened):
    """Catches a deposit or a voucher the vault refused recorded as one that may have been paid."""
    if opened:
        any_own.pay("k-1")
    stand_in.checks = "refused"
    asked = len(stand_in.checked)
    assert not_sent(any_own.pay("k-2"), limits) and any_own.taken == int(opened)
    assert len(stand_in.checked) == asked + 1
