"""The check before an upload (scripts/published_files.py), against a stand-in for PyPI's JSON API on this machine:
a version PyPI doesn't have uploads everything; files it has, identical, are left out; one it has with other contents
stops the release with nothing uploaded."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "published_files.py"
_spec = importlib.util.spec_from_file_location("published_files", SCRIPT)
assert _spec is not None and _spec.loader is not None
published_files = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(published_files)

WHEEL, ARCHIVE = "linkhash_provo-0.1.0-py3-none-any.whl", "linkhash_provo-0.1.0.tar.gz"


@pytest.fixture
def pypi():
    """A stand-in for PyPI's JSON API: {(project, version): {filename: contents}}, filled by the test."""
    releases: dict[tuple[str, str], dict[str, bytes]] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            _, project, version, _ = self.path.strip("/").split("/")  # /pypi/<project>/<version>/json
            files = releases.get((project, version))
            if files is None:
                self.send_error(404)
                return
            urls = [{"filename": n, "digests": {"sha256": hashlib.sha256(b).hexdigest()}} for n, b in files.items()]
            body = json.dumps({"urls": urls}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield releases, f"http://127.0.0.1:{server.server_address[1]}/pypi"
    server.shutdown()
    server.server_close()


def run(dist: Path, api: str, tmp_path: Path) -> tuple[subprocess.CompletedProcess, str]:
    output = tmp_path / "github_output"
    output.write_text("")
    env = {**os.environ, "PYPI_JSON_API": api, "GITHUB_OUTPUT": str(output)}
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(dist)], capture_output=True, text=True, env=env, check=False, timeout=60
    )
    return done, output.read_text()


def built(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / WHEEL).write_bytes(b"the wheel")
    (dist / ARCHIVE).write_bytes(b"the archive")
    return dist


def test_a_version_pypi_does_not_have_uploads_every_file(pypi, tmp_path):
    _, api = pypi
    dist = built(tmp_path)
    done, output = run(dist, api, tmp_path)
    assert done.returncode == 0, done.stdout
    assert sorted(p.name for p in dist.iterdir()) == [WHEEL, ARCHIVE]
    assert output == "upload=true\n"


def test_files_pypi_already_has_identical_are_left_out(pypi, tmp_path):
    releases, api = pypi
    releases[("linkhash-provo", "0.1.0")] = {WHEEL: b"the wheel"}  # a partial upload: the wheel only
    dist = built(tmp_path)
    done, output = run(dist, api, tmp_path)
    assert done.returncode == 0, done.stdout
    assert f"already on PyPI, identical: {WHEEL}" in done.stdout
    assert [p.name for p in dist.iterdir()] == [ARCHIVE]
    assert output == "upload=true\n"

    releases[("linkhash-provo", "0.1.0")][ARCHIVE] = b"the archive"  # then everything went
    done, output = run(dist, api, tmp_path)
    assert done.returncode == 0, done.stdout
    assert list(dist.iterdir()) == []
    assert output == "upload=false\n"


def test_a_file_pypi_has_with_other_contents_stops_the_release(pypi, tmp_path):
    releases, api = pypi
    releases[("linkhash-provo", "0.1.0")] = {WHEEL: b"a wheel built from another commit"}
    dist = built(tmp_path)
    done, output = run(dist, api, tmp_path)
    assert done.returncode == 1
    assert f"::error::PyPI already has {WHEEL} with other contents" in done.stdout
    assert sorted(p.name for p in dist.iterdir()) == [WHEEL, ARCHIVE]  # nothing taken out, nothing uploaded
    assert output == ""


def test_a_file_s_project_and_version_come_from_its_name():
    assert published_files.project_and_version(WHEEL) == ("linkhash-provo", "0.1.0")
    assert published_files.project_and_version("linkhash_provo_sdk_check-0.1.0.tar.gz") == (
        "linkhash-provo-sdk-check",
        "0.1.0",
    )
