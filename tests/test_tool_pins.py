"""CI, the release, scripts/check.sh and the pre-commit hooks run the same tools at the same exact versions: each tool
uvx runs is named at one version everywhere, uv itself is set to one version, and every action is pinned to a
commit. Catches a tool left unpinned (it would run whatever is newest that day) or bumped in one place only."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
FILES = [*WORKFLOWS, ROOT / "scripts" / "check.sh", ROOT / ".pre-commit-config.yaml"]

UVX = re.compile(r"\buvx\s+(?:--from\s+)?([^\s);]+)")  # the tool uvx runs: tool@version, or what --from installs
PINNED = re.compile(r"([A-Za-z0-9_.-]+)@(\d+(?:\.\d+)+)")


def code(f: Path) -> str:
    """A file's lines, comments left out."""
    return "\n".join(line for line in f.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))


def tools() -> list[tuple[str, str]]:
    """(file, what uvx is given) for each uvx run in the files."""
    return [(f.name, m.group(1)) for f in FILES for m in UVX.finditer(code(f))]


def test_every_tool_uvx_runs_is_pinned_to_an_exact_version():
    unpinned = [(f, tool) for f, tool in tools() if not PINNED.fullmatch(tool)]
    assert unpinned == []


def test_each_tool_has_one_version_everywhere():
    versions: dict[str, set[str]] = {}
    for _, tool in tools():
        if m := PINNED.fullmatch(tool):
            versions.setdefault(m.group(1), set()).add(m.group(2))
    assert {"ruff", "pyright", "pip-audit", "detect-secrets", "twine"} <= set(versions)
    assert {tool: v for tool, v in versions.items() if len(v) > 1} == {}


def test_uv_is_one_version_in_every_workflow():
    found = {v for f in WORKFLOWS for v in re.findall(r'^\s+version: "([^"]+)"', f.read_text(encoding="utf-8"), re.M)}
    assert len(found) == 1 and re.fullmatch(r"\d+\.\d+\.\d+", next(iter(found))), found


def test_every_action_is_pinned_to_a_commit_with_its_version_beside_it():
    uses = [(f.name, line.strip()) for f in WORKFLOWS for line in f.read_text(encoding="utf-8").splitlines()]
    actions = [(f, line) for f, line in uses if re.match(r"-?\s*uses:\s+[^.\s]", line)]
    assert actions, "the workflows use actions"
    loose = [(f, line) for f, line in actions if not re.search(r"@[0-9a-f]{40} # v\d", line)]
    assert loose == []
