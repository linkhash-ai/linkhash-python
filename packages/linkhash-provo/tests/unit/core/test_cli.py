"""provo verify / provo ledger on a file of receipts, with only a public key."""

import io
import json
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from linkhash.core.times import rfc3339
from support.receipts import whole

from linkhash.provo import LocalSigner, seal
from linkhash.provo.cli import main

KEY = LocalSigner(bytes(range(32)))


def _run(argv):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = main(argv)
    return rc, out.getvalue()


def _files(tmp_path, n=3):
    rows, prev = [], None
    for i in range(n):
        r = seal(
            whole(
                {
                    "receiptId": f"rcpt_{i}",
                    "idempotencyKey": f"k{i}",
                    "agent": {"keyFingerprint": KEY.fingerprint, "signer": "local"},
                    "intent": {"to": {"url": "https://api.example.com/x"}},
                    "outcome": {"status": "settled"},
                    "amountSettled": {"amount": "0.01", "currency": "USDC"},
                    "timestamps": {"createdAt": f"2026-11-02T10:00:0{i}.000Z"},
                }
            ),
            prev,
            KEY,
        )
        rows.append(r)
        prev = r["receiptHash"]
    path = tmp_path / "receipts.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    pub = tmp_path / "agent.pub"
    pub.write_bytes(
        KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    return path, str(pub)


def test_verify_ok_then_broken(tmp_path):
    path, pub = _files(tmp_path)
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 0 and "receipts: 3 in 1 chain" in out and "result:  OK" in out
    assert "first:   rcpt_0 (2026-11-02)    last: rcpt_2 (2026-11-02)" in out  # the report names both ends
    lines = path.read_text().splitlines()
    lines[1] = lines[1].replace('"0.01"', '"0.02"')
    path.write_text("\n".join(lines) + "\n")
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 1 and "BROKEN at rcpt_1 (line 2): hash mismatch" in out


def test_a_file_with_no_receipts_fails_since_nothing_was_checked(tmp_path):
    path, pub = _files(tmp_path, n=0)
    for empty in ("", "\n\n"):
        path.write_text(empty)
        rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
        assert rc == 1 and out.splitlines()[-1] == "result:  BROKEN: no receipts: nothing was checked"


def test_an_unreadable_line_is_reported_by_its_line_number(tmp_path):
    path, pub = _files(tmp_path)
    path.write_text(path.read_text() + "\n{not json\n")
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 1 and "BROKEN at line 5: unreadable record" in out


def test_ledger_lists_receipts_and_totals(tmp_path):
    path, _ = _files(tmp_path)
    rc, out = _run(["ledger", str(path)])
    assert rc == 0 and "3 receipts · spent 0.03 USDC · failed 0" in out and "api.example.com" in out


def _dated(tmp_path):
    """A file, its lines out of order: a payment of three days ago, and in the last two hours one settled, one whose
    reply was lost, one a policy blocked and two that failed. Returns it, and the receipts by age, oldest first."""
    usdc = {"currency": "USDC"}
    now = datetime.now(UTC)
    made = []
    for n, (ago, status, amount) in enumerate(
        (
            (timedelta(days=3), "settled", "5.00"),
            (timedelta(hours=2), "settled", "0.02"),
            (timedelta(minutes=50), "settlement_unknown", "1.00"),
            (timedelta(minutes=40), "policy_blocked", "7.00"),
            (timedelta(minutes=30), "failed", "3.00"),
            (timedelta(minutes=20), "failed", "3.00"),
        )
    ):
        body = whole(
            {
                "receiptId": f"rcpt_{n}",
                "idempotencyKey": f"k{n}",
                "agent": {"keyFingerprint": KEY.fingerprint, "signer": "local"},
                "intent": {"to": {"url": "https://api.example.com/x"}},
                "offer": {"amount": {"amount": amount, **usdc}},
                "outcome": {"status": status},
                "amountSettled": {"amount": amount, **usdc} if status == "settled" else None,
                "timestamps": {"createdAt": rfc3339(now - ago)},
            }
        )
        made.append(seal(body, None, KEY))
    path = tmp_path / "receipts.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in reversed(made)))
    return str(path), made


@pytest.mark.parametrize(
    "last, summary",
    [
        ([], "6 receipts · spent 5.02 USDC · failed 2 · blocked 1"),
        (["--last", "7d"], "6 receipts · spent 5.02 USDC · failed 2 · blocked 1"),
        (["--last", "24h"], "5 receipts · spent 0.02 USDC · failed 2 · blocked 1"),
        (["--last", "90m"], "4 receipts · spent 0 · failed 2 · blocked 1"),
    ],
)
def test_ledger_adds_up_what_settled_in_the_time_asked_for(tmp_path, last, summary):
    """Catches a payment outside the window counted, hours read as minutes, and money that only may have moved, or
    was refused, added to what was spent."""
    path, _ = _dated(tmp_path)
    rc, out = _run(["ledger", path, *last])
    assert rc == 0 and out.splitlines()[-1] == summary


def test_ledger_as_json_is_the_receipts_themselves(tmp_path):
    """Oldest first, whole, and those in the time asked for. Catches receipts left out of what a program reads."""
    path, made = _dated(tmp_path)
    rc, out = _run(["ledger", path, "--json"])
    assert rc == 0 and json.loads(out) == made
    rc, out = _run(["ledger", path, "--json", "--last", "24h"])
    assert rc == 0 and json.loads(out) == made[1:]


def test_a_window_verifies_from_the_hash_it_continues_from(tmp_path):
    """Only the receipts since some point: with continue_from, the window must start exactly at that hash;
    without it, every chain must start at genesis, so the window is a gap. Either way, a receipt dropped
    inside is a gap, and so is a whole history's first receipt."""
    from linkhash.provo import verify

    path, pub = _files(tmp_path, n=6)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    pk = KEY.public_key()
    last_checked, window = rows[2]["receiptHash"], rows[3:]

    unsaid = verify(window, [pk])
    assert unsaid.error is not None
    assert not unsaid.ok and "gap" in unsaid.error and "continue_from" in unsaid.error
    checked = verify(window, [pk], continue_from=last_checked)
    assert checked.ok and checked.count == 3 and checked.starts == (("rcpt_3", last_checked),)
    assert not verify(window, [pk], continue_from=rows[1]["receiptHash"]).ok  # starts elsewhere: a gap

    dropped = [rows[3], rows[5]]  # rcpt_4 dropped inside the window
    r = verify(dropped, [pk], continue_from=last_checked)
    assert r.error is not None
    assert not r.ok and "gap" in r.error and r.broken_at == "rcpt_5"
    full = verify([r for r in rows if r["receiptId"] != "rcpt_2"], [pk])  # a whole history: must be complete
    assert full.error is not None
    assert not full.ok and "gap" in full.error
    first_gone = verify(rows[1:], [pk])  # the oldest receipt deleted
    assert first_gone.error is not None
    assert not first_gone.ok and "gap" in first_gone.error and first_gone.broken_at == "rcpt_1"

    (tmp_path / "window.jsonl").write_text("".join(json.dumps(r) + "\n" for r in window))
    argv = ["verify", str(tmp_path / "window.jsonl"), "--receipt-signer-key", str(pub)]
    rc, out = _run(argv)
    assert rc == 1 and "BROKEN at rcpt_3" in out and "continue_from" in out
    rc, out = _run([*argv, "--continue-from", last_checked])
    assert rc == 0 and "starts: rcpt_3 continues from " + last_checked + " (the hash you gave)" in out


def _replace(path, n, edit):
    lines = path.read_text().splitlines()
    lines[n] = json.dumps(edit(json.loads(lines[n])))
    path.write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize("rid", [["x"], "input 99"])  # not a string; a string like the report's own "input N"
def test_the_broken_line_is_the_file_s_own(tmp_path, rid):
    """Whatever the receipt calls itself, the report names the line it's on."""
    path, pub = _files(tmp_path)
    _replace(path, 2, lambda r: {**r, "receiptId": rid})
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 1 and ("(line 3)" in out or "at line 3:" in out), out


def test_a_receipt_without_an_id_is_named_by_its_line(tmp_path):
    path, pub = _files(tmp_path)
    _replace(path, 1, lambda r: {k: v for k, v in r.items() if k != "receiptId"})
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 1 and "BROKEN at line 2:" in out, out


def test_ledger_reads_a_file_verify_passes_and_says_which_line_isn_t_a_receipt(tmp_path):
    path, pub = _files(tmp_path)
    lines = path.read_text().splitlines()
    r = json.loads(lines[2])  # the newest: nothing links to it
    r["timestamps"]["createdAt"] = None
    lines[2] = json.dumps(
        seal(
            {k: v for k, v in r.items() if k not in ("receiptHash", "signature", "prevReceiptHash")},
            r["prevReceiptHash"],
            KEY,
        )
    )
    path.write_text("\n".join(lines) + "\n")
    assert _run(["verify", str(path), "--receipt-signer-key", pub])[0] == 0
    for argv in (["ledger", str(path)], ["ledger", str(path), "--last", "7d"]):
        rc, out = _run(argv)
        assert rc == 0, out
    rc, out = _run(["ledger", str(path)])
    assert "3 receipts · spent 0.03 USDC" in out
    path.write_text(path.read_text() + "[1]\n{}\n")
    err = io.StringIO()
    with redirect_stderr(err):
        rc, _ = _run(["ledger", str(path)])
    assert rc == 2 and "line 4 isn't a receipt" in err.getvalue()


NO_SDK = """
import sys
class NoSdk:  # as if none of the rails' SDKs were installed, nor httpx: the quickstart has neither
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("httpx", "mpp", "x402", "stripe", "lithic", "mcp", "ap2"):
            raise ImportError(f"no {name} here")
sys.meta_path.insert(0, NoSdk())
from linkhash.provo.cli import main
sys.exit(main(["verify", sys.argv[1], "--receipt-signer-key", sys.argv[2]]))
"""


def test_verify_needs_no_rail_s_sdk(tmp_path):
    """provo verify checks receipts with the library alone: every rail's checks, and no rail's SDK (not even
    httpx), as in the quickstart's own environment."""
    path, pub = _files(tmp_path)
    r = subprocess.run([sys.executable, "-c", NO_SDK, str(path), pub], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "result:  OK" in r.stdout, r.stderr[-2000:]


def test_version_help_and_a_note_for_more_than_one_chain(tmp_path, capsys):
    import pytest

    from linkhash.provo.cli import main

    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.startswith("provo ")
    with pytest.raises(SystemExit):
        main(["verify", "--help"])
    help_text = capsys.readouterr().out
    assert "agent.pub \\\n" in help_text and "agent.pub         --continue-from" not in help_text  # two lines
    path, pub = _files(tmp_path, n=1)
    lone = seal(
        whole({"receiptId": "rcpt_9", "idempotencyKey": "k9", "agent": {"keyFingerprint": KEY.fingerprint}}), None, KEY
    )
    with path.open("a") as f:
        f.write(json.dumps(lone) + "\n")
    assert main(["verify", str(path), "--receipt-signer-key", pub]) == 0
    assert "note:    2 chains" in capsys.readouterr().out


def test_verify_with_a_vault_s_key_says_how_many_settled_receipts_it_countersigned(tmp_path):
    """Given a vault's key, the output counts the settled receipts that carry its settled countersignature (here none:
    nothing countersigned them), which is how a removed one is seen; a key that isn't one is turned away (exit 2)."""
    path, pub = _files(tmp_path)
    vault = LocalSigner(bytes(range(5, 37))).public_key().public_bytes_raw().hex()
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub, "--vault-key", vault])
    assert rc == 0 and "vault:   0 of 3 settled receipts carry its settled countersignature" in out
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        assert main(["verify", str(path), "--receipt-signer-key", pub, "--vault-key", "not-hex"]) == 2
    assert "isn't a vault's identity key" in err.getvalue()


