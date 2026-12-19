"""The payment channels page (docs/channels.md), run as written with the two channel rails' SDKs alone (x402's and
pympp): an x402 batch-settlement channel and an MPP session, against sellers speaking each scheme and stand-in chain
nodes (support.guide_rails)."""

import json
import re

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from support.guide_examples import example_keys, shown
from support.guide_rails import runner
from support.mpp_session import SessionSeller, TempoNode
from support.paths import guide_text
from support.values import present
from support.x402_batch import BatchNode, BatchSeller


def test_the_channels_example_runs(tmp_path):
    """Payment channels, both from the page's own config (x402 and MPP alone): an x402 batch-settlement channel (a
    seller speaking the scheme, a stand-in node with the contract's events) and an MPP session (a seller speaking
    pympp's session protocol, a stand-in Tempo node: the config's rpc, here), each closed by its SDK and read back
    from its chain."""
    tempo, evm = TempoNode(), BatchNode()
    session_seller, batch_seller = SessionSeller(tempo), BatchSeller(evm)
    try:
        config = present(re.search(r"<!-- config:channels.json -->\n```json\n(.*?)```", guide_text(), re.S)).group(1)
        assert json.loads(config).keys() == {"agent", "x402", "mpp"}  # the two channel rails' SDKs, nothing else
        (tmp_path / "channels.json").write_text(config.replace("https://rpc.moderato.tempo.xyz", tempo.url))
        (tmp_path / "keys").mkdir()
        (tmp_path / "keys" / "agent.seed").write_text(bytes(range(32)).hex())
        (tmp_path / "keys" / "evm.key").write_text(example_keys()["EVM_PRIVATE_KEY"])
        more = {
            '"https://routes.example/optimize"': repr(batch_seller.url),
            '"https://sepolia.base.org"': repr(evm.url),
            '"https://optimizer.example/session"': repr(session_seller.url),
            '"https://rpc.moderato.tempo.xyz"': repr(tempo.url),
        }
        run = runner(tmp_path, tempo=tempo, more=more)
        assert run("basics-channels") == shown("basics-channels")
        assert session_seller.served == 3 and batch_seller.channels  # each paid there, by voucher
    finally:
        for s in (session_seller, batch_seller, tempo, evm):
            s.close()
