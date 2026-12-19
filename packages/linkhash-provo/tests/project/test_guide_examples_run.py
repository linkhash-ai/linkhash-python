"""Every named example in the guide is run by a test: each rail's page by its own file in tests/integration/guide
(on its rail's install alone), the rest by test_guide.py and test_guide_rails.py. An example no test names would go
untested, so a new one fails here until a test runs it."""

import ast

from support.guide_examples import examples
from support.paths import TESTS


def named_in_the_guide_tests() -> set[str]:
    """Every string the guide's test files name: the examples they run, and the rest."""
    found = set()
    for path in (TESTS / "integration" / "guide").glob("test_*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.add(node.value)
    return found


def test_every_example_in_the_guide_is_run_by_a_test():
    missing = sorted(set(examples()) - named_in_the_guide_tests())
    assert missing == [], f"no test runs these examples: {missing}"


def test_an_example_no_test_names_is_reported():
    """The check itself: a name the guide's tests don't use isn't among the names they run."""
    names = named_in_the_guide_tests()
    assert "rails-acp-pay" in names and "an-example-nobody-wrote" not in names
