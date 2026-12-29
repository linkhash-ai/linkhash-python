"""AP2 mandates (linkhash.provo.mandates.ap2), offline: real mandates signed with the official AP2 SDK (this
test
plays the bank), deciding the UCP checkouts under UCP's AP2 extension they're open around, after your policy, which
also get both closed mandates (ucp.mandates()): checked at the most each can charge before anything is written, and
counted from receipts afterwards at what each charged. Anywhere else a mandate doesn't apply, and it never decides
alone. The currencies, crypto and payment channels: test_ap2_currencies.py."""

import contextlib
import json
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("ap2", reason="install with: uv run --group ap2 ...")

from jwcrypto.jwk import JWK
from linkhash.core import canonicalize
from support.ap2_bank import AGENT, BANK, amount_range, budget, issue, jwk, payees, recurrence, reference
from support.ucp_ap2 import (
    CREDENTIAL_PROVIDER,
    SIGNER,
    CredentialProvider,
    SignedBusiness,
    buy,
    checkout_mandate,
    complete_with,
    shop,
    shop_jwk,
    unwrap,
)
from support.values import present

from linkhash import provo
from linkhash.provo import NO_POLICY, MandateViolation, PolicyBlocked, payment, policy, verify
from linkhash.provo.mandates.ap2 import MandateChecks, check_chain, mandate
from linkhash.provo.rails import ucp
from linkhash.provo.spec.verdicts import deciding


def d(p) -> dict:
    return p.receipt.to_dict()


# ---- before a checkout: your policy, then the mandate, at its total ---------------------------------------


def test_a_checkout_within_the_mandate():
    p, sent, _, m = buy(SignedBusiness(30000), issue(amount_range(500), budget(1000)))  # 300 USD
    r = d(p)
    assert r["outcome"]["status"] == "settled"
    assert r["intent"]["mandateRef"].startswith(f"ap2:{m.id}:")  # the open mandate, then the closed one
    assert p.mandate and p.mandate.count("~~") == 1 and sent["payment_mandate"] == p.mandate
    assert m.spent == {"amount": "300", "currency": "USD"} and m.uses == 1
    assert m.left == {"amount": "700", "currency": "USD"}
    yours, decided = r["verdict"]["decisions"]  # your policy's, then the mandate's own, with no policy id
    assert yours["kind"] == "allow" and yours["policyId"] == "agent"
    assert (
        decided["kind"] == "allow" and decided["policyId"] is None and decided["reasons"] == ["ap2: within the mandate"]
    )


def test_over_the_mandate_nothing_is_written_or_sent():
    """Your policy allowed it and held its amount, then the mandate refused: nothing is sent, and the policy gets the
    amount back. Catches each refusal shrinking the policy's budget for good."""
    b = SignedBusiness(30000)
    limits = policy(policy_id="agent", budget={"USD": "1000"}, receipts=[])
    p, sent, _, m = buy(b, issue(amount_range(100)), limits=limits)
    assert limits.held == {} and limits.left == {"USD": "1000"}
    assert "exceeds maximum" in sent["refused"] and "checkout_mandate" not in sent and b.completes == 0
    r = d(p)
    assert r["outcome"]["status"] == "policy_blocked" and r["verdict"]["kind"] == "deny"
    assert r["outcome"]["decisionId"] == present(deciding(r["verdict"]))["decisionId"]
    assert r["intent"]["maxMoney"] == {"amount": "300", "currency": "USD"}  # what it refused
    assert r["intent"]["mandateRef"].startswith(f"ap2:{m.id}:")  # a refused one carries its mandate too
    assert m.spent == {"amount": "0", "currency": "USD"}


def test_the_budget_counts_past_receipts_at_what_they_charged():
    token = issue(budget(500))
    first, *_ = buy(SignedBusiness(30000), token)
    second, sent, *_ = buy(SignedBusiness(30000), token, receipts=[d(first)], key="k2")  # 300 more: over
    assert second.receipt is not None
    assert "budget" in sent["refused"] and second.receipt.status == "policy_blocked"
    third, _, _, m = buy(SignedBusiness(20000), token, receipts=[d(first), d(second)], key="k3")  # 200 fits
    assert third.receipt is not None
    assert third.receipt.status == "settled" and m.spent == {"amount": "500", "currency": "USD"} and m.uses == 2


def test_a_payment_mandate_that_names_its_checkout_mandate_pays_under_that_one_only():
    """AP2's payment.reference. Catches every payment under such a mandate refused, one paid with another checkout
    mandate or none beside it, and a chain said to break a limit its receipts can't show."""
    named = checkout_mandate("trip-shop")
    token = issue(amount_range(500), reference(named))
    p, _, _, m = buy(SignedBusiness(30000), token, checkout=named)
    assert d(p)["outcome"]["status"] == "settled" and m.uses == 1
    [report] = check_chain([d(p)], issuer_keys=bank_public())
    assert report.ok and "PaymentReference" not in report.checked and "AmountRange" in report.checked
    other, sent, _, m = buy(SignedBusiness(30000), token, checkout=checkout_mandate("trip-shop", "another-shop"))
    assert d(other)["outcome"]["status"] == "policy_blocked" and m.uses == 0
    assert "PaymentReference mismatch" in sent["refused"]


@pytest.mark.parametrize(
    "mode, status",
    [("lost", "settlement_unknown"), ("async", "pending")],  # no reply came back; the business is still completing it
)
def test_an_unresolved_payment_counts_at_its_maximum(mode, status):
    """Catches a payment that may have charged counted as nothing, by the mandate before the next payment or by
    check_chain() afterwards."""
    token = issue(budget(500))
    business = SignedBusiness(30000)
    business.mode = mode
    p, *_ = buy(business, token)
    assert p.receipt is not None
    assert p.receipt.status == status
    with mandate(token, issuer_key=BANK, agent_key=AGENT, receipts=[d(p)]) as m:
        assert m.spent == {"amount": "300", "currency": "USD"} and m.uses == 1  # at the most it may have charged
    [report] = check_chain([d(p)], issuer_keys=bank_public())
    assert report.spent == {"amount": "300", "currency": "USD"} and report.uses == 1


def test_the_payee_is_the_checkout_s_merchant():
    p, sent, *_ = buy(SignedBusiness(1000), issue(payees("airline-1")))  # the business is trip-shop
    assert p.receipt is not None
    assert sent.get("refused") and p.receipt.status == "policy_blocked"
    p, *_ = buy(SignedBusiness(1000, merchant="airline-1"), issue(payees("airline-1")), key="k2")
    assert p.receipt is not None
    assert p.receipt.status == "settled"


def test_recurrence_counts_uses():
    token, saved = issue(amount_range(100), budget(1000), recurrence(2)), []
    for key in ("a", "b"):
        p, *_ = buy(SignedBusiness(1000), token, receipts=saved, key=key)
        assert p.receipt is not None
        assert p.receipt.status == "settled"
        saved.append(d(p))
    p, sent, *_ = buy(SignedBusiness(1000), token, receipts=saved, key="c")
    assert p.receipt is not None
    assert "occurrences" in sent["refused"] and p.receipt.status == "policy_blocked"


