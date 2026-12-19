"""What became of an ask, read through the policy: its engine's own. An engine of your own that keeps asks answers
them; the rules, and an engine that keeps none, raise TypeError, saying whose asks are kept."""

import pytest

from linkhash.provo import Decision, policy


class AskingEngine:
    """An engine of your own that asks a person, and keeps what became of each ask."""

    def __init__(self):
        self.states = {"ask-1": "approved"}

    def decide(self, request):
        return Decision("ask", ("a person decides",))

    def asked(self, about, wait=0):
        return {"askId": about, "state": self.states[about], "expiresAt": None}

    def wait_for_answer(self, about, timeout):
        return self.states[about]


class SilentEngine:
    def decide(self, request):
        return Decision("allow")


def test_the_policy_reads_an_ask_through_its_engine():
    limits = policy(policy_id="acme/research", decider=AskingEngine())
    assert limits.asked("ask-1") == {"askId": "ask-1", "state": "approved", "expiresAt": None}
    assert limits.wait_for_answer("ask-1", timeout=1) == "approved"


@pytest.mark.parametrize(
    "made",
    [
        lambda: policy(policy_id="acme/research", max_per_tx={"USDC": "1.00"}),
        lambda: policy(policy_id="acme/research", decider=SilentEngine()),
    ],
)
def test_a_policy_whose_engine_keeps_no_asks_says_whose_do(made):
    limits = made()
    with pytest.raises(TypeError, match=r"keeps no asks \(a policy engine's does: policy\(url=…\)\)"):
        limits.asked("ask-1")
    with pytest.raises(TypeError, match="wait_for_answer"):
        limits.wait_for_answer("ask-1", timeout=1)
