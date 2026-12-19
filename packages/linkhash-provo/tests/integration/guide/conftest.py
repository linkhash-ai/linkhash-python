"""The guide's stand-ins, each a fixture of its own that loads only its own SDK, so a page's tests start only what
its examples need, and run on that rail's install alone. The x402 seller is the suite's own `seller`; a page's
RailsStub (support.guide_stand_ins), with the parts it needs, is made in its own test file."""

import pytest
from support.guide_stand_ins import LITHIC_CARD


@pytest.fixture
def mpp_seller():
    """A local MPP seller (pympp's own server, tests/support/mpp_seller.py). Skips without pympp."""
    pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
    from support.mpp_seller import StubMppSeller

    seller = StubMppSeller()
    yield seller
    seller.close()


@pytest.fixture
def tempo():
    """A Tempo node: pympp's tempo.charge signs and sends against it. Skips without pympp."""
    pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
    from support.mpp_session import TempoNode

    node = TempoNode()
    yield node
    node.close()


@pytest.fixture
def lithic_api():
    """Lithic's API, over a FakeLithic holding the agent's card (a 20.00 limit)."""
    from support.issuer_servers import lithic_server
    from support.lithic_sandbox import FakeLithic

    fake = FakeLithic()
    fake.own_card(limit_minor=2000, token=LITHIC_CARD)
    server = lithic_server(fake)
    yield server
    server.close()
