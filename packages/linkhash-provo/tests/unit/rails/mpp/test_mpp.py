"""The MPP adapter, offline: pympp pays a local stub seller, and each way a
payment can end becomes the right receipt, linked into one verifiable chain."""

import asyncio
import json

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from support.mpp_seller import PAYER, TX, StubMppSeller, payer
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, payment, policy, seal, verify
from linkhash.provo.rails.mpp import MPPChecks, MPPConfig, attach, resolve
from linkhash.provo.spec.verdicts import deciding

SEED = bytes(range(32))


@pytest.fixture
def mpp_seller():
    s = StubMppSeller()
    yield s
    s.close()


def pay(http, url, *, key="k1", prev=None, mandate=None, raises=None):
    async def go():
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev, mandate_ref=mandate) as p:
            try:
                await http.get(url)
            except Exception as e:
                if raises is None or not isinstance(e, raises):
                    raise
        return p.receipt

    return asyncio.run(go())


def test_a_settled_charge(mpp_seller):
    http = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY)
    r = present(pay(http, mpp_seller.url, mandate="ap2:intent:trip-sg")).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railReference"] == TX
    assert r["amountSettled"] == {"amount": "0.01", "currency": "pathUSD"}
    assert r["offer"]["network"] == "tempo:42431" and r["offer"]["payTo"].startswith("0x742d")
    assert r["intent"]["to"] == {"url": mpp_seller.url} and r["intent"]["mandateRef"] == "ap2:intent:trip-sg"
    assert r["intent"]["maxMoney"] == r["amountSettled"]
    assert r["railDetail"]["rail"] == "mpp" and r["railDetail"]["txHash"] == TX
    assert r["railDetail"]["mode"] == "push"  # the stand-in payer names its transfer's hash, as push mode does
    assert r["outcome"]["finalityClass"] == "irreversible"
    # MPP's credential says who paid (a did:pkh source): the receipt keeps the address, for check_on_chain
    assert r["railDetail"]["payer"] == PAYER


def test_each_ending_and_one_chain(mpp_seller):
    signer = LocalSigner(SEED)
    http = attach(signer, [payer(push=False)], policy=NO_POLICY)  # pull mode: nothing moves until the seller accepts
    chain, prev = [], None
    for mode, raises in [
        ("ok", None),
        ("problem", None),
        ("forbidden", None),
        ("error", Exception),
        ("lost", Exception),
    ]:
        mpp_seller.mode = mode
        r = pay(http, mpp_seller.url, key=f"k-{mode}", prev=prev, raises=raises)
        assert r is not None
        chain.append(r.to_dict())
        prev = r.receipt_hash
    got = [(r["outcome"]["status"], (r["outcome"].get("error") or {}).get("code")) for r in chain]
    assert got == [
        ("settled", None),
        ("failed", "credential_invalid"),  # POV §10.2: verification-failed
        ("failed", "counterparty_rejected"),  # 403: terminal, escalate
        ("settlement_unknown", "rail_unavailable"),  # 5xx after paying: may have settled
        ("settlement_unknown", "rail_unavailable"),  # no reply at all
    ]
    assert chain[3]["railReference"] == TX and chain[4]["railDetail"]["txHash"] == TX  # what resolve() needs
    assert chain[1]["railDetail"]["problemType"] == "verification-failed"
    assert [r["railDetail"]["mode"] for r in chain] == ["pull"] * 5  # each sent a signed transaction
    report = verify(chain, [signer.public_key()], checks=[MPPChecks()])
    assert report.ok, report.error


