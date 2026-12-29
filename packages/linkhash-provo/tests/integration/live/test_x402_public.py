"""Live: real test-USDC payments through the official x402 SDK and the public
x402.org facilitator (or, on Base Sepolia, your own: PROVO_BASE_FACILITATOR), on
Base Sepolia (EIP-3009 and Permit2) and Solana devnet,
each paid once through requests (x402ClientSync) and once through httpx (the
async x402Client), plus one EVM reply lost on purpose and resolved from the
chain. Every receipt is linked to the one before, across networks and
clients, and the whole chain is verified at the end. About 0.07 test USDC.

    PROVO_LIVE_TESTNET=1 uv run --group x402 pytest tests/integration/live/test_x402_public.py -v -s
"""

import asyncio
import os
import time
from decimal import Decimal

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run live testnet payments", allow_module_level=True)

import httpx
import requests
from eth_account import Account
from solders.keypair import Keypair
from support.live_chains import (  # noqa: F401  (pytest fixtures, used by name)
    FAUCET_URL,
    NETWORKS,
    PRICE,
    WALLETS,
    _fee_payer,
    balance,
    facilitator,
    seller,
    supported,
    wait_for_balance,
    wait_for_tx,
)
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner, EthAccountSignerWithRPC
from x402.mechanisms.evm.upto import UptoEvmClientScheme
from x402.mechanisms.svm.exact import register_exact_svm_client
from x402.mechanisms.svm.signers import KeypairSigner

from linkhash.provo import NO_POLICY, LocalSigner, verify
from linkhash.provo.rails.x402 import X402Checks, X402Config, attach, payment, resolve

KEY = LocalSigner(bytes(range(32)))
CHAIN = []  # every receipt these tests make, in order: each links to the one before


def _with_schemes[C: (x402Client, x402ClientSync)](c: C, net, permit2: bool, upto: bool) -> C:
    if net["family"] == "evm":
        acct = Account.from_key(WALLETS["evm_payer"]["key"])
        register_exact_evm_client(c, EthAccountSignerWithRPC(acct, net["rpc"]) if permit2 else EthAccountSigner(acct))
        if upto:  # upto settles through Permit2: its signer needs the RPC too, for the gasless approval
            c.register(net["caip2"], UptoEvmClientScheme(EthAccountSignerWithRPC(acct, net["rpc"])))
        return c
    return register_exact_svm_client(c, KeypairSigner(Keypair.from_bytes(bytes(WALLETS["sol_payer"]["key"]))))


def _session(net, permit2=False, use_httpx=False, upto=False):
    if use_httpx:
        return attach(KEY, _with_schemes(x402Client(), net, permit2, upto), policy=NO_POLICY)
    return attach(KEY, _with_schemes(x402ClientSync(), net, permit2, upto), policy=NO_POLICY)


def _pay(session, url, key):
    prev = CHAIN[-1]["receiptHash"] if CHAIN else None
    if not hasattr(session, "mount"):  # an httpx.AsyncClient: pay inside a coroutine, as you would

        async def go():
            async with session:
                with payment(agent_name="test-agent", idempotency_key=key, prev_hash=prev) as p:
                    try:
                        p.response = await session.get(url, timeout=120)
                    except Exception as e:
                        p.response = e
            return p

        p = asyncio.run(go())
    else:
        with payment(agent_name="test-agent", idempotency_key=key, prev_hash=prev) as p:
            try:
                p.response = session.get(url, timeout=120)
            except Exception as e:  # a lost reply, or a refusal: the receipt is set anyway
                p.response = e
    assert p.receipt is not None
    CHAIN.append(p.receipt.to_dict())
    assert p.receipt.prev_hash == (prev or "genesis")
    return p


@pytest.mark.parametrize("use_httpx", [False, True], ids=["requests", "httpx"])
@pytest.mark.parametrize(
    "name,permit2",
    [("base-sepolia", False), ("base-sepolia", True), ("solana-devnet", False)],
    ids=["base-eip3009", "base-permit2", "solana"],
)
def test_live_payment_gives_a_signed_linked_receipt(name, permit2, use_httpx, seller, supported, capsys):
    net = NETWORKS[name]
    fee_payer = None if net["family"] == "evm" else _fee_payer(supported, net["caip2"], 2)
    seller.charge(net, 2, fee_payer, permit2=permit2)
    payer_before, seller_before = balance(net, net["payer"]), balance(net, net["seller"])
    assert payer_before >= int(PRICE), f"payer needs refilling at {FAUCET_URL}"
    p = _pay(_session(net, permit2, use_httpx), seller.url, f"live-{name}-{permit2}-{use_httpx}-{os.urandom(3).hex()}")
    assert isinstance(p.response.raw, (requests.Response, httpx.Response))  # either client's own answer
    assert p.response.status_code == 200 and seller.settles and seller.settles[0][1].success, seller.settles
    tx = seller.settles[0][1].transaction
    assert p.receipt is not None
    d = p.receipt.to_dict()
    assert d["outcome"]["status"] == "settled" and d["railReference"] == tx
    assert d["amountSettled"] == {"amount": "0.01", "currency": "USDC"} == d["intent"]["maxMoney"]
    assert (
        d["verdict"]["kind"] == "allow" and d["agent"]["name"] == "test-agent" and d["offer"]["payTo"] == net["seller"]
    )
    ok, _ = wait_for_tx(net, tx)
    assert ok, f"transaction {tx} not confirmed"
    assert wait_for_balance(net, net["seller"], seller_before + int(PRICE)) == seller_before + int(PRICE)
    assert balance(net, net["payer"]) == payer_before - int(PRICE)
    with capsys.disabled():
        print(
            f"\n  {name}{' permit2' if permit2 else ''} ({'httpx' if use_httpx else 'requests'}): "
            f"{d['receiptId']} settled {tx}"
        )


