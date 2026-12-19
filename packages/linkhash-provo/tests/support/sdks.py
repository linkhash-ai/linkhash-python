"""The optional SDKs a test needs, for an install that has only some of them (scripts/test_installs.py runs the tests
once per install). A test file that needs one throughout skips at its top (pytest.importorskip, before the imports
that need it); a test, or a parametrized case, that needs one the rest of its file doesn't is marked needs(...)."""

import importlib.util

import pytest

# Each optional SDK's module, and the dependency group that installs it
GROUPS = {
    "x402": "x402",
    "mpp": "rails",
    "stripe": "rails",
    "lithic": "rails",
    "httpx": "rails",
    "mcp": "rails",
    "ucp_sdk": "rails",
    "ap2": "ap2",
}


def has(module: str) -> bool:
    """Whether this environment can import module."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def needs(*modules: str):
    """A mark that skips a test unless each module is installed, saying which aren't and how to install them."""
    missing = [m for m in modules if not has(m)]
    groups = " ".join(sorted({f"--group {GROUPS.get(m, 'rails')}" for m in missing}))
    return pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(missing)}: install with: uv run {groups} ...")


# The checkout rails, as a parametrize's cases: ACP needs httpx alone (its file skips without it); UCP also needs
# UCP's SDK, which reads its answers
CHECKOUT_RAILS = [pytest.param("acp", id="acp"), pytest.param("ucp", id="ucp", marks=needs("ucp_sdk"))]
