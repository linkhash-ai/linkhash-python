"""The release check (scripts/release_version.py): on this repository as it is, on a tag that doesn't match, and
on changelogs that do and don't record the release."""

import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_version.py"
_spec = importlib.util.spec_from_file_location("release_version", SCRIPT)
assert _spec is not None and _spec.loader is not None
release_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_version)


def released(tag: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), tag], capture_output=True, text=True, check=False)


def version() -> str:
    with (ROOT / "packages" / "linkhash" / "pyproject.toml").open("rb") as f:
        return tomllib.load(f)["project"]["version"]


def changelog(heading: str) -> str:
    return f"# Changelog\n\n{heading}\n\n### Added\n\n- Everything.\n\n[0.1.0]: https://example.test/v0.1.0\n"


def test_the_repository_s_own_version_can_be_released_once_its_changelog_dates_it():
    """The three distributions agree on their version and pin each other at it; with its changelog section dated,
    nothing else stands in the way."""
    v = version()
    assert release_version.problems(f"v{v}", changelog(f"## [{v}] - 2027-01-15")) == []
    said = released(f"v{v}")
    on_file = release_version.undated(v, (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert said.returncode == (1 if on_file else 0), said.stdout
    if on_file:  # until the release, its section says Unreleased: that alone is what's refused
        assert said.stdout.splitlines() == on_file


def test_a_tag_for_another_version_or_not_a_version_is_refused():
    other = released("v99.0.0")
    assert other.returncode == 1
    assert "linkhash is version" in other.stdout and "doesn't pin linkhash==99.0.0" in other.stdout
    assert "CHANGELOG.md has no section for 99.0.0" in other.stdout
    assert released("0.1.0").returncode == 1
    assert released("").returncode == 1


def test_a_changelog_records_the_release_only_with_its_section_dated():
    dated = release_version.undated
    assert dated("0.1.0", changelog("## [0.1.0] - 2027-01-15")) == []
    assert dated("0.1.0", changelog("## [0.1.0] - Unreleased")) == [
        "CHANGELOG.md's section for 0.1.0 is dated 'Unreleased': give the release's day, YYYY-MM-DD"
    ]
    assert dated("0.1.0", changelog("## [0.1.0] - 2027-13-01"))  # no such day
    assert dated("0.1.0", changelog("## [0.1.0] - 15/01/2027"))  # not YYYY-MM-DD
    assert dated("0.1.0", changelog("## [0.1.0]"))  # no date at all
    assert dated("0.1.0", changelog("## [0.1.1] - 2027-01-15")) == [
        "CHANGELOG.md has no section for 0.1.0: ## [0.1.0] - YYYY-MM-DD"
    ]
    assert dated("0.1.0", changelog("## [0.1.0] - 2027-01-15").replace("## [", "### [")) != []  # a heading of its own
