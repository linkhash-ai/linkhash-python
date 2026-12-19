"""Where things are in the repository, for the tests."""

from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
PYTHON = TESTS.parent  # the package's project: pyproject.toml, src/, scripts/
REPO = PYTHON.parents[1]
DOCS = REPO / "docs"  # the developer guide: its map (README.md), a page per topic, and rails/, a page per rail
README = PYTHON / "README.md"
SPECS = REPO / "specs"
SCRIPTS = PYTHON / "scripts"


def guide_pages() -> list[Path]:
    """The guide's pages: its map first, then each page by its path."""
    return sorted(DOCS.rglob("*.md"), key=lambda page: (page != DOCS / "README.md", page.as_posix()))


def guide_text() -> str:
    """Every page of the guide as one text: each example, config and marker appears once across them all."""
    return "\n".join(page.read_text() for page in guide_pages())
