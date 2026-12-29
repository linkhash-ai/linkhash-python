"""vault(): the hosted vault, beside the policy engine that decides. It signs only what the engine approved, so it is
refused beside a local policy; it is given one address (url= holds the keys, countersign_url= checks what the agent
signs with its own), and a vault that holds no keys gives no signers."""

import pytest

pytest.importorskip("eth_account", reason="install with: uv run --group x402 ...")

from support.policy_engine_stand_in import PolicyEngine

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault

SEED = bytes(range(32))
EVM_KEY = "0x" + "4c" * 32
NET = "eip155:84532"


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=LocalSigner(SEED))
    yield e
    e.close()


def local() -> provo.Policy:
    return policy(policy_id="acme/local", max_per_tx={"USDC": "5"})


def engine_policy(engine, tmp_path) -> provo.Policy:
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )


def test_a_vault_is_refused_beside_a_local_policy_or_none():
    """Catches a vault set beside a policy it doesn't trust: it would refuse every payment."""
    with pytest.raises(ValueError, match=r"give it the engine's policy, policy\(url=...\)"):
        vault(url="https://vault.example.com", policy=local(), instrument="wallet-1")
    with pytest.raises(ValueError, match="the engine's policy"):
        vault(countersign_url="https://vault.example.com", policy=local())
    with pytest.raises(TypeError, match="policy"):
        vault(url="https://vault.example.com", instrument="wallet-1")  # pyright: ignore[reportCallIssue]


def test_a_vault_is_given_one_address(engine, tmp_path):
    """Catches a vault with no address (there is no vault in the agent's process) or two."""
    limits = engine_policy(engine, tmp_path)
    with pytest.raises(TypeError, match="one of them"):
        vault(policy=limits)
    with pytest.raises(TypeError, match="one of them"):
        vault(url="https://vault.example.com", countersign_url="https://vault.example.com", policy=limits)


def test_a_vault_that_holds_the_keys_is_told_what_pays_and_never_pays_unreachable(engine, tmp_path):
    limits = engine_policy(engine, tmp_path)
    with pytest.raises(ValueError, match=r"instrument=\.\.\."):
        vault(url="https://vault.example.com", policy=limits)
    with pytest.raises(ValueError, match="pay_when_unreachable is for countersign_url"):
        vault(url="https://vault.example.com", policy=limits, instrument="w", pay_when_unreachable=True)


def test_a_vault_that_checks_the_agent_s_own_keys_gives_no_signers(engine, tmp_path):
    """Catches a countersigning vault handing out signers it doesn't hold: the agent's keys are in its config."""
    keys = vault(countersign_url="https://vault.example.com", policy=engine_policy(engine, tmp_path))
    assert keys.checks and not keys.signs_for_agent
    with pytest.raises(ValueError, match="give those keys to setup"):
        keys.x402_signers([NET])
    with pytest.raises(ValueError, match="through a vault that holds the keys"):
        keys.card_issuer("corp-card")


def test_is_remote_still_answers_as_signs_for_agent(engine, tmp_path):
    """Catches is_remote going, or answering differently, for code written against 0.1.0."""
    limits = engine_policy(engine, tmp_path)
    for keys, signs in (
        (vault(url="https://vault.example.com", policy=limits, instrument="w"), True),
        (vault(countersign_url="https://vault.example.com", policy=limits), False),
    ):
        assert keys.signs_for_agent is signs
        with pytest.warns(DeprecationWarning, match="is now signs_for_agent"):
            assert keys.is_remote is signs


def test_a_vault_s_ton_wallet_reads_the_chain_with_the_config_s_toncenter_key(engine, tmp_path):
    """Catches the vault's TON wallet reading toncenter without the key the config gives TON: keyless, toncenter
    answers about one request a second, and a payment's seqno and emulation fail under load."""
    pytest.importorskip("x402.mechanisms.tvm", reason="install with: uv run --group rails ...")
    ton = "tvm:-3"
    limits = policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="ton-wallet",
    )
    keys = vault(url="https://vault.example.com", policy=limits, instrument="ton-wallet")
    signers = keys.x402_signers([ton])
    (tmp_path / "toncenter.key").write_text("tc-key")  # a key is named where it is, never written in the config
    config = {
        "agent": {"name": "trip-agent"},
        "x402": {
            "networks": [
                {
                    "network": ton,
                    "toncenter_api_key": str(tmp_path / "toncenter.key"),
                    "toncenter_url": "https://testnet.toncenter.com/api/v3",
                    "assets": [
                        {"address": "EQ-test-jetton", "symbol": "TST", "decimals": 6, "max_amount_per_payment": "5"}
                    ],
                }
            ]
        },
    }
    provo.setup(config, signer=LocalSigner(SEED), x402_signers=signers, vault=keys, policy=limits)
    wallet = signers[ton]
    assert (wallet.api_key, wallet.provider_base_url) == ("tc-key", "https://testnet.toncenter.com")


def test_a_vault_s_ton_payment_attaches_what_a_facilitator_accepts_without_emulating_it(engine, tmp_path):
    """Catches a TON payment through a vault that never leaves: the SDK's fee estimate emulates the wallet's signed
    request, which with the vault's blank signature does nothing. It attaches the most a facilitator accepts instead."""
    pytest.importorskip("x402.mechanisms.tvm", reason="install with: uv run --group rails ...")
    from types import SimpleNamespace

    from x402.mechanisms.tvm.constants import DEFAULT_JETTON_WALLET_MESSAGE_AMOUNT

    keys = vault(url="http://127.0.0.1:9", policy=engine_policy(engine, tmp_path), instrument="research-wallet")
    scheme = keys.x402_signers(["tvm:-3"])["tvm:-3"].scheme()  # its estimate reads nothing of the wallet or the chain
    asked = SimpleNamespace(extra={"forwardTonAmount": "1000"})
    estimate = scheme._estimate_required_inner_value(requirements=asked)  # pyright: ignore[reportCallIssue, reportAttributeAccessIssue]
    assert estimate == DEFAULT_JETTON_WALLET_MESSAGE_AMOUNT + 1000