def test_verify_takes_a_vault_s_key_history_from_a_file(tmp_path):
    """--vault-key also names a JSON file of a vault's key history (every key it has had); a file that isn't one is
    turned away (exit 2)."""
    path, pub = _files(tmp_path)
    old, new = (LocalSigner(bytes(range(i, i + 32))).public_key().public_bytes_raw().hex() for i in (5, 6))
    history = tmp_path / "vault-keys.json"
    history.write_text(
        json.dumps(
            {
                "keys": [
                    {"key": old, "installedAt": "2026-01-01T00:00:00Z", "retiredAt": "2026-02-01T00:00:00Z"},
                    {"key": new, "installedAt": "2026-02-01T00:00:00Z"},
                ]
            }
        )
    )
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub, "--vault-key", str(history)])
    assert rc == 0 and "vault:   0 of 3 settled receipts carry its settled countersignature" in out
    history.write_text(json.dumps({"keys": [{"key": old, "retiredAt": "last week"}]}))
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        assert main(["verify", str(path), "--receipt-signer-key", pub, "--vault-key", str(history)]) == 2
    assert "not a vault's key history" in err.getvalue()


def test_verify_each_checks_a_receipt_shown_apart_from_its_chain(tmp_path):
    """PRF §8.2: any receipt presented is checked for integrity and origin on its own. Without --each the same file
    is a gap; with it, an edited receipt is still caught. Catches a lone receipt nobody can check without its chain."""
    path, pub = _files(tmp_path)
    lines = path.read_text().splitlines()
    one = tmp_path / "one.jsonl"
    one.write_text(lines[1] + "\n")
    rc, out = _run(["verify", str(one), "--receipt-signer-key", pub])
    assert rc == 1 and "its previous receipt is missing" in out
    rc, out = _run(["verify", str(one), "--receipt-signer-key", pub, "--each"])
    assert rc == 0 and "receipts: 1, each on its own" in out and "links: not followed" in out
    edited = json.loads(lines[1])
    edited["amountSettled"]["amount"] = "9.99"
    one.write_text(json.dumps(edited) + "\n")
    rc, out = _run(["verify", str(one), "--receipt-signer-key", pub, "--each"])
    assert rc == 1 and "hash mismatch" in out


