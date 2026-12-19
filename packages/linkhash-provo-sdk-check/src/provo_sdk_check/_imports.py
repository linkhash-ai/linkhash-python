"""Every name Provo imports from an SDK, read from the installed Provo's own source: each must still be there.
An import inside a try that catches ImportError is optional (Provo works without it), so it isn't required."""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from . import _read

if TYPE_CHECKING:
    from ._report import Checks

_CAUGHT = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def _catches_import_errors(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(getattr(n, "id", getattr(n, "attr", None)) in _CAUGHT for n in names)


def _optional(tree: ast.Module) -> set[int]:
    """The nodes inside a try that catches ImportError."""
    inside: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(_catches_import_errors(h) for h in node.handlers):
            for statement in node.body:
                inside.update(id(n) for n in ast.walk(statement))
    return inside


def _of(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


@cache
def imports(package: str) -> tuple[tuple[str, str], ...]:
    """(the dotted name Provo imports from package, the Provo file that imports it), each name once."""
    from linkhash import provo

    base = Path(provo.__file__).parent
    found: dict[str, str] = {}
    for f in sorted(base.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        optional = _optional(tree)
        where = "linkhash/provo/" + f.relative_to(base).as_posix()
        for node in ast.walk(tree):
            if id(node) in optional:
                continue
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and _of(node.module, package):
                for alias in node.names:
                    found.setdefault(f"{node.module}.{alias.name}", where)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _of(alias.name, package):
                        found.setdefault(alias.name, where)
    return tuple(found.items())


def check(c: Checks, package: str) -> None:
    """Each name must be there, unless its module needs an extra of the SDK's that isn't installed (Provo uses that
    part only with it): those are skipped, counted by what to install to check them."""
    unchecked: dict[str, int] = {}
    for name, where in imports(package):
        need = _read.missing_dependency(name.rsplit(".", 1)[0])
        if need:
            unchecked[need] = unchecked.get(need, 0) + 1
            continue
        c.need(_read.find(name) is not None, name, where, "Provo can't load the part that uses it")
    for need, count in unchecked.items():
        c.skip(f"{count} name(s) Provo imports from {package} need {need}, which isn't installed")
