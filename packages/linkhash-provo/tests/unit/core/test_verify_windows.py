"""verify on whole histories, windows and key changes. By default every chain starts at genesis; for a
window, --continue-from (continue_from) names the hashes the file continues from, so a new chain from
genesis isn't that. A receipt missing where an agent changed key or name is a gap; many instances of one
agent (one name, one key, a chain each) verify together. And a counterparty's text that isn't I-JSON
still makes a receipt."""

from linkhash.core.canonical import canonicalize
from support.receipts import whole

from linkhash.provo import GENESIS, LocalSigner, seal, verify
from linkhash.provo.spec.models import Money
from linkhash.provo.spec.outcome import Outcome
from linkhash.provo.spec.receipt import build

K1, K2 = LocalSigner(bytes(range(32))), LocalSigner(bytes(range(1, 33)))


def body(n, name="briefing-agent", signer=K1):
    return whole(
        {
            "schemaVersion": "prf/1.0",
            "receiptId": f"rcpt_{n}",
            "idempotencyKey": f"k{n}",
            "agent": {"name": name, "keyFingerprint": signer.fingerprint, "signer": "local"},
            "outcome": {"status": "failed"},
            "timestamps": {"createdAt": f"2026-11-02T10:00:{n:02d}.000Z"},
        }
    )


def chain(signers, names=None, start=0):
    out, prev = [], None
    for i, signer in enumerate(signers, start):
        r = seal(body(i, (names or {}).get(i, "briefing-agent"), signer), prev, signer)
        out.append(r)
        prev = r["receiptHash"]
    return out


def test_continue_from_refuses_a_new_chain_at_genesis():
    old = chain([K1] * 3)
    h = old[0]["receiptHash"]  # where the auditor's last check ended
    assert verify(old[1:], [K1.public_key()], continue_from=[h]).ok  # a real window
    fresh = chain([K1] * 3, start=10)  # everything after h hidden, a new chain handed over instead
    report = verify(fresh, [K1.public_key()], continue_from=[h])
    assert report.error is not None
    assert not report.ok and "genesis" in report.error and report.broken_at == "rcpt_10"
    assert verify(fresh, [K1.public_key()], continue_from=[h, GENESIS]).ok  # new chains allowed, said so


def test_a_receipt_missing_at_a_key_rotation_is_a_gap():
    rotated = chain([K1, K1, K2, K2])  # one chain: r2 (the new key's first) links to r1
    keys = [[K1.public_key(), K2.public_key()]]  # one agent's keys, oldest first
    assert verify(rotated, keys).ok
    for missing in (1, 2):
        report = verify([r for i, r in enumerate(rotated) if i != missing], keys)
        assert report.error is not None
        assert not report.ok and "gap" in report.error


def test_a_receipt_missing_at_a_name_change_is_a_gap():
    renamed = chain([K1] * 4, names={2: "booking-agent", 3: "booking-agent"})
    report = verify([renamed[0], renamed[1], renamed[3]], [K1.public_key()])
    assert report.error is not None
    assert not report.ok and "gap" in report.error


def test_a_window_verifies_only_from_a_hash_you_give():
    """Another agent whose earlier receipts aren't in the file: a gap, unless you say where it continues."""
    mine = chain([K1] * 2)
    since = "sha256:" + "0" * 64
    theirs = [seal(body(20, "other-agent", K2), since, K2)]
    keys = [K1.public_key(), K2.public_key()]
    report = verify(mine + theirs, keys)
    assert report.error is not None
    assert not report.ok and "gap" in report.error and "continue_from" in report.error
    report = verify(mine + theirs, keys, continue_from=[GENESIS, since])
    assert report.ok and report.chains == 2 and report.starts == (("rcpt_20", since),)


def test_many_instances_of_one_agent_verify_together():
    """One agent name and key, an instance per process or machine, each with its own chain (an export of
    the database they share, say): whole histories verify; a receipt missing from any of them is a gap,
    its first one too; windows of them verify from the hashes recorded last time."""
    a, b, c = chain([K1] * 3), chain([K1] * 3, start=10), chain([K1] * 3, start=20)
    keys = [K1.public_key()]
    report = verify(a + b + c, keys)
    assert report.ok and report.chains == 3 and report.count == 9
    for gone in (a[1], b[0], c[2]):
        if gone is c[2]:
            continue  # the newest receipt of a chain: nothing points past it (anchor the newest hash for that)
        report = verify([r for r in a + b + c if r is not gone], keys)
        assert report.error is not None
        assert not report.ok and "gap" in report.error
    last = [a[0]["receiptHash"], b[0]["receiptHash"], c[0]["receiptHash"]]
    report = verify(a[1:] + b[1:] + c[1:], keys, continue_from=last)
    assert report.ok and report.chains == 3 and len(report.starts) == 3
    assert not verify(a[1:] + b[1:] + c[1:], keys).ok  # windows need the hashes they continue from


def test_two_anchored_windows_of_one_agent_both_verify():
    a, b = chain([K1] * 3), chain([K1] * 3, start=10)  # the agent's chain restarted once
    windows = a[1:] + b[1:]
    report = verify(windows, [K1.public_key()], continue_from=[a[0]["receiptHash"], b[0]["receiptHash"]])
    assert report.ok and report.count == 4 and report.chains == 2


def test_a_counterparty_s_odd_text_still_makes_a_receipt():
    """A lone surrogate or a noncharacter from the seller (a transaction, a message, a detail)
    becomes U+FFFD: the payment happened, so its receipt must be written."""
    odd = "0x12\ud800﷐"
    r = build(
        idempotency_key="k",
        signer=K1,
        agent_name="a",
        url="https://seller.example/data",
        max_money={"amount": "0.01", "currency": "USDC"},
        offer={"amount": {"amount": "0.01", "currency": "USDC"}, "network": "eip155:84532", "payTo": odd},
        verdict=None,
        outcome=Outcome.settled(odd, Money("0.01", "USDC")),
        rail="x402",
        rail_detail={"rail": "x402", "errorReason": odd},
        created_at="2026-11-02T10:00:00.000Z",
        rail_submitted_at="2026-11-02T10:00:00.500Z",
        final_at="2026-11-02T10:00:01.000Z",
    )
    canonicalize(r)  # writable
    assert r["railReference"] == "0x12��" and r["railDetail"]["errorReason"] == "0x12��"
    sealed = seal(r, None, K1)
    assert verify([sealed], [K1.public_key()]).ok
