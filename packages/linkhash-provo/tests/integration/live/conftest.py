"""The live tests' own rule for connections left open: they don't fail a test here, as they do everywhere else.

The payment SDKs keep connections to the real services (a chain's node, a facilitator) that they never close, so Python
closes them, with a ResourceWarning, when it collects the client. The offline tests stay strict: there, stand-ins take
those services' places, and a connection left open is the library's or the test's own."""

import gc

import pytest

LEFT_OPEN = r"ignore:unclosed (<ssl\.SSLSocket|<socket\.socket|transport):ResourceWarning"


def pytest_collection_modifyitems(items):
    for item in items:
        item.add_marker(pytest.mark.filterwarnings(LEFT_OPEN))


@pytest.fixture(scope="session", autouse=True)
def collect_what_the_sdks_left():
    """Collects the SDKs' clients while the rule above still holds: after the last test, pytest's own rules do."""
    yield
    gc.collect()