@pytest.mark.parametrize(
    "status, problem, outcome",
    [
        # POV §10.2's rows
        (402, "malformed-credential", ("failed", "validation_failed")),
        (402, "invalid-challenge", ("failed", "credential_expired")),
        (402, "payment-expired", ("failed", "credential_expired")),
        (402, "payment-insufficient", ("failed", "insufficient_funds")),
        (402, "verification-failed", ("failed", "credential_invalid")),
        # the rest of the types pympp 0.22.0 declares, by what its errors say each means
        (402, "invalid-payload", ("failed", "validation_failed")),
        (402, "method-unsupported", ("failed", "unsupported_capability")),
        # with no fresh challenge to pay (with one: pending, below)
        (402, "payment-required", ("failed", "credential_invalid")),  # it didn't take the credential
        (402, "bad-request", ("failed", "validation_failed")),
        (402, "no-method-found", ("failed", "unsupported_capability")),
        (402, "payment-action-required", ("failed", "unsupported_capability")),  # e.g. 3DS, with nothing to pay
        (402, "payment-outcome-unknown", ("settlement_unknown", "rail_unavailable")),  # the seller can't tell either
        (402, "a-type-no-one-declares", ("failed", "counterparty_rejected")),  # POV §10's default: a value with no row
    ],
)
def test_each_problem_a_charge_can_be_answered_with(mpp_seller, status, problem, outcome):
    http = attach(LocalSigner(SEED), [payer(push=False)], policy=NO_POLICY)  # pull mode: the seller's answer decides
    mpp_seller.mode, mpp_seller.problem_with = "problem", (status, problem)
    r = present(pay(http, mpp_seller.url)).to_dict()
    assert (r["outcome"]["status"], r["outcome"]["error"]["code"]) == outcome
    assert r["railDetail"]["problemType"] == problem
    if outcome[0] == "failed":  # the problem's own words, as the seller wrote them
        assert r["outcome"]["error"]["message"] == "signature does not match"


def _refused(mpp_seller, signer, method, mode, problem):
    """One payment the seller refuses (mode, problem: StubMppSeller's), under a policy: (the payment, the policy)."""
    limits = policy(policy_id="routes", budget={"pathUSD": "0.05"}, receipts=[])
    http = attach(signer, [method], policy=limits)
    mpp_seller.mode = mode
    if problem is not None:
        mpp_seller.problem_with = problem

    async def go():
        with payment(agent_name="a", idempotency_key="k1", prev_hash=None) as p:
            await http.get(mpp_seller.url)
        return p

    return asyncio.run(go()), limits


@pytest.mark.parametrize(
    "mode, problem",
    [
        # it can't take the credential and asks again: as pympp's own server does when the challenge ran out on the
        # way, the route's price changed, or its secret did
        ("problem", (402, "payment-required")),
        ("problem", (402, "verification-failed")),  # its check of the transfer failed
        ("forbidden", None),  # 403: the hash already used, or bound to another challenge
        ("problem", (400, "bad-request")),  # any other refusal
    ],
    ids=["402-asked-again", "402-verification-failed", "403", "400"],
)
def test_a_pushed_transfer_the_seller_refuses_is_failed_and_still_spent(mpp_seller, mode, problem):
    """Push mode: pympp broadcast the transfer and saw it succeed before the seller was asked, so when the seller
    refuses the credential the money has moved, but nothing was bought: failed · credential_invalid at authorize,
    not paid again (fix_configuration), with railDetail.mode "push" and the transfer's hash. The policy keeps its
    hold as spent (the hold release manager), and counts it the same rebuilt from the receipt. Catches a push
    refusal read as settled, as another failure, or with its hold given back."""
    signer = LocalSigner(SEED)
    p, limits = _refused(mpp_seller, signer, payer(), mode, problem)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    o = r["outcome"]
    assert (o["status"], o["stage"], o["error"]["code"], o["error"]["retryAction"]) == (
        "failed",
        "authorize",
        "credential_invalid",
        "fix_configuration",
    )
    assert r["railDetail"]["mode"] == "push" and r["railDetail"]["txHash"] == TX and not p.ok
    assert limits.spent == {"pathUSD": "0.01"} and limits.held == {}
    rebuilt = policy(policy_id="routes", budget={"pathUSD": "0.05"}, receipts=[r])
    assert rebuilt.spent == {"pathUSD": "0.01"}
    assert verify([r], [signer.public_key()], checks=[MPPChecks()]).ok


