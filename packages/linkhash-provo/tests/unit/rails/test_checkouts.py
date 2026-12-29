"""The checkout rails (ACP, UCP) with several sessions in one block: complete is checked and
recorded against the session it completes, not the last one fetched; a lost complete after
a cancel isn't read from the cancel's reply; a complete is never sent where no block is open;
and with the business's keys, UCP completes only a checkout whose own signature verifies. A checkout the
business signs is under UCP's AP2 extension, which also needs the user's mandates (UCP: a complete without them
must fail), so here, with none, a good signature passes its check and complete then waits for the mandates
(MandateRequired); one that completes with them is in tests/unit/mandates/test_ap2.py."""

import contextlib

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")

from support.checkout_shop import BASE, COMPLETE, BusinessKey, Shop  # noqa: E402
from support.sdks import CHECKOUT_RAILS, needs  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, NoPaymentBlock, PolicyBlocked, payment, policy, verify  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
RAILS = {"acp": acp, "ucp": ucp}
SESSIONS = {"dear": {"total": 89900, "merchant": "shop_bad"}, "cheap": {"total": 1000, "merchant": "shop_ok"}}


def shop(rail, policy=NO_POLICY, **kw):
    s = Shop(rail, SESSIONS, **kw)
    return s, s.client(RAILS[rail].attach, SIGNER, policy=policy)


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_the_policy_checks_the_session_being_completed(rail):
    s, http = shop(rail, policy=policy(policy_id="t", max_per_tx={"USD": "100"}))
    with (
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
        pytest.raises(PolicyBlocked),
    ):
        http.get(f"/{s.path}/dear")  # 899 USD: over the policy
        http.get(f"/{s.path}/cheap")  # 10 USD: looked at, not paid
        http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
    assert p.receipt is not None
    assert s.completes == [] and p.receipt.status == "policy_blocked"


@needs("ucp_sdk")
def test_ucp_s_payee_is_the_checkout_being_completed():
    s = Shop("ucp", SESSIONS)
    only_cheap = policy(policy_id="t", merchant_allowlist=[f"{BASE}/{s.path}/cheap"])  # only that checkout
    http = s.client(ucp.attach, SIGNER, policy=only_cheap)
    with (
        payment(agent_name="a", idempotency_key="k", prev_hash=None),
        pytest.raises(PolicyBlocked, match="merchant_not_in_allowlist"),
    ):
        http.get(f"/{s.path}/dear")  # shop_bad's
        http.get(f"/{s.path}/cheap")  # shop_ok's
        http.post(f"/{s.path}/dear/complete", json=COMPLETE["ucp"])
    assert s.completes == []


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_refused_complete_records_its_own_session(rail):
    s, http = shop(rail)
    s.complete_with = 400
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        http.get(f"/{s.path}/dear")
        http.get(f"/{s.path}/cheap")
        http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["offer"]["offerRef"] == "dear" and r["offer"]["amount"]["amount"] == "899"
    checks = acp.ACPChecks() if rail == "acp" else ucp.UCPChecks()
    report = verify([r], [SIGNER.public_key()], checks=[checks])
    assert report.ok, report.error


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_lost_complete_after_a_cancel_is_unknown(rail):
    s, http = shop(rail)
    s.complete_with = "lost"
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p, pytest.raises(httpx.ReadTimeout):
        http.get(f"/{s.path}/dear")
        http.get(f"/{s.path}/cheap")
        http.post(f"/{s.path}/cheap/cancel")  # "cancel a session you won't pay"
        http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
    assert s.cancels == ["cheap"] and s.completes == ["dear"]
    assert p.receipt is not None
    assert p.receipt.status == "settlement_unknown"  # not the cancel's 200, read as this complete's


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_no_block_open_complete_isn_t_sent(rail):
    s, http = shop(rail)
    with pytest.raises(NoPaymentBlock):
        http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
    assert s.completes == []
    http.post(f"/{s.path}/dear/cancel")  # canceling pays nothing: it goes out, with no receipt
    assert s.cancels == ["dear"]


def signed_shop():
    key = BusinessKey()
    s = Shop("ucp", SESSIONS, key=key)
    return s, s.client(ucp.attach, SIGNER, business_keys=[key.jwk()])


def complete(s, http, sid, *, look_at=(), then=()):
    """Complete sid, looking at it after the checkouts in look_at and before those in then."""
    with payment(agent_name="a", idempotency_key=f"k-{sid}", prev_hash=None) as p:
        for other in (*look_at, sid, *then):
            http.get(f"/{s.path}/{other}")
        with contextlib.suppress(ucp.MerchantAuthorizationInvalid, ucp.MandateRequired):
            http.post(f"/{s.path}/{sid}/complete", json=COMPLETE["ucp"])
    assert p.receipt is not None
    return p.receipt.to_dict()


