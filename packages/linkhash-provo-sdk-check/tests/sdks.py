"""The checker's input is the set of SDKs installed: these tests change that, not the checker. changed() makes an
environment like this one, where the SDKs named are copies with their source edited (or missing, as when not
installed), and runs the real provo-sdk-check in it, in a child Python process."""

from __future__ import annotations

import json
import shutil
import site
import subprocess
import sys
from pathlib import Path

SITE = Path(next(p for p in site.getsitepackages() if p.endswith("site-packages")))

# The child: only the environment built (its .pth files too, which install Provo and the checker), then the command.
RUN = "import runpy, site, sys; site.addsitedir(sys.argv.pop(1)); runpy.run_module('provo_sdk_check', alter_sys=True)"


def changed(
    tmp_path: Path,
    *args: str,
    edits: dict[str, list[tuple[str, str | None, str]]] | None = None,
    missing: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    """Runs provo-sdk-check with args where each package in edits is a copy with (files, old, new) applied: in each
    file the glob files matches, old (which must be in one at least) becomes new; with old None, new is added at the
    end of each. Each package in missing isn't installed (its package and its distribution's metadata are left
    out)."""
    env = tmp_path / "site-packages"
    env.mkdir(parents=True)
    edits = edits or {}
    for entry in SITE.iterdir():
        name = entry.name.split("-")[0].lower()
        if entry.name in edits:
            shutil.copytree(entry, env / entry.name, ignore=shutil.ignore_patterns("__pycache__"))
        elif name in missing and (entry.is_dir() or entry.suffix == ".dist-info"):
            continue
        else:
            (env / entry.name).symlink_to(entry)
    for package, changes in edits.items():
        for files, old, new in changes:
            hit = 0
            for path in sorted((env / package).glob(files)):
                text = path.read_text(encoding="utf-8")
                if old is None or old in text:
                    hit += 1
                    path.write_text(text + new if old is None else text.replace(old, new), encoding="utf-8")
            assert hit, f"{package}/{files} doesn't have {old!r}: the SDK changed, so this test's edit must"
    return subprocess.run(
        [sys.executable, "-S", "-c", RUN, str(env), *args], capture_output=True, text=True, timeout=300
    )


def report(tmp_path: Path, sdk: str, **kw) -> dict:
    """The checker's JSON report for one SDK, in an environment changed as changed() does."""
    done = changed(tmp_path, "--json", sdk, **kw)
    assert done.returncode in (0, 1), done.stderr
    (r,) = json.loads(done.stdout)["sdks"]
    return r
