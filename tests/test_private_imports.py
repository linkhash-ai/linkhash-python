"""No distribution imports another's private modules or names: linkhash-provo uses linkhash.core's public names
only, and provo-sdk-check linkhash.provo's. Within one distribution, private modules are its own to share."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# each distribution's source folder -> the top-level module it owns
OWNS = {
    ROOT / "packages" / "linkhash" / "src": "linkhash.core",
    ROOT / "packages" / "linkhash-provo" / "src": "linkhash.provo",
    ROOT / "packages" / "linkhash-provo-sdk-check" / "src": "provo_sdk_check",
}


def _private(part: str) -> bool:
    return part.startswith("_") and not (part.startswith("__") and part.endswith("__"))


def _imported(tree: ast.Module) -> list[tuple[str, list[str]]]:
    """(module, names) for every absolute import in a module: `import a.b` gives ("a.b", [])."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.module, [alias.name for alias in node.names]))
        elif isinstance(node, ast.Import):
            found.extend((alias.name, []) for alias in node.names)
    return found


def _foreign_private(module: str, names: list[str], own: str) -> bool:
    """Whether this import reaches a private module or name of a distribution other than `own`."""
    others = [top for top in OWNS.values() if top != own]
    if not any(module == top or module.startswith(top + ".") for top in others):
        return False
    return any(_private(part) for part in module.split(".")) or any(_private(name) for name in names)


def test_no_distribution_imports_another_s_private_modules() -> None:
    bad = []
    for src, own in OWNS.items():
        for path in sorted(src.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for module, names in _imported(tree):
                if _foreign_private(module, names, own):
                    bad.append(f"{path.relative_to(ROOT).as_posix()}: {module} {names or ''}".rstrip())
    assert not bad, "imports of another distribution's private parts:\n" + "\n".join(bad)


def test_the_check_sees_a_private_import_and_lets_a_public_one_through() -> None:
    assert _foreign_private("linkhash.provo._adapters", ["PINS"], "provo_sdk_check")
    assert _foreign_private("linkhash.provo", ["_install"], "provo_sdk_check")
    assert _foreign_private("linkhash.core.vault._vault_keys", [], "linkhash.provo")
    assert not _foreign_private("linkhash.provo.sdk_tables", ["tested_version"], "provo_sdk_check")
    assert not _foreign_private("linkhash.provo._adapters", ["PINS"], "linkhash.provo")  # its own
    assert not _foreign_private("json", ["_default_decoder"], "linkhash.provo")  # not a distribution of ours
