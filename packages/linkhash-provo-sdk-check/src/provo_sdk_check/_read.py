"""Reading an installed SDK without calling it: its version, its source's strings and constants, its classes, and
the values and fields its typed models declare.

Reading its classes imports the SDK's modules, which runs their top-level code. Nothing here calls an SDK's
functions or its network code.
"""

from __future__ import annotations

import ast
import importlib
import importlib.metadata
import importlib.util
import inspect
import json
import pkgutil
import re
import sys
import typing
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any


def version(dist: str) -> str | None:
    """The installed version of a distribution, or None. A package installed from git also names its commit."""
    try:
        d = importlib.metadata.distribution(dist)
    except importlib.metadata.PackageNotFoundError:
        return None
    commit = ((json.loads(d.read_text("direct_url.json") or "{}")).get("vcs_info") or {}).get("commit_id")
    return f"{d.version} ({commit[:12]})" if commit else d.version


@cache
def root(package: str) -> Path | None:
    """Where an installed package's source is, or None."""
    try:
        spec = importlib.util.find_spec(package)
    except (ImportError, ValueError):
        return None
    return Path(spec.origin).parent if spec is not None and spec.origin else None


@cache
def package_trees(package: str) -> tuple[tuple[str, ast.Module], ...]:
    """(path from the package's parent folder, parsed source) of each of the package's files."""
    base = root(package)
    if base is None:
        return ()
    out = []
    for f in sorted(base.rglob("*.py")):
        try:
            out.append((f.relative_to(base.parent).as_posix(), ast.parse(f.read_text(encoding="utf-8"))))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
    return tuple(out)


