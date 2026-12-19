"""Check a rail adapter's outcome mapping against the Payment Outcome Vocabulary's reference vectors.

A vector file (specs/pov-vectors/<rail>.json) holds a rail's events and the outcome each must map to, taken from the
mapping tables in section 10 of specs/provo-outcome-vocabulary.md. The mapping is any function that takes one event
(a dict) and returns an `Outcome`, or an outcome object as a dict with `railReference` and `amountSettled` beside its
fields. Each outcome must be one the vocabulary allows and hold every field its vector expects.

    provo pov-conformance linkhash.provo.rails.x402:pov_outcome specs/pov-vectors/x402.json
    python -m linkhash.provo.conformance my_adapter.outcomes:to_pov vectors.json

It prints each vector that fails, then how many passed. It exits 0 when all pass, 1 when one fails, and 2 when the
mapping or a file can't be read, or the mapping needs a package that isn't installed. `--registry` prints the
vocabulary's registry as JSON.
"""

from __future__ import annotations

import argparse
import copy
import importlib
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .spec.outcome import Outcome
from .spec.pov_registry import registry

__all__ = [
    "Result",
    "add_arguments",
    "as_outcome",
    "check",
    "command",
    "load_mapping",
    "load_vectors",
    "main",
    "run",
]


@dataclass(frozen=True)
class Result:
    """One vector's result.

    Attributes:
        name: The vector's name.
        problem: What is wrong, or None when it passes.
    """

    name: str
    problem: str | None = None

    @property
    def ok(self) -> bool:
        """Whether the vector passed."""
        return self.problem is None


def load_mapping(path: str) -> Callable[[dict], object]:
    """Import the mapping function named "package.module:function". Raises ValueError when there is none.

    Args:
        path: The function's import path, "package.module:function".
    """
    module, _, name = path.partition(":")
    if not module or not name:
        raise ValueError(f"name the mapping as package.module:function, not {path!r}")
    try:
        found = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as e:
        raise ValueError(f"can't load {path}: {e}") from e
    if not callable(found):
        raise ValueError(f"{path} isn't a function")
    return found


def load_vectors(path: str | Path) -> dict:
    """Read a vector file. Raises ValueError when it can't be read or isn't a vector file.

    Args:
        path: The vector file's path.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"can't read the vectors {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("vectors"), list):
        raise ValueError(f"{path} isn't a vector file: {{'rail', 'vectors': [...]}}")
    return data


def as_outcome(value: object) -> dict:
    """Return an outcome as a dict, with `railReference` and `amountSettled` beside its fields.

    Args:
        value: What the mapping returned: an `Outcome`, or a dict.
    """
    if isinstance(value, Outcome):
        d = value.to_dict()
        d["railReference"] = value.rail_reference
        d["amountSettled"] = value.amount_settled.to_dict() if value.amount_settled is not None else None
        return d
    if isinstance(value, dict):
        return value
    raise TypeError(f"a mapping returns a POV outcome (a dict, or an Outcome), not a {type(value).__name__}")


def check(mapping: Callable[[dict], object], vectors: dict) -> list[Result]:
    """Run a mapping on each vector and return the results, in order.

    Args:
        mapping: The function from one rail event to its outcome.
        vectors: A vector file's content, as `load_vectors()` reads it.

    Raises:
        ValueError: The mapping needs a package that isn't installed: it can't be run, which isn't a failure.
    """
    results = []
    for n, v in enumerate(vectors["vectors"], 1):
        name = str(v.get("name") or f"vector {n}")
        try:
            got = as_outcome(mapping(copy.deepcopy(v["event"])))
        except ImportError as e:
            raise ValueError(f"can't run the mapping: {e}") from e
        except Exception as e:  # the adapter's: reported as this vector's failure
            results.append(Result(name, f"the mapping raised {type(e).__name__}: {e}"))
            continue
        results.append(Result(name, _allowed(got) or _matches(v.get("expected") or {}, got)))
    return results


def _allowed(got: dict) -> str | None:
    """Return why the vocabulary doesn't allow the outcome, or None."""
    try:
        Outcome.from_dict(got)
    except (ValueError, KeyError, TypeError) as e:
        return f"an outcome POV doesn't allow: {e}"
    return None


def _matches(expected: dict, got: dict, where: str = "") -> str | None:
    """Return the first field of `expected` that `got` doesn't hold, or None."""
    for key, want in expected.items():
        at = f"{where}{key}"
        have = got.get(key) if isinstance(got, dict) else None
        if isinstance(want, dict) and isinstance(have, dict):
            found = _matches(want, have, f"{at}.")
            if found:
                return found
        elif have != want:
            return f"{at} is {have!r}, expected {want!r}"
    return None


def run(mapping_path: str, vector_paths: list[str], out: TextIO | None = None) -> int:
    """Check a mapping against each vector file, print what fails, and return the exit status (0 when all pass).

    Args:
        mapping_path: The mapping's import path, "package.module:function".
        vector_paths: The vector files' paths.
        out: Where to print, standard output by default.
    """
    out = out or sys.stdout
    mapping = load_mapping(mapping_path)
    failed = passed = 0
    for path in vector_paths:
        vectors = load_vectors(path)
        for r in check(mapping, vectors):
            if r.ok:
                passed += 1
            else:
                failed += 1
                print(f"FAIL {vectors.get('rail', path)}: {r.name}: {r.problem}", file=out)
    print(f"{passed} passed, {failed} failed", file=out)
    return 1 if failed else 0


def add_arguments(p: argparse.ArgumentParser) -> None:
    """Add the command's arguments to a parser.

    Args:
        p: The parser, such as `provo`'s subcommand parser.
    """
    p.add_argument("mapping", metavar="MODULE:FUNCTION", nargs="?", help="the adapter's mapping, by import path")
    p.add_argument("vectors", metavar="VECTORS.json", nargs="*", help="the vector files to check it against")
    p.add_argument("--registry", action="store_true", help="print POV's registry as JSON, and check nothing")


def command(args: argparse.Namespace, out: TextIO | None = None) -> int:
    """Run `provo pov-conformance` (or `python -m linkhash.provo.conformance`) with parsed arguments.

    Args:
        args: The arguments `add_arguments()` added, parsed.
        out: Where to print, standard output by default.
    """
    out = out or sys.stdout
    if args.registry:
        print(json.dumps(registry(), indent=2), file=out)
        return 0
    if not args.mapping or not args.vectors:
        print("give the mapping (MODULE:FUNCTION) and at least one VECTORS.json", file=sys.stderr)
        return 2
    try:
        return run(args.mapping, args.vectors, out)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return its exit code.

    Args:
        argv: The arguments, without the program's name; the process's own by default.
    """
    p = argparse.ArgumentParser(prog="pov-conformance", description="Check a rail adapter against POV's vectors.")
    add_arguments(p)
    return command(p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
