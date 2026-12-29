"""The live tests are where people look for them: the guide names each, by rail (Contributing's Tests), so a
rail's live tests can't go missing from the rule that says to run them. Each runs only when asked
(PROVO_LIVE_TESTNET=1), so a plain test run never spends test funds; and the local-index script runs them all."""

import ast
import re

from support.paths import SCRIPTS, TESTS, guide_text

LIVE = sorted(p.name for p in (TESTS / "integration" / "live").glob("test_*.py"))


def test_the_guide_names_every_live_test():
    assert LIVE, "no live tests found"
    missing = [f for f in LIVE if f not in guide_text()]
    assert not missing, f"the guide doesn't name {', '.join(missing)}"


def skips_unless_asked(source: str) -> bool:
    """Whether the file skips itself whole unless PROVO_LIVE_TESTNET=1: at its top level, not inside a function, an if
    that asks for it and whose first step is pytest.skip(..., allow_module_level=True)."""
    for node in ast.parse(source).body:
        if not isinstance(node, ast.If) or ast.unparse(node.test) != "os.environ.get('PROVO_LIVE_TESTNET') != '1'":
            continue
        first = node.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Call):
            whole = {k.arg: ast.unparse(k.value) for k in first.value.keywords}.get("allow_module_level") == "True"
            return whole and ast.unparse(first.value.func) == "pytest.skip"
    return False


def test_each_live_test_runs_only_when_asked():
    """Catches a live test that would spend test funds in a plain run."""
    for name in LIVE:
        source = (TESTS / "integration" / "live" / name).read_text(encoding="utf-8")
        assert skips_unless_asked(source), f"{name} runs without PROVO_LIVE_TESTNET=1"


def test_a_live_test_that_asks_and_doesn_t_skip_is_reported():
    """The check itself: the question alone, with no skip of the whole file under it, isn't enough."""
    asked = 'if os.environ.get("PROVO_LIVE_TESTNET") != "1":\n    '
    assert skips_unless_asked(asked + 'pytest.skip("set it", allow_module_level=True)\n')
    for instead in ("pass", 'print("set it")', 'pytest.skip("set it")'):
        assert not skips_unless_asked(asked + instead + "\n"), instead
    assert not skips_unless_asked("import os\n")


def test_the_local_index_script_runs_every_live_test():
    text = (SCRIPTS / "live_from_local_index.py").read_text(encoding="utf-8")
    whole = re.search(r'^LIVE_TESTS = \["tests/integration/live"\]$', text, re.M)
    assert whole, "its default should be the whole live folder"
    assert 'groups["rails"]' in text, "it should install the other rails' SDKs, or their live tests skip"
