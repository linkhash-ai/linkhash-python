"""The AP2 mandates page (docs/mandates.md), and Your own limits' table of a policy over a mandate, run as written on
UCP's install with AP2's SDK (httpx, ucp-sdk and ap2): each example from its own file, against a stand-in UCP business
that signs its checkouts under UCP's AP2 extension and the user's credential provider (support.guide_rails)."""

import re

import pytest

pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
pytest.importorskip("ap2", reason="install with: uv run --group rails --group ap2 ...")

from jwcrypto.jwk import JWK
from support.guide_examples import shown
from support.guide_rails import runner, saved
from support.guide_stand_ins import RailsStub
from support.paths import DOCS


@pytest.fixture
def business():
    """The UCP business (signing its checkouts for an AP2 platform) and the user's credential provider."""
    rails = RailsStub(parts=("ucp", "cp"))
    yield rails
    rails.close()


def test_everywhere_else_the_policy_decides_runs(business, tmp_path):
    """AP2, everywhere else: a UCP checkout the business doesn't sign, with the bank's mandate and a policy, is the
    policy's alone (its receipt carries no mandate); with the mandate alone, it's refused before its card is
    tokenized or its checkout completed, since a mandate never decides alone."""
    run = runner(tmp_path, rails=business)
    run("ap2-issue")  # the bank's mandates (AP2, the bank's side)
    assert run("ap2-elsewhere") == shown("ap2-elsewhere")
    assert business.business.completes == 1  # the second checkout was refused before its complete


def test_a_ucp_checkout_with_both_mandates_runs(business, tmp_path):
    """AP2, a UCP checkout in its order: the user's credential provider checks the payment mandate before it issues the
    token that carries it, and the business and its payment processor check both mandates at complete."""
    run = runner(tmp_path, rails=business)
    run("ap2-issue")  # the bank's mandates (AP2, the bank's side)
    bank = JWK.from_json((tmp_path / "bank.pub.jwk").read_text())  # both trust the bank that issued them
    business.credential_provider.bank = business.business.bank = bank
    assert run("ap2-ucp") == shown("ap2-ucp")
    assert business.business.completes == 1 and len(business.credential_provider.checked) == 1
    assert not business.business.refused
    assert run("ap2-check") == shown("ap2-check")  # AP2: that receipt, checked against its mandate


UMBRELLA_ROW = re.compile(  # a row of the table: the policy's cap, the mandate's per payment, then each column's cell
    r"^\| `max_per_tx=\{\"USD\": \"(\d+)\"\}` \| up to \$(\d+) per payment \| ([^|]+) \| ([^|]+) \|$", re.M
)
OUTCOMES = {  # each cell of the table: the receipt's status, and its verdict's (policyId, kind) decisions
    "paid": ("settled", [("trip", "allow"), (None, "allow")]),
    "refused by the policy": ("policy_blocked", [("trip", "deny")]),  # the mandate isn't asked
    "refused by the mandate": ("policy_blocked", [("trip", "allow"), (None, "deny")]),
}


def test_the_umbrella_table_is_what_happens(business, tmp_path):
    """Your own limits' table (Your policy, and the user's mandate): each row's policy and mandate, on a UCP checkout
    under UCP's AP2 extension at each column's total, through the guide's own AP2 examples with that row's limits.
    A cell that says "paid" settles; one the policy refuses never reaches the mandate; one the mandate refuses has
    the policy's allow first."""
    text = (DOCS / "limits.md").read_text()
    columns = [int(c) for c in re.findall(r"\| A \$(\d+) payment", text)]
    rows = UMBRELLA_ROW.findall(text)
    assert columns == [5, 20] and len(rows) == 2, "the table's shape changed: update this test with it"
    for n, (cap, per_payment, *cells) in enumerate(rows):
        for dollars, cell in zip(columns, cells, strict=True):
            folder = tmp_path / f"row{n}-{dollars}"
            folder.mkdir()
            run = runner(
                folder,
                rails=business,
                more={
                    'AmountRange(currency="USD", max=5)': f'AmountRange(currency="USD", max={int(per_payment) * 100})',
                    'Budget(currency="USD", max=0.02)': 'Budget(currency="USD", max=1000)',
                    'max_per_tx={"USD": "1"}': f'max_per_tx={{"USD": "{cap}"}}',
                },
            )
            run("ap2-issue")
            business.credential_provider.bank = business.business.bank = JWK.from_json(
                (folder / "bank.pub.jwk").read_text()
            )
            business.business.total = dollars * 100
            run("ap2-ucp")
            (r,) = saved(folder, "ucp-receipts.jsonl")
            decisions = [(d["policyId"], d["kind"]) for d in r["verdict"]["decisions"]]
            assert (r["outcome"]["status"], decisions) == OUTCOMES[cell.strip()], (cap, per_payment, dollars, cell)
