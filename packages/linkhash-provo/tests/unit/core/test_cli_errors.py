"""provo verify and provo ledger turn away what they can't use with exit code 2 and one plain line on stderr: a file
that can't be read, a key that isn't one, options that don't go together, a --last that isn't a time. Never a
traceback."""

import base64
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from linkhash.provo import LocalSigner, seal
from linkhash.provo.cli import main

KEY = LocalSigner(bytes(range(32)))
ENGINE = LocalSigner(bytes(range(5, 37)))


@pytest.fixture
def files(tmp_path, monkeypatch):
    """In tmp_path: one receipt, the agent's key, a folder (read as a file, it can't be), an engine's JWKS whose one
    key is for another use, and a file nobody may read."""
    monkeypatch.chdir(tmp_path)
    receipt = seal({"schemaVersion": "x", "receiptId": "r1", "agent": {"keyFingerprint": KEY.fingerprint}}, None, KEY)
    Path("receipts.jsonl").write_text(json.dumps(receipt) + "\n")
    Path("agent.pub").write_bytes(
        KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    Path("not-a-key.pub").write_text("hello")
    Path("folder").mkdir()
    x = base64.urlsafe_b64encode(ENGINE.public_key().public_bytes_raw()).rstrip(b"=").decode()
    jwk = {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": ENGINE.fingerprint, "use": "instances"}
    Path("instances.json").write_text(json.dumps({"keys": [jwk]}))
    Path("garbled.json").write_text("{not json")
    Path("locked.json").write_text("{}")
    os.chmod("locked.json", 0)
    yield tmp_path
    os.chmod("locked.json", 0o600)


VERIFY = ["verify", "receipts.jsonl", "--receipt-signer-key", "agent.pub"]


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["verify", "missing.jsonl", "--receipt-signer-key", "agent.pub"], "can't read missing.jsonl: "),
        (["verify", "folder", "--receipt-signer-key", "agent.pub"], "can't read folder: "),
        (["verify", "receipts.jsonl", "--receipt-signer-key", "missing.pub"], "can't read the public key missing.pub"),
        (["verify", "receipts.jsonl", "--receipt-signer-key", "folder"], "can't read the public key folder"),
        (["verify", "receipts.jsonl", "--receipt-signer-key", "not-a-key.pub"], "not-a-key.pub isn't a PEM public key"),
        ([*VERIFY, "--policy-service-key", "missing.pub"], "can't read the policy service's key (missing.pub)"),
        ([*VERIFY, "--policy-service-key", "garbled.json"], "--policy-service-key garbled.json: not an engine's"),
        (
            [*VERIFY, "--policy-service-key", "instances.json"],
            '--policy-service-key instances.json: no decision key in it (keys of use "decisions")',
        ),
        ([*VERIFY, "--vault-key", "missing.json"], "--vault-key missing.json isn't a vault's identity key"),
        pytest.param(
            [*VERIFY, "--vault-key", "locked.json"],
            "can't read the vault's key history (locked.json)",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mode 0: chmod sets read-only"),
        ),
        ([*VERIFY, "--vault-key", "garbled.json"], "--vault-key garbled.json: not a vault's key history"),
        ([*VERIFY, "--anchors", "receipts.jsonl", "--each"], "--anchors cover chains: they aren't checked with --each"),
        ([*VERIFY, "--anchors", "missing.jsonl"], "can't read missing.jsonl: "),
        (
            [*VERIFY, "--publications-node", "http://127.0.0.1:9"],
            "--publications-node is where --publisher's publications are read: give --publisher too",
        ),
        (["ledger", "missing.jsonl"], "can't read missing.jsonl: "),
        (["ledger", "receipts.jsonl", "--last", "7w"], "--last takes a number and d, h or m (e.g. 7d), not '7w'"),
        (["ledger", "receipts.jsonl", "--last", "d"], "--last takes a number and d, h or m (e.g. 7d), not 'd'"),
        (["ledger", "receipts.jsonl", "--last=-7d"], "--last takes a number and d, h or m (e.g. 7d), not '-7d'"),
        (["ledger", "receipts.jsonl", "--last", "99999999999d"], "--last '99999999999d' reaches before the year 1"),
        (["ledger", "receipts.jsonl", "--last", "999999999d"], "--last '999999999d' reaches before the year 1"),
    ],
)
def test_what_can_t_be_used_is_exit_2_with_one_plain_line(files, argv, said):
    """Catches an option's error escaping as a traceback (an OSError, an OverflowError), or reported as a
    verification failure (exit 1) when nothing was checked."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    assert (code, err.getvalue().count("\n")) == (2, 1), err.getvalue()
    assert err.getvalue().startswith(said), err.getvalue()
