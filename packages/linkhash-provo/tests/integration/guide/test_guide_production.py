"""In production's page (docs/production.md): a remote receipt signer, run as written on x402's install alone (the
SDK's own httpx too), against the stub x402 seller and a stand-in signing service (support.guide_rails)."""

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("httpx", reason="install with: uv run --group x402 ...")

from support.guide_examples import shown
from support.guide_rails import runner
from support.guide_stand_ins import RailsStub


@pytest.fixture
def signing_service():
    """A signing service that holds the receipt key and signs what it's sent."""
    rails = RailsStub(parts=("signer",))
    yield rails
    rails.close()


def test_a_remote_receipt_signer_runs(seller, signing_service, tmp_path):
    """In production, Your keys: the receipt key is the signing service's; the receipt verifies with its public key.
    Catches the example no longer running on x402's install alone, or its receipt not verifying."""
    run = runner(tmp_path, x402_seller=seller, rails=signing_service)
    assert run("remote-signer") == shown("remote-signer")
    assert seller.paid == 1