def test_verify_with_anchors_catches_a_cut_tail_and_says_what_isn_t_covered(tmp_path):
    """PRF §8.3: given the anchors kept beside the receipts, the newest receipts can't be removed unseen, and the
    output says how many receipts no anchor covers yet."""
    from linkhash import provo

    path, pub = _files(tmp_path)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    anchors = tmp_path / "anchors.jsonl"
    anchors.write_text(json.dumps(provo.anchor(rows[:2], KEY)) + "\n")
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub, "--anchors", str(anchors)])
    assert rc == 0 and "anchors: 1 hold, covering 2 receipts; 1 after the newest anchor aren't covered" in out
    path.write_text(json.dumps(rows[0]) + "\n")  # the second receipt, which the anchor covers, removed
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 0  # the links alone can't tell
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub, "--anchors", str(anchors)])
    assert rc == 1 and "anchor: records it covers are missing: 1 of 2 are there" in out


def _published(tmp_path):
    """Three receipts, an anchor over the first two, and two publications of it: the files, and the records."""
    from support.publications import records

    from linkhash import provo

    path, pub = _files(tmp_path)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    closing = provo.anchor(rows[:2], KEY)
    anchors = tmp_path / "anchors.jsonl"
    anchors.write_text(json.dumps(closing) + "\n")
    published = records([{"acme": {"travel": closing}}] * 2)["acme", "travel"]
    publications = tmp_path / "publications.jsonl"
    publications.write_text("".join(json.dumps(p) + "\n" for p in published))
    argv = ["verify", str(path), "--receipt-signer-key", pub, "--anchors", str(anchors)]
    return [*argv, "--publications", str(publications)], publications, published


