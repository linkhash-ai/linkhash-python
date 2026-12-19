"""Every public name has a docstring a reader can use through help() or an editor.

A public name is one listed in a module's __all__, and each public method of a public class. Each needs a
docstring; a public function that takes arguments documents them in an Args: section; and none of them names a
private module's file (a reader can't open what the package doesn't show) or a test file.

Read from the source, without importing it, so the optional SDKs needn't be installed."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [ROOT / "packages" / p / "src" for p in ("linkhash", "linkhash-provo", "linkhash-provo-sdk-check")]
PRIVATE_FILE = re.compile(r"(?<![\w.])_[a-z]\w*\.py\b|\btests/")


@dataclass(frozen=True)
class Module:
    name: str
    path: Path
    tree: ast.Module


def _modules() -> dict[str, Module]:
    found = {}
    for base in SOURCES:
        for path in sorted(base.rglob("*.py")):
            parts = list(path.relative_to(base).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            name = ".".join(parts)
            found[name] = Module(name, path, ast.parse(path.read_text(encoding="utf-8")))
    return found


def _exported(module: Module) -> list[str]:
    """The names a public module's __all__ lists; none for a private module (one with a part named _x)."""
    if any(part.startswith("_") for part in module.name.split(".")):
        return []
    for node in module.tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
            return [ast.literal_eval(e) for e in node.value.elts]  # type: ignore[attr-defined]
    return []


def _resolve(modules: dict[str, Module], module: Module, name: str) -> ast.AST | None:
    """The def or class a name is bound to, following `from ... import` into the packages; None for a value."""
    for node in module.tree.body:
        defines = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name
        if defines and not _overload(node):  # an @overload stub: the function itself comes after
            return node
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (alias.asname or alias.name) != name:
                    continue
                package = module.name if module.path.name == "__init__.py" else module.name.rpartition(".")[0]
                if node.level:
                    base = package.split(".")
                    base = base[: len(base) - node.level + 1]
                    source = ".".join([*base, node.module] if node.module else base)
                else:
                    source = node.module or ""
                if source in modules:
                    return _resolve(modules, modules[source], alias.name)
                if f"{source}.{alias.name}" in modules:
                    return None  # a submodule: its module docstring is checked below
    return None


def _overload(node: ast.AST) -> bool:
    decorators = getattr(node, "decorator_list", [])
    return any(ast.unparse(d).rpartition(".")[2] == "overload" for d in decorators)


def _public_items() -> dict[str, ast.AST]:
    modules = _modules()
    items: dict[str, ast.AST] = {}
    for module in modules.values():
        names = _exported(module)
        if names:
            items[module.name] = module.tree
        for name in names:
            node = _resolve(modules, module, name)
            if node is None:
                continue
            items[f"{module.name}.{name}"] = node
            if isinstance(node, ast.ClassDef):
                for member in node.body:
                    if (
                        isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and not member.name.startswith("_")
                        and not _overload(member)
                    ):
                        items[f"{module.name}.{name}.{member.name}"] = member
    return items


def _takes_arguments(node: ast.AST | None) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    a = node.args
    every = [*a.posonlyargs, *a.args, *a.kwonlyargs]
    return bool([p for p in every if p.arg not in ("self", "cls")] or a.vararg or a.kwarg)


def test_every_public_name_has_a_docstring() -> None:
    missing = [name for name, node in _public_items().items() if not ast.get_docstring(node)]  # type: ignore[arg-type]
    assert not missing, "public names without a docstring:\n" + "\n".join(missing)


def test_public_functions_document_their_arguments() -> None:
    modules = _modules()
    bad = []
    for module in modules.values():
        for name in _exported(module):
            node = _resolve(modules, module, name)
            if _takes_arguments(node) and "Args:" not in (ast.get_docstring(node) or ""):  # type: ignore[arg-type]
                bad.append(f"{module.name}.{name}")
    assert not bad, "public functions without an Args: section:\n" + "\n".join(bad)


def test_no_public_docstring_names_a_private_file() -> None:
    bad = [
        f"{name}: {hit}"
        for name, node in _public_items().items()
        for hit in PRIVATE_FILE.findall(ast.get_docstring(node) or "")  # type: ignore[arg-type]
    ]
    assert not bad, "public docstrings naming a private module's file or a test:\n" + "\n".join(bad)


def test_the_rules_see_what_they_check() -> None:
    assert PRIVATE_FILE.search("see _channels.py") and PRIVATE_FILE.search("tests/unit/test_x.py")
    assert not PRIVATE_FILE.search("linkhash/provo/__init__.py or anchors.py")
    items = _public_items()
    assert "linkhash.core.seal" in items and "linkhash.provo.pay" in items
    assert _takes_arguments(items["linkhash.core.seal"])
