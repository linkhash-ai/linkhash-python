"""UCP's page (docs/rails/ucp.md), run as written on UCP's install alone (httpx and ucp-sdk): each example from its
own file, against a stand-in UCP business and its tokenizer (support.guide_rails). Over MCP the examples need the MCP
SDK too, and with Stripe's tokens stripe-python: each of those is a test of its own."""

import pytest

pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")

from support.guide_examples import example_keys, shown
from support.guide_rails import json_after, runner, saved, stripe_at
from support.guide_stand_ins import RailsStub
from support.sdks import needs

from linkhash.provo import LocalSigner, verify

AGENT = LocalSigner(bytes.fromhex(example_keys()["PROVO_AGENT_SEED"])).public_key()


@pytest.fixture
def business():
    """The UCP business and its tokenizer, and Stripe's shared payment tokens (no SDK needed to serve them)."""
    rails = RailsStub(parts=("ucp", "tokens"))
    yield rails
    rails.close()


def test_the_ucp_page_s_examples_run(business, tmp_path):
    """UCP's page, in its order, on one chain, with the handler's tokenizer: a quote, then pay() (the railDetail the
    page shows is that receipt's), the building block, a quoted checkout turned down (`cancelled`), a pending receipt
    resolved once the business placed the order, and a reply UCP's SDK doesn't read as a checkout. Catches an example
    that no longer runs on UCP's install alone, or prints something else."""
    run = runner(tmp_path, rails=business)
    assert run("rails-ucp-pay") == shown("rails-ucp-pay")
    shown_detail = json_after("rails/ucp.md", "## What the receipt records")
    recorded = {k: v for k, v in saved(tmp_path)[0]["railDetail"].items() if v is not None}
    assert set(shown_detail) == set(recorded)  # every field the receipt has, and no other
    varies = {"sessionUrl", "business"}  # the stand-in's address
    assert {k: v for k, v in shown_detail.items() if k not in varies} == {
        k: v for k, v in recorded.items() if k not in varies
    }
    assert run("rails-ucp") == "ucp settled\n"
    assert run("rails-ucp-cancel") == shown("rails-ucp-cancel")
    business.business.mode = "async"  # complete answered complete_in_progress: the receipt is open
    assert run("rails-ucp") == "ucp pending\n"
    business.business.mode, business.business.state = "ok", "completed"  # the business placed the order since
    assert run("rails-ucp-resolve") == shown("rails-ucp-resolve")
    assert run("rails-ucp-read") == shown("rails-ucp-read")
    assert business.business.completes == 3 and business.issued == []  # never paid again; no Stripe token
    chain = saved(tmp_path)
    report = verify(chain, [AGENT])
    assert report.ok and report.chains == 1 and len(chain) == 5


@needs("mcp")
def test_the_ucp_page_s_mcp_examples_run(business, tmp_path):
    """UCP's page, over MCP: pay() naming the business it pays, and the building block on an MCP session, each against
    the business's MCP endpoint (the MCP SDK's own server). Needs the MCP SDK beside UCP's."""
    run = runner(tmp_path, rails=business)
    assert run("rails-ucp-mcp-pay") == shown("rails-ucp-mcp-pay")
    assert run("rails-ucp-mcp") == "ucp mcp settled\n"
    report = verify(saved(tmp_path), [AGENT])
    assert report.ok and report.chains == 1 and report.count == 2


@needs("stripe")
def test_the_ucp_page_s_stripe_examples_run(business, tmp_path):
    """UCP's page, with the config's Stripe token: issued to the Stripe profile the checkout's handler names. Needs
    stripe-python beside UCP's SDK."""
    run = runner(tmp_path, rails=business, more=stripe_at(business.url))
    assert run("rails-ucp-setup") == shown("rails-ucp-setup")
    assert [t["seller_details[network_business_profile]"] for t in business.issued] == ["profile_fare_shop"]
    assert business.business.completes == 1 and len(saved(tmp_path)) == 1
