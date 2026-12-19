"""Before an upload: compare the built files with those PyPI already has for the same version.

    python3 scripts/published_files.py dist

A file PyPI already has, with the same sha256, is taken out of the folder: it was published by an earlier run of this
release (a rerun after a partial upload), so it isn't uploaded again. A file PyPI has under the same name with another
sha256 stops the release: PyPI never replaces a file, so the release would mix files built from two commits. What is
left in the folder is what to upload. When GITHUB_OUTPUT is set (in a workflow), it records upload=true or false.
PYPI_JSON_API sets another index's JSON API (the tests' stand-in); PyPI's is the default.

Standard library only: the publish job runs it with the runner's own Python, before anything is installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

PYPI = "https://pypi.org/pypi"


def project_and_version(filename: str) -> tuple[str, str]:
    """A distribution file's project and version, from its name: `linkhash_provo-0.1.0-py3-none-any.whl` or
    `linkhash_provo-0.1.0.tar.gz` gives ("linkhash-provo", "0.1.0")."""
    stem = filename.removesuffix(".tar.gz").removesuffix(".whl")
    name, version = stem.split("-")[:2]
    return re.sub(r"[-_.]+", "-", name).lower(), version


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def on_pypi(project: str, version: str, api: str = PYPI) -> dict[str, str]:
    """{filename: sha256} of the files PyPI has for this version of the project: none when it has no such version."""
    try:
        with urllib.request.urlopen(f"{api}/{project}/{version}/json", timeout=30) as reply:
            release = json.load(reply)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}
        raise
    return {f["filename"]: f["digests"]["sha256"] for f in release.get("urls", [])}


def compare(built: dict[str, str], published: dict[str, str]) -> tuple[list[str], list[str]]:
    """(the built files PyPI already has, identical; the built files PyPI has with other contents), by filename."""
    same = sorted(name for name, digest in built.items() if published.get(name) == digest)
    differ = sorted(name for name, digest in built.items() if name in published and published[name] != digest)
    return same, differ


def main(argv: list[str]) -> int:
    folder = Path(argv[0]) if argv else Path("dist")
    files = sorted(p for p in folder.iterdir() if p.name.endswith((".whl", ".tar.gz")))
    if not files:
        print(f"::error::no distributions in {folder}")
        return 1
    built = {p.name: sha256_of(p) for p in files}
    published: dict[str, str] = {}
    for project, version in sorted({project_and_version(p.name) for p in files}):
        published.update(on_pypi(project, version, os.environ.get("PYPI_JSON_API", PYPI)))
    same, differ = compare(built, published)
    for name in differ:
        print(f"::error::PyPI already has {name} with other contents ({published[name]}, built {built[name]})")
    if differ:
        print("Nothing was uploaded. Release a new version: PyPI never replaces a file.")
        return 1
    for name in same:
        print(f"already on PyPI, identical: {name}")
        (folder / name).unlink()
    left = [p.name for p in files if p.name not in same]
    print("to upload: " + (", ".join(left) or "nothing"))
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(f"upload={'true' if left else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
