"""Every distribution shares the `linkhash` namespace cleanly. Run with both packages installed:

uv run --project packages/linkhash-provo pytest tests
"""

import importlib
from pathlib import Path

import linkhash

PACKAGES = Path(__file__).resolve().parents[1] / "packages"


def test_linkhash_is_a_namespace_package():
    """Catches a distribution that ships linkhash/__init__.py: it would hide every other product's modules."""
    assert getattr(linkhash, "__file__", None) is None
    assert sorted(p.parent.parent.name for p in PACKAGES.glob("*/src/linkhash")) == ["linkhash", "linkhash-provo"]
    assert list(PACKAGES.glob("*/src/linkhash/__init__.py")) == []


def test_both_packages_import_together_and_share_core_s_names():
    """Catches a package that shadows the other, or Provo carrying its own copy of what core defines."""
    core = importlib.import_module("linkhash.core")
    provo = importlib.import_module("linkhash.provo")
    assert len(list(linkhash.__path__)) == 2
    assert provo.LocalSigner is core.LocalSigner
    assert provo.GENESIS is core.GENESIS
