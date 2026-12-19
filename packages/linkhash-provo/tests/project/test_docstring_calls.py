"""Every call a docstring shows, of the library's own functions, takes the arguments it is shown with.

A docstring's example is the first code a reader copies. Each line of a docstring that calls `provo.<name>(...)` or a
rail's `<rail>.<name>(...)` is parsed, and its arguments are bound against the function's signature: a parameter that
was renamed, or one shown on the wrong function, fails here. `...` stands for any other arguments, as the docstrings
use it, and `name()` names a function without calling it.
"""

import ast
import importlib
import inspect
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "linkhash" / "provo"
MODULES = {
    "provo": "linkhash.provo",
    "x402": "linkhash.provo.rails.x402",
    "mpp": "linkhash.provo.rails.mpp",
    "ucp": "linkhash.provo.rails.ucp",
    "acp": "linkhash.provo.rails.acp",
}


def _docstrings() -> list[tuple[str, str]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                doc = ast.get_docstring(node, clean=True)
                if doc:
                    found.append((f"{path.relative_to(SRC)}:{getattr(node, 'lineno', 1)}", doc))
    return found


def _calls(line: str) -> list[ast.Call]:
    """The calls of the library's functions on one line of code, if the line parses alone."""
    code = line.split("  #")[0].strip()
    for cut in (code, code.rstrip(",")):
        try:
            tree = ast.parse(cut)
        except SyntaxError:
            continue
        return [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id in MODULES
        ]
    return []


def _shown() -> list[tuple[str, str, ast.Call]]:
    shown = []
    for where, doc in _docstrings():
        for line in doc.splitlines():
            if any(f"{m}." in line for m in MODULES):
                pieces = re.findall(r"`([^`]+)`", line) or [line]  # inline code, or a line of an example
                shown += [(where, piece.strip(), call) for piece in pieces for call in _calls(piece)]
    return shown


SHOWN = _shown()


def _elided(argument: ast.expr) -> bool:
    return isinstance(argument, ast.Starred) or (isinstance(argument, ast.Constant) and argument.value is Ellipsis)


def test_the_docstrings_show_calls_to_check():
    """Catches the scan finding nothing, which would pass every docstring unread."""
    assert len(SHOWN) > 10


@pytest.mark.parametrize(("where", "line", "call"), SHOWN, ids=[f"{w}:{c.func.attr}" for w, _, c in SHOWN])  # pyright: ignore[reportAttributeAccessIssue]
def test_a_call_a_docstring_shows_binds_to_the_function_s_signature(where, line, call):
    assert isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
    module = importlib.import_module(MODULES[call.func.value.id])
    fn = getattr(module, call.func.attr, None)
    if fn is None or not callable(fn) or inspect.isclass(fn) and not hasattr(fn, "__init__"):
        pytest.fail(f"{where}: {line}: {call.func.value.id}.{call.func.attr} isn't in the library")
    if not call.args and not call.keywords:
        return  # `name()`: the function named, not a call shown
    signature = inspect.signature(fn)
    named = {k.arg: k.value for k in call.keywords if k.arg}
    if any(_elided(a) for a in [*call.args, *named.values()]):
        # "..." stands for any other arguments: each one named must still be a parameter
        takes_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values())
        unknown = [n for n in named if n not in signature.parameters and not takes_any]
        if unknown:
            pytest.fail(f"{where}: {line}: {fn.__name__}() takes no {', '.join(unknown)}")
        return
    if any(k.arg is None for k in call.keywords):
        return  # **kwargs: nothing to bind by name
    try:
        signature.bind(*call.args, **named)
    except TypeError as e:
        pytest.fail(f"{where}: {line}: {e}")