def test_live_lost_reply_is_resolved_from_the_chain(seller, capsys):
    net = NETWORKS["base-sepolia"]
    seller.charge(net, 2, None)
    seller.drop_reply = True
    payer_before = balance(net, net["payer"])
    try:
        p = _pay(_session(net), seller.url, "live-lost-" + os.urandom(3).hex())
    finally:
        seller.drop_reply = False
    assert p.receipt is not None
    assert p.receipt.status == "settlement_unknown" and p.receipt.to_dict()["railDetail"]["transferMethod"] == "eip3009"
    tx = seller.settles[0][1].transaction
    assert wait_for_tx(net, tx)[0]
    resolved = None
    for _ in range(20):
        resolved = resolve(
            p.receipt, prev_hash=CHAIN[-1]["receiptHash"], signer=KEY, config=X402Config(rpc={net["caip2"]: net["rpc"]})
        )
        if resolved is not None:
            break
        time.sleep(3)
    assert resolved is not None
    d = resolved.to_dict()
    CHAIN.append(d)
    assert d["outcome"]["status"] == "settled" and d["railReference"].lower() == tx.lower()
    assert (
        d["railDetail"]["resolvesReceiptId"] == p.receipt.receipt_id and d["railDetail"]["resolvesVia"] == "chain_query"
    )
    assert balance(net, net["payer"]) == payer_before - int(PRICE)  # paid once
    with capsys.disabled():
        print(f"\n  lost reply: {d['receiptId']} resolves {p.receipt.receipt_id}")


def _resolve_lost(net, p):
    """Ask the chain about a lost reply until it can tell (a fresh transaction takes a few seconds to show)."""
    for _ in range(20):
        config = X402Config(rpc={net["caip2"]: net["rpc"]})
        resolved = resolve(p.receipt, prev_hash=CHAIN[-1]["receiptHash"], signer=KEY, config=config)
        if resolved is not None:
            CHAIN.append(resolved.to_dict())
            return CHAIN[-1]
        time.sleep(3)
    raise AssertionError("the chain never told")


def test_live_lost_solana_reply_is_resolved_by_the_payers_signature(seller, supported, capsys):
    """Solana: the transaction id is the facilitator's signature, unknown until it settles; the receipt keeps
    the payer's own signature, which resolve() finds among the payer's transactions."""
    net = NETWORKS["solana-devnet"]
    seller.charge(net, 2, _fee_payer(supported, net["caip2"], 2))
    seller.drop_reply = True
    try:
        p = _pay(_session(net), seller.url, "live-lost-sol-" + os.urandom(3).hex())
    finally:
        seller.drop_reply = False
    assert p.receipt is not None
    x = p.receipt.to_dict()["railDetail"]
    assert p.receipt.status == "settlement_unknown" and x["transferMethod"] == "svm" and x["payerSignature"]
    tx = seller.settles[0][1].transaction
    d = _resolve_lost(net, p)
    assert d["outcome"]["status"] == "settled" and d["railReference"] == tx
    with capsys.disabled():
        print(f"\n  lost Solana reply: {d['receiptId']} resolves {p.receipt.receipt_id} ({tx[:12]}…)")


def test_live_lost_upto_reply_reads_what_moved(seller, supported, capsys):
    """upto: the payer signs at most PRICE and the seller charges 40% of it; with the reply lost, only the
    chain's Transfer event says how much moved."""
    net = NETWORKS["base-sepolia"]
    kind = next((k for k in supported.kinds if k.scheme == "upto" and str(k.network) == net["caip2"]), None)
    if kind is None:
        pytest.skip("this facilitator settles no upto on Base Sepolia: test_x402_mezo.py pays one")
    charged = int(PRICE) * 4 // 10
    seller.charge(net, 2, None, upto_facilitator=kind.extra["facilitatorAddress"], charged=charged)
    seller.drop_reply = True
    payer_before = balance(net, net["payer"])
    try:
        p = _pay(_session(net, upto=True), seller.url, "live-lost-upto-" + os.urandom(3).hex())
    finally:
        seller.drop_reply = False
    assert p.receipt is not None
    assert p.receipt.status == "settlement_unknown" and p.receipt.to_dict()["railDetail"]["scheme"] == "upto"
    tx = seller.settles[0][1].transaction
    assert wait_for_tx(net, tx)[0]
    d = _resolve_lost(net, p)
    assert d["outcome"]["status"] == "settled" and d["railReference"].lower() == tx.lower()
    assert int(Decimal(d["amountSettled"]["amount"]) * 10**6) == charged and d["anomalies"] is None
    assert balance(net, net["payer"]) == payer_before - charged  # charged once, and less than signed
    with capsys.disabled():
        print(f"\n  lost upto reply: settled {d['amountSettled']['amount']} of {d['intent']['maxMoney']['amount']}")


def test_live_the_whole_chain_verifies(supported):
    upto = any(k.scheme == "upto" for k in supported.kinds)  # its lost reply, and what resolves it
    assert len(CHAIN) == (12 if upto else 10), "run the whole file"
    report = verify(CHAIN, [KEY.public_key()], checks=[X402Checks()])
    assert report.ok and report.chains == 1 and report.count == len(CHAIN), report
    assert report.statuses == (
        {"settled": 9, "settlement_unknown": 3} if upto else {"settled": 8, "settlement_unknown": 2}
    )
