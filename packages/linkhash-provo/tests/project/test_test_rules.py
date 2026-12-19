"""The testing rules, checked on the test files of all three suites: the library's, the core's and the SDK
checker's. It reads each file's syntax tree, so it sees what a test imports, patches and asserts.

- Unit tests go through the public API: no private import (a `_` module or name) and no private attribute.
- Unit tests fake only external resources, the boundaries in ALLOWED: a patch of anything else, the package under test
  or an SDK, is a violation.
- Integration tests use no mocks at all: only stood-up services, reached through public settings.
- Project tests (packages/linkhash-provo/tests/project/, and the SDK checker's test_in_step.py) check that the repo's
  own files agree with each other, so they may read private tables; otherwise they follow the unit tests' rules.
- No `pytest.raises(Exception)` without `match=`, and no test without an assertion.

What doesn't follow them yet is in EXCEPTIONS, each entry with its reason and the test that would replace it. An entry
that no longer matches anything fails too, so the list only shrinks.
"""

import ast
from dataclasses import dataclass
from pathlib import Path

from support.paths import REPO

# Each suite: its tests folder, the packages under test, and each file's kind (unit, integration or project).
SUITES = {
    "lib": (
        REPO / "packages" / "linkhash-provo" / "tests",
        {"linkhash"},
        lambda rel: rel.parts[0] if rel.parts[0] in ("unit", "integration", "project") else "misplaced",
    ),
    "core": (
        REPO / "packages" / "linkhash" / "tests",
        {"linkhash"},
        lambda rel: "unit",
    ),
    "sdk-check": (
        REPO / "packages" / "linkhash-provo-sdk-check" / "tests",
        {"provo_sdk_check", "linkhash"},
        lambda rel: {"test_live.py": "integration", "test_in_step.py": "project"}.get(rel.name, "unit"),
    ),
}

# The boundaries a test may fake, by kind of test. Anything else a test patches is a violation.
ALLOWED = {
    "unit": {
        "monkeypatch.setenv": "environment variables",
        "monkeypatch.delenv": "environment variables",
        "monkeypatch.chdir": "the working directory (where a config is looked for)",
        "httpx.MockTransport": "an HTTP transport: the service behind it is the external resource",
        # Python's documented way to make an import fail with ImportError, as a missing optional extra does
        "monkeypatch.setitem(sys.modules, None)": "an SDK's optional module, missing",
        # Not a fake: each suite's conftest refuses any connection off this machine, so a test is offline
        "monkeypatch.setattr socket.socket.connect": "a network guard: nothing leaves the machine",
        "monkeypatch.setattr socket.socket.connect_ex": "a network guard: nothing leaves the machine",
        "monkeypatch.setattr socket.getaddrinfo": "a network guard: no name is looked up off the machine",
    },
    "integration": {
        "monkeypatch.setenv": "environment variables: a public setting",
        "monkeypatch.delenv": "environment variables: a public setting",
        "monkeypatch.chdir": "the working directory: a public setting",
        # Not a fake: it refuses any connection off this machine, so an offline test can't reach a real service.
        "monkeypatch.setattr socket.socket.connect": "a network guard: nothing leaves the machine",
        "monkeypatch.setattr socket.socket.connect_ex": "a network guard: nothing leaves the machine",
        "monkeypatch.setattr socket.getaddrinfo": "a network guard: no name is looked up off the machine",
    },
}
ALLOWED["project"] = ALLOWED["unit"]  # project tests fake what unit tests may, and read private tables besides

PATCHES = {"setattr", "setitem", "delattr", "syspath_prepend"}
MOCKS = {"mock.patch", "mock.patch.object", "mock.patch.dict", "patch", "patch.object", "MagicMock", "Mock"}
PUBLIC_UNDERSCORED = {"_replace", "_asdict", "_fields", "_make"}  # namedtuple's public API


@dataclass(frozen=True)
class Violation:
    path: str  # suite/relative path
    rule: str
    detail: str
    line: int


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _target(call: ast.Call) -> str:
    """What a monkeypatch call patches: `obj.name`, or the dotted string it names."""
    if not call.args:
        return "?"
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if len(call.args) > 1 and isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str):
        return f"{ast.unparse(first)}.{call.args[1].value}"
    return ast.unparse(first)