def test_a_mandate_counts_only_its_own_currency():
    p, sent, *_ = buy(SignedBusiness(30000, currency="EUR"), issue(budget(1000)))  # a USD mandate
    assert "no mandate counts EUR (USD)" in sent["refused"] and "nothing is converted" in sent["refused"]
    assert p.receipt is not None
    assert p.receipt.status == "policy_blocked"


def test_with_no_mandate_for_its_currency_the_refusal_says_what_each_counts():
    with mandate(issue(budget(100, currency="EUR")), issuer_key=BANK, agent_key=AGENT):
        p, sent, *_ = buy(SignedBusiness(30000, currency="GBP"), issue(budget(1000)))  # and a USD mandate
    assert p.receipt is not None
    assert "no mandate counts GBP (EUR; USD)" in sent["refused"] and p.receipt.status == "policy_blocked"


def _named_in(sent) -> tuple:
    """(payee, payment_instrument) as the closed payment mandate names them, read as the credential provider does."""
    from ap2.sdk.mandate import MandateClient

    hops = MandateClient().verify(
        token=sent["payment_mandate"], key_or_provider=lambda token: BANK, expected_aud=CREDENTIAL_PROVIDER
    )
    assert isinstance(hops, list)  # a chain verifies to its hops
    return hops[-1]["payee"], hops[-1]["payment_instrument"]


def test_the_payment_mandate_names_the_payee_and_instrument_you_give():
    """payment(payee=, instrument=): who is paid and with what, as the closed payment mandate names them (an instrument
    with no type is the rail's); by default the checkout's merchant, and the rail."""
    _, sent, *_ = buy(SignedBusiness(1000), issue(budget(500)))
    assert _named_in(sent) == ({"id": "trip-shop", "name": "Trip Shop"}, {"id": "ucp", "type": "ucp"})
    payee = {"id": "airline-1", "name": "Example Air", "website": "https://air.example"}
    card = {"id": "card-1", "type": "card", "description": "the agent's card"}
    _, sent, *_ = buy(SignedBusiness(1000), issue(budget(500)), payee=payee, instrument=card, key="k2")
    assert _named_in(sent) == (payee, card)
    _, sent, *_ = buy(SignedBusiness(1000), issue(budget(500)), instrument={"id": "card-1"}, key="k3")
    assert _named_in(sent)[1] == {"id": "card-1", "type": "ucp"}


