"""Running the guide's rail examples as written, each from its own file, against local stand-ins. What changes in each
file: its URLs point at the stand-ins, each SDK's client through its own setting (Stripe's base_addresses, pympp's
rpc_url, Lithic's base_url); nothing in the example's process is patched. A test starts only the stand-ins its page
needs, so it runs on that rail's install alone, and the runner points an example only at the stand-ins it's given."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from support.guide_examples import NAMED, URL, example_keys
from support.paths import DOCS, TESTS, guide_text
from support.values import present

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

LITHIC_CLIENT = 'lithic.Lithic(api_key=os.environ["LITHIC_SANDBOX_KEY"], environment="sandbox")'
STAND_INS = '__import__("support.guide_stand_ins", fromlist=["_"])'  # in the example's own file
STDERR: dict[str, str] = {}  # what each example the runner ran wrote to stderr (its log), by name


def runner(
    folder: Path,
    *,
    x402_seller=None,
    mpp_seller=None,
    rails=None,
    tempo=None,
    lithic=None,
    more: dict | None = None,
    path: Iterable[Path] = (),
) -> Callable[[str], str]:
    """run(name): the guide's example of that name, copied to its own file in folder and run with python, its URLs
    pointed at the stand-ins given (each one's url): the x402 seller, the MPP seller, the RailsStub (the ACP merchant,
    the UCP business, Stripe's API, the signer, the credential provider), the Tempo node, Lithic's API. more: other
    swaps; path: folders on the example's PYTHONPATH. Returns what it printed; it must exit 0."""
    swaps = dict(more or {})
    if x402_seller is not None:
        swaps[URL] = repr(x402_seller.url)
    if mpp_seller is not None:
        swaps['"https://optimizer.example/route"'] = repr(mpp_seller.url)
    if rails is not None:
        swaps |= {
            '"https://shop.example/acp"': repr(rails.url + "/acp"),
            '"https://psp.example"': repr(rails.url + "/psp"),
            '"https://shop.example/ucp"': repr(rails.url + "/ucp"),
            '"https://tokenizer.example/ucp"': repr(rails.url + "/tokenizer/ucp"),
            '"https://shop.example/.well-known/ucp"': repr(rails.url + "/.well-known/ucp"),
            '"https://signer.example"': repr(rails.url + "/signer"),
            '"https://cp.example/token"': repr(rails.url + "/cp/token"),  # the user's credential provider
            'StripeClient(os.environ["STRIPE_TEST_KEY"])': (
                f'StripeClient(os.environ["STRIPE_TEST_KEY"], base_addresses={{"api": {rails.url!r}}})'
            ),
        }
    swaps['Client("https://shop.example/ucp/mcp")'] = f"Client({STAND_INS}.ucp_mcp_server())"  # in its own process
    if tempo is not None:
        swaps["tempo.charge("] = f"tempo.charge(rpc_url={tempo.url!r}, "  # pympp's own setting
    if lithic is not None:
        swaps[LITHIC_CLIENT] = f'lithic.Lithic(api_key=os.environ["LITHIC_SANDBOX_KEY"], base_url={lithic.url!r})'
    env = {
        **os.environ,
        **example_keys(),
        "TEMPO_PRIVATE_KEY": "0x" + "11" * 32,
        "STRIPE_TEST_KEY": "sk_test_stub",
        "STRIPE_CARDHOLDER": "ich_stub",
        "PSP_API_KEY": "psp_stub",
        "LITHIC_SANDBOX_KEY": "stub",
        "LITHIC_CARD": "0f6c1d2e-3a4b-4c5d-8e9f-a0b1c2d3e4f5",
        "PYTHONPATH": os.pathsep.join([*map(str, path), str(TESTS)]),
    }

    def run(name: str) -> str:
        code = dict(NAMED.findall(guide_text()))[name]
        for a, b in swaps.items():
            code = code.replace(a, b)
        file = folder / f"example_{name.replace('-', '_')}.py"
        file.write_text(code)
        r = subprocess.run(
            [sys.executable, file.name], cwd=folder, env=env, capture_output=True, text=True, timeout=120
        )
        assert r.returncode == 0, f"{name}:\n{r.stderr[-3000:]}"
        STDERR[name] = r.stderr
        return r.stdout

    return run


def saved(folder: Path, name: str = "receipts.jsonl") -> list[dict]:
    """The receipts the examples saved in folder, in order."""
    return [json.loads(line) for line in (folder / name).read_text().splitlines()]


def stripe_at(url: str) -> dict:
    """The checkout pages' Stripe steps pointed at the stand-in for Stripe's API, through their own setting (the step's
    base_url=, the config's stripe.base_url)."""
    return {
        'payment_method="pm_card_visa", merchant="profile_fare_shop"': (
            f'payment_method="pm_card_visa", merchant="profile_fare_shop", base_url={url!r}'
        ),
        '"secret_key": {"env": "STRIPE_TEST_KEY"},': (
            f'"secret_key": {{"env": "STRIPE_TEST_KEY"}}, "base_url": {url!r},'
        ),
    }


def json_after(page: str, heading: str) -> dict:
    """The first json block after a heading of a guide page."""
    text = (DOCS / page).read_text()
    after = text[text.index(heading) :]
    return json.loads(present(re.search(r"```json\n(.*?)```", after, re.S)).group(1))


def config_folder(folder: Path, rails, tempo) -> Path:
    """Every rail at once's config, as written: its provo.json, its Tempo RPC at the stand-in node (as the examples'
    URLs are), and the agent's Stripe account at the stand-in for Stripe's API (stripe.base_url: its tokens and
    Issuing), its keys in the files it names (and in TEMPO_PRIVATE_KEY and STRIPE_TEST_KEY, as the runner sets them)."""
    config = present(re.search(r"<!-- config:every-rail -->\n```json\n(.*?)```", guide_text(), re.S)).group(1)
    config = config.replace('"https://rpc.moderato.tempo.xyz"', repr(tempo.url).replace("'", '"'))
    config = config.replace(
        '"secret_key": {"env": "STRIPE_TEST_KEY"},',
        f'"secret_key": {{"env": "STRIPE_TEST_KEY"}}, "base_url": "{rails.url}",',
    )
    assert tempo.url in config and rails.url in config.split('"stripe"')[1]
    (folder / "provo.json").write_text(config)
    (folder / "keys").mkdir()
    (folder / "keys" / "agent.seed").write_text(bytes(range(32)).hex())
    (folder / "keys" / "evm.key").write_text(example_keys()["EVM_PRIVATE_KEY"])
    (folder / "keys" / "card.json").write_text(json.dumps({"type": "card"}))
    return folder


def unlocked_warning() -> str:
    """The warning the cards page shows for a card that isn't locked to a merchant, from after its card id: the id
    is the stand-in's."""
    text = guide_text()
    after = text[text.index("<!-- /example:rails-card-locks -->") :]
    shown_warning = present(re.search(r"Its start .*?\n\n```text\n(.*?)\n```", after, re.S)).group(1)
    return shown_warning.split("ic_…", 1)[1]
