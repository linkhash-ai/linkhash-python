"""MPP's page (docs/rails/mpp.md), run as written on pympp's install alone: each example from its own file, against
pympp's own seller and a stand-in Tempo node (support.guide_rails). The page's seller that may speak x402 or MPP needs
x402's SDK too, so that test runs on the two together."""

import json
import re

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from support.guide_examples import shown
from support.guide_rails import runner, saved
from support.paths import guide_text
from support.sdks import needs
from support.values import present


def test_the_mpp_page_s_examples_run(mpp_seller, tempo, tmp_path):
    """apay() under a policy, the building block, the receipt's railDetail and a quote that signs nothing, each
    printing what the page shows. Catches an example that no longer runs on pympp's install alone, or prints
    something else."""
    alone = tmp_path / "mpp-apay"  # a chain of its own
    alone.mkdir()
    assert runner(alone, mpp_seller=mpp_seller, tempo=tempo)("rails-mpp-apay") == shown("rails-mpp-apay")
    run = runner(tmp_path, mpp_seller=mpp_seller, tempo=tempo)
    assert run("rails-mpp") == shown("rails-mpp")
    assert run("rails-mpp-detail") == shown("rails-mpp-detail")  # the receipt rails-mpp just saved
    assert run("rails-mpp-quote") == shown("rails-mpp-quote")  # nothing signed, no receipt
    assert mpp_seller.paid == 2 and len(saved(tmp_path)) == 1


def test_the_mpp_config_example_runs(mpp_seller, tempo, tmp_path):
    """MPP's page, From a config: a config with MPP alone (its Tempo RPC at the stand-in node), and apay() through
    the client setup() made from it, under the config's agent name."""
    config = present(re.search(r"<!-- config:mpp.json -->\n```json\n(.*?)```", guide_text(), re.S)).group(1)
    assert json.loads(config).keys() == {"agent", "mpp"}  # no other rail: it runs on pympp's install alone
    (tmp_path / "mpp.json").write_text(config.replace("https://rpc.moderato.tempo.xyz", tempo.url))
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "agent.seed").write_text(bytes(range(32)).hex())
    assert runner(tmp_path, mpp_seller=mpp_seller, tempo=tempo)("rails-mpp-setup") == shown("rails-mpp-setup")
    assert mpp_seller.paid == 1
    (r,) = saved(tmp_path)
    assert r["agent"]["name"] == "trip-agent"  # the config's name: apay was given none


def test_the_session_example_runs(tmp_path):
    """MPP's session, against a seller speaking pympp's session protocol and a stand-in Tempo node, on which the
    close's settlement and release are what resolve_session reads. Twice: a new session on one chain."""
    from support.mpp_session import SessionSeller, TempoNode

    node = TempoNode()
    seller = SessionSeller(node)  # 0.01 a request, a suggested deposit of 0.05
    try:
        more = {
            '"https://optimizer.example/session"': repr(seller.url),
            '"https://rpc.moderato.tempo.xyz"': repr(node.url),
        }
        run = runner(tmp_path, more=more)
        assert run("rails-mpp-session") == shown("rails-mpp-session")
        assert seller.served == 3
        assert run("rails-mpp-session") == shown("rails-mpp-session")  # a new session on one chain
    finally:
        seller.close()
        node.close()


@needs("x402")
def test_a_seller_that_may_speak_x402_or_mpp(seller, mpp_seller, tempo, tmp_path):
    """MPP's page, a seller that may speak x402 or MPP: pay() tries x402 first, and a seller that speaks MPP only is
    paid over MPP; with sync clients alone, x402 pays. Needs both rails' SDKs."""
    run = runner(tmp_path, x402_seller=seller, mpp_seller=mpp_seller, tempo=tempo)
    assert run("rails-pick") == shown("rails-pick")  # the seller speaks MPP only: x402, tried first, is skipped
    assert run("rails-pick-sync") == shown("rails-pick-sync")
    assert mpp_seller.paid == 1 and [r["railDetail"]["rail"] for r in saved(tmp_path)] == ["mpp", "x402"]
