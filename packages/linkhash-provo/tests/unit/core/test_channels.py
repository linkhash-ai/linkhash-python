"""Payment channels in the core: a deposit moves into escrow (escrowed), paid requests spend from it (pending),
settlements pay the seller from it (settled), and the rest comes back (released). The statuses' own rules, no
anomaly on money coming back, both as final for a resolution, and totals that count the deposit once:
provo ledger's spent and held (a policy's are in tests/unit/policy); and a deposit whose reply was lost."""

import decimal
import io
import json
from contextlib import redirect_stdout
from decimal import Decimal

import pytest

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.rails.mpp import MPPChecks
from linkhash.provo.spec.anomalies import compute_anomalies
from linkhash.provo.spec.channels import inside_deposit, is_deposit
from linkhash.provo.spec.models import Money
from linkhash.provo.spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from linkhash.provo.spec.receipt import build
from linkhash.provo.spec.resolution import ResolutionCheck

KEY = LocalSigner(bytes(range(32)))
TOKEN = "USDC"


def usd(amount: str) -> dict:
    return {"amount": amount, "currency": TOKEN}


def receipt(n, outcome, *, prev=None, detail=None, price="0.01", max_money=None, mandate_ref=None, key=None):
    body = build(
        idempotency_key=key or f"k{n}",
        signer=KEY,
        agent_name="trip-agent",
        url="https://api.example.com/data",
        max_money=max_money or usd(price),
        offer={"amount": usd(price), "network": "tempo:42431", "payTo": "0xseller"},
        verdict=None,
        outcome=outcome,
        rail="mpp",
        rail_detail={"rail": "mpp", **(detail or {})},
        created_at=f"2026-11-10T10:00:{n:02d}.000Z",
        final_at=f"2026-11-10T10:00:{n:02d}.500Z",
        rail_submitted_at=f"2026-11-10T10:00:{n:02d}.100Z",
        mandate_ref=mandate_ref,
    )
    body["receiptId"] = f"rcpt_{n}"
    return seal(body, prev, KEY)


def promised():
    """A paid request whose voucher the seller accepted: pending, waiting on the seller to settle."""
    from datetime import UTC, datetime, timedelta

    return Outcome(
        status=Status.PENDING,
        stage=Stage.SETTLE,
        finality_class=FinalityClass.NONE,
        pending_reason=PendingReason.COUNTERPARTY,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )


def channel(mandate_ref=None, released=True):
    """A deposit of 1.00, three requests at 0.01, a settlement of the three (0.03), then the rest back (0.97)."""
    ref = {"mandate_ref": mandate_ref} if mandate_ref else {}
    deposit = receipt(
        1, Outcome.escrowed("0xopen", Money("1.00", TOKEN)), price="1.00", detail={"channelId": "0xchannel"}, **ref
    )
    link = {"channelId": "0xchannel"}  # each receipt names its channel, as each voucher does
    chain = [deposit]
    for n in (2, 3, 4):
        chain.append(
            receipt(
                n, promised(), prev=chain[-1]["receiptHash"], detail={**link, "cumulativeAmount": str(n - 1)}, **ref
            )
        )
    settle = Outcome.settled("0xsettle", Money("0.03", TOKEN))
    chain.append(
        receipt(
            5,
            settle,
            prev=chain[-1]["receiptHash"],
            detail={**link, "resolvesReceiptId": "rcpt_4"},
            key="k4",
            max_money=usd("0.03"),
            price="0.03",
            **ref,
        )
    )
    if released:
        back = Outcome.released("0xclose", Money("0.97", TOKEN))
        chain.append(receipt(6, back, prev=chain[-1]["receiptHash"], detail={**link}, price="1.00", **ref))
    return chain


