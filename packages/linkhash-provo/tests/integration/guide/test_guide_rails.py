"""The guide's examples that pay on several rails at once, run as written with every rail's SDK installed: Every rail
at once (docs/every-rail.md), a merchant your agent finds (docs/found-merchants.md), and what came back across a
chain of every rail (docs/your-chain.md). Each from its own file, against local stand-ins: the x402 stub seller, an
MPP seller and a Tempo node, and one server playing the ACP merchant, its payment provider, a UCP business and its
tokenizer, and Stripe's API (support.guide_rails). Each rail's own page is tested on its rail's install alone, in
its own file here."""

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("stripe", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group x402 --group rails ...")

from support.guide_examples import shown
from support.guide_rails import config_folder, runner
from support.guide_stand_ins import RailsStub


@pytest.fixture
def rails():
    """Every part: the ACP merchant and its provider, the UCP business and its tokenizer, Stripe's API."""
    stub = RailsStub()
    yield stub
    stub.close()


def test_the_config_example_runs(seller, mpp_seller, tempo, rails, tmp_path):
    """Every rail at once's config: every rail configured, and one payment each over x402 and MPP."""
    config_folder(tmp_path, rails, tempo)  # provo.json and its keys, in the folder the examples run in
    run = runner(tmp_path, x402_seller=seller, mpp_seller=mpp_seller, rails=rails, tempo=tempo)
    assert run("rails-setup") == shown("rails-setup")
    assert seller.paid == 1 and mpp_seller.paid == 1


def test_the_basics_trip_runs(seller, mpp_seller, tempo, rails, tmp_path):
    """Every rail at once: a trip under one budget, with the basics only: every client from the config (x402, MPP,
    the checkouts with their credential steps, the card's issuer), every payment through pay() or apay()."""
    config_folder(tmp_path, rails, tempo)
    run = runner(tmp_path, x402_seller=seller, mpp_seller=mpp_seller, rails=rails, tempo=tempo)
    assert run("basics-trip") == shown("basics-trip")
    assert seller.paid == 1 and mpp_seller.paid == 1 and rails.shop.completes == 1  # each in its own currency
    assert rails.business.completes == 0 and not any(rails.issuing.auths.values())  # refused before either was paid
    # one token from the agent's Stripe account: the ACP fare's, to the merchant's profile (the room was refused first)
    assert [t["seller_details[network_business_profile]"] for t in rails.issued] == ["profile_fare_shop"]


def test_the_basics_options_run(seller, mpp_seller, tempo, rails, tmp_path):
    """Every rail at once, your options: tried in your order, with no quote first: x402's price is over the budget (its
    receipt is the refusal), and the card pays, under one key, in one chain."""
    config_folder(tmp_path, rails, tempo)
    run = runner(tmp_path, x402_seller=seller, mpp_seller=mpp_seller, rails=rails, tempo=tempo)
    assert run("basics-options") == shown("basics-options")
    assert seller.paid == 0 and rails.issuing.creates == 1


def test_the_same_trip_by_hand_runs(seller, mpp_seller, tempo, rails, tmp_path):
    """Every rail at once, by hand: all five rails attached, with no config, each payment in its own payment() block,
    one chain, checked at the end with every rail's own checks."""
    run = runner(tmp_path, x402_seller=seller, mpp_seller=mpp_seller, rails=rails, tempo=tempo)
    assert run("rails-all") == shown("rails-all")
    assert seller.paid == 1 and mpp_seller.paid == 1 and rails.shop.completes == 1 and rails.business.completes == 1
    assert rails.issuing.creates == 1 and all(c["status"] == "active" for c in rails.issuing.cards.values())


def test_the_found_merchant_example_runs(seller, mpp_seller, tempo, rails, tmp_path):
    """Found merchants: the config's rails, and a merchant found at run time: discover reads each site's profile, the
    chosen one gets a rail made then (its keys from its profile), refused by a policy naming only the shops set up, then
    paid under one that names it too, on the one chain."""
    found = RailsStub(parts=("ucp",))  # the business the agent found, at an origin of its own
    try:
        more = {
            '"https://shop.example"': repr(rails.url),
            '"https://hotel-b.example"': repr(found.url),
            '"https://blog.example"': repr(seller.url),  # a site that's no UCP business
            '"https://tokenizer.example/ucp/tokenize"': repr(rails.url + "/tokenizer/ucp/tokenize"),
        }
        folder = config_folder(tmp_path, rails, tempo)
        run = runner(
            tmp_path, x402_seller=seller, mpp_seller=mpp_seller, rails=rails, tempo=tempo, more=more, path=[folder]
        )
        assert run("basics-found") == shown("basics-found")
        assert found.business.completes == 1 and rails.business.completes == 0  # paid once, at the one it found
    finally:
        found.close()


def test_what_came_back_is_read_across_every_rail(seller, mpp_seller, tempo, rails, tmp_path):
    """Your chain, money that came back: check_refunds over a chain of every rail's payments (MPP's, x402's, a
    checkout's on ACP and on UCP, and a card's, refunded), finding the card's refund and saying which it didn't ask.
    The examples before it make that chain, each as its own page shows it."""
    run = runner(tmp_path, x402_seller=seller, mpp_seller=mpp_seller, rails=rails, tempo=tempo)
    for name in ("rails-mpp", "rails-pick", "rails-pick-sync", "rails-acp", "rails-ucp", "rails-ucp-pay", "rails-card"):
        run(name)
    run("rails-card-pay")
    run("rails-card-money-back")  # the merchant refunds it
    assert run("rails-check-refunds") == shown("rails-check-refunds")  # that refund, chain-wide
