"""The TON and Mezo setup scripts read wallet keys, so what they install is pinned:
exact versions in package.json, the same in package-lock.json, and a checksum for
every locked package (`npm ci --ignore-scripts` installs exactly that)."""

import json

import pytest
from support.paths import SCRIPTS

FOLDERS = ["ton-testnet", "mezo-testnet"]


@pytest.mark.parametrize("folder", FOLDERS)
def test_the_setup_script_installs_exact_checked_packages(folder):
    package = json.loads((SCRIPTS / folder / "package.json").read_text())
    lock = json.loads((SCRIPTS / folder / "package-lock.json").read_text())
    wanted = package["dependencies"]
    loose = {name: v for name, v in wanted.items() if not v[:1].isdigit()}
    assert loose == {}, f"pin exact versions, not ranges: {loose}"
    assert lock["packages"][""]["dependencies"] == wanted, "package-lock.json is out of step: run npm install"
    assert lock["packages"][""].get("name") == package["name"]
    for name, version in wanted.items():
        assert lock["packages"][f"node_modules/{name}"]["version"] == version, name
    unchecked = [path for path, p in lock["packages"].items() if path and "integrity" not in p and not p.get("link")]
    assert unchecked == [], f"locked without a checksum: {unchecked}"
