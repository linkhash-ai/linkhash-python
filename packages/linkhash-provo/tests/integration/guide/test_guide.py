"""The guide's examples are tested: every python block is a named example, the README's copies are the
guide's, and each runs as written, offline: these against the stub seller, the rails- and ap2- ones (and the
basics- ones) in each page's own test file, against its stand-ins."""

import json
import re
import subprocess
import sys

from support.guide_examples import config, example_keys, examples, run_example, shown
from support.paths import DOCS, README, REPO, SCRIPTS, SPECS, guide_text
from support.sdks import needs
from support.values import present


def test_every_python_example_in_the_guide_is_named():
    blocks = re.findall(r"```python\n(.*?)```", guide_text(), re.S)
    assert len(blocks) == len(examples()), "every python block in the guide is a named, tested example"
    assert set(examples(README)) <= set(examples()), "the README's examples come from the guide"
    for name, code in examples(README).items():
        assert code == examples()[name], f"the README's {name} example differs from the guide's"


def test_the_readme_s_config_is_the_guide_s():
    """The README's provo.json is Getting started's (x402 alone), which Getting started's examples run with."""
    marked = r"<!-- config:provo.json -->\n```json\n(.*?)```"
    assert re.findall(marked, README.read_text(), re.S) == re.findall(marked, guide_text(), re.S)
    assert len(re.findall(marked, guide_text(), re.S)) == 1


def test_every_example_runs_as_a_file(seller, tmp_path):
    """In the guide's order, in one empty folder, each from its own file: the quick
    starts, the chain pattern (paid, then a lost reply), resolve, the public key and
    verify; the network setups run up to the point where they'd pay."""
    from support.evm_node import EvmNode

    from linkhash.provo import LocalSigner

    env = example_keys()
    seen = set()

    def run(name, fails=False):
        seen.add(name)
        return run_example(name, tmp_path, seller, env, fails)

    (tmp_path / "x402.json").write_text(config("x402.json"))  # x402's page: its config, then pay() with it
    assert run("x402-pay") == shown("x402-pay")
    for name in ("x402", "httpx"):
        r = json.loads(run(name))  # each prints its receipt as JSON
        assert r["outcome"]["status"] == "settled" and r["prevReceiptHash"] == "genesis"
    assert run("quote") == "offered {'amount': '0.01', 'currency': 'USDC'} allow\n"  # nothing paid
    run("chain")  # settles, saves receipts.jsonl
    seller.mode = "lost"
    run("chain")  # a lost reply: saved, linked to the first
    seller.mode, seller.price = "ok", "2000000"  # over the SDK's $1 cap: the SDK raises
    assert "spend_controls" in run("chain", fails=True)  # the error reaches you ...
    seller.price = "10000"
    saved = [json.loads(x) for x in (tmp_path / "receipts.jsonl").read_text().splitlines()]
    assert [r["outcome"]["status"] for r in saved] == [
        "settled",
        "settlement_unknown",
        "policy_blocked",
    ]  # ... and it's saved
    assert (
        saved[1]["prevReceiptHash"] == saved[0]["receiptHash"]
        and saved[2]["prevReceiptHash"] == saved[1]["receiptHash"]
    )
    paid = seller.paid
    node = EvmNode()  # Base Sepolia's node, as resolve asks it: the lost payment's authorization was used
    try:
        out = run_example("resolve", tmp_path, seller, env, swaps={'"https://sepolia.base.org"': repr(node.url)})
    finally:
        node.close()
    seen.add("resolve")
    assert out == shown("resolve")  # the lost reply, closed from the chain: settled, pointing at it
    assert seller.paid == paid  # resolving never pays again
    run("pubkey")
    assert run("verify") == shown("verify")  # 4 receipts in 1 chain, the lost one resolved
    assert run("anchors") == shown("anchors")  # Your chain: one anchor over the four, none left uncovered
    assert run("anchors") == shown("anchors")  # again, with nothing new: no second anchor, the same answer
    assert (tmp_path / "agent.pub").read_bytes().startswith(b"-----BEGIN PUBLIC KEY")
    assert LocalSigner(bytes(range(32))).fingerprint == saved[0]["agent"]["keyFingerprint"]
    assert run("at-once").split() == ["True", "1", "3"]  # three payments at once, linked when saved: one chain
    assert run("policy") == shown("policy")  # two paid within the budget, the third refused before signing
    assert run("policy-list") == shown("policy-list")  # Your own limits: two policies, a list given at attach
    assert run("policy-counts") == shown("policy-counts")  # Your own limits: made again, each counts its own
    assert run("policy-engine") == shown("policy-engine")  # Your own limits: an engine allows, asks, shadows, fails
    for name in ("permit2", "solana", "ton", "token"):
        run(name)
    assert run("names") == "['x402', 'mpp', 'ucp', 'acp', 'card']\n"  # Provo's fixed names: each its own string
    # the rails- and ap2- examples run in their pages' own files; the quickstart, x402-batch, chain-resolve and Getting
    # started's (basics-setup, basics-http, basics-quote, basics-limits) below; basics-trip, basics-found,
    # basics-channels, basics-options and remote-signer in their pages' own files, with the stand-ins; the policy
    # engine's (policy-url, policy-url-ask) in test_guide_policy_engine.py, against a stand-in engine
    skipped = (
        "quickstart",
        "x402-batch",
        "chain-resolve",
        "basics-setup",
        "basics-http",
        "basics-trip",
        "basics-found",
        "basics-channels",
        "basics-limits",
        "basics-quote",
        "basics-options",
        "remote-signer",
        "policy-url",
        "policy-url-ask",
    )
    mine = {n for n in examples() if not n.startswith(("rails-", "ap2-")) and n not in skipped}
    assert seen == mine, f"not run: {mine - seen}"
    assert seller.paid == 14  # x402-pay, x402, httpx, chain twice, three at once, two under the policy, two nested,
    # two engines


