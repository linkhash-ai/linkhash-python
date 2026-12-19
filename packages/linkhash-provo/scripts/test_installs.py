"""Run the library's tests once per install: no optional SDK, each rail's SDKs alone, some together, and everything.

    uv run python scripts/test_installs.py              # every install
    uv run python scripts/test_installs.py x402 mpp     # the installs named
    uv run python scripts/test_installs.py --list       # what each one installs

Each install is a fresh environment with only the library and linkhash under it (editable, from src/), pytest, and that
install's SDKs, at the versions pyproject.toml's groups pin (AP2's from its GitHub source, with the project's
overrides). Every test either runs there or skips, saying which SDK it needs. An install passes when no test fails or
errors (an import of a missing SDK at collection is an error), and the tests of each rail it installed ran rather than
skipped: so the flows of the rails installed are exercised with nothing else there. Offline, like the default test run
(live tests skip without PROVO_LIVE_TESTNET). The environments are kept under .installs/ (git-ignored): a rerun
reinstalls only what's missing.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
CORE = PROJECT.parent / "linkhash"  # the package the library depends on, installed beside it from its own src/
HOME = PROJECT / ".installs"

# Each install: the packages it adds (by name, pinned from pyproject.toml's groups), and the tests that must run
# there rather than skip (the rails it installed): a folder, a file, or one test (file::name). "none" is the library
# alone: its core runs everywhere. Each rail's page of the guide runs on its rail's install alone (its tests in
# tests/integration/guide); with Stripe's tokens, ACP and UCP add stripe-python.
INSTALLS = {
    "none": (
        (),
        (
            "tests/unit/core",
            "tests/integration/guide/test_guide::test_the_capabilities_table_is_what_the_rails_page_shows",
        ),
    ),
    "x402": (
        ("x402",),
        (
            "tests/unit/rails/x402",
            "tests/integration/guide/test_guide::test_every_example_runs_as_a_file",
            "tests/integration/guide/test_guide::test_getting_started_s_examples_run_on_its_config",
            "tests/integration/guide/test_guide_production.py",
        ),
    ),
    "mpp": (
        ("pympp",),
        (
            "tests/unit/rails/mpp",
            "tests/integration/guide/test_guide_mpp::test_the_mpp_page_s_examples_run",
            "tests/integration/guide/test_guide_mpp::test_the_mpp_config_example_runs",
            "tests/integration/guide/test_guide_mpp::test_the_session_example_runs",
        ),
    ),
    "acp": (
        ("httpx",),
        ("tests/unit/rails/acp", "tests/integration/guide/test_guide_acp::test_the_acp_page_s_examples_run"),
    ),
    "acp-stripe": (
        ("httpx", "stripe"),
        ("tests/integration/guide/test_guide_acp::test_the_acp_page_s_stripe_examples_run",),
    ),
    "ucp": (
        ("httpx", "ucp-sdk", "mcp"),
        (
            "tests/unit/rails/ucp",
            "tests/integration/guide/test_guide_ucp::test_the_ucp_page_s_examples_run",
            "tests/integration/guide/test_guide_ucp::test_the_ucp_page_s_mcp_examples_run",
        ),
    ),
    "ucp-stripe": (
        ("httpx", "ucp-sdk", "stripe"),
        ("tests/integration/guide/test_guide_ucp::test_the_ucp_page_s_stripe_examples_run",),
    ),
    "ucp-ap2": (
        ("httpx", "ucp-sdk", "ap2"),
        ("tests/unit/rails/ucp", "tests/unit/mandates", "tests/integration/guide/test_guide_mandates.py"),
    ),
    "stripe": (
        ("stripe",),
        (
            "tests/unit/rails/card/test_stripe.py",
            "tests/integration/guide/test_guide_cards::test_the_stripe_cards_examples_run",
            "tests/integration/guide/test_guide_cards::test_the_stripe_cards_config_issue_and_resolve_examples_run",
        ),
    ),
    "lithic": (
        ("lithic",),
        (
            "tests/unit/rails/card/test_lithic.py",
            "tests/integration/guide/test_guide_cards::test_the_lithic_cards_examples_run",
        ),
    ),
    "x402-mpp": (
        ("x402", "pympp"),
        (
            "tests/unit/rails/x402",
            "tests/unit/rails/mpp",
            "tests/integration/guide/test_guide_mpp::test_a_seller_that_may_speak_x402_or_mpp",
            "tests/integration/guide/test_guide_channels.py",
        ),
    ),
    "all": (
        ("x402", "pympp", "stripe", "lithic", "httpx", "mcp", "ucp-sdk", "ap2"),
        ("tests/unit", "tests/integration/guide"),
    ),
}


def _name(requirement: str) -> str:
    """A requirement's distribution name: what's before its extras, version or URL."""
    for stop in "[=<>!~ @;":
        requirement = requirement.split(stop, 1)[0]
    return requirement.strip().lower()


def _pins() -> tuple[dict, list, list]:
    """({name: requirement} from the project's dependency groups, the dev group, the override requirements)."""
    meta = tomllib.loads((PROJECT / "pyproject.toml").read_text())
    groups, sources = meta["dependency-groups"], meta["tool"]["uv"].get("sources", {})
    pins = {}
    for group, requirements in groups.items():
        if group == "dev":
            continue
        for r in requirements:
            source = sources.get(_name(r))
            if source and "git" in source:  # AP2's SDK: not on PyPI, so from its GitHub source, at its revision
                r = f"{_name(r)} @ git+{source['git']}@{source['rev']}"
            pins[_name(r)] = r
    return pins, groups["dev"], meta["tool"]["uv"].get("override-dependencies", [])


def _environment(name: str, packages, pins, dev, overrides) -> Path:
    """The install's environment: made once, then reused while its requirements stay the same (a pin moved: made
    again)."""
    venv = HOME / name
    python = venv / "bin" / "python"
    wanted = [*dev, *(pins[p] for p in packages)]
    made_for = venv / "requirements.txt"
    if not python.exists() or not made_for.exists() or made_for.read_text() != "\n".join(wanted):
        shutil.rmtree(venv, ignore_errors=True)
        subprocess.run(["uv", "venv", "-q", "--python", sys.executable, str(venv)], check=True)
        extra = []
        if overrides:
            (venv / "overrides.txt").write_text("\n".join(overrides) + "\n")
            extra = ["--overrides", str(venv / "overrides.txt")]
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "-q",
                "--python",
                str(python),
                *extra,
                "-e",
                str(CORE),
                "-e",
                str(PROJECT),
                *wanted,
            ],
            check=True,
        )
        made_for.write_text("\n".join(wanted))
    return python


