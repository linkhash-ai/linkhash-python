"""Checks, before a release is published, that the tag being released names the version all three distributions
carry, that each pins the one beneath it at that same version (they are released together, at one version), and
that CHANGELOG.md has that version's section, dated: ## [0.1.0] - 2027-01-15.

    python scripts/release_version.py v0.1.0

Exits 0 when they agree; otherwise says what differs and exits 1.
"""

import re
import sys
import tomllib
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
PINS = {  # each distribution, and the one it pins exactly
    "linkhash": None,
    "linkhash-provo": "linkhash",
    "linkhash-provo-sdk-check": "linkhash-provo",
}


def project(name: str) -> dict:
    """The [project] table of a distribution's pyproject.toml."""
    with (ROOT / "packages" / name / "pyproject.toml").open("rb") as f:
        return tomllib.load(f)["project"]


def pinned(dependencies: list[str], name: str) -> str | None:
    """The exact version a list of dependencies pins name at (name==X), or None if it doesn't pin it exactly."""
    for dependency in dependencies:
        found = re.fullmatch(rf"{re.escape(name)}\s*==\s*([^\s;,]+)", dependency.strip())
        if found:
            return found.group(1)
    return None


def undated(version: str, changelog: str) -> list[str]:
    """What keeps a changelog from recording this release: empty when it has the version's section, dated with a
    real day (## [0.1.0] - 2027-01-15), as Keep a Changelog writes it."""
    heading = re.search(rf"^## \[{re.escape(version)}\] - (.*)$", changelog, re.M)
    if heading is None:
        return [f"CHANGELOG.md has no section for {version}: ## [{version}] - YYYY-MM-DD"]
    when = heading.group(1).strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", when):
            date.fromisoformat(when)
            return []
    except ValueError:
        pass
    return [f"CHANGELOG.md's section for {version} is dated {when!r}: give the release's day, YYYY-MM-DD"]


def problems(tag: str, changelog: str | None = None) -> list[str]:
    """What keeps this tag from being released: empty when the tag, the versions, the pins and the changelog
    (CHANGELOG.md's, unless one is given) agree."""
    if not tag.startswith("v"):
        return [f"the tag {tag!r} isn't v<version>"]
    version, said = tag[1:], []
    for name, beneath in PINS.items():
        found = project(name)
        if found["version"] != version:
            said.append(f"{name} is version {found['version']}, not {version}")
        if beneath is not None and pinned(found.get("dependencies", []), beneath) != version:
            said.append(f"{name} doesn't pin {beneath}=={version}")
    return said + undated(version, CHANGELOG.read_text(encoding="utf-8") if changelog is None else changelog)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    said = problems(argv[1])
    for problem in said:
        print(problem)
    if not said:
        print(f"{argv[1]}: all three at {argv[1][1:]}, pinned to each other, dated in CHANGELOG.md")
    return 1 if said else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