@needs("x402")
def test_the_batch_settlement_example_runs(tmp_path):
    """x402's batch-settlement channel, against a seller speaking the scheme and a stand-in node, on which the
    refund's claim and what came back are what resolve_channel reads. Twice: a new channel's run, on one chain."""
    from support.x402_batch import BatchNode, BatchSeller

    node = BatchNode()
    seller = BatchSeller(node)  # 0.01 USDC a request
    swaps = {'"https://routes.example/optimize"': repr(seller.url), '"https://sepolia.base.org"': repr(node.url)}
    try:
        for _ in range(2):
            out = run_example("x402-batch", tmp_path, None, example_keys(), swaps=swaps)
            assert out == "escrowed pending pending pending settled released\n"
        saved = [json.loads(x) for x in (tmp_path / "receipts.jsonl").read_text().splitlines()]
        assert len(saved) == 12 and saved[6]["prevReceiptHash"] == saved[5]["receiptHash"]  # one chain
    finally:
        seller.close()
        node.close()


@needs("x402")
def test_the_quickstart_runs_as_the_guide_says(tmp_path):
    """The guide's Quickstart block is examples/quickstart/first_receipt.py, word for word. Run twice
    in a copy of that folder, it makes a chain of two receipts that provo verify passes."""
    from linkhash.provo.cli import main

    folder = REPO / "examples" / "quickstart"
    assert examples()["quickstart"] == (folder / "first_receipt.py").read_text()
    for name in ("first_receipt.py", "seller.py", "provo.json"):
        (tmp_path / name).write_text((folder / name).read_text())
    for _ in range(2):
        r = subprocess.run(
            [sys.executable, "first_receipt.py"], cwd=tmp_path, capture_output=True, text=True, timeout=120
        )
        assert r.returncode == 0, r.stderr[-3000:]
        assert r.stdout.split("\n")[1].startswith("settled sha256:")
    saved = [json.loads(x) for x in (tmp_path / "receipts.jsonl").read_text().splitlines()]
    assert saved[1]["prevReceiptHash"] == saved[0]["receiptHash"]
    for key in ("agent.seed", "payer.key"):  # the keys it made aren't readable by others
        assert (tmp_path / key).stat().st_mode & 0o077 == 0
    assert main(["verify", str(tmp_path / "receipts.jsonl"), "--receipt-signer-key", str(tmp_path / "agent.pub")]) == 0