@pytest.mark.parametrize(
    "mode, problem", [("problem", (402, "verification-failed")), ("forbidden", None)], ids=["402", "403"]
)
def test_a_pulled_transfer_the_seller_refuses_moved_nothing(mpp_seller, mode, problem):
    """Pull mode: the seller broadcasts the signed transaction, so its refusal means nothing moved: failed, with
    railDetail.mode "pull", and the policy gives its hold back. Catches the push exception applied without its mode
    (a pull refusal can be credential_invalid too)."""
    p, limits = _refused(mpp_seller, LocalSigner(SEED), payer(push=False), mode, problem)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "failed" and r["railDetail"]["mode"] == "pull"
    assert limits.spent == {} and limits.held == {}


def test_verify_flags_a_pushed_transfer_whose_receipt_gives_its_hold_back(mpp_seller):
    """MPP's checks read railDetail as the hold release manager does: a push-mode receipt naming its transfer, failed
    for any reason but a refused credential, would have its hold given back though the money moved (the old mapping
    of a 4xx other than 402 or 403 wrote one). Catches the check missing it, or flagging the right receipt."""
    from linkhash.provo.spec.outcome import ErrorCode, Outcome, Stage
    from linkhash.provo.spec.sealing import seal

    signer = LocalSigner(SEED)
    mpp_seller.mode = "forbidden"
    r = present(pay(attach(signer, [payer()], policy=NO_POLICY), mpp_seller.url)).to_dict()
    assert verify([r], [signer.public_key()], checks=[MPPChecks()]).ok
    r["outcome"] = Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE).to_dict()
    report = verify([seal(r, None, signer)], [signer.public_key()], checks=[MPPChecks()])
    assert not report.ok and "its pushed transfer moved" in str(report.error)


def test_the_ledger_counts_a_refused_push_as_spent(mpp_seller, tmp_path):
    """provo ledger's total spent counts what moved: a settled payment, and a pushed transfer the seller refused, not
    a pulled one it refused (nothing moved). Catches the ledger undercounting what left the wallet."""
    import io
    from contextlib import redirect_stdout

    from linkhash.provo.cli import main

    signer = LocalSigner(SEED)
    chain, prev = [], None
    for key, mode, push in [("ok", "ok", True), ("pushed", "forbidden", True), ("pulled", "forbidden", False)]:
        mpp_seller.mode = mode
        r = pay(attach(signer, [payer(push=push)], policy=NO_POLICY), mpp_seller.url, key=key, prev=prev)
        assert r is not None
        chain.append(r.to_dict())
        prev = r.receipt_hash
    path = tmp_path / "receipts.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in chain))
    out = io.StringIO()
    with redirect_stdout(out):
        main(["ledger", str(path)])
    assert "3 receipts · spent 0.02 pathUSD · failed 2" in out.getvalue()


def test_the_payer_s_own_cap_is_policy_blocked(mpp_seller):
    from mpp import PaymentError

    http = attach(LocalSigner(SEED), [payer(max_amount=5000)], policy=NO_POLICY)
    r = present(pay(http, mpp_seller.url, raises=(ValueError, PaymentError))).to_dict()
    assert r["outcome"]["status"] == "policy_blocked" and mpp_seller.paid == 0
    assert r["verdict"]["kind"] == "deny" and present(deciding(r["verdict"]))["reasons"] == [
        "over the method's max_amount"
    ]
    assert r["outcome"]["decisionId"] == present(deciding(r["verdict"]))["decisionId"]
    assert r["intent"]["maxMoney"] is None  # nothing was signed


def test_one_payment_per_block(mpp_seller):
    """A second paid request in a block raises Provo's own error, which says why (it was pympp's
    NoMethodFoundError, which named no reason), whichever client asks: the same or another."""
    from linkhash.provo import OnePaymentPerBlock

    http, other = (
        attach(LocalSigner(SEED), [payer()], policy=NO_POLICY),
        attach(LocalSigner(SEED), [payer()], policy=NO_POLICY),
    )

    async def twice():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            await http.get(mpp_seller.url)
            for client in (http, other):
                with pytest.raises(OnePaymentPerBlock, match=r"one paid request per payment\(\) block"):
                    await client.get(mpp_seller.url)
        return p.receipt

    r = asyncio.run(twice())
    assert r is not None
    assert r.status == "settled" and mpp_seller.paid == 1


