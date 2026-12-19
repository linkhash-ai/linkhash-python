"""UCP over MCP with the official MCP SDK (in-process: its Client talking to its
MCPServer), so attach_mcp is tested against the real call_tool and results."""

import asyncio

import pytest

pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
pytest.importorskip("mcp", reason="install with: uv run --group rails ...")

from mcp import Client
from support.ucp_business import Business, business_server, instrument
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify
from linkhash.provo.rails.ucp import UCPChecks, attach_mcp

SEED = bytes(range(32))
META = {"ucp-agent": {"profile": "https://agent.example/.well-known/ucp"}}


def test_a_checkout_over_the_mcp_sdk():
    b = Business()

    async def go():
        async with Client(business_server(b)) as client:
            shop = attach_mcp(LocalSigner(SEED), client, policy=NO_POLICY)
            c = (
                await shop.call_tool("create_checkout", {"meta": META, "checkout": {"line_items": []}})
            ).structured_content
            with payment(agent_name="trip-agent", idempotency_key="mcp-sdk-1", prev_hash=None) as p:
                await shop.call_tool(
                    "complete_checkout", {"meta": META, "id": c["id"], "checkout": {"payment": instrument()}}
                )
            return p.receipt

    r = present(asyncio.run(go())).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railReference"] == "ord_1"
    assert r["railDetail"]["transport"] == "mcp" and r["railDetail"]["handlerId"] == "stripe_payments"
    assert r["railDetail"]["business"] == r["offer"]["payTo"] == "https://shop.example"  # whom, from its order
    assert b.seen_keys == ["mcp-sdk-1"]  # the idempotency key Provo put in meta reached the business
    assert verify([r], [LocalSigner(SEED).public_key()], checks=[UCPChecks()]).ok


def test_a_tool_that_fails_after_complete_is_unknown():
    b = Business()
    b.mode = "lost"  # the business raises mid-complete: the tool fails (is_error), and may have charged

    async def go():
        async with Client(business_server(b)) as client:
            shop = attach_mcp(LocalSigner(SEED), client, policy=NO_POLICY)
            c = (await shop.call_tool("create_checkout", {"meta": META, "checkout": {}})).structured_content
            with payment(agent_name="a", idempotency_key="mcp-sdk-2", prev_hash=None) as p:
                await shop.call_tool(
                    "complete_checkout", {"meta": META, "id": c["id"], "checkout": {"payment": instrument()}}
                )
            return p.receipt

    r = present(asyncio.run(go())).to_dict()
    assert r["outcome"]["status"] == "settlement_unknown" and b.completes == 1


def test_your_own_block_gets_the_tool_s_result_as_its_reply():
    """Over MCP, complete's tool result is the block's reply: its checkout through json(), and no HTTP status. Catches
    p.response left empty in your own block, or the result left as it came (no json() to call)."""
    b = Business()

    async def go():
        async with Client(business_server(b)) as client:
            shop = attach_mcp(LocalSigner(SEED), client, policy=NO_POLICY)
            created = await shop.call_tool("create_checkout", {"meta": META, "checkout": {"line_items": []}})
            c = created.structured_content
            with payment(agent_name="trip-agent", idempotency_key="mcp-reply", prev_hash=None) as p:
                await shop.call_tool(
                    "complete_checkout", {"meta": META, "id": c["id"], "checkout": {"payment": instrument()}}
                )
            return p

    p = asyncio.run(go())
    assert p.response.status_code is None and p.response.json()["status"] == "completed"