def _x402_config_folder(folder) -> None:
    """Getting started's provo.json, as written (x402 alone), with its keys in the files it names, owner-only."""
    config = re.search(r"<!-- config:provo.json -->\n```json\n(.*?)```", guide_text(), re.S)
    assert config is not None
    (folder / "provo.json").write_text(config.group(1))
    assert set(json.loads(config.group(1))) == {"agent", "x402"}, "Getting started's config sets up x402 alone"
    (folder / "keys").mkdir()
    for name, key in (("agent.seed", bytes(range(32)).hex()), ("evm.key", example_keys()["EVM_PRIVATE_KEY"])):
        (folder / "keys" / name).write_text(key)
        (folder / "keys" / name).chmod(0o600)


@needs("x402")
def test_getting_started_s_examples_run_on_its_config(seller, tmp_path):
    """Getting started's programs, each from its own file, with its x402-only config, against the x402 stub seller:
    setup and two linked payments, a request with its own headers (the seller refuses one without them), a quote then
    pay(q), and a policy that refuses the second payment. Each prints what the page shows."""
    _x402_config_folder(tmp_path)
    assert run_example("basics-setup", tmp_path, seller, {}) == shown("basics-setup")
    seller.needs = {"X-Report": "weekly"}  # a header pay() must pass on, through provo.http()
    assert run_example("basics-http", tmp_path, seller, {}) == shown("basics-http")
    seller.needs = {}
    assert run_example("basics-quote", tmp_path, seller, {}) == shown("basics-quote")
    assert run_example("basics-limits", tmp_path, seller, {}) == shown("basics-limits")
    assert seller.paid == 5  # two, one with its headers, one quoted, one under the policy (the second refused)


def _normalized(text: str) -> str:
    """The verify command's report, with what differs between runs (receipt ids, dates) made the same."""
    return re.sub(r"\(\d{4}-\d\d-\d\d\)", "(DATE)", re.sub(r"rcpt_[0-9a-f]{32}", "rcpt_ID", text))