def test_a_lost_reply_ends_the_block_s_paid_request_too(mpp_seller):
    from linkhash.provo import OnePaymentPerBlock

    http = attach(LocalSigner(SEED), [payer(push=False)], policy=NO_POLICY)
    mpp_seller.mode = "lost"

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            with pytest.raises(Exception, match="unknown"):
                await http.get(mpp_seller.url)
            mpp_seller.mode = "ok"
            with pytest.raises(OnePaymentPerBlock):  # the money may have moved: never paid again under this key
                await http.get(mpp_seller.url)
        return p.receipt

    assert present(asyncio.run(go())).status == "settlement_unknown" and mpp_seller.paid == 1


def test_a_seller_asking_again_within_the_paid_request_isn_t_paid_twice(mpp_seller):
    """The seller turns the credential down and asks again with a fresh challenge: pympp returns that 402 as its
    answer, nothing more is signed, and nothing is raised."""
    http = attach(LocalSigner(SEED), [payer(push=False)], policy=NO_POLICY)
    mpp_seller.mode = "again"

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            response = await http.get(mpp_seller.url)
        return response, p.receipt

    response, r = asyncio.run(go())
    assert response.status_code == 402 and mpp_seller.paid == 1 and mpp_seller.challenges == 2
    assert r is not None
    o = r.to_dict()["outcome"]
    assert (o["status"], o["pendingReason"]) == ("pending", "payer_action")  # POV §10.2: 402 + fresh Challenge


@pytest.mark.parametrize("problem", ["payment-action-required", "payment-required", None])
def test_a_fresh_challenge_to_pay_is_pending_for_the_payer_to_act(mpp_seller, problem):
    """POV §10.2's "402 + fresh Challenge": the seller asks to be paid afresh (a 3DS step, say), with a challenge.
    pending · payer_action, whose actionDescriptor names the challenge and the URL and whose expiresAt is the
    challenge's; the receipt verifies. Catches it read as failed (unsupported_capability, credential_invalid), or a
    pending receipt missing what the payer acts on."""
    signer = LocalSigner(SEED)
    http = attach(signer, [payer(push=False)], policy=NO_POLICY)
    mpp_seller.mode, mpp_seller.problem_with, mpp_seller.problem_asks_again = "problem", (402, problem), True
    r = present(pay(http, mpp_seller.url)).to_dict()
    o = r["outcome"]
    assert (o["status"], o["stage"], o["pendingReason"]) == ("pending", "authorize", "payer_action")
    assert o["expiresAt"] == "2099-01-01T00:00:00.000Z" and "error" not in o
    descriptor = o["actionDescriptor"]
    assert descriptor["type"] == "challenge" and descriptor["url"] == mpp_seller.url
    assert descriptor["challengeId"] and mpp_seller.challenges == 2  # the one it asked with the problem
    assert verify([r], [signer.public_key()], checks=[MPPChecks()]).ok


def test_an_action_asked_with_no_challenge_to_pay_stays_failed(mpp_seller):
    """payment-action-required with no fresh challenge: nothing for the payer to pay, so its row
    (unsupported_capability), never a pending receipt with no expiry. Catches pending made up without one."""
    http = attach(LocalSigner(SEED), [payer(push=False)], policy=NO_POLICY)
    mpp_seller.mode, mpp_seller.problem_with = "problem", (402, "payment-action-required")
    r = present(pay(http, mpp_seller.url)).to_dict()
    assert (r["outcome"]["status"], r["outcome"]["error"]["code"]) == ("failed", "unsupported_capability")


def test_an_unknown_token_is_not_paid(mpp_seller):
    from mpp import NoMethodFoundError

    mpp_seller.currency = "0x" + "77" * 20
    http = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY)
    r = present(pay(http, mpp_seller.url, raises=NoMethodFoundError)).to_dict()
    assert r["outcome"]["status"] == "failed" and "decimals" in r["outcome"]["error"]["message"]
    assert mpp_seller.paid == 0
    http = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY, assets={mpp_seller.currency: ("TOK", 2)})
    assert present(pay(http, mpp_seller.url)).to_dict()["amountSettled"] == {"amount": "100", "currency": "TOK"}


