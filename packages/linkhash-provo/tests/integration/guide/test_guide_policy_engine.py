"""Your own limits' policy engine section (docs/limits.md, A policy engine decides): its examples, run as written on
x402's install alone, against the stub x402 seller and a stand-in policy engine served on this machine
(support.policy_engine_stand_in). What changes in each file: the engine's address, and the seller's."""

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from support.guide_examples import config, example_keys, run_example, shown
from support.policy_engine_stand_in import PolicyEngine

from linkhash.provo import LocalSigner

ADDRESS = '"https://policy.example.com"'  # the engine's address, as the page writes it
ENROL = ("POST", "/v1/enrol")


@pytest.fixture
def engine():
    """The engine, with the group's receipt key registered: the example's agent's (its PROVO_AGENT_SEED)."""
    e = PolicyEngine(receipt_key=LocalSigner(bytes.fromhex(example_keys()["PROVO_AGENT_SEED"])))
    yield e
    e.close()


def test_the_policy_engine_s_examples_run(seller, engine, tmp_path):
    """One config, one address: the engine's approval is on the receipt and verifies with the engine's key; started
    again, the agent needs no token, waits for a person's answer and pays once they approve. Catches the page's
    programs no longer running as written, a token read when there was no need, or a person's answer never
    reaching the agent."""
    keys = example_keys()
    (tmp_path / "policy.json").write_text(config("policy.json").replace(ADDRESS, f'"{engine.url}"'))
    swaps = {ADDRESS: repr(engine.url)}

    enrolling = {**keys, "PROVO_ENROLLMENT_TOKEN": engine.token()}
    assert run_example("policy-url", tmp_path, seller, enrolling, swaps=swaps) == shown("policy-url")
    assert seller.paid == 1 and len(engine.approved) == 1 and engine.received.count(ENROL) == 1
    assert (tmp_path / "keys" / "instance.json").is_file()  # the instance's key, beside the config

    engine.ask_over = "0.001"  # the policy now asks a person about a payment of this size
    person = engine.answer_once_waited_for()
    assert run_example("policy-url-ask", tmp_path, seller, keys, swaps=swaps) == shown("policy-url-ask")
    person.join(5)
    assert seller.paid == 2 and len(engine.approved) == 2
    assert (
        engine.received.count(ENROL) == 1 and len(engine.instances()) == 1
    )  # the same instance: it never enrolled again
