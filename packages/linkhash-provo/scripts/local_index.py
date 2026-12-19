"""A local PyPI index holding this repository's packages (linkhash, linkhash-provo and
linkhash-provo-sdk-check), built as users get them.

    uv run python scripts/local_index.py             # build all three, serve them, and wait (Ctrl-C stops it)
    uv run python scripts/local_index.py --port 8765
    uv run python scripts/local_index.py --also ../other/pkg-a --also ../other/pkg-b   # and projects built on them

For testing changes not yet released with anything that installs the packages by name: another project, a fresh
environment, the live tests (scripts/live_from_local_index.py uses `serving()` here). It builds each package's
wheel and source package, starts pypiserver on 127.0.0.1, and publishes them to it with `uv publish`. Nothing
leaves this machine. `--also <folder>` (as often as needed) builds and serves another project beside them, after
them: one that depends on these packages by name, so that it can be installed by name too.

Install from it with the local index checked first, so a package of the same name on PyPI is never picked
instead, and everything else comes from PyPI:

    uv pip install --index-url https://pypi.org/simple --extra-index-url http://127.0.0.1:8765/simple \\
        --index-strategy first-index linkhash-provo==0.1.0
"""

import argparse
import contextlib
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2]
PROJECTS = (PACKAGES / "linkhash", PACKAGES / "linkhash-provo", PACKAGES / "linkhash-provo-sdk-check")  # in order
PYPISERVER = "pypiserver==2.4.2"
PYPI = "https://pypi.org/simple"


@dataclass(frozen=True)
class LocalIndex:
    url: str  # http://127.0.0.1:<port>
    versions: dict[str, str]  # each package it holds -> its version

    @property
    def simple(self) -> str:
        return f"{self.url}/simple"

    def install_args(self) -> list[str]:
        """`uv pip install` arguments that take this repository's packages from here and the rest from PyPI. uv
        checks --extra-index-url before --index-url, and stops at the first index that has a package."""
        return ["--index-url", PYPI, "--extra-index-url", self.simple, "--index-strategy", "first-index"]

    def requirement(self, name: str) -> str:
        return f"{name}=={self.versions[name]}"


def run(*cmd, **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for(url: str, seconds: float = 90) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"the local index didn't start: {url}")


@contextlib.contextmanager
def serving(port: int | None = None, also: tuple[Path, ...] = ()) -> Iterator[LocalIndex]:
    """The three packages, and the projects in `also` after them, built and published to a local index, for as long as
    the block runs."""
    projects = (*PROJECTS, *(Path(p).resolve() for p in also))
    versions = {}
    for project in projects:
        meta = tomllib.loads((project / "pyproject.toml").read_text())["project"]
        versions[meta["name"]] = meta["version"]
    with tempfile.TemporaryDirectory(prefix="linkhash-index-") as tmp:
        dist, held = Path(tmp) / "dist", Path(tmp) / "packages"
        held.mkdir()
        for project in projects:
            run("uv", "build", "-q", "--out-dir", dist, project)
        index = LocalIndex(f"http://127.0.0.1:{port or free_port()}", versions)
        # -a . -P . : no upload auth, fine on loopback for a throwaway index
        serve = ["pypi-server", "run", "-i", "127.0.0.1", "-p", index.url.rsplit(":", 1)[1], "-a", ".", "-P", ".", held]
        server = subprocess.Popen(
            ["uvx", "-q", "--from", PYPISERVER, *(str(a) for a in serve)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_for(f"{index.simple}/")
            files = [*sorted(dist.glob("*.whl")), *sorted(dist.glob("*.tar.gz"))]
            run("uv", "publish", "--publish-url", f"{index.url}/", "--username", "provo", "--password", "local", *files)
            for name in versions:
                _wait_for(f"{index.simple}/{name}/")
            yield index
        finally:
            server.terminate()
            server.wait(timeout=10)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8765, help="the port on 127.0.0.1 (default 8765)")
    parser.add_argument(
        "--also",
        type=Path,
        action="append",
        default=[],
        metavar="FOLDER",
        help="another project to build and serve beside these, one that depends on them (repeat for more)",
    )
    args = parser.parse_args(argv)
    with serving(args.port, tuple(args.also)) as index:
        wanted = " ".join(index.requirement(name) for name in index.versions)
        print(f"\nserving {wanted} at {index.simple}/ (Ctrl-C stops it). Install with:\n")
        print(f"  uv pip install {' '.join(index.install_args())} {index.requirement('linkhash-provo')}\n", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
