"""A vault's TON wallet and toncenter's API key: named in the config as text or held by a signer of yours, the wallet
reads the chain with it, and so does asking again about a payment the wallet made."""

import pytest

pytest.importorskip("x402.mechanisms.tvm", reason="install with: uv run --group rails ...")

from support.policy_engine_stand_in import PolicyEngine
from support.receipts import whole
from support.servers import stop
from support.toncenter import toncenter

from linkhash import provo
from linkhash.provo import LocalSigner, policy, seal, vault

SIGNER = LocalSigner(bytes(range(32)))
TON = "tvm:-3"


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=SIGNER)
    yield e
    e.close()


@pytest.fixture
def chain():
    """toncenter, with no transactions yet: (its URL, every ask with the API key sent)."""
    url, asked, server = toncenter(lambda path, params: {"transactions": []})
    yield url, asked
    stop(server)


def _lost() -> dict:
    """The receipt of a TON payment whose reply was lost: only the chain can say how it ended."""
    body = {
        "receiptId": "rcpt_1",
        "agent": {"name": "trip-agent", "keyFingerprint": SIGNER.fingerprint},
        "offer": {"amount": {"amount": "0.01", "currency": "TST"}},
        "outcome": {"status": "settlement_unknown"},
        "timestamps": {"createdAt": "2026-11-02T00:00:00.000Z", "railSubmittedAt": "2026-11-02T00:00:00.000Z"},
        "railDetail": {
            "rail": "x402",
            "transferMethod": "tvm",
            "scheme": "exact",
            "network": TON,
            "payer": "0:aa",
            "tonBodyHash": "ab" * 32,
        },
    }
    return seal(whole(body), None, SIGNER)


@pytest.mark.parametrize("held", [False, True], ids=["in-a-file", "held-by-your-signer"])
def test_the_config_s_toncenter_key_reads_for_the_wallet_and_for_resolve(engine, chain, tmp_path, held):
    """Catches resolve() failing for a payment a vault's wallet made, and the wallet given the name of a held key in
    place of the key."""
    url, asked = chain
    limits = policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="ton-wallet",
    )
    keys = vault(url="https://vault.example.com", policy=limits, instrument="ton-wallet")
    signers = keys.x402_signers([TON])
    (tmp_path / "toncenter.key").write_text("tc-key")
    named = {"signer": "my-toncenter"} if held else str(tmp_path / "toncenter.key")  # where the key is
    network = {
        "network": TON,
        "toncenter_api_key": named,
        "toncenter_url": url,
    }
    rails = provo.setup(
        {"agent": {"name": "trip-agent"}, "x402": {"networks": [network]}},
        signer=SIGNER,
        x402_signers=signers,
        vault=keys,
        policy=limits,
        keyed_signer=LocalSigner.keys_only(keys={}, secrets={"my-toncenter": "tc-key"}) if held else None,
    )
    assert signers[TON].api_key == "tc-key"  # pragma: allowlist secret (made up)
    lost = _lost()
    rails.resolve(lost, prev_hash=lost["receiptHash"])
    assert asked and {key for *_, key in asked} == {"tc-key"}