def test_verify_with_publications_says_what_is_published_and_that_the_medium_wasn_t_read(tmp_path):
    """PRF §8.5: given a chain's publication records beside its anchors, the output says how many receipts are under
    a published anchor, and plainly that nothing was read from the medium. Catches an offline pass that reads as
    'it was written', a broken record passing, and options that can't go together being accepted."""
    argv, publications, published = _published(tmp_path)
    rc, out = _run(argv)
    assert rc == 0 and "published: 2 publications hold, covering 2 receipts; 1 receipts not yet published" in out
    assert "on chain:  not read: the publications were checked against the anchors only" in out
    publications.write_text(json.dumps(published[0]) + "\n" + json.dumps({**published[1], "position": 3, "nonce": 2}))
    rc, out = _run(argv)
    assert rc == 1 and "result:  BROKEN at publication 3: publication: publication 2 is missing" in out
    assert "on chain:" not in out  # nothing more is said of publications that don't hold
    for wrong, said in (
        (["--each"], "aren't checked with --each"),
        (["--publisher", "0x" + "52" * 20], "give that chain's node too"),
    ):
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            assert main([*argv, *wrong]) == 2
        assert said in err.getvalue()
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        assert main([*argv[:4], "--publications", str(publications)]) == 2  # no --anchors
        assert main([*argv[:6], "--publisher", "0x" + "52" * 20]) == 2  # no --publications
    assert "give --anchors too" in err.getvalue() and "give --publications too" in err.getvalue()


