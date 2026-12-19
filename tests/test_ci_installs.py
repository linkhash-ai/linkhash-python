"""CI's test-installs job runs every install scripts/test_installs.py knows, and nothing else: an install added there
without CI running it would never be tested."""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packages" / "linkhash-provo" / "scripts" / "test_installs.py"
_spec = importlib.util.spec_from_file_location("test_installs", SCRIPT)
assert _spec is not None and _spec.loader is not None
test_installs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(test_installs)


def test_ci_runs_every_install_the_script_knows():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = ci.split("\n  test-installs:\n", 1)[1].split("\n  # ", 1)[0]
    found = re.search(r"^\s+install: \[(.*)\]$", job, re.M)
    assert found, "ci.yml's test-installs job has no install matrix"
    assert [name.strip() for name in found.group(1).split(",")] == list(test_installs.INSTALLS)