def test_escrowed_and_released_carry_what_moved_and_are_final():
    for make in (Outcome.escrowed, Outcome.released):
        o = make("0xtx", Money("1.00", TOKEN))
        assert o.is_terminal and o.stage is Stage.SETTLE and o.finality_class is FinalityClass.IRREVERSIBLE
        assert (
            Outcome.from_dict(o.to_dict() | {"railReference": "0xtx", "amountSettled": usd("1.00")}).status is o.status
        )
        with pytest.raises(ValueError, match="railReference"):
            Outcome(
                status=o.status,
                stage=Stage.SETTLE,
                finality_class=FinalityClass.IRREVERSIBLE,
                amount_settled=Money("1.00", TOKEN),
            )
        with pytest.raises(ValueError, match="stage settle"):
            Outcome(
                status=o.status,
                stage=Stage.SUBMIT,
                finality_class=FinalityClass.IRREVERSIBLE,
                rail_reference="0xtx",
                amount_settled=Money("1.00", TOKEN),
            )


def test_money_coming_back_or_held_is_no_anomaly():
    chain = channel()
    assert [compute_anomalies(r) for r in chain] == [None] * len(chain)
    released = chain[-1]
    assert Decimal(released["amountSettled"]["amount"]) > Decimal(released["offer"]["amount"]["amount"]) - 1  # 0.97
    report = verify(chain, [KEY.public_key()])
    assert report.ok and report.statuses == {"escrowed": 1, "pending": 3, "settled": 1, "released": 1}


def test_escrowed_and_released_resolve_like_any_final_receipt():
    check = ResolutionCheck()
    pending = {"receiptId": "rcpt_a", "idempotencyKey": "k", "outcome": {"status": "pending"}}
    assert check.check(pending, None) is None
    back = {"receiptId": "rcpt_b", "idempotencyKey": "k", "outcome": {"status": "released"}}
    assert check.check(back, "rcpt_a") is None  # a release that ends a request the seller never settled
    unknown = {"receiptId": "rcpt_c", "idempotencyKey": "j", "outcome": {"status": "settlement_unknown"}}
    assert check.check(unknown, None) is None
    deposit = {"receiptId": "rcpt_d", "idempotencyKey": "j", "outcome": {"status": "escrowed"}}
    assert check.check(deposit, "rcpt_c") is None  # a deposit whose reply was lost, found on chain


def _ledger(tmp_path, chain):
    from linkhash.provo.cli import main

    path = tmp_path / "receipts.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in chain))
    out = io.StringIO()
    with redirect_stdout(out):
        main(["ledger", str(path)])
    return out.getvalue()


def test_provo_ledger_counts_what_the_seller_got_and_what_escrow_still_holds(tmp_path):
    open_channel = _ledger(tmp_path, channel(released=False))
    assert "spent 0.03 USDC" in open_channel and "held in escrow 0.97 USDC" in open_channel
    closed = _ledger(tmp_path, channel())
    assert "spent 0.03 USDC" in closed and "held in escrow" not in closed  # nothing left once it came back


def test_a_deposit_whose_reply_was_lost_is_its_own_money():
    """A deposit step the seller never answered names its channel too, but nothing spends from it: it counts at the
    most it moves (intent.maxMoney) until the chain says what it did."""
    lost = {
        "outcome": {"status": "settlement_unknown"},
        "railDetail": {"channelId": "0xc1", "sessionAction": "open", "amountAtomic": "50000"},
    }
    assert not inside_deposit(lost) and is_deposit(lost)
    lost_request = {
        "outcome": {"status": "settlement_unknown"},
        "railDetail": {"channelId": "0xc1", "sessionAction": "open", "cumulativeAmount": "10000"},
    }
    assert inside_deposit(lost_request) and not is_deposit(lost_request)  # a voucher: it spends from the deposit


