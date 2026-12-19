"""A decision token allows one payment (PRF §3.8: jti and decisionId are single-use):
across the receipts given to one verify(), a token is on one payment's receipts only, which may repeat it (what
resolves a payment keeps its verdict)."""

import copy

from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.spec.tokens import issue
from linkhash.provo.spec.verdicts import decision

SIGNER = LocalSigner(bytes(range(32)))
INTENT = {
    "to": {"url": "https://api.example.com/data"},
    "maxMoney": {"amount": "0.08", "currency": "USDC"},
    "purposeHash": None,
    "mandateRef": None,
    "mandate": None,
}
OFFER = {
    "amount": {"amount": "0.08", "currency": "USDC"},
    "rail": "x402",
    "offerRef": "req_1",
    "expires": None,
    "network": "eip155:84532",
    "payTo": "0x1111111111111111111111111111111111111111",
}


def allowed(decision_id="dec_1"):
    """A verdict allowing the payment, with its local decision's token."""
    token = issue(
        SIGNER, decision_id=decision_id, policy_id="trip", policy_version=1, intent=INTENT, offer=OFFER, now=1.8e9
    )
    d = decision("allow", decision_id=decision_id, policy_id="trip", policy_version=1, token=token)
    return {"kind": "allow", "decisions": [d]}


def chain(*bodies, ids: str = "rcpt_"):
    out, prev = [], None
    for n, (key, verdict, status) in enumerate(bodies):
        body = whole(
            {
                "receiptId": f"{ids}{n}",
                "idempotencyKey": key,
                "agent": {"name": "a", "keyFingerprint": SIGNER.fingerprint},
                "intent": copy.deepcopy(INTENT),
                "offer": copy.deepcopy(OFFER),
                "verdict": verdict,
                "outcome": {"status": status},
                "timestamps": {"createdAt": f"2027-01-15T08:00:0{n}.000Z"},
            }
        )
        out.append(seal(body, prev, SIGNER))
        prev = out[-1]["receiptHash"]
    return out


def test_one_payment_s_receipts_may_carry_its_token_again():
    """The unknown receipt and what resolves it (one idempotency key) both carry the verdict: it holds."""
    v = allowed()
    report = verify(chain(("pay-1", v, "settlement_unknown"), ("pay-1", v, "settled")), [SIGNER.public_key()])
    assert report.ok, report.error


def test_a_token_on_two_payments_fails_verify():
    """Two idempotency keys, one token: the second payment is caught, wherever its receipt is (another chain too).
    Catches a token's reuse missed, or the receipt that reused it misnamed."""
    v = allowed()
    report = verify(chain(("pay-1", v, "settled"), ("pay-2", v, "settled")), [SIGNER.public_key()])
    assert not report.ok and report.broken_at == "rcpt_1"
    assert str(report.error).startswith("a decision token used for two payments: its jti")
    assert "'pay-1' and 'pay-2'" in str(report.error)
    apart = chain(("pay-1", v, "settled")) + chain(("pay-2", v, "settled"), ids="rcpt_b")  # two chains (instances)
    assert "used for two payments" in str(verify(apart, [SIGNER.public_key()]).error)
    assert "used for two payments" in str(verify(apart, [SIGNER.public_key()], links=False).error)


def test_a_decision_id_on_two_payments_fails_too():
    """A token issued again for the same decision (a new jti) is still one decision: its decisionId is single-use."""
    report = verify(chain(("pay-1", allowed(), "settled"), ("pay-2", allowed(), "settled")), [SIGNER.public_key()])
    assert "used for two payments: its decisionId 'dec_1'" in str(report.error)
    fresh = verify(
        chain(("pay-1", allowed("dec_1"), "settled"), ("pay-2", allowed("dec_2"), "settled")), [SIGNER.public_key()]
    )
    assert fresh.ok, fresh.error


def test_receipts_with_no_idempotency_key_are_never_one_payment():
    """A settled payment and an unknown one carrying the same token, neither with an idempotency key: None was taken
    for one key, so the token passed as one payment's. A whole receipt must carry its key; read without its schema,
    each such receipt is a payment of its own. Catches distinct payments merged because their keys are both missing."""
    v = allowed()
    keyless = chain((None, v, "settled"), (None, v, "settlement_unknown"))
    whole_ = verify(keyless, [SIGNER.public_key()])
    assert not whole_.ok and "idempotencyKey is the payment's key" in str(whole_.error)
    alone = verify(keyless, [SIGNER.public_key()], schema=False)
    assert not alone.ok and alone.broken_at == "rcpt_1"
    assert "is on receipt 'rcpt_0' (no idempotencyKey) and receipt 'rcpt_1' (no idempotencyKey)" in str(alone.error)


def test_two_settled_receipts_with_no_idempotency_key_aren_t_one_payment_settled_twice():
    """Catches two keyless payments reported as one key (None) settled twice."""
    two = chain((None, allowed("dec_1"), "settled"), (None, allowed("dec_2"), "settled"))
    found = verify(two, [SIGNER.public_key()], schema=False)
    assert found.ok, found.error