def scan(source: str, path: str, suite: str, kind: str, packages: set[str]) -> list[Violation]:
    """Every rule a test file's source breaks."""
    tree = ast.parse(source)
    found: list[Violation] = []

    def flag(rule: str, detail: str, node: ast.AST) -> None:
        found.append(Violation(path, rule, detail, getattr(node, "lineno", 0)))

    allowed = ALLOWED[kind]
    private_ok = kind == "project"  # the repo's own files checked against each other
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in packages:
                if not private_ok and any(_private(part) for part in node.module.split(".")):
                    flag("private import", node.module, node)
                for alias in node.names:
                    if not private_ok and _private(alias.name):
                        flag("private import", f"{node.module}.{alias.name}", node)
            elif node.module in ("unittest.mock", "unittest") and (
                node.module == "unittest.mock" or any(a.name == "mock" for a in node.names)
            ):
                flag("mock", "unittest.mock", node)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if (
                    not private_ok
                    and alias.name.split(".")[0] in packages
                    and any(_private(p) for p in alias.name.split("."))
                ):
                    flag("private import", alias.name, node)
                if alias.name == "unittest.mock":
                    flag("mock", "unittest.mock", node)
        elif (
            isinstance(node, ast.Attribute)
            and not private_ok
            and _private(node.attr)
            and node.attr not in PUBLIC_UNDERSCORED
        ):
            if not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                flag("private attribute", ast.unparse(node), node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "sitecustomize" in node.value:
            flag("patch", "sitecustomize", node)  # code run at start-up, to patch the process under test
        elif isinstance(node, ast.Call):
            fn = ast.unparse(node.func)
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in ("monkeypatch", "mp")
            ):
                name = f"monkeypatch.{node.func.attr}"
                if node.func.attr == "setitem" and node.args and ast.unparse(node.args[0]) == "sys.modules":
                    gone = len(node.args) > 2 and isinstance(node.args[2], ast.Constant) and node.args[2].value is None
                    name = "monkeypatch.setitem(sys.modules, None)" if gone else "monkeypatch.setitem(sys.modules)"
                detail = f"{name} {_target(node)}"
                if (
                    name not in allowed
                    and detail not in allowed
                    and (node.func.attr in PATCHES or name in ALLOWED["unit"])
                ):
                    flag("patch", detail, node)
            if fn in MOCKS:
                flag("mock", fn, node)
            elif fn.endswith("MockTransport") and "httpx.MockTransport" not in allowed:
                flag("patch", "httpx.MockTransport", node)
            elif (
                fn in ("pytest.raises", "raises")
                and node.args
                and ast.unparse(node.args[0]) in ("Exception", "BaseException")
                and not any(k.arg == "match" for k in node.keywords)
            ):
                flag("broad raises", ast.unparse(node.args[0]), node)
    for fnode in ast.walk(tree):
        if isinstance(fnode, (ast.FunctionDef, ast.AsyncFunctionDef)) and fnode.name.startswith("test_"):
            body = list(ast.walk(fnode))
            asserts = any(isinstance(n, ast.Assert) for n in body) or any(
                isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] in ("raises", "warns", "fail")
                for n in body
            )
            if not asserts:
                flag("no assertion", fnode.name, fnode)
    return found


def violations() -> list[Violation]:
    found = []
    for suite, (root, packages, kind_of) in SUITES.items():
        for f in sorted([*root.rglob("test_*.py"), *root.rglob("conftest.py")]):
            rel = f.relative_to(root)
            if f == Path(__file__).resolve():
                continue  # its own examples are strings: what it checks for, not what it does
            kind = kind_of(rel)
            if kind == "misplaced":  # the library's tests are unit, integration or project tests, by their folder
                if rel.name != "conftest.py":
                    found.append(
                        Violation(f"{suite}/{rel.as_posix()}", "misplaced", "not in unit/, integration/ or project/", 0)
                    )
                kind = "unit"
            found += scan(f.read_text(), f"{suite}/{rel.as_posix()}", suite, kind, packages)
    return found


# (file, its reason and fix, what it breaks: (rule, detail)), each covering every occurrence in that file.
EXCEPTIONS: list[tuple[str, str, set[tuple[str, str]]]] = [
    (
        "lib/unit/rails/test_shared_payment_tokens.py",
        (
            "Checks that under UCP's AP2 extension the business's Stripe profile is named before the mandates decide, "
            "by calling the step that names it and reading the payment block's state: the public path is a UCP "
            "checkout under AP2 paid through a vault. "
            "Fix: an end-to-end test of a UCP business under AP2, paid through a vault. "
            "And it computes a token's expiry and Idempotency-Key at a given time, to check a retry on either side "
            "of a minute's end, which pay() reaches only at the clock's own time (and the clock isn't faked). "
            "Fix: a public way to give a payment its time."
        ),
        {
            ("private import", "linkhash.provo._adapters"),
            ("private import", "linkhash.provo._adapters._spt"),
            ("private import", "linkhash.provo._adapters.block._state"),
            ("private import", "linkhash.provo._adapters._checkouts"),
            ("private import", "linkhash.provo._adapters._checkouts._name_stripe_profile"),
        },
    ),
    (
        "lib/unit/services/test_vault.py",
        (
            "Checks the TON fee a vault's TON payment attaches by calling the x402 SDK's own estimate step, which the "
            "vault's scheme replaces: the public path is a TON payment through a vault, which needs a TON node to "
            "read the wallet's state from. Fix: a stand-in TON node, and the payment made end to end through it."
        ),
        {("private attribute", "scheme._estimate_required_inner_value")},
    ),
]


