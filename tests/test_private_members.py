"""No module reaches into another object's private members: obj._name is read only where _name is defined, in the
module of the class that owns it (self._name and cls._name anywhere). What one module needs of another's object is a
name without the underscore, so readers and the type checker see a real interface. Importing a sibling's private
module (from . import _evm) is fine: it is the package's own.

A few third-party objects are allowed below, each with why: nothing public does what they do."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [ROOT / "packages" / p / "src" for p in ("linkhash", "linkhash-provo", "linkhash-provo-sdk-check")]

# (file, the object's expression, the member): third-party fields with no public setter
ALLOWED = {
    # requests and httpx fill a response's body once it is read; Provo reads it itself, up to a limit, and fills it
    # as they would (a new httpx.Response would decode a compressed body a second time)
    ("linkhash/provo/_adapters/_reading.py", "response", "_content"),
    ("linkhash/provo/_adapters/_reading.py", "response", "_content_consumed"),
}
# the standard library's own public names that start with an underscore: a named tuple's
PUBLIC = {"_replace", "_asdict", "_fields", "_make", "_field_defaults"}


def _private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__")) and name not in PUBLIC


def _defined(tree: ast.Module) -> set[str]:
    """The private names this module defines: its functions, classes and class-level names, and what its methods
    set on self or cls."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for t in ast.walk(target):
                    if isinstance(t, ast.Name):
                        found.add(t.id)
                    elif (
                        isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id in ("self", "cls")
                    ):
                        found.add(t.attr)
    return {n for n in found if _private(n)}


def _reached(path: Path, base: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    own, where = _defined(tree), path.relative_to(base).as_posix()
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not _private(node.attr) or node.attr in own:
            continue
        if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
            continue
        holder = ast.unparse(node.value)
        if (where, holder, node.attr) not in ALLOWED:
            bad.append(f"{where}:{node.lineno}: {holder}.{node.attr}")
    return bad


def test_no_module_reaches_into_another_objects_private_members() -> None:
    bad = [hit for base in SOURCES for path in sorted(base.rglob("*.py")) for hit in _reached(path, base)]
    assert not bad, "private members reached from another module (name them without the underscore):\n" + "\n".join(bad)


def test_the_rule_sees_a_reach_and_lets_a_module_use_its_own(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "class A:\n    def __init__(self):\n        self._n = 1\n\ndef read(a):\n    return a._n\n", encoding="utf-8"
    )
    (tmp_path / "b.py").write_text("def read(a):\n    return a._n + a._replace().x\n", encoding="utf-8")
    assert _reached(tmp_path / "a.py", tmp_path) == []
    assert _reached(tmp_path / "b.py", tmp_path) == ["b.py:2: a._n"]
