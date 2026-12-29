"""What verify() checks when it is told nothing more: every rail's own checks, so a receipt re-sealed with its key
after its rail detail was changed fails; and no receipts at all is a failure, since nothing was checked."""

from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.rails.x402 import X402Checks
from linkhash.provo.spec.verify import NOTHING_CHECKED

KEY = LocalSigner(bytes(range(32)))
SELLER, ELSEWHERE = "0x" + "11" * 20, "0x" + "22" * 20
EVERY_RAIL = ("x402", "mpp", "acp", "ucp", "card")


def x402_receipt(pay_to: str, network: str = "eip155:84532") -> dict:
    """A settled x402 receipt whose offer pays SELLER on Base Sepolia, and whose rail detail says it paid `pay_to` on
    `network`, sealed."""
    body = whole(
        {
            "receiptId": "rcpt_1",
            "agent": {"name": "a", "keyFingerprint": KEY.fingerprint, "signer": "local"},
            "intent": {"to": {"url": "https://x.example"}, "maxMoney": {"amount": "0.01", "currency": "USDC"}},
            "offer": {
                "amount": {"amount": "0.01", "currency": "USDC"},
                "rail": "x402",
                "network": "eip155:84532",
                "payTo": SELLER,
            },
            "attempt": {"attemptNo": 1, "rail": "x402"},
            "outcome": {"status": "settled"},
            "railDetail": {"rail": "x402", "network": network, "payTo": pay_to},
        }
    )
    return seal(body, None, KEY)


def test_a_receipt_re_sealed_with_its_rail_detail_changed_fails_with_no_checks_named():
    honest = verify([x402_receipt(SELLER)], [KEY.public_key()])
    assert honest.ok, honest.error
    assert honest.rail_checks == EVERY_RAIL
    forged = x402_receipt(ELSEWHERE)  # signed by the agent's own key, so its hash and signature hold
    report = verify([forged], [KEY.public_key()])
    assert not report.ok and report.broken_at == "rcpt_1"
    assert report.error == "x402: railDetail.payTo differs from the offer's payTo"
    elsewhere = verify([x402_receipt(SELLER, network="eip155:8453")], [KEY.public_key()])  # offered on another chain
    assert not elsewhere.ok and elsewhere.error == "x402: railDetail.network differs from the offer's network"


def test_checks_given_run_alone_and_none_given_runs_none():
    forged = x402_receipt(ELSEWHERE)
    named = verify([forged], [KEY.public_key()], checks=[X402Checks()])
    assert not named.ok and named.rail_checks == ("x402",)
    opted_out = verify([forged], [KEY.public_key()], checks=())
    assert opted_out.ok and opted_out.rail_checks == ()  # the links, hashes and payment checks only


def test_no_receipts_is_no_proof():
    for given in ([], (line for line in ())):
        report = verify(given, [KEY.public_key()])
        assert not report.ok and report.count == 0
        assert report.error == NOTHING_CHECKED == "no receipts: nothing was checked"
