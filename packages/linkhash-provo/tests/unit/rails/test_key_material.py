"""A config's Solana and TON payer keys, in each form they are written, are the wallet the SDK derives from them:
the rails' signer has the address of the SDK's own signer over the same key, so a form read differently would pay
from another wallet. A key that isn't one is refused without being repeated."""

import json

import pytest

pytest.importorskip("solders", reason="install with: uv run --group x402 ...")
pytest.importorskip("pytoniq_core", reason="install with: uv run --group x402 ...")

from solders.keypair import Keypair

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner

SOL, TON = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "tvm:-3"
KEYPAIR = Keypair.from_seed(bytes(range(32)))
# a TON wallet's 24 words, made for this test (pytoniq_core's mnemonic_new); nothing holds anything under them
WORDS = (
    "dice visit harbor vacuum people claim tool local spike detect play receive guide interest steel devote claim "
    "alone session mistake price mirror valve treat"
)


def paying(network: str, payer_key: object, monkeypatch):
    """The rails' signer for network, its payer_key as the config gives it (TON's with its toncenter key)."""
    monkeypatch.setenv("TONCENTER_KEY", "toncenter-test-key")
    entry = {"network": network, "payer_key": payer_key}
    if network == TON:
        entry["toncenter_api_key"] = {"env": "TONCENTER_KEY"}
    rails = provo.setup(
        {"agent": {"name": "a"}, "x402": {"networks": [entry]}}, policy=NO_POLICY, signer=LocalSigner(bytes(32))
    )
    return provo.x402_signer(rails.keyed_signer, "x402:" + network, network)


@pytest.mark.parametrize("form", ["keypair-file", "json-text", "base58"])
def test_a_solana_keypair_in_each_form_is_the_same_wallet(tmp_path, monkeypatch, form):
    """Catches Solana's keypair file (a JSON list of 64 bytes) or its JSON text taken for another form, or its bytes
    misread."""
    (tmp_path / "sol.json").write_text(json.dumps(list(bytes(KEYPAIR))))
    (tmp_path / "sol.json").chmod(0o600)
    monkeypatch.setenv("SOL_JSON", json.dumps(list(bytes(KEYPAIR))))
    monkeypatch.setenv("SOL_B58", str(KEYPAIR))
    given = {"keypair-file": str(tmp_path / "sol.json"), "json-text": {"env": "SOL_JSON"}, "base58": {"env": "SOL_B58"}}
    assert paying(SOL, given[form], monkeypatch).address == str(KEYPAIR.pubkey())


def test_a_ton_mnemonic_is_the_wallet_the_sdk_derives_from_it(monkeypatch):
    """Catches the 24 words taken for a private key, or the wallet derived otherwise than the SDK does."""
    from x402.mechanisms.tvm.signers import WalletV5R1Config, WalletV5R1MnemonicSigner

    sdk = WalletV5R1MnemonicSigner(WalletV5R1Config.from_mnemonic(TON, WORDS))
    monkeypatch.setenv("TON_WORDS", WORDS)
    mine = paying(TON, {"env": "TON_WORDS"}, monkeypatch)
    assert (mine.address, mine.sign_message(b"m")) == (sdk.address, sdk.sign_message(b"m"))


@pytest.mark.parametrize(
    ("network", "written", "said"),
    [
        (SOL, json.dumps([1, 2, 3]), "isn't a Solana payer's key"),
        (SOL, json.dumps(list(range(64))), "isn't a Solana payer's key"),  # its public half isn't its seed's
        (SOL, "[1, 2, 300]", "isn't a Solana payer's key"),
        (TON, WORDS.replace("dice", "zebra"), "isn't a TON payer's key"),  # the SDK would derive another wallet
        (TON, WORDS.replace("dice", "visit"), "isn't a TON payer's key"),  # TON's own words, in a wrong mnemonic
        (TON, "not-hex-or-base64!", "isn't a TON payer's key"),
    ],
)
def test_a_key_that_isn_t_one_is_refused_without_being_repeated(monkeypatch, network, written, said):
    monkeypatch.setenv("PAYER_KEY", written)
    with pytest.raises(ValueError, match=said) as e:
        paying(network, {"env": "PAYER_KEY"}, monkeypatch)
    assert str(e.value) == f"x402.networks[0].payer_key: it {said}"