@needs("x402")
def test_the_quickstart_s_verify_output_is_what_the_guide_shows(tmp_path):
    """The Quickstart's two outputs of provo verify: OK after two runs, and BROKEN at line 1, exit 1, once an amount in
    the first receipt is changed. Receipt ids and dates differ between runs; the rest is word for word."""
    folder = REPO / "examples" / "quickstart"
    for name in ("first_receipt.py", "seller.py", "provo.json"):
        (tmp_path / name).write_text((folder / name).read_text())
    for _ in range(2):
        r = subprocess.run([sys.executable, "first_receipt.py"], cwd=tmp_path, capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr[-3000:]
    verify = [
        sys.executable,
        "-m",
        "linkhash.provo.cli",
        "verify",
        "receipts.jsonl",
        "--receipt-signer-key",
        "agent.pub",
    ]

    def shown_output(name):
        text = guide_text()
        return present(re.search(rf"<!-- output:{name} -->\n```text\n(.*?)```", text, re.S)).group(1)

    ok = subprocess.run(verify, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0 and _normalized(ok.stdout) == _normalized(shown_output("quickstart-verify"))
    lines = (tmp_path / "receipts.jsonl").read_text().splitlines()
    first = json.loads(lines[0])
    first["amountSettled"]["amount"] = "0.02"
    (tmp_path / "receipts.jsonl").write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n")
    broken = subprocess.run(verify, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert broken.returncode == 1 and _normalized(broken.stdout) == _normalized(shown_output("quickstart-broken"))


@needs("x402")
def test_the_repository_readme_s_snippet_runs_in_the_quickstart(tmp_path):
    """The repository's README: its Python snippet, run in a copy of the quickstart after its first run, prints what
    the README says; its provo verify output is what the command prints once an amount in the first receipt is
    changed (receipt ids differ between runs)."""
    text = (REPO / "README.md").read_text()
    (snippet,) = re.findall(r"```python\n(.*?)```", text, re.S)
    said = present(re.search(r"It prints `(.*?)`", text)).group(1)
    shown = present(re.search(r"```text\n\$ (provo verify .*?)\n(.*?)```", text, re.S))
    folder = REPO / "examples" / "quickstart"
    for name in ("first_receipt.py", "seller.py", "provo.json"):
        (tmp_path / name).write_text((folder / name).read_text())
    first = subprocess.run([sys.executable, "first_receipt.py"], cwd=tmp_path, capture_output=True, timeout=120)
    assert first.returncode == 0, first.stderr[-3000:]
    (tmp_path / "snippet.py").write_text(snippet)
    r = subprocess.run([sys.executable, "snippet.py"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout == said + "\n", r.stderr[-3000:]
    receipt = json.loads((tmp_path / "receipts.jsonl").read_text().splitlines()[0])
    receipt["amountSettled"]["amount"] = "0.02"
    (tmp_path / "receipts.jsonl").write_text(json.dumps(receipt) + "\n")
    command = shown.group(1).split()[2:]  # past "provo verify"
    broken = subprocess.run(
        [sys.executable, "-m", "linkhash.provo.cli", "verify", *command],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert broken.returncode == 1 and _normalized(broken.stdout) == _normalized(shown.group(2))


WATCH_THE_SEED = """
import os, runpy, sys
changed = []
sys.addaudithook(lambda e, a: changed.append(a) if e == "os.chmod" and "agent.seed" in str(a[0]) else None)
os.umask(0)  # what a bare write would leave: readable and writable by anyone
runpy.run_path("first_receipt.py", run_name="__main__")
print("chmod:", len(changed), "mode:", oct(os.stat("agent.seed").st_mode & 0o777))
"""


@needs("x402")
def test_the_quickstart_creates_its_seed_owner_only_from_the_start(tmp_path):
    """Never readable by others even for a moment: created 0600, not written and then chmod'ed (a run
    killed in between would leave it readable for good)."""
    folder = REPO / "examples" / "quickstart"
    for name in ("first_receipt.py", "seller.py", "provo.json"):
        (tmp_path / name).write_text((folder / name).read_text())
    r = subprocess.run(
        [sys.executable, "-c", WATCH_THE_SEED], cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert r.returncode == 0, r.stderr[-3000:]
    assert "chmod: 0 mode: 0o600" in r.stdout, r.stdout


def _shape(o):
    """A receipt's field names, nested (values ignored, except which objects are null)."""
    if isinstance(o, dict):
        return {k: _shape(v) for k, v in o.items()}
    return None


def test_the_guide_s_sample_receipt_has_the_library_s_fields(seller):
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo import NO_POLICY, LocalSigner
    from linkhash.provo.rails.x402 import attach, payment

    found = re.findall(r"<!-- receipt:sample -->\n```json\n(.*?)```\n<!-- /receipt:sample -->", guide_text(), re.S)
    assert len(found) == 1, "the guide has one sample receipt"
    sample = json.loads(found[0])
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    session = attach(LocalSigner(bytes(range(32))), client, policy=NO_POLICY)
    with payment(agent_name="briefing-agent", idempotency_key="brief-2026-11-02", prev_hash=None) as p:
        session.get(seller.url)
    assert p.receipt is not None
    real = p.receipt.to_dict()
    assert _shape(sample) == _shape(real)  # the same fields, all the way down
    assert sample["agent"]["keyFingerprint"] == real["agent"]["keyFingerprint"]  # made with the guide's test key
    # and it checks as printed: a reader who copies it can verify it with that key
    from linkhash.provo import verify

    checked = verify([sample], [LocalSigner(bytes(range(32))).public_key()])
    assert checked.ok and checked.count == 1, checked.error


def test_the_token_table_matches_the_sdk(seller):
    r = subprocess.run(
        [sys.executable, str(SCRIPTS / "x402_token_table.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr


@needs("x402")
def test_closing_open_receipts_runs_as_your_chain_says(seller, tmp_path):
    """Your chain's chain-resolve: the full pattern leaves a lost reply open; rails.resolve, from x402's config, asks
    Base Sepolia's node (a stand-in) and closes it, and run again finds nothing left open (a receipt resolved twice
    is what verify refuses)."""
    from support.evm_node import EvmNode

    from linkhash.provo import verify
    from linkhash.provo.rails.x402 import X402Checks

    env = example_keys()
    seller.mode = "lost"
    run_example("chain", tmp_path, seller, env)  # one payment, its reply lost: settlement_unknown
    node = EvmNode()  # the authorization was used, in its transaction
    try:
        (tmp_path / "provo.json").write_text(
            config("x402.json").replace('"https://sepolia.base.org"', json.dumps(node.url))
        )
        assert run_example("chain-resolve", tmp_path, seller, env) == shown("chain-resolve")
        assert run_example("chain-resolve", tmp_path, seller, env) == "0 open, closed as []\n"
    finally:
        node.close()
    saved = [json.loads(x) for x in (tmp_path / "receipts.jsonl").read_text().splitlines()]
    assert [r["outcome"]["status"] for r in saved] == ["settlement_unknown", "settled"]
    assert saved[1]["railDetail"]["resolvesReceiptId"] == saved[0]["receiptId"] and seller.paid == 1
    from linkhash.provo import LocalSigner

    assert verify(saved, [LocalSigner(bytes(range(32))).public_key()], checks=[X402Checks()]).ok


@needs("x402")
def test_x402_s_raildetail_excerpt_has_the_library_s_fields(seller):
    """x402's page shows a settled payment's railDetail: the same fields as one the library writes (a field added
    or renamed in the code breaks this, not the page)."""
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo import NO_POLICY, LocalSigner
    from linkhash.provo.rails.x402 import attach, payment

    found = re.findall(r"<!-- raildetail:x402 -->\n```json\n(.*?)```", guide_text(), re.S)
    assert len(found) == 1, "x402's page has one railDetail excerpt"
    shown_detail = json.loads("{" + found[0] + "}")["railDetail"]
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    session = attach(LocalSigner(bytes(range(32))), client, policy=NO_POLICY)
    with payment(agent_name="briefing-agent", idempotency_key="brief-2026-11-02", prev_hash=None) as p:
        session.get(seller.url)
    assert p.receipt is not None
    real = p.receipt.to_dict()["railDetail"]
    assert list(shown_detail) == list(real)  # the same fields, in the same order
    terms = ("rail", "network", "scheme", "asset", "payTo", "amountAtomic", "transferMethod", "logged")
    assert {k: shown_detail[k] for k in terms} == {k: real[k] for k in terms}  # the stub seller's terms, as shown


def _cli_text(text: str) -> str:
    """provo verify's and provo ledger's output with what changes each run made alike: ids, times, a key's
    fingerprint past its first four digits, and the stub seller's host (the page's api.example.com)."""
    text = re.sub(r"rcpt_[0-9a-f]+…?", "rcpt_…", text.replace("127.0.0.1", "api.example.com"))
    text = re.sub(r"\d{4}-\d{2}-\d{2}(T[\d:.]+Z)?", "DATE", text)
    return re.sub(r"(ed25519:[0-9a-f]{4})[0-9a-f]*…?", r"\1…", text)


@needs("x402")
def test_checking_many_instances_prints_what_your_chain_shows(seller, tmp_path, capsys, monkeypatch):
    """Your chain's "Many instances, and a rotated key": instance A pays twice with the old key and once with the
    new one, instance B once with the new one; provo verify with both keys passes (four receipts, two chains),
    with the new one alone it's BROKEN at the first, and provo ledger lists the four. Each as the page shows it."""
    from cryptography.hazmat.primitives import serialization
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo import NO_POLICY, LocalSigner
    from linkhash.provo.cli import main
    from linkhash.provo.rails.x402 import attach, payment

    old, new = LocalSigner(bytes(range(32))), LocalSigner(bytes(range(1, 33)))  # the old one: the guide's test key
    for signer, name in ((old, "old"), (new, "new")):
        pem = signer.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        (tmp_path / f"agent-{name}.pub").write_bytes(pem)
    lines = []
    for instance, signers in (("a", (old, old, new)), ("b", (new,))):
        last = None
        for i, signer in enumerate(signers):
            client = x402ClientSync()
            register_exact_evm_client(client, EthAccountSigner(Account.create()))
            with payment(agent_name="briefing-agent", idempotency_key=f"brief-{instance}-{i}", prev_hash=last) as p:
                attach(signer, client, policy=NO_POLICY).get(seller.url)
            assert p.receipt is not None
            lines.append(json.dumps(p.receipt.to_dict()))
            last = p.receipt.receipt_hash
    (tmp_path / "all.jsonl").write_text("\n".join(lines) + "\n")
    page = (DOCS / "your-chain.md").read_text()
    after = page[page.index("### Many instances, and a rotated key") :]
    verified, ledger = re.findall(r"```text\n(.*?)```", after, re.S)[:2]
    keys = ["--receipt-signer-key", "agent-old.pub,agent-new.pub"]  # one agent's keys, oldest first
    monkeypatch.chdir(tmp_path)  # the output names the file as it was given
    assert main(["verify", "all.jsonl", *keys]) == 0
    assert _cli_text(capsys.readouterr().out) == _cli_text(verified)
    assert main(["verify", "all.jsonl", "--receipt-signer-key", "agent-new.pub"]) == 1
    broken = present(re.search(r"exits 1: `(result: .*?)`", after)).group(1)
    assert _cli_text(broken) in _cli_text(capsys.readouterr().out)
    assert main(["ledger", "all.jsonl", "--last", "7d"]) == 0
    assert _cli_text(capsys.readouterr().out) == _cli_text(ledger)


def test_x402_s_config_follows_the_schema():
    """The config x402's page shows (x402 alone) is one the schema allows."""
    import pytest

    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((SPECS / "provo-config.schema.json").read_text())
    errors = [e.message for e in jsonschema.Draft202012Validator(schema).iter_errors(json.loads(config("x402.json")))]
    assert errors == []


def test_the_capabilities_table_is_what_the_rails_page_shows(tmp_path):
    """The rails page's capabilities() table, on any install: it reads the adapters' own tables, no rail's SDK.
    Catches the table changing without the page, or capabilities() needing an SDK."""
    assert run_example("rails-capabilities", tmp_path, None, {}) == shown("rails-capabilities")


def test_the_published_example_checks_as_the_guide_says():
    """examples/published/ is what a publishing service gives one chain, made up: its receipts, anchors and
    publications check against each other here, with no chain. Catches the example going stale against the
    verifier, and the guide's figures for it."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from linkhash.core.publications import payload

    from linkhash.provo import verify

    folder = REPO / "examples" / "published"
    receipts, anchors, records = (
        [json.loads(line) for line in (folder / name).read_text().splitlines()]
        for name in ("receipts.jsonl", "anchors.jsonl", "publications.jsonl")
    )
    key = load_pem_public_key((folder / "agent.pub").read_bytes())
    assert isinstance(key, Ed25519PublicKey)
    found = verify(receipts, [key], anchors=anchors, one_chain_per_key=True, publications=records)
    assert found.ok, found.error
    assert (found.count, found.anchors, found.anchored, found.publications, found.published, found.unpublished) == (
        6,
        3,
        6,
        2,
        6,
        0,
    )
    hidden = verify(receipts, [key], anchors=anchors, publications=records[:1])  # the newest record left out
    assert hidden.ok and (hidden.published, hidden.unpublished) == (
        2,
        4,
    )  # offline it passes: the chain is what gives it away
    first, second = records
    assert (first["from"], first["medium"], second["nonce"]) == (
        "0x" + "3" * 40,
        "eip155:84532",
        1,
    )
    # what the guide says is on the chain: the tag, the top hash, and the top hash before
    assert payload(first["top"]).hex() == "4c485031" + first["top"][7:] + "00" * 32
    assert payload(second["top"], first["top"]).hex() == "4c485031" + second["top"][7:] + first["top"][7:]
    text = guide_text()
    assert (
        "0x" + payload(first["top"]).hex() in text and "0x" + payload(second["top"], first["top"]).hex() in text
    )  # as decoded there
    shortened = [f"{r['top'][:11]}…{r['top'][-4:]}" for r in records]  # the table's "sha256:abcd…wxyz"
    for said in (first["transaction"], second["transaction"], first["from"], *shortened):
        assert said in text, said