def _results(xml: Path) -> list[tuple[str, str]]:
    """(the test's path and name, its result: passed, failed, error or skipped) from pytest's JUnit XML."""
    out = []
    for case in ET.parse(xml).getroot().iter("testcase"):
        where = (case.get("classname") or "").replace(".", "/") + "::" + (case.get("name") or "")
        tags = {child.tag for child in case}
        result = next((t for t in ("error", "failure", "skipped") if t in tags), "passed")
        out.append((where, {"failure": "failed"}.get(result, result)))
    return out


def _ran(results, prefix: str) -> int:
    """How many of the tests under prefix (a folder or a file) passed."""
    path = prefix.removesuffix(".py")
    return sum(1 for where, result in results if where.startswith(path) and result == "passed")


def run(name: str, pins, dev, overrides) -> bool:
    packages, required = INSTALLS[name]
    python = _environment(name, packages, pins, dev, overrides)
    xml = HOME / name / "results.xml"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PROVO_")}  # offline: no live test, no config
    subprocess.run(
        [
            str(python),
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--continue-on-collection-errors",
            f"--junitxml={xml}",
        ],
        cwd=PROJECT,
        env=env,
        capture_output=True,
    )
    results = _results(xml) if xml.exists() else []
    bad = [(where, result) for where, result in results if result in ("failed", "error")]
    counts = {r: sum(1 for _, x in results if x == r) for r in ("passed", "failed", "error", "skipped")}
    missing = [p for p in required if _ran(results, p) == 0]
    ok = bool(results) and not bad and not missing
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {', '.join(f'{n} {r}' for r, n in counts.items() if n)}")
    for where, result in bad[:25]:
        print(f"     {result}: {where}")
    for prefix in missing:
        print(f"     didn't run: {prefix} (skipped or missing)")
    return ok


def main(argv) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("installs", nargs="*", help=f"some of {', '.join(INSTALLS)} (default: every one)")
    parser.add_argument("--list", action="store_true", help="say what each install adds, and stop")
    parser.add_argument("--fresh", action="store_true", help="make each environment again")
    args = parser.parse_args(argv)
    unknown = sorted(set(args.installs) - set(INSTALLS))
    if unknown:
        parser.error(f"unknown install {', '.join(unknown)}: one of {', '.join(INSTALLS)}")
    pins, dev, overrides = _pins()
    if args.list:
        for name, (packages, required) in INSTALLS.items():
            print(f"{name}: {', '.join(pins[p] for p in packages) or 'the library alone'}; runs {', '.join(required)}")
        return 0
    names = args.installs or list(INSTALLS)
    if args.fresh:
        for name in names:
            shutil.rmtree(HOME / name, ignore_errors=True)
    failed = [name for name in names if not run(name, pins, dev, overrides)]
    print(
        f"\n{len(names) - len(failed)} of {len(names)} installs pass"
        + (f"; failing: {', '.join(failed)}" if failed else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
