"""The developer guide's examples, across its pages: finding them, and running one as a reader would."""

import os
import re
import subprocess
import sys
from pathlib import Path

from support.paths import guide_text
from support.values import present

NAMED = re.compile(r"<!-- example:([\w-]+) -->\n```python\n(.*?)```\n<!-- /example:\1 -->", re.S)


URL = '"https://api.example.com/data"'


def examples(path: Path | None = None) -> dict:
    """The named examples of a file (the README), or of the guide's pages, by name."""
    found = NAMED.findall(path.read_text() if path else guide_text())
    names = [n for n, _ in found]
    assert len(names) == len(set(names)), f"{path.name if path else 'the guide'}: an example name appears twice"
    return dict(found)


def example(path: Path | None = None) -> str:
    return examples(path)["x402"]


def shown(name) -> str:
    """The output the guide shows right after an example: the first "It prints:" block after it."""
    text = guide_text()
    after = text[text.index(f"<!-- /example:{name} -->") :]
    return present(re.search(r"It prints:\n\n```text\n(.*?)```", after, re.S)).group(1)


def example_keys() -> dict:
    """Fresh test keys, in the environment variables the examples read: each wallet's key only where its library is
    installed (an EVM key with eth_account, a Solana one with solders, a TON mnemonic with pytoniq), since only the
    examples that pay on that chain read it, and they need its library anyway."""
    import importlib.util

    keys = {"TONCENTER_API_KEY": "test", "PROVO_AGENT_SEED": bytes(range(32)).hex(), "TOKEN_ADDRESS": "0x" + "ab" * 20}
    if importlib.util.find_spec("eth_account"):
        from eth_account import Account

        keys["EVM_PRIVATE_KEY"] = Account.create().key.hex()
    if importlib.util.find_spec("solders"):
        from solders.keypair import Keypair

        keys["SOLANA_PRIVATE_KEY"] = str(Keypair())
    if importlib.util.find_spec("pytoniq_core"):
        from pytoniq_core.crypto.keys import mnemonic_new

        keys["TON_MNEMONIC"] = " ".join(mnemonic_new())
    return keys


def run_example(name, folder, seller, env, fails=False, swaps: dict | None = None) -> str:
    """Copy the example into its own file and run it with python, as a reader would.
    The one change: its URL points at the local stub seller (and swaps' other addresses at their stand-ins)."""
    code = examples()[name]
    if URL in code:
        code = code.replace(URL, repr(seller.url))
    for old, new in (swaps or {}).items():
        code = code.replace(old, new)
    path = folder / f"example_{name}.py"  # not x402.py or httpx.py: those would shadow the SDK
    path.write_text(code)
    r = subprocess.run(
        [sys.executable, path.name], cwd=folder, env={**os.environ, **env}, capture_output=True, text=True, timeout=120
    )
    if fails:
        assert r.returncode != 0, f"{name}.py was expected to fail"
        return r.stderr
    assert r.returncode == 0, f"example_{name}.py failed:\n{r.stderr[-3000:]}"
    return r.stdout


def config(name: str) -> str:
    """A config the guide shows, marked <!-- config:NAME -->, as its text."""
    return present(re.search(rf"<!-- config:{re.escape(name)} -->\n```json\n(.*?)```", guide_text(), re.S)).group(1)
