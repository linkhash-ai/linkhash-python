"""The docs install every rail's SDK the same way: one block in the guide (Getting started's Install), copied into the
README word for word,
naming each SDK at the version the tests run against (pyproject.toml's x402 and rails groups, and AP2's pinned commit).
No public doc names another version of one, and the example apps pin the same versions, so a version bump that
leaves a doc or an app behind fails here. The library says what to install from one table, at the same pins."""

import re
import tomllib

from support.paths import PYTHON, README, REPO, guide_pages, guide_text
from support.values import present

BLOCK = re.compile(r"<!-- install:rails -->\n```bash\n(.*?)```\n<!-- /install:rails -->", re.S)
REQUIREMENT = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*(.*)$")  # name, [extras], version spec


def spec(requirement: str) -> tuple[str, str]:
    """(name, version spec) of a requirement line."""
    m = present(REQUIREMENT.match(requirement))
    return m.group(1), m.group(2)


def pinned() -> dict[str, str]:
    """{SDK: version spec} the tests run against; AP2's is its commit, as "@<sha>"."""
    project = tomllib.loads((PYTHON / "pyproject.toml").read_text())
    groups = project["dependency-groups"]
    pins = dict(spec(req) for req in groups["x402"] + groups["rails"])
    pins["ap2"] = "@" + project["tool"]["uv"]["sources"]["ap2"]["rev"]
    return pins


def installs(block: str) -> dict[str, str]:
    """{SDK: version spec} from a block's pip install lines."""
    found = {}
    for requirement in re.findall(r'^pip install "([^"]+)"', block, re.M):
        if " @ git+" in requirement:
            name, url = requirement.split(" @ ", 1)
            found[name] = "@" + url.rsplit("@", 1)[1]
        else:
            name, version = spec(requirement)
            found[name] = version
    return found


def test_the_library_says_to_install_each_sdk_at_the_version_the_tests_run_against():
    """Every "needs ...: pip install ..." the library says comes from one table (_adapters/_install.py), pinned as
    the tests run each SDK and the guide installs it. Catches a pin that moved without its hints."""
    from linkhash.provo._adapters import _install

    hints = installs("\n".join(_install.pip(name) for name in _install.PINS))
    pins = pinned()
    assert set(hints) == set(pins) - {"httpx"}, "every SDK the tests pin but httpx, which no hint names"
    assert hints == {name: pins[name] for name in hints}


def test_no_install_hint_in_the_library_is_written_by_hand():
    """Catches a hint that names an SDK without the table's pin, as each did before (pip install stripe)."""
    by_hand = [
        f"{f.relative_to(PYTHON)}:{n}"
        for f in sorted((PYTHON / "src" / "linkhash" / "provo").rglob("*.py"))
        if f.name != "_install.py"
        for n, line in enumerate(f.read_text().splitlines(), 1)
        if "pip install" in line
    ]
    assert by_hand == []


def public_docs():
    return [*guide_pages(), README, *(REPO / "examples").glob("*/README.md")]


def test_the_guide_installs_every_rail_s_sdk_at_the_version_the_tests_run_against():
    blocks = BLOCK.findall(guide_text())
    assert len(blocks) == 1, "one install block, in Getting started"
    assert installs(blocks[0]) == pinned()


def test_the_readme_installs_them_as_the_guide_does():
    assert BLOCK.findall(README.read_text()) == BLOCK.findall(guide_text())


def test_no_public_doc_names_another_version_of_a_rail_s_sdk():
    pins = pinned()
    sdks = "|".join(re.escape(name) for name in pins if name != "ap2")
    named = re.compile(rf"\b({sdks})(?:\[[^\]]*\])?(==|>=)([0-9][0-9.]*[0-9])")
    other = [
        f"{doc.relative_to(REPO)}: {m[0]}"
        for doc in public_docs()
        for m in named.finditer(doc.read_text())
        if m[2] + m[3] != pins[m[1]]
    ]
    assert other == []
    commits = {
        c for doc in public_docs() for c in re.findall(r"google-agentic-commerce/AP2@([0-9a-f]{7,40})", doc.read_text())
    }
    assert commits <= {pins["ap2"][1:]}


def test_the_example_apps_pin_what_the_library_is_tested_against():
    pins = pinned()
    for app in ("quickstart",):
        project = tomllib.loads((REPO / "examples" / app / "pyproject.toml").read_text())
        for requirement in project["project"]["dependencies"]:
            name, version = spec(requirement)
            if name in pins and name != "ap2":
                assert version == pins[name], f"examples/{app}: {requirement}"
        ap2 = project.get("tool", {}).get("uv", {}).get("sources", {}).get("ap2")
        assert ap2 is None or "@" + ap2["rev"] == pins["ap2"], f"examples/{app}: AP2 at {ap2}"