EXCEPTED = {(path, rule, detail): why for path, why, items in EXCEPTIONS for rule, detail in items}


def _key(v: Violation) -> tuple[str, str, str]:
    return (v.path, v.rule, v.detail)


def test_every_test_file_follows_the_rules():
    """Catches a new private import, private attribute, patch of something that isn't a boundary, mock in an
    integration test, broad raises or test without an assertion."""
    new = sorted({f"{v.path}:{v.line} {v.rule}: {v.detail}" for v in violations() if _key(v) not in EXCEPTED})
    assert new == [], "these break the testing rules:\n" + "\n".join(new)


def test_every_exception_still_applies():
    """Catches an entry left behind once its fix landed: the list only shrinks."""
    hit = {_key(v) for v in violations()}
    stale = sorted(f"{k}" for k in EXCEPTED if k not in hit)
    assert stale == [], "remove these from EXCEPTIONS, they no longer apply:\n" + "\n".join(stale)


def test_every_exception_has_a_reason_and_a_fix():
    """Catches an entry without its reason."""
    assert [path for path, why, _ in EXCEPTIONS if "fix:" not in why.lower()] == []


def _rules(source: str, kind: str = "unit", suite: str = "lib") -> set[tuple[str, str]]:
    return {(v.rule, v.detail) for v in scan(source, "x", suite, kind, {"linkhash"})}


def test_the_guard_flags_a_private_import_and_a_private_attribute():
    """Catches a guard that stopped seeing private names."""
    src = "from linkhash.provo._adapters.block._payment import payment\nfrom linkhash.provo import _x\n"
    src += "import linkhash.provo.spec._y\n"
    src += "def test_a():\n    assert thing._state\n"
    assert _rules(src) == {
        ("private import", "linkhash.provo._adapters.block._payment"),
        ("private import", "linkhash.provo._x"),
        ("private import", "linkhash.provo.spec._y"),
        ("private attribute", "thing._state"),
    }


def test_the_guard_flags_a_patch_of_the_package_or_an_sdk_but_not_a_boundary():
    """Catches a guard that lets a patch of Provo's code or an SDK's through, or flags a boundary."""
    src = (
        "def test_a(monkeypatch):\n"
        "    monkeypatch.setattr(X402Lookups, 'rpc', f)\n"
        "    monkeypatch.setattr(tempo, 'charge', f)\n"
        "    monkeypatch.setattr('time.time', f)\n"
        "    monkeypatch.setattr(time, 'sleep', f)\n"
        "    monkeypatch.setenv('KEY', 'v')\n"
        "    monkeypatch.chdir('/')\n"
        "    httpx.MockTransport(f)\n"
        "    assert True\n"
    )
    assert _rules(src) == {
        ("patch", "monkeypatch.setattr X402Lookups.rpc"),
        ("patch", "monkeypatch.setattr tempo.charge"),
        ("patch", "monkeypatch.setattr time.time"),
        ("patch", "monkeypatch.setattr time.sleep"),  # sleeping is faked only by the slept fixture
    }
    assert ("patch", "httpx.MockTransport") in _rules(src, kind="integration")


def test_the_guard_flags_mocks_broad_raises_and_tests_that_assert_nothing():
    """Catches a guard blind to unittest.mock, `raises(Exception)` without match=, or a test with no assertion."""
    src = (
        "from unittest import mock\n"
        "def test_a():\n    with pytest.raises(Exception):\n        f()\n"
        "def test_b():\n    with pytest.raises(Exception, match='x'):\n        f()\n"
        "def test_c():\n    f()\n"
    )
    assert _rules(src) == {("mock", "unittest.mock"), ("broad raises", "Exception"), ("no assertion", "test_c")}


def test_a_missing_optional_module_is_a_boundary_but_a_fake_one_is_a_patch():
    """Catches a guard that flags sys.modules[name] = None (a missing extra), or lets a fake module through."""
    gone = "def test_a(monkeypatch):\n    monkeypatch.setitem(sys.modules, 'x402.ext', None)\n    assert True\n"
    fake = "def test_a(monkeypatch):\n    monkeypatch.setitem(sys.modules, 'x402', object())\n    assert True\n"
    assert _rules(gone) == set()
    assert _rules(fake) == {("patch", "monkeypatch.setitem(sys.modules) sys.modules.x402")}
    assert ("patch", "monkeypatch.setitem(sys.modules, None) sys.modules.x402.ext") in _rules(gone, kind="integration")


def test_project_tests_may_read_private_tables_and_nothing_else_may():
    """Catches the project tests' allowance leaking to unit tests, or being lost."""
    src = "from linkhash.provo._adapters.config._fields import FIELDS\ndef test_a():\n    assert x._table\n"
    assert _rules(src, kind="project") == set()
    private = {("private import", "linkhash.provo._adapters.config._fields"), ("private attribute", "x._table")}
    assert _rules(src) == private