def test_verify_reads_the_publications_from_their_medium_when_given_the_publisher_and_its_node(tmp_path):
    """With --publisher and the medium's node, each publication is looked up there. Catches a publication withheld
    passing, another address accepted as the publisher, and a node for another network than the records' used."""
    from support.evm_node import EvmNode
    from support.publications import MEDIUM, PUBLISHER, written

    argv, _, published = _published(tmp_path)
    node = EvmNode(written(published))
    rc, out = _run([*argv, "--publisher", PUBLISHER, "--check-on-chain", f"{MEDIUM}={node.url}"])
    assert rc == 0, out
    assert f"on chain:  2 of 2 found at {MEDIUM} from {PUBLISHER}; newest at 2026-11-27T10:00:12Z" in out
    assert "not read" not in out
    more = EvmNode(written(published, sent=3))  # the address has written one more than was shown
    rc, out = _run([*argv, "--publisher", PUBLISHER, "--check-on-chain", f"{MEDIUM}={more.url}"])
    assert rc == 1 and "on chain:  BROKEN: the address has written 3 publications, 2 were given" in out
    rc, out = _run([*argv, "--publisher", "0x" + "ee" * 20, "--check-on-chain", f"{MEDIUM}={node.url}"])
    assert rc == 1 and "on chain:  BROKEN at publication 1: it says it was written from" in out
    rc, out = _run([*argv, "--publisher", PUBLISHER, "--check-on-chain", f"eip155:8453={node.url}"])
    assert rc == 2 and f"on chain:  not read: no node was given for the publications' medium ({MEDIUM})" in out
    # --publications-node reads the publications alone: the receipts' own payments aren't asked about
    rc, out = _run([*argv, "--publisher", PUBLISHER, "--publications-node", node.url])
    assert rc == 0 and f"on chain:  2 of 2 found at {MEDIUM} from {PUBLISHER}" in out and "on-chain:" not in out


def test_what_is_broken_exits_1_whatever_check_can_t_run(tmp_path):
    """Catches exit 2, "couldn't check", after BROKEN was printed, because a later check's file or option can't be
    read; and a publication whose medium is no chain blamed on the node."""
    pytest.importorskip("eth_account")
    from support.evm_node import EvmNode
    from support.publications import PUBLISHER, written

    argv, publications, published = _published(tmp_path)
    node = EvmNode(written(published, sent=3))  # one more than were given: withheld
    read = [*argv, "--publisher", PUBLISHER, "--publications-node", node.url]
    for more in ([], ["--mandate-issuer-keys", str(tmp_path / "none.jwks")], ["--check-on-chain", "eip155:1"]):
        with redirect_stderr(io.StringIO()):
            rc, out = _run([*read, *more])
        assert rc == 1 and "on chain:  BROKEN" in out, more
    publications.write_text("".join(json.dumps({**p, "medium": "eip155:" + "9" * 5000}) + "\n" for p in published))
    rc, out = _run(read)
    assert rc == 1 and "isn't an EVM chain" in out and "the node can't be read" not in out
    node.close()


def test_a_publications_node_that_can_t_be_reached_is_a_check_that_couldn_t_run(tmp_path):
    """Exit 2, not 1: nothing is known to be wrong with the publications. Catches an outage read as a broken record,
    and one that passes."""
    from support.publications import PUBLISHER
    from support.rpc_node import down_url

    argv, _, _ = _published(tmp_path)
    rc, out = _run([*argv, "--publisher", PUBLISHER, "--publications-node", down_url()])
    assert rc == 2 and "on chain:  not read" in out and "BROKEN" not in out


def test_verify_one_chain_per_key_refuses_a_second_chain_under_a_key(tmp_path):
    """Two whole chains under one key verify by default (an agent's instances); with --one-chain-per-key the second
    fails, so a chain left out can't hide behind another."""
    path, pub = _files(tmp_path)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    again = seal(
        {k: v for k, v in rows[0].items() if k != "idempotencyKey"} | {"receiptId": "rcpt_b", "idempotencyKey": "kb"},
        None,
        KEY,
    )
    path.write_text(path.read_text() + json.dumps(again) + "\n")
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub])
    assert rc == 0 and "in 2 chains" in out
    rc, out = _run(["verify", str(path), "--receipt-signer-key", pub, "--one-chain-per-key"])
    assert rc == 1 and "a second chain sealed by" in out