@cache
def _strings(package: str) -> tuple[tuple[str, str], ...]:
    """(file, text) of every string in the package's source: implicit concatenations joined, and an f-string with
    {} for each value it formats."""
    out = []
    for f, tree in package_trees(package):
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                out.append((f, "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.append((f, node.value))
    return tuple(out)


def says(package: str, text: str, where: tuple[str, ...] = ()) -> bool:
    """Whether a string in the package's source holds text, in a file whose path has one of where (any file when
    where is empty)."""
    return any(text in s for f, s in _strings(package) if not where or any(w in f for w in where))


@cache
def constants(package: str, prefix: str) -> frozenset[str]:
    """The values of every module-level NAME = "value" in the package's source whose name starts with prefix."""
    out = set()
    for _, tree in package_trees(package):
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if any(n.startswith(prefix) for n in names) and isinstance(node.value.value, str):
                    out.add(node.value.value)
    return frozenset(out)


def find(path: str) -> Any:
    """The object at a dotted path (module.Class.Nested.attribute), or None: whatever the path's longest
    importable module is, the rest is read as attributes."""
    parts = path.split(".")
    for cut in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        for name in parts[cut:]:
            obj = getattr(obj, name, None)
            if obj is None:
                return None
        return obj
    return None


def missing_dependency(module: str) -> str | None:
    """Return what to install for an SDK module that can't import, or None.

    That is the SDK's extra that brings the missing module (for example x402[tvm]), or the missing module's name when
    no extra does. None when the module imports, or when the module itself is missing from the SDK (a change to
    report). An SDK may raise its own ImportError; then the missing module is the one its cause names.
    """
    top = module.split(".")[0]
    try:
        importlib.import_module(module)
    except ImportError as e:
        missing = _missing_module(e)
        if missing is None or missing.split(".")[0] == top or _installed(missing.split(".")[0]):
            return None
        return _extra_with(top, missing.split(".")[0]) or missing
    return None


def _missing_module(error: BaseException | None) -> str | None:
    """The module a failed import couldn't find: the error's own, or the first in what caused it."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ModuleNotFoundError) and error.name:
            return error.name
        error = error.__cause__ or error.__context__
    return None


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _canonical(name: str) -> str:
    """A distribution's or a module's name as PyPI compares them: pytoniq_core and pytoniq-core are one."""
    return re.sub(r"[-_.]+", "-", name).lower()


@cache
def _extras(package: str) -> tuple[str, dict[str, frozenset[str]]] | None:
    """(the distribution that installs package, {each extra it declares: the distributions that extra adds}), or
    None when no installed distribution provides package."""
    dists = importlib.metadata.packages_distributions().get(package)
    if not dists:
        return None
    dist = importlib.metadata.distribution(dists[0])
    extras: dict[str, set[str]] = {}
    for requirement in dist.requires or []:
        name = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
        extra = re.search(r"""extra\s*==\s*['"]([^'"]+)['"]""", requirement)
        if name and extra:
            extras.setdefault(extra.group(1), set()).add(_canonical(name.group(1)))
    return dist.metadata["Name"], {extra: frozenset(names) for extra, names in extras.items()}


def _extra_with(package: str, module: str) -> str | None:
    """The smallest of package's extras that installs module (x402[tvm], not x402[all]), as dist[extra]; None if
    none names it."""
    found = _extras(package)
    if found is None:
        return None
    dist, extras = found
    bringing = [(len(names), extra) for extra, names in extras.items() if _canonical(module) in names]
    return f"{dist}[{min(bringing)[1]}]" if bringing else None


@cache
def classes(package: str) -> dict[str, tuple[type, ...]]:
    """Every class defined in the package's importable modules, by name (modules that need an extra that isn't
    installed are left out)."""
    base = importlib.import_module(package)
    found: dict[str, list[type]] = {}
    modules = [base]
    for info in pkgutil.walk_packages(getattr(base, "__path__", []), package + "."):
        try:
            modules.append(importlib.import_module(info.name))
        except Exception:  # noqa: S112 (a module that won't import without an optional extra: skipped)
            continue
    for m in modules:
        for name, value in vars(m).items():
            if inspect.isclass(value) and value.__module__ == m.__name__:
                found.setdefault(name, []).append(value)
    return {k: tuple(v) for k, v in found.items()}


def _annotations(klass: type) -> dict:
    """A class's own annotations, unevaluated where Python can (3.14 and later), else as Python stored them."""
    if sys.version_info < (3, 14):
        return dict(klass.__dict__.get("__annotations__", {}))
    import annotationlib

    try:
        return annotationlib.get_annotations(klass, format=annotationlib.Format.STRING)
    except Exception:
        return {}


def literals_of(annotation: object) -> list[str]:
    """The Literal[...] strings anywhere in an annotation: a type, or its source text."""
    if isinstance(annotation, typing.ForwardRef):
        annotation = annotation.__forward_arg__
    if isinstance(annotation, str):
        try:
            tree = ast.parse(annotation, mode="eval")
        except SyntaxError:
            return []
        out = []
        for node in ast.walk(tree):
            head = getattr(node, "value", None)
            if isinstance(node, ast.Subscript) and getattr(head, "id", getattr(head, "attr", None)) == "Literal":
                items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
                out += [e.value for e in items if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return out
    if typing.get_origin(annotation) is typing.Literal:
        return [a for a in typing.get_args(annotation) if isinstance(a, str)]
    return [v for a in typing.get_args(annotation) for v in literals_of(a)]


def declared(cls: object, field: str) -> frozenset[str] | None:
    """The values a typed SDK model declares for one of its fields (its Literal[...] annotation), or None when the
    model has no such field, or declares no values for it."""
    fields = getattr(cls, "model_fields", None)
    if isinstance(fields, dict) and field in fields:
        values = literals_of(fields[field].annotation)
        return frozenset(values) if values else None
    for klass in getattr(cls, "__mro__", ()):
        ann = _annotations(klass)
        if field in ann:
            values = literals_of(ann[field])
            return frozenset(values) if values else None
    return None


def has_field(cls: object, name: str) -> bool:
    """Whether a typed SDK model has a field: by name, or, for a pydantic model, by its alias."""
    fields = getattr(cls, "model_fields", None)
    if isinstance(fields, dict):
        return name in fields or any(getattr(f, "alias", None) == name for f in fields.values())
    return any(name in _annotations(klass) for klass in getattr(cls, "__mro__", ()))


def value(obj: Any, name: str) -> Any:
    """A field of an SDK object (Stripe's, a pydantic model) or a dict, or None."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    try:
        return obj[name]
    except (KeyError, TypeError, IndexError, AttributeError):
        return getattr(obj, name, None)


def takes(func: Callable[..., object], *params: str) -> bool:
    """Whether a function or class takes each of these parameters, by name."""
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    return all(p in signature.parameters for p in params)
