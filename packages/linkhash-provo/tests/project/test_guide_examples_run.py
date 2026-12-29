"""Every named example in the guide is run by a test: each rail's page by its own file in tests/integration/guide
(on its rail's install alone), the rest by test_guide.py and test_guide_rails.py. An example no test runs would go
untested, so a new one fails here until a test runs it."""

import ast

from support.guide_examples import examples
from support.paths import TESTS

RUN_AS_A_FOLDER = {"quickstart"}  # examples/quickstart, copied and run whole by test_guide.py, not from its page


def _named(call: ast.Call) -> ast.expr | None:
    """What a call runs, when it runs an example: run(name), run_example(name, ...) or runner(...)(name)."""
    func = call.func
    runs = isinstance(func, ast.Name) and func.id in ("run", "run_example")
    made = isinstance(func, ast.Call) and isinstance(func.func, ast.Name) and func.func.id == "runner"
    return call.args[0] if (runs or made) and call.args else None


def run_by(source: str) -> set[str]:
    """The examples a test file runs: each name it hands to a runner, written there or in the loop it comes from."""
    found: set[str] = set()

    def visit(node: ast.AST, looped: dict[str, set[str]]) -> None:
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and isinstance(node.iter, ast.Tuple):
            names = {e.value for e in node.iter.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            looped = {**looped, node.target.id: names}
        if isinstance(node, ast.Call):
            named = _named(node)
            if isinstance(named, ast.Constant) and isinstance(named.value, str):
                found.add(named.value)
            elif isinstance(named, ast.Name):
                found.update(looped.get(named.id, ()))
        for child in ast.iter_child_nodes(node):
            visit(child, looped)

    visit(ast.parse(source), {})
    return found


def test_every_example_in_the_guide_is_run_by_a_test():
    """Catches an example no test runs, one a test only mentions (in a list of what it skips, say) among them."""
    files = (TESTS / "integration" / "guide").glob("test_*.py")
    ran = set().union(*(run_by(path.read_text(encoding="utf-8")) for path in files))
    missing = sorted(set(examples()) - ran - RUN_AS_A_FOLDER)
    assert missing == [], f"no test runs these examples: {missing}"


def test_only_a_name_handed_to_a_runner_counts_as_run():
    """The check itself: a name that is only skipped, or shown, isn't run."""
    source = (
        'skipped = ("only-skipped",)\n'
        'assert run("alone") == shown("only-shown")\n'
        'run_example("in-a-file", folder)\n'
        'runner(folder)("made-there")\n'
        'for name in ("looped", "looped-too"):\n    run(name)\n'
        'for name in ("only-listed",):\n    print(name)\n'
    )
    assert run_by(source) == {"alone", "in-a-file", "made-there", "looped", "looped-too"}