@pytest.mark.parametrize(
    ("amount", "said"),
    [
        ("sNaN", "an amount isn't a decimal"),
        ("NaN", "an amount isn't a decimal"),
        ("Infinity", "an amount isn't a decimal"),
        ("-Infinity", "an amount isn't a decimal"),
        ("not a number", "an amount isn't a decimal"),
        ("1e999999999", "an amount is too large to add up"),
    ],
)
def test_a_channel_amount_that_isn_t_a_finite_decimal_is_an_error_not_a_crash(amount, said):
    """Without the schema (verify(schema=False)) nothing else reads a channel receipt's amount first. Catches a
    signaling NaN raising InvalidOperation when added up, and an infinite amount making the books balance."""
    from linkhash.provo.spec.channels import check_chains

    chain = channel()
    assert check_chains([chain], label="mpp", mine=lambda d: "channelId" in d) is None
    settled = chain[4]
    settled["amountSettled"] = {**settled["amountSettled"], "amount": amount}
    found = check_chains([chain], label="mpp", mine=lambda d: "channelId" in d)
    assert found == (f"mpp: channel 0xchannel: {said}", "rcpt_5")


def test_a_total_named_beside_a_failure_isn_t_taken_as_accepted():
    """A 500 whose session receipt names the new total: the payer's SDK may go back to the old one and sign the same
    again, so an honest chain holds two requests at one total."""
    link = {"channelId": "0xchannel", "cumulativeAmount": "2", "acceptedCumulative": "2"}
    lost = Outcome.settlement_unknown(ErrorCode.TIMEOUT, Stage.SETTLE)
    first = receipt(1, lost, detail=link)
    report = verify([first, receipt(2, promised(), prev=first["receiptHash"], detail=link)], [KEY.public_key()])
    assert report.ok, report.error


def test_a_channel_is_added_up_exactly_whatever_precision_the_host_set():
    """Catches a channel that paid out more than its deposit, hidden by rounding to the host's decimal precision."""
    link = {"intent": "session", "channelId": "0xchannel"}
    deposit = receipt(1, Outcome.escrowed("0xopen", Money("1.0001", TOKEN)), price="1.0001", detail=link)
    paid = Outcome.settled("0xsettle", Money("1.0004", TOKEN))
    settle = receipt(2, paid, prev=deposit["receiptHash"], detail={**link, "logIndex": 1}, price="1.0004")
    with decimal.localcontext(prec=4):
        report = verify([deposit, settle], [KEY.public_key()], checks=[MPPChecks()])
    assert not report.ok and "paid out 1.0004 USDC" in str(report.error)


def settlements(*totals: int, currency: str = TOKEN) -> list[dict]:
    """An MPP session's deposit of 1.00, then a settlement of 0.01 at each of these running totals."""
    link = {"channelId": "0xchannel", "intent": "session"}
    chain = [receipt(1, Outcome.escrowed("0xopen", Money("1.00", TOKEN)), price="1.00", detail=link)]
    for n, total in enumerate(totals, 2):
        paid = Outcome.settled(f"0xsettle{n}", Money("0.01", currency))
        detail = {**link, "settledTotal": str(total)}
        chain.append(receipt(n, paid, prev=chain[-1]["receiptHash"], detail=detail))
    return chain


def test_a_channel_s_settlements_only_add_up():
    """A channel's running total only rises on chain. Catches a settlement shown at a total already passed."""
    assert verify(settlements(10_000, 20_000), [KEY.public_key()]).ok
    for totals, said in (((20_000, 10_000), "10000 after 20000"), ((10_000, 10_000), "10000 after 10000")):
        report = verify(settlements(*totals), [KEY.public_key()])
        assert not report.ok and report.broken_at == "rcpt_3"
        assert report.error == f"mpp: channel 0xchannel: the settlements' running totals don't rise ({said})"


def test_a_channel_settled_in_another_currency_than_its_deposit_is_refused():
    """Catches amounts of two currencies added up against one deposit."""
    report = verify(settlements(10_000, currency="EUR"), [KEY.public_key()])
    assert not report.ok and report.error == "mpp: channel 0xchannel moves money in two currencies"