def test_no_payment_no_receipt_and_outside_a_block_nothing_is_paid(mpp_seller):
    from linkhash.provo import NoPaymentBlock

    http = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY)

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            pass
        with pytest.raises(NoPaymentBlock):  # no block open here (a worker thread, say): not paid unrecorded
            await http.get(mpp_seller.url)
        return p.receipt

    assert asyncio.run(go()) is None
    assert mpp_seller.paid == 0


def test_resolve_from_the_chain(mpp_seller):
    from support.rpc_node import RpcNode

    signer = LocalSigner(SEED)
    http = attach(signer, [payer()], policy=NO_POLICY)
    mpp_seller.mode = "lost"
    lost = pay(http, mpp_seller.url, raises=Exception)
    assert lost is not None
    x = lost.to_dict()["railDetail"]
    mined = {}  # the node's receipts, by transaction: none yet
    node = RpcNode(lambda method, params: mined.get(params[0]) if method == "eth_getTransactionReceipt" else None)
    config = MPPConfig(rpc={int(x["chainId"]): node.url})
    assert resolve(lost, prev_hash=lost.receipt_hash, signer=signer, config=config) is None  # not mined yet
    mined[x["txHash"]] = {"status": "0x1"}
    done = present(resolve(lost, prev_hash=lost.receipt_hash, signer=signer, config=config)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["railDetail"]["resolvesReceiptId"] == lost.receipt_id
    assert done["prevReceiptHash"] == lost.receipt_hash
    mined[x["txHash"]] = {"status": "0x0"}  # mined, and reverted: the transfer didn't happen
    reverted = present(resolve(lost, prev_hash=lost.receipt_hash, signer=signer, config=config)).to_dict()
    assert reverted["outcome"]["status"] == "failed" and reverted["amountSettled"] is None
    body = {k: v for k, v in lost.to_dict().items() if k not in ("prevReceiptHash", "receiptHash", "signature")}
    elsewhere = seal({**body, "railDetail": {**x, "chainId": 9}}, None, signer)
    with pytest.raises(ValueError, match="no RPC for chain 9"):  # a setup mistake, not "can't tell yet"
        resolve(elsewhere, prev_hash=None, signer=signer, config=config)
    report = verify([lost.to_dict(), done], [signer.public_key()], checks=[MPPChecks()])
    assert report.ok, report.error
    edited = json.loads(json.dumps(lost.to_dict()))
    edited["railDetail"]["txHash"] = "0x" + "00" * 32
    with pytest.raises(ValueError, match="edited"):
        resolve(edited, prev_hash=None, signer=signer)
    assert MPPConfig().rpc[42431].startswith("https://")


def test_checks_catch_a_resolution_of_a_final_receipt(mpp_seller):
    signer = LocalSigner(SEED)
    http = attach(signer, [payer()], policy=NO_POLICY)
    ok = pay(http, mpp_seller.url)
    assert ok is not None
    d = ok.to_dict()
    from linkhash.provo import seal
    from linkhash.provo.spec.outcome import ErrorCode, Outcome, Stage
    from linkhash.provo.spec.receipt import build

    # a resolution of a settled payment, built and signed as a resolution is (the payment's own fields, and
    # railDetail naming the receipt it resolves), with the public receipt and chain API
    body = build(
        idempotency_key=d["idempotencyKey"],
        signer=signer,
        agent_name=d["agent"]["name"],
        url=None,
        to=d["intent"]["to"],
        max_money=d["intent"]["maxMoney"],
        offer=d["offer"],
        verdict=None,
        outcome=Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE),
        rail="mpp",
        rail_detail={**d["railDetail"], "resolvesReceiptId": d["receiptId"], "resolvesVia": "chain_query"},
        created_at=d["timestamps"]["createdAt"],
        final_at=d["timestamps"]["finalAt"],
        rail_submitted_at=d["timestamps"]["railSubmittedAt"],
    )
    forged = seal(body, ok.receipt_hash, signer)
    report = verify([ok.to_dict(), forged], [signer.public_key()], checks=[MPPChecks()])
    assert report.error is not None
    assert not report.ok and "already final" in report.error


