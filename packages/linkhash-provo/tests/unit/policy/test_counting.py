"""What a policy has spent (linkhash.provo.spec.policy): only its own payments (the receipts with one of its decisions),
and
what resolves them, counted as a mandate counts them."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from support.values import present

from linkhash import provo
from linkhash.provo.spec.policy import counted, history, own
from linkhash.provo.spec.verdicts import combine, decision


def r(
    rid,
    status,
    *,
    amount=None,
    maxed=None,
    policy=None,
    pending=None,
    created: str | None = "2026-11-10T12:00:00.000Z",
    **detail,
):
    """A receipt, as far as counting reads one (created: its createdAt, None for none)."""
    decisions = [decision("allow", policy_id=policy)] if policy else []
    return {
        "receiptId": rid,
        "verdict": combine(decisions),
        "outcome": {"status": status, **({"pendingReason": pending} if pending else {})},
        "amountSettled": {"amount": amount, "currency": "USDC"} if amount else None,
        "intent": {"maxMoney": {"amount": maxed, "currency": "USDC"} if maxed else None},
        "railDetail": detail or None,
        "timestamps": {"createdAt": created},
    }


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def total(receipts, policy="trip", credits=None):
    return sum((s.amount for s in history(receipts, policy, credits)), Decimal(0))


def test_only_its_own_payments_count():
    rs = [
        r("a", "settled", amount="1", policy="trip"),
        r("b", "settled", amount="2", policy="org"),
        r("c", "settled", amount="4"),  # no policy decided it
    ]
    assert total(rs, "trip") == 1 and total(rs, "org") == 2 and total(rs, "other") == 0


def test_each_outcome_counts_as_a_mandate_counts_it():
    rs = [
        r("settled", "settled", amount="1", maxed="5", policy="trip"),  # what moved
        r("unknown", "settlement_unknown", maxed="2", policy="trip"),  # the most it may have moved
        r("pending", "pending", maxed="4", policy="trip", pending="counterparty"),
        r("asked", "pending", maxed="8", policy="trip", pending="human_approval"),  # nothing was signed
        r("failed", "failed", maxed="16", policy="trip"),
        r("blocked", "policy_blocked", maxed="32", policy="trip"),
        r("cancelled", "cancelled", maxed="64", policy="trip"),
    ]
    assert total(rs) == 7


def test_a_resolution_counts_in_place_of_the_payment_it_resolves():
    lost = r("lost", "settlement_unknown", maxed="1.00", policy="trip")
    found = r("found", "settled", amount="0.80", resolvesReceiptId="lost", resolvesVia="chain_query")  # no verdict
    assert total([lost]) == Decimal("1.00") and total([lost, found]) == Decimal("0.80")
    assert [x["receiptId"] for x in own([found, lost], "trip")] == ["found"]
    assert total([lost, found], "org") == 0  # another policy's resolution isn't this one's


def channel(top_up_by: str | None = "trip"):
    c = {"channelId": "0xc1"}
    return [
        r("open", "escrowed", amount="0.05", policy="trip", sessionAction="open", **c),
        r("req1", "pending", maxed="0.01", pending="counterparty", sessionAction="open", cumulativeAmount="1", **c),
        r("req2", "pending", maxed="0.01", pending="counterparty", sessionAction="voucher", cumulativeAmount="2", **c),
        r("top", "escrowed", amount="0.05", policy=top_up_by, sessionAction="topUp", **c),
        r("settle", "settled", amount="0.02", sessionAction="close", resolvesReceiptId="req2", resolvesVia="x", **c),
        r("back", "released", amount="0.08", sessionAction="close", resolvesVia="chain_query", **c),
    ]


def test_a_channel_counts_its_deposits_once_and_gets_its_rest_back():
    rs = channel()
    assert [s.amount for s in history(rs, "trip")] == [Decimal("0.05"), Decimal("0.05"), Decimal("-0.08")]
    assert total(rs) == Decimal("0.02")  # what the channel paid out: its requests spend from the deposits
    assert total(rs[:3]) == Decimal("0.05")  # before the close: the deposit, once


def test_a_channel_two_policies_paid_into_gives_back_to_neither():
    rs = channel(top_up_by="org")  # whose money came back can't be told: each keeps counting what it deposited
    assert total(rs, "trip") == Decimal("0.05") and total(rs, "org") == Decimal("0.05")
    rs = channel(top_up_by=None)  # a top-up no policy decided: the same
    assert total(rs, "trip") == Decimal("0.05")


def test_a_deposit_whose_reply_was_lost_counts_at_its_most():
    lost = r("open", "settlement_unknown", maxed="0.05", policy="trip", sessionAction="open", channelId="0xc1")
    assert total([lost]) == Decimal("0.05")  # money may be in escrow: until the chain says what it did


def test_money_back_outside_provo_comes_off():
    rs = [r("a", "settled", amount="10", policy="trip")]
    assert total(rs, credits={"a": {"amount": "4", "currency": "USDC"}}) == 6
    assert total(rs, credits={"a": {"amount": "40", "currency": "USDC"}}) == 0
    with pytest.raises(ValueError):
        total(rs, credits={"a": {"amount": "4", "currency": "USD"}})  # in another currency: not this payment's


def test_a_payment_that_counts_but_can_t_be_read_is_an_error():
    with pytest.raises(ValueError):
        counted(r("a", "settled", amount="lots", policy="trip"))  # counting it as nothing would undercount
    assert counted(r("b", "failed", policy="trip")) is None


def test_what_can_t_be_counted_names_the_receipt():
    """Catches an error that doesn't say which receipt, or which credit, can't be read."""
    with pytest.raises(ValueError, match="^receipt a: a settled payment with no readable amount$"):
        counted(r("a", "settled", amount="lots", policy="trip"))
    with pytest.raises(ValueError, match="^credit for a: a Money dict in USDC$"):
        total([r("a", "settled", amount="10", policy="trip")], credits={"a": {"amount": "4", "currency": "USD"}})


def test_money_back_comes_off_a_settled_payment_only():
    """Catches a credit taken off a payment that hasn't settled (its most may still move)."""
    rs = [r("a", "settlement_unknown", maxed="10", policy="trip")]
    assert total(rs, credits={"a": {"amount": "4", "currency": "USDC"}}) == 10


