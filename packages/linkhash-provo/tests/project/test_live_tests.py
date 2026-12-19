"""The live tests are where people look for them: the guide names each, by rail (Contributing's Tests), so a
rail's live tests can't go missing from the rule that says to run them. Each runs only when asked
(PROVO_LIVE_TESTNET=1), so a plain test run never spends test funds; and the local-index script runs them all."""

import re

from support.paths import SCRIPTS, TESTS, guide_text

LIVE = sorted(p.name for p in (TESTS / "integration" / "live").glob("test_*.py"))


def test_the_guide_names_every_live_test():
    assert LIVE, "no live tests found"
    missing = [f for f in LIVE if f not in guide_text()]
    assert not missing, f"the guide doesn't name {', '.join(missing)}"


def test_each_live_test_runs_only_when_asked():
    for name in LIVE:
        text = (TESTS / "integration" / "live" / name).read_text(encoding="utf-8")
        assert 'os.environ.get("PROVO_LIVE_TESTNET") != "1"' in text, f"{name} runs without PROVO_LIVE_TESTNET=1"


def test_the_local_index_script_runs_every_live_test():
    text = (SCRIPTS / "live_from_local_index.py").read_text(encoding="utf-8")
    whole = re.search(r'^LIVE_TESTS = \["tests/integration/live"\]$', text, re.M)
    assert whole, "its default should be the whole live folder"
    assert 'groups["rails"]' in text, "it should install the other rails' SDKs, or their live tests skip"