def waits_for_the_mandates(r) -> bool:
    """The business's signature verified, and complete wasn't sent for want of the user's mandates."""
    message = (r["outcome"].get("error") or {}).get("message") or ""
    return r["railDetail"]["merchantAuthorizationVerified"] is True and message.startswith("mandate_required")


def refused_for_its_signature(r) -> bool:
    """Complete wasn't sent because the business's signature didn't verify, not for want of a mandate."""
    message = (r["outcome"].get("error") or {}).get("message") or ""
    refused = r["outcome"]["status"] == "failed" and message.startswith("merchant_authorization_invalid")
    return refused and r["railDetail"]["merchantAuthorizationVerified"] is False


@needs("ucp_sdk", "ap2")
def test_with_the_business_s_keys_a_good_signature_passes_its_check():
    s, http = signed_shop()
    r = complete(s, http, "dear")
    assert s.completes == [] and waits_for_the_mandates(r)


@needs("ucp_sdk", "ap2")  # the business's keys need AP2's SDK, which checks their signature
@pytest.mark.parametrize("signature", [None, "garbage", "eyJhbGciOiJFUzI1NiJ9.e30.c2ln", {"not": "a jws"}])
def test_with_the_business_s_keys_an_unsigned_or_unreadable_checkout_isn_t_completed(signature):
    """Catches a signature that can't be read taken as verified: the receipt says it's the signature that stopped it,
    where a good one would only wait for the mandates."""
    s, http = signed_shop()
    s.signature["dear"] = signature
    r = complete(s, http, "dear")
    assert s.completes == [], r["outcome"]
    if signature is None:
        assert r["outcome"]["error"]["message"].startswith("merchant_authorization_missing")
    else:
        assert refused_for_its_signature(r), r["outcome"]


@needs("ucp_sdk", "ap2")
@pytest.mark.parametrize("seen", [{"look_at": ["cheap"]}, {"then": ["cheap"]}], ids=["before", "after"])
def test_another_checkout_s_good_signature_doesn_t_count(seen):
    """Catches a checkout completed on the signature of another one, looked at before it or after it."""
    s, http = signed_shop()
    s.signature["dear"] = "garbage"
    r = complete(s, http, "dear", **seen)  # cheap's signature is good, dear's isn't
    assert s.completes == [] and refused_for_its_signature(r), r["outcome"]


@needs("ucp_sdk", "ap2")
def test_the_business_s_keys_may_come_from_a_function_read_once_for_each_payment():
    """business_keys= a function: what it returns is the business's keys for that payment (read once, however often
    the checkout is seen), so a rotated key is picked up, and None checks nothing."""
    key, calls, now = BusinessKey(), [], {}
    s = Shop("ucp", SESSIONS, key=key)

    def business_keys(url):
        calls.append(url)
        return now["keys"]

    http = s.client(ucp.attach, SIGNER, business_keys=business_keys)
    now["keys"] = [key.jwk()]
    r = complete(s, http, "dear", look_at=["cheap", "dear"])
    assert s.completes == [] and waits_for_the_mandates(r)
    assert calls == [f"{BASE}/{s.path}/cheap"]  # the first checkout it saw, the business's: read once
    now["keys"] = [BusinessKey().jwk()]  # another key: the business's signature no longer verifies
    r = complete(s, http, "cheap")
    assert s.completes == [] and r["outcome"]["error"]["message"].startswith("merchant_authorization_invalid")
    assert len(calls) == 2
    now["keys"], s.signature["cheap"] = None, None  # no keys: nothing is checked, so an unsigned checkout completes
    r = complete(s, http, "cheap")
    assert s.completes == ["cheap"] and r["outcome"]["status"] == "settled"


@needs("ucp_sdk", "ap2")
def test_a_later_unsigned_version_of_the_checkout_isn_t_completed():
    s, http = signed_shop()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None):
        http.get(f"/{s.path}/dear")  # signed
        s.signature["dear"], s.sessions = None, {**SESSIONS, "dear": {"total": 99900, "merchant": "shop_bad"}}
        http.get(f"/{s.path}/dear")  # the total changed, unsigned
        with pytest.raises(ucp.MerchantAuthorizationInvalid):
            http.post(f"/{s.path}/dear/complete", json=COMPLETE["ucp"])
    assert s.completes == []