def test_what_a_receipt_counts_says_which_receipt_and_when():
    """Catches the receipt's id or its time lost: the day a payment counts on is its createdAt (max_per_day)."""
    from datetime import UTC, datetime

    from linkhash.provo.spec.policy import Spend

    assert counted(r("a", "settled", amount="1", policy="trip")) == Spend(
        "a", datetime(2026, 11, 10, 12, tzinfo=UTC), "USDC", Decimal("1")
    )
    unreadable = {**r("b", "settled", amount="1"), "timestamps": {"createdAt": "yesterday"}}
    assert (
        present(counted(unreadable)).when is None and present(counted({**unreadable, "timestamps": None})).when is None
    )


def test_a_resolution_of_a_resolution_is_followed_too():
    """Catches the search for resolutions stopping after one step: a lost reply resolved as still unknown, then
    resolved again, counts as its last word."""
    lost = r("lost", "settlement_unknown", maxed="1.00", policy="trip")
    again = r("again", "settlement_unknown", maxed="1.00", resolvesReceiptId="lost", resolvesVia="chain_query")
    found = r("found", "settled", amount="0.80", resolvesReceiptId="again", resolvesVia="chain_query")
    assert [x["receiptId"] for x in own([found, again, lost], "trip")] == ["found"]
    assert total([found, again, lost]) == Decimal("0.80")


def test_the_day_a_policy_counts_is_utc_s():
    """max_per_day counts the calendar day in UTC, as card issuers do: a payment from just before midnight UTC
    yesterday doesn't count today, one from just after it does, and one with no time counts as today's."""
    now = datetime.now(UTC)
    rs = [
        r(
            "late",
            "settled",
            amount="0.01",
            policy="day",
            created=stamp((now - timedelta(days=1)).replace(hour=23, minute=30)),
        ),
        r("early", "settled", amount="0.01", policy="day", created=stamp(now.replace(hour=0, minute=30))),
        r("undated", "settled", amount="0.01", policy="day", created=None),
    ]
    limits = provo.policy(policy_id="day", max_per_day={"USDC": "0.05"}, receipts=rs)
    assert limits.spent == {"USDC": "0.03"} and limits.left == {"USDC": "0.03"}


def test_money_back_given_to_a_policy_comes_off_what_it_spent():
    rs = [r("a", "settled", amount="0.01", policy="trip")]
    back = {"a": {"amount": "0.004", "currency": "USDC"}}
    assert provo.policy(policy_id="trip", budget={"USDC": "1"}, receipts=rs, credits=back).spent == {"USDC": "0.006"}


def test_a_pushed_mpp_transfer_the_seller_refused_counts_as_spent():
    """The hold release manager's one exception (linkhash.provo.spec._holds): an MPP payment in Tempo's push mode that
    the
    seller refused (failed · credential_invalid, railDetail.mode "push", the transfer's hash) moved its offer's amount,
    so it counts, and money back on it comes off. Every other failed receipt counts nothing. Catches the exception
    read too widely (pull mode, where the seller broadcasts; another code; no hash; another rail) or not at all."""

    def refused(
        rid="p",
        *,
        rail="mpp",
        mode="push",
        code="credential_invalid",
        tx: str | None = "0x" + "ab" * 32,
        offer: str | None = "0.01",
    ):
        x = r(rid, "failed", policy="trip", rail=rail, mode=mode, txHash=tx)
        x["outcome"]["error"] = {"code": code}
        x["offer"] = {"amount": {"amount": offer, "currency": "USDC"}} if offer else {}
        return x

    assert total([refused()]) == Decimal("0.01")
    others = [refused(mode="pull"), refused("c", code="counterparty_rejected"), refused("n", tx=None)]
    assert total([*others, refused("x", rail="x402")]) == 0
    assert total([refused()], credits={"p": {"amount": "0.004", "currency": "USDC"}}) == Decimal("0.006")
    with pytest.raises(ValueError, match="^receipt p: a failed payment with no readable amount$"):
        counted(refused(offer=None))  # counting it as nothing would undercount
