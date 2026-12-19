"""The refusals an SDK's client can make, by their wording: the message of each error its client's source creates
(an f-string, a concatenation or a .format() with {} for what it fills in). Provo reads a refusal by its words, so
a newer SDK that words one these don't hold is reported for review. A message built in a variable first isn't read."""

from __future__ import annotations

import ast
from functools import cache
from typing import TYPE_CHECKING

from . import _read

if TYPE_CHECKING:
    from linkhash.provo import ErrorCode


def _text(node: ast.expr) -> str | None:
    """The wording of a message argument, with {} for each value it fills in; None when it isn't one."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        return None if left is None and right is None else (left or "{}") + (right or "{}")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return _text(node.left)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return _text(node.func.value)
    return None


def read_as(code: ErrorCode, reason: str) -> str:
    """What Provo records for a refusal it reads as (code, reason)."""
    if code.value == "policy_denied":
        return f"recorded as policy_blocked: {reason}"
    if code.value == "validation_failed":
        return "recorded as failed, validation_failed (Provo's default): check it isn't a limit of yours, or can't pay"
    return f"recorded as failed, {code.value}: {reason}"


@cache
def refusals(package: str, where: tuple[str, ...], classes: tuple[str, ...] = ()) -> frozenset[str]:
    """The wording of each error the package's source creates with a message, in files whose path has one of where:
    of the classes named, or of any class whose name ends in Error."""
    found = set()
    for f, tree in _read.package_trees(package):
        if not any(w in f for w in where):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name in classes if classes else name.endswith("Error"):
                text = _text(node.args[0])
                if text and text.replace("{}", "").strip():
                    found.add(text)
    return frozenset(found)
