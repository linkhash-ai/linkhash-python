"""provo.setup() for payment channels and UCP over MCP, with no attach() of yours: x402's batch settlement on a
network (the SDK's scheme, made once and registered on every x402 client the config makes, so pay() and apay() carry
on one channel), an MPP session from the config's Tempo method (rails.session()), and UCP checkouts over a business's
MCP endpoint (apay(..., transport="mcp"), its session made for the call). Offline: stand-in sellers, chains and an
MCP business."""

import asyncio
import threading

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mcp", reason="install with: uv run --group x402 --group rails ...")

from mcp import Client
from support.guide_stand_ins import RailsStub, ucp_mcp_server
from support.mpp_session import CHAIN, PATH_USD, SessionSeller, TempoNode
from support.mpp_session import KEY as TEMPO_KEY
from support.values import present
from support.x402_batch import KEY as EVM_KEY
from support.x402_batch import NET, BatchNode, BatchSeller

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, policy, seal, verify
from linkhash.provo.rails import mpp, ucp, x402

SIGNER = LocalSigner(bytes(range(32)))
PROFILE = "https://agent.example/.well-known/ucp"


def d(r) -> dict:
    return r if isinstance(r, dict) else r.to_dict()


def head(saved):
    return d(saved[-1])["receiptHash"] if saved else None


def summary(receipts, action: str) -> list[tuple]:
    out = []
    for r in map(d, receipts):
        amount = r["amountSettled"] or r["intent"]["maxMoney"] or {}
        out.append((r["outcome"]["status"], r["railDetail"].get(action), amount.get("amount")))
    return out


def batch_config(**batch) -> dict:
    network = {"network": NET, "payer_key": {"env": "EVM_PAYER"}, "batch_settlement": batch}
    return {"agent": {"name": "route-agent"}, "x402": {"networks": [network]}}


def test_x402_batch_settlement_from_the_config(tmp_path, monkeypatch):
    """One scheme per network, on the kept sync client and on each async one made for a call: a payment through
    either carries on the same channel, its running total rising. The SDK's own refund (rails.batch_settlement)
    closes it, and resolve_channel reads the rest from the chain. salt picks the channel; storage keeps it."""
    monkeypatch.setenv("EVM_PAYER", EVM_KEY)
    node = BatchNode()
    seller = BatchSeller(node)  # 0.01 USDC a request
    try:
        kept = tmp_path / "channels"
        rails = provo.setup(
            batch_config(channel_salt="0x" + "11" * 32, storage_folder=str(kept)), policy=NO_POLICY, signer=SIGNER
        )
        saved: list = []
        for i in range(2):
            saved += provo.pay(seller.url, rails=rails, idempotency_key=f"route-{i}", prev_hash=head(saved)).receipts
        later = asyncio.run(provo.apay(seller.url, rails=rails, idempotency_key="route-2", prev_hash=head(saved)))
        saved += later.receipts
        mine = provo.pay(
            seller.url, rails=[present(rails.x402)], idempotency_key="route-3", prev_hash=head(saved)
        )  # no agent_name
        saved += mine.receipts
        assert summary(saved, "channelAction") == [
            ("escrowed", "deposit", "0.05"),
            ("pending", "voucher", "0.01"),
            ("pending", "voucher", "0.01"),
            ("pending", "voucher", "0.01"),  # apay's: a client made for the call, the same scheme
            ("pending", "voucher", "0.01"),
        ]
        rs = list(map(d, saved))
        assert [r["railDetail"]["cumulativeAmount"] for r in rs[1:]] == ["10000", "20000", "30000", "40000"]
        assert {r["agent"]["name"] for r in rs} == {"route-agent"}  # the config's, on the client it made too
        channel = rs[0]["railDetail"]["channelId"]
        assert {r["railDetail"]["channelId"] for r in rs} == {channel} and any(kept.iterdir())
        assert rails.list_rails()[0].get("channels") == [NET]

        back = rails.batch_settlement[NET].refund(seller.url)  # the SDK's own close: no block, no receipt
        assert back.success
        saved += x402.resolve_channel(
            saved, prev_hash=head(saved), signer=SIGNER, config=x402.X402Config(rpc={NET: node.url})
        )
        assert summary(saved[5:], "channelAction") == [("settled", "claim", "0.04"), ("released", "refund", "0.01")]
        report = verify(list(map(d, saved)), [SIGNER.public_key()], checks=[x402.X402Checks()])
        assert report.ok and report.chains == 1, report

        other = provo.setup(batch_config(), policy=NO_POLICY, signer=SIGNER)  # the SDK's default salt: another channel
        p = provo.pay(seller.url, rails=other, idempotency_key="route-4", prev_hash=None)
        assert d(p.receipts[0])["railDetail"]["channelId"] != channel
    finally:
        seller.close()
        node.close()


