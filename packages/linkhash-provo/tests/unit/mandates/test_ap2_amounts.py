"""How a mandate counts money, the same way in mandate() and in check_chain: amounts in their
currency's own minor units (JPY has none below the yen), the budget left as AP2 itself counts it,
a later refund never shrinking what one payment charged, and each closed mandate checked against
the bank that signed the open one. Offline: the stand-in bank and a UCP business that signs its checkouts."""

import json

import pytest

pytest.importorskip("ap2", reason="install with: uv run --group ap2 ...")

from jwcrypto.jwk import JWK
from support.ap2_bank import AGENT, BANK, amount_range, budget, issue, jwk, payees
from support.ucp_ap2 import CREDENTIAL_PROVIDER, SignedBusiness, buy, checkout_mandate, complete_with, shop

from linkhash.provo import payment, policy
from linkhash.provo.mandates.ap2 import check_chain, mandate
from linkhash.provo.rails import ucp


def ucp_payment(total_minor, currency, open_mandate, *, bank=BANK, key="k"):
    p, sent, _, m = buy(SignedBusiness(total_minor, currency=currency), open_mandate, bank=bank, key=key)
    assert p.receipt is not None
    return p.receipt.to_dict(), m, sent


def test_a_budget_ap2_can_t_count_right_is_refused_up_front():
    with (  # JPY has no minor unit below the yen
        pytest.raises(ValueError, match="counts in cents"),
        mandate(issue(budget(10000, currency="JPY")), issuer_key=BANK, agent_key=AGENT),
    ):
        pass


def test_jpy_is_counted_in_yen_by_mandate_and_by_check_chain():
    r, m, _ = ucp_payment(4000, "JPY", issue(amount_range(5000, currency="JPY", decimals=0)))
    assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "4000", "currency": "JPY"}
    assert m.spent == {"amount": "4000", "currency": "JPY"}
    [report] = check_chain([r], issuer_keys=[BANK])
    assert report.ok, report.violations
    assert report.spent == {"amount": "4000", "currency": "JPY"}


def test_the_budget_left_is_what_ap2_allows():
    """AP2's own check counts Budget.max * 100 cut to cents: a 19.99 budget allows 19.98."""
    with mandate(issue(budget(19.99)), issuer_key=BANK, agent_key=AGENT) as m:
        assert m.left == {"amount": "19.98", "currency": "USD"}
    r, _, sent = ucp_payment(1999, "USD", issue(budget(19.99)))
    assert "budget" in sent["refused"] and r["outcome"]["status"] == "policy_blocked"
    r, _, _ = ucp_payment(1998, "USD", issue(budget(19.99)), key="k2")
    assert r["outcome"]["status"] == "settled"


def test_a_charge_above_what_was_authorized_is_a_violation_a_refund_doesn_t_hide():
    """Catches a business that completes for more than the mandate authorized going unreported, by the mandate itself
    or by check_chain(), or a refund making it look within the limit."""
    b = SignedBusiness(9000)  # 90 USD: within the 100 per payment
    http = shop(b, policy=policy(policy_id="agent", max_per_tx={"USD": "1000"}))
    with (
        mandate(
            issue(amount_range(100)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("trip-shop")
        ) as m,
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        c = http.post("/checkout-sessions", json={}).json()
        sent = ucp.mandates(http, c, credential_provider=CREDENTIAL_PROVIDER)
        b.total = 117950  # the business completes for 1179.50 instead
        complete_with(http, c, sent)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["amountSettled"] == {"amount": "1179.5", "currency": "USD"}
    assert m.violations == [f"{r['receiptId']}: charged 1179.5 USD, above the 90 USD authorized"]
    [plain] = check_chain([r], issuer_keys=[BANK])
    [credited] = check_chain(
        [r], issuer_keys=[BANK], credits={r["receiptId"]: {"amount": "1100.00", "currency": "USD"}}
    )
    assert not plain.ok and not credited.ok  # 1179.50 was charged in one payment either way


@pytest.mark.parametrize("kids", [(None, None), ("1", "1")])
def test_trusting_another_bank_doesn_t_break_the_check(kids):
    def bank(kid):
        k = jwk(kid or "x")
        if kid is None:
            d = json.loads(k.export())
            d.pop("kid")
            k = JWK(**d)
        return k

    bank_a, bank_b = bank(kids[0]), bank(kids[1])
    r, _, _ = ucp_payment(1000, "USD", issue(budget(3000), bank=bank_b), bank=bank_b)
    pub = [JWK.from_json(k.export_public()) for k in (bank_a, bank_b)]
    [one] = check_chain([r], issuer_keys=[pub[1]])
    [both] = check_chain([r], issuer_keys=pub)  # the auditor trusts both banks
    assert one.ok and both.ok, both.violations


def test_a_mandate_with_no_money_limit_counts_no_total():
    """Payees only: no currency of its own, so its payments aren't added up."""
    r, m, _ = ucp_payment(89900, "USD", issue(payees("trip-shop")))
    assert r["outcome"]["status"] == "settled" and m.spent is None and m.left is None
    [report] = check_chain([r], issuer_keys=[BANK])
    assert report.ok and report.spent is None


def test_a_mandate_counts_exactly_whatever_precision_the_host_set():
    import decimal

    with decimal.localcontext(prec=4):  # 300.01 USD is over 300, however the host rounds
        r, _, sent = ucp_payment(30001, "USD", issue(amount_range(300)))
    assert "exceeds maximum" in sent["refused"] and r["outcome"]["status"] == "policy_blocked"
