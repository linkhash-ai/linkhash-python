"""The three packages (linkhash-provo, linkhash underneath it, and linkhash-provo-sdk-check beside it) build and
install the way users get them, and hold only what they should: no tests, scripts, caches, coverage data or lock
files, even when a checkout has them lying about."""

import shutil
import subprocess
import tarfile
import zipfile

import pytest
from support.paths import PYTHON

ROOT = PYTHON
CORE = PYTHON.parent / "linkhash"  # the package linkhash-provo depends on, built beside it
CHECKER = PYTHON.parent / "linkhash-provo-sdk-check"
PROJECTS = (CORE, ROOT, CHECKER)
pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build")

# What a developer's runs leave in a project folder (pytest --cov, mypy, pytest, ruff), none of it to be published
LOCAL_JUNK = {
    ".coverage": "coverage data, which names this machine's paths",
    ".coverage.host.1234.XyZ": "a parallel run's coverage data",
    ".mypy_cache/3.12/cache.json": "mypy's cache",
    ".pytest_cache/README.md": "pytest's cache",
    ".ruff_cache/CACHEDIR.TAG": "ruff's cache",
}
# A copy leaves out what's large and is never built from: the environments and installed npm packages
NOT_COPIED = shutil.ignore_patterns(".venv", ".installs", "node_modules", "__pycache__", "dist")


@pytest.fixture(scope="module")
def dist(tmp_path_factory):
    """Each project built from a copy of its folder that has the local junk a checkout collects in it."""
    out, copies = tmp_path_factory.mktemp("dist"), tmp_path_factory.mktemp("projects")
    for project in PROJECTS:
        copy = copies / project.name
        shutil.copytree(project, copy, ignore=NOT_COPIED)
        for name in LOCAL_JUNK:
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            (copy / name).write_text("local")
        subprocess.run(["uv", "build", "-q", "--out-dir", str(out), str(copy)], check=True)
    return out


def _names(dist):
    """Every file in the wheels, and every file in the source packages, of the three distributions."""
    wheel: list[str] = []
    for whl in sorted(dist.glob("*.whl")):
        with zipfile.ZipFile(whl) as archive:
            wheel += archive.namelist()
    sdist: list[str] = []
    for tgz in sorted(dist.glob("*.tar.gz")):
        with tarfile.open(tgz) as archive:
            sdist += archive.getnames()
    assert len(list(dist.glob("*.whl"))) == len(list(dist.glob("*.tar.gz"))) == len(PROJECTS)
    return wheel, sdist


def test_no_wheel_ships_the_shared_namespace_s_init(dist):
    """Catches a distribution carrying linkhash/__init__.py: installed, it would hide the others' modules."""
    wheel, _ = _names(dist)
    assert "linkhash/__init__.py" not in wheel
    assert {"linkhash/core/__init__.py", "linkhash/provo/__init__.py"} <= set(wheel)


def _local(name: str) -> bool:
    """Whether a file in a package is only of use in a checkout."""
    parts = name.split("/")
    local = {"uv.lock", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".coverage"}
    return bool(local & set(parts)) or parts[-1].startswith(".coverage.") or name.endswith((".pyc", ".pyo"))


def test_no_package_carries_a_lock_file_a_cache_coverage_data_or_a_local_environment(dist):
    """What is only of use in a checkout stays there: uv.lock, tool caches, coverage data (with this machine's
    paths), a .venv, compiled files, though each project built had them. (The build backend adds .gitignore to
    every source package itself.)"""
    wheel, sdist = _names(dist)
    assert [n for n in wheel + sdist if _local(n)] == []


def test_what_counts_as_local_junk():
    assert all(_local(f"linkhash-0.1.0/{name}") for name in LOCAL_JUNK)
    assert not _local("linkhash-0.1.0/src/linkhash/core/coverage.py")


def test_the_packages_carry_the_license_and_no_installed_npm_packages(dist):
    wheel, sdist = _names(dist)
    assert len([n for n in wheel if n.endswith("dist-info/licenses/LICENSE")]) == len(PROJECTS)
    assert len([n for n in sdist if n.count("/") == 1 and n.endswith("/LICENSE")]) == len(PROJECTS)
    assert [n for n in wheel + sdist if "node_modules" in n] == []  # the setup scripts' npm installs stay local


def test_the_source_packages_carry_no_tests_and_no_scripts(dist):
    """The tests and the scripts are in the repository, not on PyPI: a source package with one and not the other
    would hold tests that read a scripts/ folder it doesn't have."""
    _, sdist = _names(dist)
    assert [n for n in sdist if n.split("/")[1:2] in (["tests"], ["scripts"])] == []
    assert len([n for n in sdist if n.split("/")[1:2] == ["src"]]) > 100  # and still everything that builds
    for project in PROJECTS:  # each one's own
        name = project.name.replace("-", "_")
        assert any(n.startswith(f"{name}-") and n.split("/")[1:2] == ["src"] for n in sdist), project.name


def test_the_wheel_installs_and_runs_without_optional_packages(dist, tmp_path):
    """pip install linkhash-provo: it brings linkhash (here from the wheel built beside it, as an index would
    serve it), the CLI works, and linkhash.provo.rails.x402 imports without the x402 SDK (it's only
    needed when attach() runs), or any database driver."""
    (whl,) = dist.glob("linkhash_provo-*.whl")
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "-q", str(venv)], check=True)
    py = venv / "bin" / "python"
    subprocess.run(["uv", "pip", "install", "-q", "--python", str(py), "--find-links", str(dist), str(whl)], check=True)
    r = subprocess.run(
        [str(venv / "bin" / "provo"), "--help"],
        capture_output=True,
        text=True,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
    )
    assert r.returncode == 0, r.stderr
    r = subprocess.run(
        [
            str(py),
            "-c",
            "import linkhash.core, linkhash.provo, linkhash.provo.rails.x402; "
            "import importlib.util as u; print(u.find_spec('x402') is None, "
            "u.find_spec('psycopg') is None)",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0 and r.stdout.strip() == "True True", r.stderr