@pytest.mark.parametrize(
    "field, other, says",
    [
        ("recipient", "0x" + "99" * 20, "recipient differs from the offer's payTo"),
        ("challengeId", "another", "challengeId differs from the offer's offerRef"),
    ],
)
def test_checks_catch_a_receipt_that_paid_another_offer_than_it_names(mpp_seller, field, other, says):
    """What the rail recorded as paid is what was offered. Catches a receipt whose payment went to another recipient, or
    answered another challenge, that still verifies."""
    signer = LocalSigner(SEED)
    d = present(pay(attach(signer, [payer()], policy=NO_POLICY), mpp_seller.url)).to_dict()
    body = {k: v for k, v in d.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}
    assert verify([seal(body, None, signer)], [signer.public_key()], checks=[MPPChecks()]).ok
    odd = seal({**body, "railDetail": {**d["railDetail"], field: other}}, None, signer)
    report = verify([odd], [signer.public_key()], checks=[MPPChecks()])
    assert not report.ok and says in present(report.error)


def test_a_cap_that_skips_the_challenge_is_policy_blocked(mpp_seller):
    """pympp's tempo caps drop an over-cap challenge at selection (NoMethodFoundError),
    rather than refusing it while signing: still the payer's own policy."""
    import dataclasses

    from mpp import NoMethodFoundError

    capped = dataclasses.replace(payer(), can_handle_challenge=lambda c: int(c.request["amount"]) <= 5000)
    http = attach(LocalSigner(SEED), [capped], policy=NO_POLICY)
    r = present(pay(http, mpp_seller.url, raises=NoMethodFoundError)).to_dict()
    assert r["outcome"]["status"] == "policy_blocked" and mpp_seller.paid == 0
    assert r["offer"]["amount"] == {"amount": "0.01", "currency": "pathUSD"}  # what was asked, though nothing paid it


@pytest.mark.parametrize(
    "written, read_as, code",
    [
        ("payment-expired/", "payment-expired", "credential_expired"),  # a trailing slash
        ("https://seller.example/errors/payment-expired", "payment-expired", "credential_expired"),  # its last part
        (None, None, "counterparty_rejected"),  # no type: POV's default
    ],
)
def test_a_problem_s_type_is_read_however_the_seller_writes_it(mpp_seller, written, read_as, code):
    """Catches a type with a trailing slash, or another site's, misread, or a problem with no type given one."""
    http = attach(LocalSigner(SEED), [payer(push=False)], policy=NO_POLICY)
    mpp_seller.mode, mpp_seller.problem_with = "problem", (402, written)
    r = present(pay(http, mpp_seller.url)).to_dict()
    assert (r["outcome"]["error"]["code"], r["railDetail"].get("problemType")) == (code, read_as)


def test_a_second_rail_can_t_pay_in_a_block_another_rail_paid_in(mpp_seller, seller):
    """Catches a block another rail already paid in taken over by a second: one payment per block, whatever the rail,
    and the second is never paid."""
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo import OnePaymentPerBlock
    from linkhash.provo.rails import x402 as x402_rail

    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    session = x402_rail.attach(LocalSigner(SEED), client, policy=NO_POLICY)
    http = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY)

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            session.get(seller.url, timeout=10)
            with pytest.raises(OnePaymentPerBlock, match="one paid request per payment"):
                await http.get(mpp_seller.url)
        return p

    p = asyncio.run(go())
    assert p.receipt is not None
    assert p.receipt.to_dict()["railDetail"]["rail"] == "x402" and (seller.paid, mpp_seller.paid) == (1, 0)


def test_your_own_block_gets_its_reply_from_the_rail(mpp_seller):
    """In your own payment() block, MPP fills in p.response from the paid reply it saw: nothing to set. Catches
    p.response left empty (no reply) unless you set it."""
    http = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY)

    async def go():
        with payment(agent_name="trip-agent", idempotency_key="k-reply", prev_hash=None) as p:
            await http.get(mpp_seller.url)
        return p

    p = asyncio.run(go())
    assert p.response.status_code == 200 and p.response.json() == {"data": "ok"}
