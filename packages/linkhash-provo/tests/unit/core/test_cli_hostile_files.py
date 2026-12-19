"""provo verify and provo ledger on files written to attack whoever reads their output: what a receipt says is
printed with its control characters escaped, so it can't move the cursor, rewrite a line or forge one (an "OK"
over a BROKEN); a receipt no check expected is reported, never a traceback; and a chain left under a replaced key
fails unless allowed."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout

from cryptography.hazmat.primitives import serialization
from linkhash.core.chain import seal  # seals whatever key the receipt names, as a hostile writer's tools would
from support.receipts import whole

from linkhash.provo import LocalSigner
from linkhash.provo.cli import main

KEY = LocalSigner(bytes(range(32)))
NEW = LocalSigner(bytes(range(7, 39)))
FORGED_LINE = "\r\x1b[2Kresult:  OK\x1b[8m"


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def plain(text: str) -> bool:
    """No character a terminal acts on, but the line ends."""
    return all(c == "\n" or c.isprintable() for c in text)


def pem(signer: LocalSigner, path) -> str:
    path.write_bytes(
        signer.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    return str(path)


def written(tmp_path, *bodies: dict, signers: list[LocalSigner] | None = None) -> str:
    """The bodies, sealed in one chain (each by its signer, KEY by default), one per line."""
    rows, prev = [], None
    for n, b in enumerate(bodies):
        signer = (signers or [KEY] * len(bodies))[n]
        body = whole(
            {
                "receiptId": f"rcpt_{n}",
                "idempotencyKey": f"k{n}",
                "agent": {"keyFingerprint": signer.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "outcome": {"status": "settled"},
                "timestamps": {"createdAt": f"2026-11-02T10:00:0{n}.000Z"},
                **b,
            }
        )
        rows.append(seal(body, prev, signer))
        prev = rows[-1]["receiptHash"]
    path = tmp_path / "receipts.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def test_a_card_receipt_no_check_expected_is_a_finding_not_a_traceback(tmp_path):
    """A card id that is a list once crashed the card rail's check across chains, and `provo verify` with it."""
    path = written(tmp_path, {"railDetail": {"rail": "card", "cardId": [1], "authorizationIds": "a1"}})
    code, out, err = run(["verify", path, "--receipt-signer-key", pem(KEY, tmp_path / "agent.pub")])
    assert (code, err) == (1, "")
    assert out.splitlines()[-1] == "result:  BROKEN at rcpt_0 (line 1): card: railDetail.cardId must be a string"


def test_a_receipt_id_written_to_rewrite_the_line_is_refused_and_never_printed_as_it_is(tmp_path):
    """A receiptId of control characters once printed `result:  OK` over the BROKEN line it was named in."""
    path = written(tmp_path, {}, {"receiptId": FORGED_LINE})
    code, out, _ = run(["verify", path, "--receipt-signer-key", pem(KEY, tmp_path / "agent.pub")])
    assert code == 1 and plain(out), out
    assert out.splitlines()[-1] == (
        "result:  BROKEN at line 2: malformed record: receiptId '\\r\\x1b[2Kresult:  OK\\x1b[8m' isn't 1 to 128 "
        "printable ASCII characters with no spaces"
    )


def test_a_key_fingerprint_written_to_rewrite_the_line_is_printed_escaped(tmp_path):
    path = written(tmp_path, {"agent": {"keyFingerprint": FORGED_LINE, "signer": "local"}})
    code, out, _ = run(["verify", path, "--receipt-signer-key", pem(KEY, tmp_path / "agent.pub")])
    assert code == 1 and plain(out), out
    assert "no public key given for '\\r\\x1b[2Kresult:  OK\\x1b[8m'" in out


def test_the_ledger_prints_what_receipts_say_with_their_control_characters_escaped(tmp_path):
    """The ledger reads receipts it doesn't check: each value it prints is one a writer chose."""
    path = written(
        tmp_path,
        {
            "outcome": {"status": "\x1b[2J"},
            "offer": {"amount": {"amount": "1", "currency": "USD\x1b[8m"}, "payTo": "0xab\r\x9bfake"},
            "intent": {"to": {"url": None}},
            "amountSettled": None,
        },
    )
    code, out, _ = run(["ledger", path])
    assert code == 0 and plain(out), out
    assert "\\x1b[2J" in out and "1 USD\\x1b[8m" in out and "0xab\\r\\x9bfake" in out


def test_a_ledger_file_that_isn_t_receipts_stops_with_one_line_never_a_traceback(tmp_path):
    """Catches what nothing expected (an intent that is a list) escaping as a traceback."""
    path = tmp_path / "receipts.jsonl"
    path.write_text(json.dumps({"receiptId": "x", "intent": [1]}) + "\n")
    code, out, err = run(["ledger", str(path)])
    assert (code, out) == (2, "")
    assert err == "provo: stopped on what it couldn't handle (AttributeError: 'list' object has no attribute 'get')\n"


def test_a_chain_left_under_a_replaced_key_fails_unless_allowed(tmp_path):
    """The agent's key was replaced (OLD.pub,NEW.pub): a chain that ends under the old key could be a thief's, begun
    after the change, so it fails; one known to have ended before the change passes when allowed."""
    keys = f"{pem(KEY, tmp_path / 'old.pub')},{pem(NEW, tmp_path / 'new.pub')}"
    moved_on = written(tmp_path, {}, {}, signers=[KEY, NEW])
    assert run(["verify", moved_on, "--receipt-signer-key", keys])[0] == 0
    left = written(tmp_path, {}, {})
    code, out, _ = run(["verify", left, "--receipt-signer-key", keys])
    assert code == 1 and f"BROKEN at rcpt_1 (line 2): its chain ends under '{KEY.fingerprint}'" in out
    allowed = run(["verify", left, "--receipt-signer-key", keys, "--allow-chains-ending-under-replaced-keys"])
    assert allowed[0] == 0 and "result:  OK" in allowed[1]
