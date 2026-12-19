"""Run the live tests (testnets and test modes) against the package as users get it.

    uv run python scripts/live_from_local_index.py            # every live test, every rail
    uv run python scripts/live_from_local_index.py -k httpx   # extra args go to pytest
    uv run python scripts/live_from_local_index.py tests/integration/live/test_x402_ton.py   # one file

It builds the packages (linkhash and linkhash-provo), starts a local PyPI server
(pypiserver, on 127.0.0.1) and publishes them to it (scripts/local_index.py),
installs `linkhash-provo` by name from it into a fresh environment, and runs the
live tests there. Those tests check that `provo` comes from that install, not from src/.

Needs the same wallet and key files as the live tests (see docs/testnets.md); a test without its keys skips. The
local index is checked first, so a package of the same name on PyPI is never
picked instead; everything else comes from PyPI.
"""

import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from local_index import run, serving

PROJECT = Path(__file__).resolve().parents[1]
LIVE_TESTS = ["tests/integration/live"]


def main(pytest_args):
    meta = tomllib.loads((PROJECT / "pyproject.toml").read_text())
    name = meta["project"]["name"]
    groups = meta["dependency-groups"]
    test_deps = groups["dev"] + groups["x402"] + groups["rails"]  # every rail's SDK (AP2's isn't on PyPI, nor needed)

    with serving() as index, tempfile.TemporaryDirectory(prefix="provo-live-") as tmp:
        venv = Path(tmp) / "venv"
        run("uv", "venv", "-q", "--python", sys.executable, venv)
        py = venv / "bin" / "python"
        # linkhash-provo, and linkhash under it, come from the local index only
        run("uv", "pip", "install", "-q", "--python", py, *index.install_args(), index.requirement(name), *test_deps)

        env = {**os.environ, "PROVO_LIVE_TESTNET": "1", "PROVO_EXPECT_INSTALLED": index.requirement(name)}
        env.pop("VIRTUAL_ENV", None)
        # test files given on the command line replace the default set
        paths = [a for a in pytest_args if a.startswith("tests/")]
        tests = [] if paths else LIVE_TESTS
        result = subprocess.run(
            [str(py), "-m", "pytest", *tests, "-v", "-s", "-p", "no:cacheprovider", *pytest_args],
            cwd=PROJECT,
            env=env,
        )
        return result.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