def test_while_the_payment_runs_what_was_decided_carries_the_closed_mandate():
    """provo.decided(), for code the rail's SDK calls once the mandate decided (a credential step, a wallet behind a
    vault): its intent names the closed mandate (mandateRef) and carries it (mandate), as the receipt does."""
    http = shop(SignedBusiness(30000), policy=policy(policy_id="agent", max_per_tx={"USD": "1000"}))
    with (
        mandate(issue(budget(500)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("trip-shop")),
        payment(agent_name="trip-agent", idempotency_key="k", prev_hash=None) as p,
    ):
        c = http.post("/checkout-sessions", json={}).json()
        sent = ucp.mandates(http, c, credential_provider=CREDENTIAL_PROVIDER)
        seen = present(provo.decided()).intent
        complete_with(http, c, sent)
    intent = d(p)["intent"]
    assert seen is not None
    assert p.receipt is not None
    assert p.receipt.status == "settled" and seen == intent and seen["mandate"] == sent["payment_mandate"]


def test_an_order_completed_in_another_currency_counts_toward_the_mandate_at_what_was_decided():
    """The business completed in EUR the checkout decided in USD. Catches it left out of the mandate and the limits,
    and a hold that stays for good."""
    b = SignedBusiness(30000)
    b.settles_in = "EUR"
    limits = policy(policy_id="agent", budget={"USD": "1000"}, receipts=[])
    p, *_ = buy(b, issue(budget(500)), limits=limits)
    assert d(p)["outcome"]["status"] == "settled"
    assert d(p)["amountSettled"] == {"amount": "300", "currency": "USD"}
    assert limits.held == {} and limits.left == {"USD": "700"}


def test_a_payment_resolved_later_keeps_its_mandate_and_counts_once():
    """A lost reply, resolved later from the business: the receipt that resolves it carries the same intent, its
    mandate too, so the chain's mandate checks read it as the payment it resolves. Catches one payment counted twice,
    once lost and once resolved."""
    token, lost = issue(budget(500)), SignedBusiness(30000)
    lost.mode = "lost"  # complete reached the business; no reply came back
    p, *_ = buy(lost, token)
    assert p.receipt is not None
    assert p.receipt.status == "settlement_unknown"
    lost.state = "completed"
    done = present(ucp.resolve(p.receipt, prev_hash=p.receipt.receipt_hash, signer=SIGNER, http=shop(lost))).to_dict()
    assert done["outcome"]["status"] == "settled" and done["intent"] == d(p)["intent"] and done["intent"]["mandate"]
    m = mandate(token, issuer_key=BANK, agent_key=AGENT, receipts=[d(p), done])
    [report] = check_chain([d(p), done], issuer_keys=bank_public(), credits={})
    assert m.spent == report.spent == {"amount": "300", "currency": "USD"} and m.uses == report.uses == 1


def test_a_bad_mandate_is_refused_at_the_door():
    with pytest.raises(ValueError, match="expired"):
        mandate(issue(amount_range(10), exp_in=-10), issuer_key=BANK, agent_key=AGENT).__enter__()
    with pytest.raises(ValueError, match="another key"):
        mandate(issue(amount_range(10), holder=jwk("someone-else")), issuer_key=BANK, agent_key=AGENT).__enter__()
    with pytest.raises(ValueError, match="^this AP2 checkout mandate is bound to another key"):
        theirs = checkout_mandate("trip-shop", holder=jwk("someone-else"))
        mandate(issue(amount_range(10)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=theirs)
    # what doesn't verify is a ValueError too, as documented: AP2's SDK raised its JWS library's error (signed by
    # someone other than the bank, or tampered with) or NotImplementedError (not an SD-JWT), which a caller catching
    # ValueError missed
    good = issue(amount_range(10))
    header, _, rest = good.partition(".")
    for token, key in (
        (good, jwk("not-the-bank")),
        (header + ".eyJmb28iOiAiYmFyIn0." + rest.partition(".")[2], BANK),  # its payload swapped
        ("not a mandate", BANK),
    ):
        with pytest.raises(ValueError, match=r"^this AP2 mandate doesn't verify with the issuer key given \("):
            mandate(token, issuer_key=key, agent_key=AGENT)
    with pytest.raises(ValueError, match=r"^this AP2 checkout mandate doesn't verify"):
        mandate(good, issuer_key=BANK, agent_key=AGENT, checkout_mandate=issue(amount_range(10), bank=jwk("x")))
    with (
        mandate(issue(amount_range(10)), issuer_key=BANK, agent_key=AGENT),
        pytest.raises(ValueError, match="mandate_ref"),
        payment(agent_name="a", idempotency_key="k", prev_hash=None, mandate_ref="x"),
    ):
        pass
    with pytest.raises(TypeError):  # nothing is converted: there's no currency map
        unknown: dict = {"currencies": {"USDC": "USD"}}  # as a dict: the type checker refuses the keyword too
        mandate(issue(budget(10)), issuer_key=BANK, agent_key=AGENT, **unknown).__enter__()


@pytest.mark.parametrize("which, said", [("open", "the mandate"), ("checkout_open", "the checkout mandate")])
def test_a_mandate_that_expires_after_it_is_made_pays_nothing_more(which, said):
    """An agent keeps the object while the user's permission ends: the payment mandate's, or the checkout mandate's.
    Catches expiry checked only when mandate() is called."""
    b = SignedBusiness(1000)
    m = mandate(issue(budget(500)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate(b.merchant))
    http = shop(b, policy=policy(policy_id="agent", max_per_tx={"USD": "1000"}))
    with (
        pytest.raises(PolicyBlocked, match=f"ap2: {said} has expired"),
        m,
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        c = http.post("/checkout-sessions", json={}).json()
        getattr(m, which).exp = int(time.time()) - 1  # as if made a while ago: its end has passed since
        complete_with(http, c, ucp.mandates(http, c, credential_provider=CREDENTIAL_PROVIDER))
    assert d(p)["outcome"]["status"] == "policy_blocked" and b.completes == 0 and m.uses == 0 and m.held == {}


# ---- only the calls that ask for it -----------------------------------------------------------------


def by_the_policy_alone(decisions) -> bool:
    """The policy decided, and the mandate didn't come in (a rail's own controls may have, PRF §3.5)."""
    return "agent" in [x["policyId"] for x in decisions] and not any(
        why.startswith("ap2:") for x in decisions for why in x["reasons"]
    )


def plain_shop(business, policy=NO_POLICY):
    """The agent's UCP client for a business that doesn't sign its checkouts: not under UCP's AP2 extension.
    policy: what decides every payment made through it (by default none, said outright)."""
    import httpx
    from support.ucp_business import BASE

    return ucp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(business)), policy=policy)


def x402_session(policy=NO_POLICY):
    """An x402 client attached with policy (by default none, said outright)."""
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo.rails import x402

    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    return x402.attach(SIGNER, client, policy=policy)


def test_a_mandate_decides_only_a_checkout_under_ap2(seller):
    """The mandate comes in only where the protocol carries it, a UCP checkout under UCP's AP2 extension: an x402
    payment, and a UCP checkout the business doesn't sign, are decided by the policy alone, even past the mandate's
    100 USD, and their receipts carry no mandate."""
    pytest.importorskip("x402")
    from support.ucp_business import Business, instrument

    limits = policy(policy_id="agent", max_per_tx={"USD": "1000", "USDC": "1"})
    session, plain = x402_session(limits), Business(30000)  # 300 USD, unsigned: not under UCP's AP2 extension
    with mandate(issue(amount_range(100)), issuer_key=BANK, agent_key=AGENT) as m:  # 100 USD each
        with payment(agent_name="a", idempotency_key="data", prev_hash=None) as data:
            session.get(seller.url)
        with payment(agent_name="a", idempotency_key="ticket", prev_hash=None) as ticket:
            http = plain_shop(plain, limits)
            c = http.post("/checkout-sessions", json={}).json()
            http.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    for p in (data, ticket):
        r = d(p)
        assert r["outcome"]["status"] == "settled" and r["intent"]["mandateRef"] is None
        assert by_the_policy_alone(r["verdict"]["decisions"])
    assert seller.paid == 1 and plain.completes == 1 and m.uses == 0


def test_a_mandate_never_decides_alone(seller):
    """With the user's mandate open and clients attached with no policy (NO_POLICY), nothing is paid, on any rail: the
    refusal says to give a policy, which decides every payment."""
    pytest.importorskip("x402")
    from support.ucp_business import Business, instrument

    session, plain, b = x402_session(), Business(1000), SignedBusiness(1000)
    with mandate(
        issue(budget(1000)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("trip-shop")
    ) as m:
        with (
            pytest.raises(Exception, match="never decides a payment alone"),  # the SDK's error, carrying the refusal
            payment(agent_name="a", idempotency_key="data", prev_hash=None) as data,
        ):
            session.get(seller.url)
        with (
            pytest.raises(PolicyBlocked, match="never decides a payment alone"),
            payment(agent_name="a", idempotency_key="ticket", prev_hash=None) as ticket,
        ):
            http = plain_shop(plain)
            c = http.post("/checkout-sessions", json={}).json()
            http.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
        with (
            pytest.raises(PolicyBlocked, match="never decides a payment alone"),
            payment(agent_name="a", idempotency_key="signed", prev_hash=None) as signed,
        ):
            http = shop(b)
            ucp.mandates(http, http.post("/checkout-sessions", json={}).json(), credential_provider=CREDENTIAL_PROVIDER)
    for p in (data, ticket, signed):
        assert d(p)["outcome"]["status"] == "policy_blocked"
    assert seller.paid == 0 and plain.completes == 0 and b.completes == 0 and m.uses == 0


def test_the_policy_decides_a_mandated_checkout_first():
    """Your policy is the umbrella: it decides first, then the mandate. Its decision token binds the payment, not
    the mandate closed after it, so the receipt still verifies."""
    limits = policy(policy_id="trip", max_per_tx={"USD": "1000"})
    p, *_ = buy(SignedBusiness(30000), issue(budget(1000)), limits=limits)
    r = d(p)
    assert [(x["policyId"], x["kind"]) for x in r["verdict"]["decisions"]] == [("trip", "allow"), (None, "allow")]
    assert limits.spent == {"USD": "300"}
    report = verify([r], [SIGNER.public_key()], checks=[ucp.UCPChecks()])
    assert report.ok, report.error


def test_a_checkout_the_policy_refuses_is_never_put_to_the_mandate():
    """The policy refused first: the mandate wasn't asked, so nothing was closed or held, and the receipt carries
    no mandate."""
    b = SignedBusiness(30000)
    p, sent, _, m = buy(b, issue(budget(1000)), limits=policy(policy_id="trip", max_per_tx={"USD": "100"}))
    r = d(p)
    assert r["outcome"]["status"] == "policy_blocked" and "policy trip" in sent["refused"] and b.completes == 0
    assert [x["policyId"] for x in r["verdict"]["decisions"]] == ["trip"]
    assert r["intent"]["mandateRef"] is None and r["intent"]["mandate"] is None and not m.held and m.uses == 0


def test_a_checkout_refused_before_complete_still_names_its_instrument():
    """Refused by your policy in ucp.mandates(), before any token is asked for or complete is sent: the receipt
    still says which instrument would have paid (its handler and type, never its credential), from the create that
    named it, as a refused complete's receipt does."""
    from support.ucp_business import BASE, instrument

    b = SignedBusiness(30000)  # 300 USD, over the policy's 100
    usd = mandate(issue(budget(1000)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("trip-shop"))
    cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument("x402")}
    options = provo.ucp(cart=cart, credential=CredentialProvider(), credential_provider=CREDENTIAL_PROVIDER)
    limits = policy(policy_id="trip", max_per_tx={"USD": "100"})
    with pytest.raises(PolicyBlocked, match="policy trip") as refused:
        provo.pay(BASE, rails=[shop(b, policy=limits)], options=options, mandates=usd, **trip("k"))
    r = d(refused.value.payment)
    assert r["outcome"]["status"] == "policy_blocked" and b.completes == 0
    named = r["railDetail"]
    assert (named["handlerId"], named["instrumentType"], named["instrumentBrand"], named["instrumentLast4"]) == (
        "x402",
        "card",
        "visa",
        "4242",
    )
    assert "spt_secret" not in json.dumps(r)


def test_a_quote_whose_price_rose_names_the_instrument_its_checkout_carries():
    """pay(q) reads the quote's checkout again; its price rose after the quote, above the quote's own ceiling, so
    it's price_exceeded in ucp.mandates(), before complete (a policy refusing it would be policy_blocked). Nothing
    sent in that payment named the instrument, but the checkout the business returned carries it (UCP's checkout has
    payment.instruments, and UCP's sample business returns the ones the create named), so the receipt says what
    would have paid."""
    from support.ucp_business import BASE, instrument

    from linkhash.provo import QuoteStatus

    b = SignedBusiness(30000, keeps_payment=True)  # 300 USD when quoted
    rails = [shop(b, policy=policy(policy_id="trip", max_per_tx={"USD": "1000"}))]
    usd = mandate(
        issue(budget(1000)),
        issuer_key=BANK,
        agent_key=AGENT,
        receipts=[],
        checkout_mandate=checkout_mandate("trip-shop"),
    )
    cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument("x402")}
    options = provo.ucp(cart=cart, credential=CredentialProvider(), credential_provider=CREDENTIAL_PROVIDER)
    q = provo.quote(BASE, rails=rails, options=options, mandates=usd)
    assert q.offer is not None
    assert q.status is QuoteStatus.OFFERED and q.offer["amount"] == {"amount": "300", "currency": "USD"}
    b.total = 36000  # the price goes up after the quote: 360 USD
    with pytest.raises(provo.PriceExceeded, match="above this payment's ceiling") as refused:
        provo.pay(q, rails=rails, **trip("k"))
    assert isinstance(refused.value, PolicyBlocked)  # code that stops at a refusal stops here too
    r = d(refused.value.payment)
    o = r["outcome"]
    assert (o["status"], o["stage"], o["error"]["code"], o["error"]["retryAction"]) == (
        "failed",
        "authorize",
        "price_exceeded",
        "raise_ceiling_or_abort",
    )
    assert r["verdict"] is None and b.completes == 0  # no policy decided it: the ceiling comes first
    named = r["railDetail"]
    assert (named["handlerId"], named["instrumentType"], named["credentialType"]) == ("x402", "card", None)
    assert "spt_secret" not in json.dumps(r)


def trip(key) -> dict:
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


def test_a_token_asked_for_before_the_mandates_are_closed_isn_t_issued():
    """AP2's order: the agent closes the mandates, and the credential provider checks the payment mandate before it
    issues the payment token. For a checkout the business signed, a token asked for before ucp.mandates() has closed
    them isn't asked for at all (MandateRequired), and its receipt says why; nothing is charged."""
    b = SignedBusiness(30000)
    with (
        mandate(
            issue(budget(1000)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("trip-shop")
        ) as m,
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        http = shop(b, policy=policy(policy_id="trip", max_per_tx={"USD": "1000"}))
        c = http.post("/checkout-sessions", json={}).json()
        with pytest.raises(ucp.MandateRequired, match="close the user's mandates for it first"):
            http.post(
                "https://tokenizer.example/ucp/tokenize",
                json={
                    "binding": {"type": "dev.ucp.shopping.checkout", "id": c["id"]},
                    "usage_limits": {"max_amount": 30000, "currency": "usd"},
                },
            )
    r = d(p)
    assert r["outcome"]["status"] == "failed" and r["outcome"]["error"]["code"] == "validation_failed"
    assert b.completes == 0 and m.uses == 0 and not m.held


# ---- UCP's AP2 extension: the business signs its checkouts, the agent sends both mandates ---------


def test_both_mandates_are_bound_to_the_signed_checkout():
    from ap2.sdk.mandate import MandateClient
    from ap2.sdk.utils import compute_sha256_b64url

    b = SignedBusiness(30000)
    p, sent, c, _ = buy(b, issue(budget(500)))
    r = d(p)
    assert r["outcome"]["status"] == "settled" and b.completes == 1
    detail = r["railDetail"]
    jwt = ucp.checkout_jwt(c)
    assert detail["merchantAuthorizationVerified"] is True and detail["merchantAuthorizationKid"] == "shop-2026"
    assert detail["checkoutHash"] == compute_sha256_b64url(jwt)
    assert detail["checkoutMandateRef"] == compute_sha256_b64url(sent["checkout_mandate"].split("~")[0])
    client = MandateClient()  # both chains verify against the bank's key, and both name this checkout's hash
    payment_hops = client.verify(  # for the user's credential provider, which checks it before it issues the token
        token=sent["payment_mandate"], key_or_provider=lambda token: BANK, expected_aud=CREDENTIAL_PROVIDER
    )
    checkout_hops = client.verify(  # for the business, which checks it at complete
        token=sent["checkout_mandate"], key_or_provider=lambda token: BANK, expected_aud="trip-shop"
    )
    assert isinstance(payment_hops, list) and isinstance(checkout_hops, list)  # chains verify to their hops
    assert payment_hops[-1]["transaction_id"] == detail["checkoutHash"]
    assert payment_hops[-1]["payee"]["id"] == "trip-shop"  # the checkout's merchant, as the mandate names it
    assert checkout_hops[-1]["checkout_hash"] == detail["checkoutHash"] and checkout_hops[-1]["checkout_jwt"] == jwt
    assert ucp.verify_merchant_authorization(c, [shop_jwk()]) == "shop-2026"


def test_a_shop_the_checkout_mandate_doesn_t_allow():
    b = SignedBusiness(1000)
    p, sent, *_ = buy(b, issue(budget(500)), checkout=checkout_mandate("other-shop"))
    assert p.receipt is not None
    assert "not in allowed list" in sent["refused"] and b.completes == 0 and p.receipt.status == "policy_blocked"


@pytest.mark.parametrize("unset", [None, ""])
def test_a_checkout_without_an_open_checkout_mandate_is_refused(unset):
    """No open checkout mandate (none given, or an empty setting): closing one for a checkout is refused, saying so
    (an empty one too, not an AttributeError)."""
    m = mandate(issue(budget(500)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=unset)
    with pytest.raises(MandateViolation, match="no open checkout mandate"):
        m.close_checkout("header.payload.signature")


def test_a_checkout_whose_signature_doesn_t_hold_isn_t_completed():
    b = SignedBusiness(1000, tamper=True)
    p, sent, *_ = buy(b, issue(budget(500)))
    assert "merchant_authorization_invalid" in sent["refused"] and b.completes == 0
    r = d(p)
    assert r["outcome"]["status"] == "failed" and r["railDetail"]["merchantAuthorizationVerified"] is False


def _signed_with(key, alg: str, kid: str) -> dict:
    """A checkout signed as UCP's AP2 extension signs one (a detached JWS over the checkout minus ap2, JCS), by key
    under alg: a business's own key, outside the stand-in's ES256."""
    import base64

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    c = {k: v for k, v in SignedBusiness(1000).checkout().items() if k != "ap2"}
    header = b64(json.dumps({"alg": alg, "kid": kid}).encode())
    signed = f"{header}.{b64(canonicalize(c, allow_floats=True))}".encode()
    c["ap2"] = {"merchant_authorization": f"{header}..{b64(key.sign(signed))}"}
    return c


def test_a_checkout_signed_in_an_algorithm_ucp_doesn_t_name_doesn_t_hold():
    """UCP's rule: a checkout's merchant_authorization is signed with ES256, ES384 or ES512. One signed with EdDSA,
    by a key the business publishes, doesn't hold. Catches any JWS algorithm taken as a business's signature."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    c = _signed_with(key, "EdDSA", "shop-ed")
    ed = json.loads(JWK.from_pyca(key.public_key()).export_public())
    with pytest.raises(ucp.MerchantAuthorizationInvalid, match="didn't verify"):
        ucp.verify_merchant_authorization(c, [{**ed, "kid": "shop-ed"}])


def test_money_back_outside_provo_gives_the_budget_back_as_credits():
    """A refund doesn't go through Provo, so no receipt records it: its credits (provo.check_refunds) give the
    budget the money back. Without them, the budget counts what was paid."""
    token = issue(budget(500))
    first, *_ = buy(SignedBusiness(30000), token)
    assert first.receipt is not None
    credits = {first.receipt.receipt_id: {"amount": "100", "currency": "USD"}}  # the shop refunded 100
    with mandate(token, issuer_key=BANK, agent_key=AGENT, receipts=[d(first)]) as m:
        assert m.spent == {"amount": "300", "currency": "USD"}  # the receipts alone: what was paid
    with mandate(token, issuer_key=BANK, agent_key=AGENT, receipts=[d(first)], credits=credits) as m:
        assert m.spent == {"amount": "200", "currency": "USD"} and m.uses == 1
    second, *_ = buy(SignedBusiness(10000), token, key="k2")
    credits = {present(second.receipt).receipt_id: {"amount": "400", "currency": "USD"}}  # more than it charged
    m = mandate(token, issuer_key=BANK, agent_key=AGENT, receipts=[d(first), d(second)], credits=credits)
    assert m.spent == {"amount": "300", "currency": "USD"}  # its own 100 back, and none of the first's


# ---- afterwards: checking a chain against its mandates, from the receipts alone ----------------


def bank_public():
    return JWK.from_json(BANK.export_public())


def chain_of(token, totals, *, separately=False, **kw):
    """Checkouts one after another, linked: each block given the receipts before it, or (separately) none."""
    chain, m = [], None
    for n, total in enumerate(totals):
        prev = chain[-1]["receiptHash"] if chain else None
        p, _, _, m = buy(
            SignedBusiness(total), token, receipts=[] if separately else chain, key=f"k{n}", prev=prev, **kw
        )
        chain.append(d(p))
    return chain, present(m)  # the mandate the checkouts were paid under


def test_each_receipt_carries_its_mandate():
    """PRF §3.7: the presentation the agent signed, whose halves hash to mandateRef."""
    from ap2.sdk.mandate import MandateClient
    from ap2.sdk.utils import compute_sha256_b64url

    (r,), m = chain_of(issue(budget(3000)), [5000])
    presented, ref = r["intent"]["mandate"], r["intent"]["mandateRef"]
    assert ref == f"ap2:{m.id}:{compute_sha256_b64url(MandateClient().get_closed_mandate_jwt(presented))}"
    assert compute_sha256_b64url(presented.split("~")[0]) == m.id


def test_a_mandated_chain_verifies():
    chain, _ = chain_of(issue(amount_range(1500), budget(3000)), [30000, 20000])
    report = verify(chain, [SIGNER.public_key()], checks=[ucp.UCPChecks(), MandateChecks(issuer_keys=bank_public())])
    assert report.ok and report.count == 2, report.error


AP2_SDK = r'pip install "ap2 @ git\+https://github\.com/google-agentic-commerce/AP2@[0-9a-f]{40}"$'  # its commit


def test_without_ap2_s_sdk_a_mandate_and_its_check_say_what_to_install(monkeypatch):
    """AP2's SDK reads, checks and writes every mandate, and it isn't on PyPI (there, ap2 is someone else's
    package): without it, mandate() and checking a chain that carries a mandate say to install it from its pinned
    commit, and a chain with none needs nothing. Catches a bare ModuleNotFoundError, which points to pip install
    ap2."""
    token = issue(budget(3000))
    chain, _ = chain_of(token, [5000])  # made while AP2's SDK is there
    for name in ("ap2", "ap2.sdk", "ap2.sdk.mandate"):
        monkeypatch.setitem(sys.modules, name, None)  # its import fails, as without it
    with pytest.raises(ImportError, match=r"^mandate\(\) needs AP2's SDK: " + AP2_SDK):
        mandate(token, issuer_key=BANK, agent_key=AGENT)
    with pytest.raises(ImportError, match=r"^check_chain needs AP2's SDK: " + AP2_SDK):
        check_chain(chain, issuer_keys=bank_public())
    assert check_chain([], issuer_keys=bank_public()) == []


def test_a_chain_within_its_mandate_checks_out():
    token = issue(amount_range(1500), budget(3000), recurrence(5), payees("trip-shop"))
    chain, m = chain_of(token, [30000, 20000])
    [report] = check_chain(chain, issuer_keys=bank_public())  # the receipts alone, and whom you trust
    assert report.ok and report.mandate == m.id and report.issuer == "bank", report
    assert report.count == 2 and report.uses == 2 and report.spent == {"amount": "500", "currency": "USD"}
    assert set(report.checked) >= {"AmountRange", "Budget", "AgentRecurrence", "AllowedPayees"}


def test_two_processes_that_lost_track_of_each_other_are_caught():
    """Each mandate() block only knew its own receipts (two processes, say): each payment passed, together
    they went over the budget. Afterwards, the chain shows it, at the receipt that went over."""
    chain, _ = chain_of(issue(budget(500)), [30000, 30000], separately=True)
    [report] = check_chain(chain, issuer_keys=bank_public())  # over the budget is a flag: money may have come back
    assert report.ok and [rid for rid, _ in report.flags] == [chain[1]["receiptId"]]
    assert "exceeds budget" in report.flags[0][1] and "provo.check_refunds" in report.flags[0][1]
    [report] = check_chain(chain, issuer_keys=bank_public(), credits={})  # nothing came back: a violation
    assert not report.ok and [rid for rid, _ in report.violations] == [chain[1]["receiptId"]]
    assert report.spent == {"amount": "600", "currency": "USD"}
    v = verify(chain, [SIGNER.public_key()], checks=[MandateChecks(issuer_keys=bank_public(), credits={})])
    assert v.error is not None
    assert not v.ok and v.broken_at == chain[1]["receiptId"] and "exceeds budget" in v.error
    back = {chain[1]["receiptId"]: {"amount": "100", "currency": "USD"}}  # 100 refunded on the second: explained
    [report] = check_chain(chain, issuer_keys=bank_public(), credits=back)
    assert report.ok and not report.flags


def test_more_payments_than_the_mandate_allows_are_caught_afterwards():
    """Two payments under a mandate for one, neither knowing of the other. Catches uses not counted along the
    chain."""
    chain, _ = chain_of(issue(amount_range(500), budget(1000), recurrence(1)), [1000, 1000], separately=True)
    [report] = check_chain(chain, issuer_keys=bank_public())
    assert not report.ok and report.uses == 2
    [(rid, why)] = report.violations
    assert rid == chain[1]["receiptId"] and "occurrences" in why


def test_a_payment_to_someone_the_mandate_doesn_t_allow_is_caught_afterwards():
    """An agent that signs, with its own keys, a closed mandate for a payee outside the mandate's list, skipping the
    checks before paying. Catches a report that lists AllowedPayees as checked and never compares who was paid."""
    from ap2.sdk.generated.payment_mandate import PaymentMandate
    from ap2.sdk.mandate import MandateClient
    from ap2.sdk.utils import compute_sha256_b64url

    token = issue(payees("trip-shop"))
    (r,), m = chain_of(token, [30000])
    [report] = check_chain([r], issuer_keys=bank_public())
    assert report.ok, report.violations
    client = MandateClient()
    hops = client.verify(
        token=r["intent"]["mandate"], key_or_provider=lambda token: BANK, expected_aud=CREDENTIAL_PROVIDER
    )
    assert isinstance(hops, list)  # a chain verifies to its hops
    elsewhere = PaymentMandate.model_validate({**hops[-1], "payee": {"id": "other-shop", "name": "Other Shop"}})
    signed = client.present(
        holder_key=AGENT,
        mandate_token=token,
        payloads=[elsewhere],
        nonce=r["idempotencyKey"],
        aud=CREDENTIAL_PROVIDER,
    )
    ref = f"ap2:{m.id}:{compute_sha256_b64url(client.get_closed_mandate_jwt(signed))}"
    r["intent"] = {**r["intent"], "mandate": signed, "mandateRef": ref}
    [report] = check_chain([r], issuer_keys=bank_public())
    assert not report.ok and "AllowedPayees" in report.checked
    [(rid, why)] = report.violations
    assert rid == r["receiptId"] and "payee" in why.lower()


def test_a_payment_that_names_a_made_up_mandate_is_caught():
    """Two payments of 300 under a 500 budget, the second naming an id no mandate has, so that each counts alone.
    Catches the id in mandateRef believed without hashing the mandate the receipt carries."""
    chain, m = chain_of(issue(budget(500)), [30000, 30000], separately=True)
    prefix, _, closed = chain[1]["intent"]["mandateRef"].split(":")
    chain[1]["intent"]["mandateRef"] = f"{prefix}:{'A' * 43}:{closed}"
    real, made_up = check_chain(chain, issuer_keys=bank_public(), credits={})
    assert real.ok and real.mandate == m.id and real.count == 1
    assert not made_up.ok and made_up.issuer is None
    assert made_up.violations == [(chain[1]["receiptId"], "ap2: its mandate isn't the one its mandateRef names")]


@pytest.mark.parametrize(
    "seconds, why",
    [(400, "ap2: paid after the mandate expired"), (-400, "ap2: paid before the mandate was issued")],
)
def test_a_payment_outside_the_mandate_s_dates_is_caught_afterwards(seconds, why):
    """Catches a receipt made after the user's permission ended, or before it was given, that checks out."""
    token = issue(budget(500), exp_in=300)
    (r,), m = chain_of(token, [1000])
    issued = datetime.fromtimestamp(present(m.open.iat), UTC)
    r["timestamps"]["createdAt"] = (issued + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    [report] = check_chain([r], issuer_keys=bank_public())
    assert not report.ok and (r["receiptId"], why) in report.violations


def test_a_claimed_or_foreign_mandate_is_a_finding():
    from ap2.sdk.generated.open_payment_mandate import OpenPaymentMandate
    from ap2.sdk.mandate import MandateClient
    from support.ucp_business import Business, instrument

    token = issue(budget(3000))
    with mandate(token, issuer_key=BANK, agent_key=AGENT) as m:
        mandate_id = m.id
    http = plain_shop(Business(1000))  # not under UCP's AP2 extension: the receipt only names the mandate
    with payment(agent_name="a", idempotency_key="claimed", prev_hash=None, mandate_ref=f"ap2:{mandate_id}:x") as p:
        c = http.post("/checkout-sessions", json={}).json()
        http.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    claimed = d(p)
    [report] = check_chain([claimed], issuer_keys=bank_public())  # names the mandate, carries none: not checked
    assert report.ok and report.unchecked == [claimed["receiptId"]] and report.checked == []
    (real,), _ = chain_of(token, [1000])  # a presentation of that mandate, for another payment, given as its own
    beside = {claimed["receiptId"]: real["intent"]["mandate"]}
    [report] = check_chain([claimed], issuer_keys=bank_public(), mandates=beside)
    assert (
        not report.ok
        and report.violations[0][0] == claimed["receiptId"]
        and "closed mandate" in report.violations[0][1]
    )

    rogue = jwk("rogue")  # a "bank" the auditor doesn't trust
    now = int(time.time())
    forged = MandateClient().create(
        payloads=[
            OpenPaymentMandate(
                constraints=[budget(10**6)], cnf={"jwk": json.loads(AGENT.export_public())}, iat=now, exp=now + 3600
            )
        ],
        issuer_key=rogue,
    )
    (r,), _ = chain_of(forged, [1000], bank=rogue)
    [report] = check_chain([r], issuer_keys=bank_public())
    assert not report.ok and report.issuer is None and "issuer you trust" in report.violations[0][1]
    [report] = check_chain([r], issuer_keys=[bank_public(), JWK.from_json(rogue.export_public())])
    assert report.ok and report.issuer == "rogue"  # trusted once you say so


def test_provo_verify_checks_the_mandates_the_receipts_carry(tmp_path, capsys):
    """provo verify --mandate-issuer-keys: the chain, then each mandate; without the keys, it says so."""
    from cryptography.hazmat.primitives import serialization
    from jwcrypto.jwk import JWKSet

    from linkhash.provo.cli import main

    rows, _ = chain_of(issue(budget(500), payees("trip-shop")), [30000, 30000], separately=True)
    pub = SIGNER.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    (tmp_path / "agent.pub").write_bytes(pub)
    banks = JWKSet()
    banks.add(bank_public())
    (tmp_path / "banks.jwks").write_text(banks.export(private_keys=False))

    def run(rows_, *extra):
        (tmp_path / "receipts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows_))
        argv = ["verify", str(tmp_path / "receipts.jsonl"), "--receipt-signer-key", str(tmp_path / "agent.pub")]
        return main(argv + list(extra)), capsys.readouterr()

    code, out = run(rows[:1])
    assert code == 0 and "1 receipts were made under 1 AP2 mandate(s): not checked" in out.out
    code, out = run(rows[:1], "--mandate-issuer-keys", str(tmp_path / "banks.jwks"))
    assert code == 0 and "issued by bank" in out.out and "within it" in out.out and "AllowedPayees" in out.out
    code, out = run(rows, "--mandate-issuer-keys", str(tmp_path / "banks.jwks"))
    assert code == 0 and "result:  OK" in out.out  # the chain itself is fine ...
    assert "FLAGGED at line 2" in out.out and "exceeds budget" in out.out  # ... over its budget, unless refunded

    edited = [dict(rows[0], amountSettled={"amount": "1", "currency": "USD"})]  # an edited receipt
    code, out = run(edited, "--mandate-issuer-keys", str(tmp_path / "banks.jwks"))
    assert code == 1 and "hash mismatch" in out.out
    assert "not checked: the receipts don't verify" in out.out and "within it" not in out.out


# ---- one mandate object, opened again or passed to pay() --------------------------------------------------


def test_one_mandate_counts_every_block_it_s_open_in():
    """mandate() makes an object: opened around each checkout, it counts every payment it decided, so a second
    checkout past the budget is refused before anything is written."""
    b = SignedBusiness(30000)  # 300 USD a checkout
    m = mandate(issue(budget(400)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate(b.merchant))
    http, done = shop(b, policy=policy(policy_id="agent", max_per_tx={"USD": "1000"})), []
    for key in ("first", "second"):
        with m, payment(agent_name="a", idempotency_key=key, prev_hash=None) as p:
            c = http.post("/checkout-sessions", json={}).json()
            with contextlib.suppress(MandateViolation):  # refused: its receipt says so
                complete_with(http, c, ucp.mandates(http, c, credential_provider=CREDENTIAL_PROVIDER))
        done.append(p)
    assert [d(p)["outcome"]["status"] for p in done] == ["settled", "policy_blocked"]
    assert m.uses == 1 and m.spent == {"amount": "300", "currency": "USD"} and b.completes == 1


def test_pay_with_a_mandate_and_a_policy_pays_x402_by_the_policy(seller):
    """pay(mandates=m) through an x402 client attached with a policy: a mandate doesn't apply to crypto, so the policy
    decides it alone, and its receipt carries no mandate; with the mandate and a client attached with no policy
    (NO_POLICY), it's refused before anything is signed."""
    pytest.importorskip("x402")
    from linkhash import provo

    block = {"agent_name": "a", "prev_hash": None}
    usd = mandate(issue(amount_range(100)), issuer_key=BANK, agent_key=AGENT)
    via = [x402_session(policy(policy_id="agent", max_per_tx={"USDC": "1"}))]
    p = provo.pay(seller.url, rails=via, mandates=usd, idempotency_key="k1", **block)
    assert d(p)["outcome"]["status"] == "settled" and d(p)["intent"]["mandateRef"] is None and usd.uses == 0
    with pytest.raises(PolicyBlocked, match="never decides a payment alone") as refused:
        provo.pay(seller.url, rails=[x402_session()], mandates=usd, idempotency_key="k2", **block)
    assert refused.value.payment is not None
    assert refused.value.payment.receipt is not None
    r = refused.value.payment.receipt.to_dict()
    assert r["outcome"]["status"] == "policy_blocked" and r["railDetail"]["refusedBy"] == "provo_policy"
    assert seller.paid == 1


@pytest.mark.parametrize(
    "limits_of, refusal, left",
    [
        (lambda: [budget(500)], "budget", {"amount": "200", "currency": "USD"}),
        (lambda: [amount_range(500), budget(1000), recurrence(1)], "occurrences", {"amount": "700", "currency": "USD"}),
    ],
    ids=["the budget", "the last use"],
)
def test_one_mandate_open_in_two_threads_holds_for_both(limits_of, refusal, left):
    """Each bare thread opens the one mandate in its own context: a checkout it holds in one thread counts against
    the other's, so together they can't spend past it, nor both take its last use, and what is left says so."""
    import threading

    m = mandate(issue(*limits_of()), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("trip-shop"))
    limits = policy(policy_id="agent", max_per_tx={"USD": "1000"})
    held, decided, seen = threading.Event(), threading.Event(), {}

    def first():
        with m, payment(agent_name="trip-agent", idempotency_key="a", prev_hash=None):
            one = shop(SignedBusiness(30000), policy=limits)
            ucp.mandates(one, one.post("/checkout-sessions", json={}).json(), credential_provider=CREDENTIAL_PROVIDER)
            seen["held"], seen["left"] = dict(m.held), m.left
            held.set()  # 300 held while the other thread decides
            decided.wait(10)

    def second():
        held.wait(10)
        with m, payment(agent_name="trip-agent", idempotency_key="b", prev_hash=None):
            two = shop(SignedBusiness(30000), policy=limits)
            try:
                c = two.post("/checkout-sessions", json={}).json()
                ucp.mandates(two, c, credential_provider=CREDENTIAL_PROVIDER)  # 300 held + 300 > 500, or no use left
            except MandateViolation as e:
                seen["refused"] = str(e)
        decided.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert seen["held"] == {"a": 30000} and seen["left"] == left
    assert refusal in seen["refused"] and m.held == {}


def _pay_signed(business, token, *, credential=None, provider=CREDENTIAL_PROVIDER):
    """provo.pay through a UCP checkout the business signs, under a policy and the user's mandate: (the payment, the
    mandate, the complete requests the business was sent)."""
    import httpx
    from support.ucp_business import BASE, instrument

    from linkhash import provo

    sent = []

    def route(request):
        if request.url.path.endswith("/complete"):
            sent.append(json.loads(request.content))
        return business(request)

    http = ucp.attach(
        SIGNER,
        httpx.Client(transport=httpx.MockTransport(route)),
        policy=policy(policy_id="agent", max_per_tx={"USD": "1000"}),
        business_keys=[shop_jwk(business.key)],
    )
    m = mandate(token, issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate(business.merchant))
    cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}
    p = provo.pay(
        BASE,
        rails=[http],
        mandates=m,
        agent_name="trip-agent",
        idempotency_key="k",
        prev_hash=None,
        options=provo.ucp(cart=cart, credential=credential or CredentialProvider(), credential_provider=provider),
    )
    return p, m, sent


def test_pay_checks_out_under_the_user_s_mandates():
    """provo.pay with cart= and mandates=, through a client attached with a policy: the business signs its checkout, so
    ucp.mandates() decides the payment (the policy, then the mandate) and closes both mandates; the credential step is
    given the payment mandate, for the user's credential provider, and what it returns is sent as it is, its token
    carrying the mandate. The business and its payment processor check both (SignedBusiness). Over the budget, nothing
    is written or sent."""
    provider, b = CredentialProvider(), SignedBusiness(30000)  # 300 USD of 1000
    p, m, sent = _pay_signed(b, issue(budget(1000)), credential=provider)
    r = d(p)
    assert r["outcome"]["status"] == "settled" and r["intent"]["mandateRef"].startswith(f"ap2:{m.id}:")
    (body,) = sent
    credential = body["payment"]["instruments"][0]["credential"]
    assert set(credential) == {"type", "token"}  # the provider's credential, as it returned it: Provo adds nothing
    assert unwrap(credential["token"])["payment_mandate"] == p.mandate and len(provider.checked) == 1
    assert body["ap2"]["checkout_mandate"] and m.uses == 1 and b.completes == 1 and not b.refused
    over = SignedBusiness(30000)
    with pytest.raises(MandateViolation, match="budget") as refused:
        _pay_signed(over, issue(budget(100)))
    assert refused.value.payment is not None
    assert refused.value.payment.receipt is not None
    assert refused.value.payment.receipt.status == "policy_blocked" and over.completes == 0


def test_under_ap2_a_step_that_can_t_carry_the_mandate_isn_t_used():
    """A credential step that takes the checkout alone (UCP's tokenizer and Stripe's shared payment token do) can't
    hand the payment mandate to a credential provider, and without a provider named the mandate is for no one: either
    way, pay() raises before anything is decided, held or sent."""
    wrong: dict  # what each case gets wrong, as pay()'s keywords
    for wrong, raised, says in (
        ({"credential": lambda c: {"type": "card", "token": "tok"}}, TypeError, "takes the checkout alone"),
        ({"provider": None}, ValueError, "name it"),
    ):
        b = SignedBusiness(30000)
        with pytest.raises(raised, match=says):
            _pay_signed(b, issue(budget(1000)), **wrong)
        assert b.completes == 0 and not b.refused


def test_pay_closes_the_mandates_before_it_asks_for_the_credential():
    """UCP's AP2 order (docs/mandates.md): ucp.mandates() decides the payment, so it runs before the payment token
    is asked for. When the credential step runs, the mandate already holds the checkout's total, and the step is
    given the closed payment mandate, the one the receipt carries."""
    import httpx
    from support.ucp_business import BASE, instrument

    from linkhash import provo

    b = SignedBusiness(30000)
    m = mandate(issue(budget(1000)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate(b.merchant))
    http = ucp.attach(
        SIGNER,
        httpx.Client(transport=httpx.MockTransport(b)),
        policy=policy(policy_id="agent", max_per_tx={"USD": "1000"}),
        business_keys=[shop_jwk(b.key)],
    )
    held_then = []

    def credential(checkout, payment_mandate):
        held_then.append((dict(m.held), payment_mandate))
        return CredentialProvider()(checkout, payment_mandate)

    cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}
    p = provo.pay(
        BASE,
        rails=[http],
        mandates=m,
        agent_name="a",
        idempotency_key="k1",
        prev_hash=None,
        options=provo.ucp(cart=cart, credential=credential, credential_provider=CREDENTIAL_PROVIDER),
    )
    assert p.receipt is not None
    assert held_then == [({"k1": 30000}, p.mandate)] and p.receipt.status == "settled" and m.held == {}


# ---- a quote checks what complete would ------------------------------------------------------------


def test_a_quote_checks_a_signed_checkout_as_complete_would():
    """Quoting a checkout the business signed (UCP's AP2 extension), with your policy and the user's mandate: the
    business's signature (its keys given), the policy, then the payment mandate (its amount, its payee) and the open
    checkout mandate (its merchants), each as complete checks it, closing nothing, holding nothing and sending
    nothing. A checkout that complete wouldn't be sent for is unsupported; one the mandate refuses is offered, with
    its deny."""
    from support.ucp_business import BASE

    from linkhash.provo import QuoteStatus, quote

    def quoted(business, open_mandate, *, merchants=None):
        m = mandate(
            open_mandate,
            issuer_key=BANK,
            agent_key=AGENT,
            receipts=[],
            checkout_mandate=checkout_mandate(*(merchants or [business.merchant])),
        )
        limits = policy(policy_id="agent", max_per_tx={"USD": "1000"})
        return quote(
            BASE, rails=[shop(business, policy=limits)], mandates=m, options=provo.ucp(cart={"line_items": []})
        ), m

    within, m = quoted(SignedBusiness(30000), issue(amount_range(500), budget(1000)))
    assert within.offer is not None
    assert within.status is QuoteStatus.OFFERED and within.offer["amount"] == {"amount": "300", "currency": "USD"}
    assert [(d["policyId"], d["kind"]) for d in present(within.verdict)["decisions"]] == [
        ("agent", "allow"),
        (None, "allow"),
    ]
    assert within.verdict is not None
    assert within.verdict["decisions"][-1]["reasons"] == ["ap2: within the mandate"]
    assert m.spent == {"amount": "0", "currency": "USD"} and not m.held  # nothing held
    over, _ = quoted(SignedBusiness(30000), issue(amount_range(100)))  # the payment mandate: 100 USD at most
    assert over.verdict is not None
    assert over.status is QuoteStatus.OFFERED and over.verdict["kind"] == "deny"
    assert "exceeds maximum" in present(deciding(over.verdict))["reasons"][0]
    elsewhere, _ = quoted(SignedBusiness(1000), issue(budget(1000)), merchants=["other-shop"])  # its merchants
    assert elsewhere.verdict is not None
    assert elsewhere.verdict["kind"] == "deny" and present(deciding(elsewhere.verdict))["reasons"][0].startswith("ap2:")
    tampered, _ = quoted(SignedBusiness(1000, tamper=True), issue(budget(1000)))  # its signature doesn't hold
    assert tampered.error is not None
    assert tampered.status is QuoteStatus.UNSUPPORTED and tampered.error.code.value == "validation_failed"
    assert tampered.error.message is not None
    assert "merchant_authorization_invalid" in tampered.error.message and tampered.offer is not None
