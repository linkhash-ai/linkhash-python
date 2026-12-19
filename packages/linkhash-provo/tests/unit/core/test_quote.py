"""provo.Quote: every quote says which case it is, never a bare None."""

import pytest
from support.values import present

from linkhash.provo import ErrorCode, Quote, QuoteStatus

OFFER = {"amount": {"amount": "0.01", "currency": "USDC"}, "rail": "x402", "offerRef": "sha256:" + "0" * 64}
ALLOW = {"kind": "allow", "decisionId": "dec_1", "policyMode": "local", "policyVersion": None, "reasons": []}


def test_each_case_carries_what_it_says():
    q = Quote(status=QuoteStatus.OFFERED, rail="x402", offer=OFFER, verdict=ALLOW)
    assert q.allowed and q.to_dict() == {
        "status": "offered",
        "rail": "x402",
        "offer": OFFER,
        "verdict": ALLOW,
        "error": None,
    }
    assert not Quote(status=QuoteStatus.OFFERED, rail="x402", offer=OFFER, verdict={**ALLOW, "kind": "deny"}).allowed
    assert Quote(status=QuoteStatus.OFFERED, rail="x402", offer=OFFER).allowed  # no policy ran: nothing refused
    assert not Quote(status=QuoteStatus.FREE, rail="x402").allowed  # nothing to pay
    u = Quote.unsupported("card", ErrorCode.UNSUPPORTED_CAPABILITY, "a card can't ask a price")
    assert u.to_dict()["error"] == {
        "code": "unsupported_capability",
        "retryable": False,
        "retryAction": "change_rail",
        "message": "a card can't ask a price",
    }
    assert present(Quote.unavailable("x402", ErrorCode.TIMEOUT, "timed out").error).retryable  # POV: retry_same_key


@pytest.mark.parametrize(
    "build, why",
    [
        (lambda: Quote(status=QuoteStatus.OFFERED, rail="x402"), "carries its offer"),
        (lambda: Quote(status=QuoteStatus.UNSUPPORTED, rail="card"), "says why"),
        (lambda: Quote(status=QuoteStatus.UNAVAILABLE, rail="x402"), "says why"),
        (lambda: Quote(status=QuoteStatus.FREE, rail="x402", verdict=ALLOW), "allow comes only with an offer"),
        (
            lambda: Quote(
                status=QuoteStatus.FREE, rail="x402", error=Quote.unavailable("x", ErrorCode.TIMEOUT, "t").error
            ),
            "has no error",
        ),
    ],
)
def test_a_quote_that_would_be_ambiguous_is_refused(build, why):
    with pytest.raises(ValueError, match=why):
        build()