def test_payments_at_once_through_one_channel_sign_one_running_total(monkeypatch):
    """The SDK moves a channel's running total on only when the seller answers, so payments at once through one
    channel (one Rails, shared by threads) each sign the same total, and a seller keeps one voucher of each. Linked
    onto one chain as they're saved, the receipts show it, and X402Checks flags it: a channel pays one request at
    a time (the guide's rule)."""
    monkeypatch.setenv("EVM_PAYER", EVM_KEY)
    node = BatchNode()
    seller = BatchSeller(node)
    try:
        rails = provo.setup(batch_config(), policy=NO_POLICY, signer=SIGNER)
        chain = [d(r) for r in provo.pay(seller.url, rails=rails, idempotency_key="open", prev_hash=None).receipts]
        seller.hold, made, lock = threading.Barrier(3, timeout=10), [], threading.Lock()

        def pay(i):
            p = provo.pay(seller.url, rails=rails, idempotency_key=f"at-once-{i}", prev_hash=None)
            with lock:
                made.extend(d(r) for r in p.receipts)

        threads = [threading.Thread(target=pay, args=(i,)) for i in range(3)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        for r in made:  # linked as each is saved, onto the newest
            body = {k: v for k, v in r.items() if k not in ("receiptHash", "signature", "prevReceiptHash")}
            chain.append(seal(body, chain[-1]["receiptHash"], SIGNER))
        assert [r["railDetail"]["cumulativeAmount"] for r in chain[1:]] == ["10000", "20000", "20000", "20000"]
        report = verify(chain, [SIGNER.public_key()], checks=[x402.X402Checks()])
        assert report.error is not None
        assert not report.ok and "running totals don't rise" in report.error
    finally:
        seller.close()
        node.close()


def tempo_config(**session) -> dict:
    method = {"chain_id": CHAIN, "payer_key": {"env": "TEMPO_PAYER"}, "token_address": PATH_USD}
    return {"agent": {"name": "route-agent"}, "mpp": {"tempo": [{**method, **session}]}}


def test_an_mpp_session_from_the_config(monkeypatch):
    """rails.session() is pympp's session manager on Provo's transport, paying with the config's Tempo key on its
    chain and RPC, its limits the config's session (or the call's): pay through it with apay(rails=[session]), no
    agent_name needed, and close it with pympp's own close()."""
    monkeypatch.setenv("TEMPO_PAYER", TEMPO_KEY)
    node = TempoNode()
    seller = SessionSeller(node)  # 0.01 pathUSD a request, a suggested deposit of 0.05
    try:
        rails = provo.setup(
            tempo_config(rpc_url=node.url, session={"max_deposit": "0.1"}), policy=NO_POLICY, signer=SIGNER
        )

        async def go():
            saved: list = []
            async with rails.session() as m:
                for i in range(3):
                    p = await provo.apay(seller.url, rails=[m], idempotency_key=f"route-{i}", prev_hash=head(saved))
                    saved += p.receipts
                await m.close()  # pympp's own: the seller settles, the rest comes back
            return saved

        saved = asyncio.run(go())
        config = mpp.MPPConfig(rpc={CHAIN: node.url})
        saved += mpp.resolve_session(saved, prev_hash=head(saved), signer=SIGNER, config=config)
        assert summary(saved, "sessionAction") == [
            ("escrowed", "open", "0.05"),
            ("pending", "open", "0.01"),
            ("pending", "voucher", "0.01"),
            ("pending", "voucher", "0.01"),
            ("settled", "close", "0.03"),
            ("released", "close", "0.02"),
        ]
        rs = list(map(d, saved))
        assert {r["agent"]["name"] for r in rs} == {"route-agent"}
        assert verify(rs, [SIGNER.public_key()], checks=[mpp.MPPChecks()]).ok
        assert rails.list_rails()[1].get("channels") == [f"tempo:{CHAIN}"]
    finally:
        seller.close()
        node.close()

    uncapped = provo.setup(
        tempo_config(), policy=NO_POLICY, signer=SIGNER
    )  # no session in the config: the call gives the cap
    with pytest.raises(ValueError, match=r"mpp\.tempo\[0\]\.session\.max_deposit"):
        uncapped.session()  # pympp's default would let the seller size the deposit
    with pytest.raises(ValueError, match=f"no mpp.tempo method on chain {CHAIN + 1}"):
        uncapped.session(chain_id=CHAIN + 1, max_deposit="1")
    with pytest.raises(ValueError, match="mpp_methods= can't"):
        provo.setup({"agent": {"name": "a"}}, policy=NO_POLICY, signer=SIGNER, mpp_methods=lambda: []).session(
            max_deposit="1"
        )


def test_a_ucp_checkout_over_mcp_from_the_config():
    """With "mcp" in ucp.transports, discover() offers the business's MCP endpoint, and apay(..., transport="mcp")
    checks out there: an MCP session made for the call (mcp_client=, here a business in process), attached with
    the config's UCP settings, whom it pays the endpoint's business (which an allowlist matches), and your step
    asking the handler's tokenizer over REST. pay() given rails is apay() run to completion,
    so it checks out over MCP too. A config that doesn't list it can't."""
    stub = RailsStub(total=1000)  # the business's profile and its handler's tokenizer, over REST
    try:
        stub.business.mcp = endpoint = f"{stub.url}/ucp/mcp"
        opened = []

        def mcp_client(url):
            opened.append(url)
            return Client(ucp_mcp_server(total=1000))  # what's at that endpoint: the business, in process

        ucp_config = {"platform_profile_url": PROFILE, "transports": ["rest", "mcp"]}
        config = {"agent": {"name": "trip-agent"}, "ucp": ucp_config}

        def shops(*allowed):  # rails set up under a policy that allows these businesses, and their tokenizer's step
            listed = policy(policy_id="shops", merchant_allowlist=list(allowed))
            made = provo.setup(config, policy=listed, signer=SIGNER, mcp_client=mcp_client)
            shop = present(made.ucp)
            return made, ucp.tokenize(shop, f"{stub.url}/tokenizer/ucp/tokenize")  # the tokenizer, over REST

        rails, token = shops("127.0.0.1")
        offers = provo.discover(stub.url, rails=rails)
        assert [o.detail["transport"] for o in offers] == ["rest", "mcp"] and offers[1].detail["endpoint"] == endpoint
        assert rails.list_rails()[3].get("transports") == ["rest", "mcp"]

        def pay(key, through, at=endpoint, merchant=None):
            async def go():
                try:
                    return await provo.apay(
                        at,
                        rails=through[0],
                        idempotency_key=key,
                        prev_hash=None,
                        options=provo.ucp(cart=room(), transport="mcp", merchant=merchant, credential=through[1]),
                    )
                except PolicyBlocked as e:
                    return e.payment

            return asyncio.run(go())

        paid = pay("m1", (rails, token))
        assert paid is not None
        r = d(paid.receipt)
        assert r["outcome"]["status"] == "settled" and r["railDetail"]["transport"] == "mcp"
        assert r["intent"]["to"]["url"] == stub.url and r["agent"]["name"] == "trip-agent"
        assert r["intent"]["maxMoney"] == {"amount": "10", "currency": "USD"}  # the config's tokenizer: its limit
        assert opened == [endpoint] and len([s for s in stub.seen if s[1].endswith("/tokenize")]) == 1
        refused = pay("m2", shops("shop.example"))  # another business allowed: refused before its token is asked for
        assert refused is not None
        assert d(refused.receipt)["outcome"]["status"] == "policy_blocked"
        assert len([s for s in stub.seen if s[1].endswith("/tokenize")]) == 1
        # an MCP endpoint somewhere else than its business: merchant= names whom the checkout pays
        elsewhere = "https://mcp.example/ucp"
        named = pay("m5", (rails, token), at=elsewhere, merchant=stub.url)
        assert named is not None
        assert (
            d(named.receipt)["outcome"]["status"] == "settled" and d(named.receipt)["intent"]["to"]["url"] == stub.url
        )
        unnamed = pay("m6", (rails, token), at=elsewhere)  # without it, the endpoint's: not the business allowed
        assert unnamed is not None
        assert d(unnamed.receipt)["intent"]["to"]["url"] == "https://mcp.example"
        assert d(unnamed.receipt)["outcome"]["status"] == "policy_blocked"

        quoted = asyncio.run(
            provo.aquote(endpoint, rails=rails, options=provo.ucp(cart=room(), transport="mcp"))
        )  # opened over MCP
        assert quoted.offer is not None
        assert quoted.status.value == "offered" and quoted.offer["amount"] == {"amount": "10", "currency": "USD"}
        pay_quoted = provo.apay(
            endpoint,
            rails=rails,
            idempotency_key="m7",
            prev_hash=None,
            options=provo.ucp(cart=room(), checkout=quoted, transport="mcp", credential=token),
        )
        assert d(asyncio.run(pay_quoted).receipt)["offer"]["offerRef"] == quoted.checkout  # that one, paid
        paid_from_sync_code = provo.pay(  # pay() is apay(), run to completion: over MCP too
            endpoint,
            rails=rails,
            idempotency_key="m3",
            prev_hash=None,
            options=provo.ucp(cart=room(), transport="mcp", credential=token),
        )
        assert d(paid_from_sync_code.receipt)["outcome"]["status"] == "settled"
        assert d(paid_from_sync_code.receipt)["railDetail"]["transport"] == "mcp"
        rest_only = {**config, "ucp": {**ucp_config, "transports": ["rest"]}}
        with pytest.raises(ValueError, match="ucp.transports doesn't list it"):
            asyncio.run(
                provo.apay(
                    endpoint,
                    rails=provo.setup(rest_only, policy=NO_POLICY, signer=SIGNER),
                    idempotency_key="m4",
                    prev_hash=None,
                    options=provo.ucp(cart=room(), transport="mcp"),
                )
            )
        with pytest.raises(ValueError, match='add "mcp"'):
            provo.setup(rest_only, policy=NO_POLICY, signer=SIGNER, mcp_client=mcp_client)
    finally:
        stub.close()


def room() -> dict:
    instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
    return {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": {"instruments": [instrument]}}
