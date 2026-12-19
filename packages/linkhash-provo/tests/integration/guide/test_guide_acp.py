"""ACP's page (docs/rails/acp.md), run as written on ACP's install alone (httpx): each example from its own file,
against a stand-in ACP merchant and its payment provider (support.guide_rails). The page's Stripe token examples need
stripe-python too, so that test runs where both are installed."""

import pytest

pytest.importorskip("httpx", reason="install with: uv run --group rails ...")

from support.guide_examples import example_keys, shown
from support.guide_rails import json_after, runner, saved, stripe_at
from support.guide_stand_ins import RailsStub
from support.sdks import needs

from linkhash.provo import LocalSigner, verify

AGENT = LocalSigner(bytes.fromhex(example_keys()["PROVO_AGENT_SEED"])).public_key()


@pytest.fixture
def merchant():
    """The ACP merchant and its payment provider, and Stripe's shared payment tokens (no SDK needed to serve them)."""
    rails = RailsStub(parts=("acp", "tokens"))
    yield rails
    rails.close()


def test_the_acp_page_s_examples_run(merchant, tmp_path):
    """ACP's page, in its order, on one chain, with the payment provider's delegated token: pay() after a quote (the
    railDetail the page shows is that receipt's), a quoted session turned down (`cancelled`), and an open receipt
    resolved once the merchant placed the order. Catches an example that no longer runs on httpx alone, or prints
    something else."""
    run = runner(tmp_path, rails=merchant)
    assert run("rails-acp-pay") == shown("rails-acp-pay")
    shown_detail = json_after("rails/acp.md", "## What the receipt records")
    recorded = {k: v for k, v in saved(tmp_path)[0]["railDetail"].items() if v is not None}
    assert set(shown_detail) == set(recorded)  # every field the receipt has, and no other
    varies = {"sessionUrl", "allowanceExpiresAt"}  # the stand-in's address, and an expiry 15 minutes from now
    assert {k: v for k, v in shown_detail.items() if k not in varies} == {
        k: v for k, v in recorded.items() if k not in varies
    }
    assert run("rails-acp-cancel") == shown("rails-acp-cancel")
    merchant.shop.mode = "error"  # complete answered 500: the receipt is open
    assert run("rails-acp") == "acp settlement_unknown\n"
    merchant.shop.mode, merchant.shop.state = "ok", "completed"  # the merchant placed the order since
    assert run("rails-acp-resolve") == shown("rails-acp-resolve")
    # the provider's tokens, none from Stripe; and no checkout completed twice
    assert merchant.issued == [] and merchant.shop.completes == 2
    chain = saved(tmp_path)
    report = verify(chain, [AGENT])
    assert report.ok and report.chains == 1 and len(chain) == 4


@needs("stripe")
def test_the_acp_page_s_stripe_examples_run(merchant, tmp_path):
    """ACP's page, with Stripe's shared payment tokens: the config's token step, and a step that picks Stripe's token
    by the session's providers, each token to the merchant's Stripe profile. Needs stripe-python beside httpx."""
    run = runner(tmp_path, rails=merchant, more=stripe_at(merchant.url))
    assert run("rails-acp-setup") == shown("rails-acp-setup")
    assert [t["seller_details[network_business_profile]"] for t in merchant.issued] == ["profile_fare_shop"]
    assert run("rails-acp-stripe") == shown("rails-acp-stripe")
    assert len(merchant.issued) == 2 and merchant.shop.completes == 2
    report = verify(saved(tmp_path), [AGENT])
    assert report.ok and report.chains == 1 and report.count == 2
