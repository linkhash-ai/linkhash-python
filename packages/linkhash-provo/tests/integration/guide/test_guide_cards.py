"""The cards page (docs/rails/cards.md), run as written on each issuer's install alone: the Stripe Issuing examples
with stripe-python, against a stand-in for Stripe's Issuing API; the Lithic ones with lithic, against a stand-in for
Lithic's API (support.guide_rails). Each example from its own file."""

import re

import pytest
from support.guide_examples import example_keys, shown
from support.guide_rails import STDERR, runner, saved, unlocked_warning
from support.guide_stand_ins import RailsStub
from support.paths import guide_text
from support.sdks import needs
from support.values import present

from linkhash.provo import LocalSigner, verify

AGENT = LocalSigner(bytes.fromhex(example_keys()["PROVO_AGENT_SEED"])).public_key()


@pytest.fixture
def issuing():
    """Stripe's Issuing API with its test helpers, which play the merchant: it needs stripe-python, as the page does."""
    pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    rails = RailsStub(parts=("issuing",))
    yield rails
    rails.close()


@needs("stripe")
def test_the_stripe_cards_examples_run(issuing, tmp_path):
    """The page's Stripe Issuing card: the building block, pay() with the card, what came back, and of two cards the
    single-use one, handed over with the warning the page shows. Catches an example that no longer runs on
    stripe-python alone, or prints something else."""
    run = runner(tmp_path, rails=issuing)
    assert run("rails-card") == "card settled\n"
    assert run("rails-card-pay") == "card settled\n"  # the same purchase, in one pay() call
    assert run("rails-card-money-back") == "[('refund', '0.01', True)]\n"
    assert run("rails-card-locks") == shown("rails-card-locks")  # of two cards, the single-use one
    assert unlocked_warning() in STDERR["rails-card-locks"]  # ... handed over with the warning the page shows
    assert all(c["status"] == "active" for c in issuing.issuing.cards.values())
    chain = saved(tmp_path)
    report = verify(chain, [AGENT])
    assert report.ok and report.chains == 1 and {r["railDetail"]["issuer"] for r in chain} == {"stripe"}


@needs("stripe")
def test_the_stripe_cards_config_issue_and_resolve_examples_run(issuing, tmp_path):
    """The card rail from a config of its own (Stripe Issuing alone, its railDetail as the page shows it); Provo
    issuing a card, limiting it again and canceling it; and a pending payment resolved once the merchant captures."""
    config = present(re.search(r"<!-- config:card-stripe -->\n```json\n(.*?)```", guide_text(), re.S)).group(1)
    config = config.replace('"issuing": {}', f'"issuing": {{}}, "base_url": "{issuing.url}"')
    assert issuing.url in config
    (tmp_path / "provo.json").write_text(config)
    run = runner(tmp_path, rails=issuing)
    assert run("rails-card-config") == shown("rails-card-config")  # first: the stand-in's ids are the page's
    assert "isn't locked to a merchant" in STDERR["rails-card-config"]
    assert run("rails-card-issue") == shown("rails-card-issue")
    assert issuing.issuing.cards["ic_2"]["status"] == "canceled"  # the card Provo issued, canceled when asked
    assert run("rails-card-resolve") == shown("rails-card-resolve")
    chain = saved(tmp_path)
    assert [r["outcome"]["status"] for r in chain] == ["settled", "settled", "settled", "pending", "settled"]
    report = verify(chain, [AGENT])
    assert report.ok and report.chains == 1 and {r["railDetail"]["issuer"] for r in chain} == {"stripe"}


@needs("lithic")
def test_the_lithic_cards_examples_run(lithic_api, tmp_path):
    """The page's Lithic card, and a Lithic card locked to its vendor with Lithic's conditional rule (declining every
    merchant but the vendor), promoted, which pays before a card for any merchant. With the rule left a draft, it locks
    nothing: the card for any merchant, with the lower limit, goes first and is declined, and the other card pays
    next, each with its receipt. Catches an example that no longer runs on lithic alone, or prints something else."""
    run = runner(tmp_path, lithic=lithic_api)
    assert run("rails-lithic") == "lithic settled\n"
    assert run("rails-card-lithic-lock") == shown("rails-card-lithic-lock")
    assert "isn't locked" not in STDERR["rails-card-lithic-lock"]  # the locked card paid: no warning
    unpromoted = tmp_path / "unpromoted"  # the same, with the rule left a draft: it locks nothing
    unpromoted.mkdir()
    draft = {"lc.auth_rules.v2.promote(rule.token)": "pass"}
    out = runner(unpromoted, lithic=lithic_api, more=draft)("rails-card-lithic-lock")
    declined, paid = saved(unpromoted)  # the lower limit went first, and was declined; then the other card paid
    assert declined["outcome"]["status"] == "failed" and declined["outcome"]["error"]["code"] == "limit_exceeded"
    assert paid["outcome"]["status"] == "settled" and out == "the locked card settled\n"
    assert STDERR["rails-card-lithic-lock"].count("isn't locked to a merchant") == 2  # each card, as it was handed over
    chain = saved(tmp_path)
    report = verify(chain, [AGENT])
    assert report.ok and report.chains == 1 and {r["railDetail"]["issuer"] for r in chain} == {"lithic"}
