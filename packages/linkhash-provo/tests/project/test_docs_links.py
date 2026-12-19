"""The guide's pages link to each other, and the READMEs link into them: every relative link names a
file that's there, and every #anchor a heading on that page (GitHub's anchors), so a heading renamed or a page moved
breaks this test, not a reader's link."""

import re
from pathlib import Path

from support.paths import PYTHON, REPO, guide_pages

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
FENCE = re.compile(r"^```.*?^```", re.S | re.M)
CODE = re.compile(r"`[^`\n]*`")


def anchors(page: Path) -> set[str]:
    """GitHub's anchor for each heading on a page (a repeated one gets -1, -2, ...)."""
    seen: dict[str, int] = {}
    found = set()
    for heading in re.findall(r"^#{1,6} (.+)$", FENCE.sub("", page.read_text()), re.M):
        slug = re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        if slug in seen:
            seen[slug] += 1
            slug = f"{slug}-{seen[slug]}"
        else:
            seen[slug] = 0
        found.add(slug)
    return found


def broken(page: Path) -> list[str]:
    """Each relative link on a page whose file, or whose heading on that file, isn't there."""
    problems = []
    text = FENCE.sub("", page.read_text())
    for target in LINK.findall(CODE.sub("", text)):
        if re.match(r"^(https?|mailto):", target):
            continue
        path, _, anchor = target.partition("#")
        linked = (page.parent / path).resolve() if path else page
        if not linked.exists():
            problems.append(f"{target}: no such file")
        elif anchor and linked.suffix == ".md" and anchor not in anchors(linked):
            problems.append(f"{target}: no such heading")
    return problems


def test_every_link_in_the_guide_and_into_it_resolves():
    docs = [
        *guide_pages(),
        PYTHON / "README.md",
        REPO / "packages" / "linkhash-provo-sdk-check" / "README.md",
        *(REPO / "examples").glob("*/README.md"),
    ]
    problems = {str(page.relative_to(REPO)): broken(page) for page in docs}
    assert {page: found for page, found in problems.items() if found} == {}


def test_a_link_to_a_missing_heading_or_page_is_reported(tmp_path):
    """The check itself: a link to a heading that isn't on the page, or to a page that isn't there, is reported,
    and a link to a heading that is, isn't."""
    page = tmp_path / "page.md"
    page.write_text("# Title\n\n## A part\n\n[ok](#a-part) [gone](#not-here) [missing](other.md)\n")
    assert broken(page) == ["#not-here: no such heading", "other.md: no such file"]
