"""A card can't ask the merchant's price: cards.quote() always says so."""

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.stripe_issuing import FakeIssuing  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, QuoteStatus  # noqa: E402
from linkhash.provo.rails.card.stripe import attach  # noqa: E402


def test_a_card_quote_is_unsupported_and_asks_nothing():
    issuing = FakeIssuing()
    cards = attach(
        LocalSigner(bytes(range(32))), stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY
    )
    q = cards.quote()
    assert q.status is QuoteStatus.UNSUPPORTED and q.offer is None and q.verdict is None
    assert q.error is not None
    assert q.error.code.value == "unsupported_capability" and q.error.retry_action.value == "change_rail"
    assert issuing.writes == 0 and not issuing.cards  # Stripe wasn't asked anything that changes
