"""pov-conformance (POV §12): each rail adapter's mapping (its pov_outcome) passes POV's reference vectors
(specs/pov-vectors/), and the runner catches an adapter that doesn't: a wrong outcome, one POV doesn't allow, a
mapping that raises."""

import json
import sys

import pytest
from support.paths import SPECS
from support.sdks import needs

from linkhash.provo import cli
from linkhash.provo.conformance import check, load_mapping, load_vectors

VECTORS = SPECS / "pov-vectors"
RAILS = [
    pytest.param("x402", marks=needs("x402"), id="x402"),
    pytest.param("mpp", marks=needs("mpp"), id="mpp"),
    pytest.param("cards", marks=needs("stripe"), id="cards"),
    pytest.param("ucp", marks=needs("ucp_sdk"), id="ucp"),
    pytest.param("acp", marks=needs("httpx"), id="acp"),
]


@pytest.mark.parametrize("rail", RAILS)
def test_each_rail_s_adapter_passes_its_vectors(rail):
    """Catches a mapping drifting from POV §10's rows, or an adapter's outcome POV doesn't allow."""
    vectors = load_vectors(VECTORS / f"{rail}.json")
    results = check(load_mapping(vectors["mapping"]), vectors)
    assert results and all(r.ok for r in results), [(r.name, r.problem) for r in results if not r.ok]


def test_every_rail_s_vectors_are_checked():
    assert sorted(p.stem for p in VECTORS.glob("*.json")) == sorted(str(p.id) for p in RAILS)


def settled_always(event):
    """A third-party adapter that answers settled to everything."""
    return {"status": "settled", "stage": "settle", "finalityClass": "irreversible", "railReference": "x"} | {
        "amountSettled": {"amount": "1", "currency": "USD"}
    }


def retry_by_the_wrong_table(event):
    """An adapter whose failed outcome says retry where POV §7 says escalate."""
    error = {"code": "insufficient_funds", "retryable": True, "retryAction": "retry_same_key"}
    return {"status": "failed", "stage": "authorize", "finalityClass": "none", "error": error}


def raises(event):
    raise KeyError("settle")


VECTOR = {
    "rail": "test",
    "vectors": [
        {
            "name": "a short balance",
            "event": {},
            "expected": {"status": "failed", "error": {"code": "insufficient_funds"}},
        }
    ],
}


@pytest.mark.parametrize(
    "mapping, why",
    [
        (settled_always, "status is 'settled', expected 'failed'"),
        (retry_by_the_wrong_table, "insufficient_funds's retryAction is escalate_human (POV §7), not retry_same_key"),
        (raises, "the mapping raised KeyError"),
    ],
)
def test_the_runner_catches_an_adapter_that_doesn_t_conform(mapping, why):
    (r,) = check(mapping, VECTOR)
    assert not r.ok and why in str(r.problem) and r.name == "a short balance"


def test_the_command_prints_what_fails_and_exits_by_it(tmp_path, capsys):
    path = tmp_path / "v.json"
    path.write_text(json.dumps(VECTOR))
    assert cli.main(["pov-conformance", "json:dumps", str(path)]) == 1  # a function, but no adapter: it returns text
    out = capsys.readouterr().out
    assert "FAIL test: a short balance: the mapping raised TypeError" in out and "0 passed, 1 failed" in out
    assert cli.main(["pov-conformance", "no.such.module:f", str(path)]) == 2
    assert "can't load no.such.module:f" in capsys.readouterr().err
    assert cli.main(["pov-conformance", "--registry"]) == 0
    assert json.loads(capsys.readouterr().out)["vocabulary"] == "POV"


def test_a_mapping_whose_sdk_isn_t_installed_can_t_run_and_isn_t_a_failure(monkeypatch, capsys):
    """UCP's mapping reads checkouts through ucp-sdk, as its receipts do. Without it, the command used to print each
    vector as failed. Catches a missing install reported as a mapping that doesn't conform."""
    monkeypatch.setitem(sys.modules, "ucp_sdk", None)  # its import fails, as without it
    vectors = str(VECTORS / "ucp.json")
    assert cli.main(["pov-conformance", "linkhash.provo.rails.ucp:pov_outcome", vectors]) == 2
    captured = capsys.readouterr()
    assert "can't run the mapping" in captured.err and "pip install" in captured.err and "FAIL" not in captured.out
