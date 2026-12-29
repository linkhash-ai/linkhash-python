"""A vault= that isn't one is refused where it is given, never taken for no vault: payments would go out unchecked."""

import importlib.util

import pytest

import linkhash.provo as provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails import mpp, x402


class OfAnotherVersion:
    """A vault made for another version of the library: it says it checks, and lacks the rest of what is asked."""

    signs_for_agent, checks = False, True

    def prepare(self, rail):
        raise AssertionError("it was used")


def x402_attach(vault):
    from x402 import x402ClientSync

    return x402.attach(LocalSigner(b"1" * 32), x402ClientSync(), policy=provo.NO_POLICY, vault=vault)


def mpp_attach(vault):
    return mpp.attach(LocalSigner(b"1" * 32), [], policy=provo.NO_POLICY, vault=vault)


def mpp_session_transport(vault):
    return mpp.session_transport(LocalSigner(b"1" * 32), policy=provo.NO_POLICY, vault=vault)


def setup(vault):
    return provo.setup({"agent": {"name": "a"}}, policy=provo.NO_POLICY, signer=LocalSigner(b"1" * 32), vault=vault)


@pytest.mark.parametrize("give", [setup, x402_attach, mpp_attach, mpp_session_transport])
@pytest.mark.parametrize("vault", [OfAnotherVersion(), "https://vault.example"], ids=["another-version", "a-url"])
def test_a_vault_that_isnt_one_is_refused(give, vault):
    needs = {x402_attach: "x402", mpp_attach: "mpp", mpp_session_transport: "mpp"}.get(give)
    if needs and importlib.util.find_spec(needs) is None:
        pytest.skip(f"needs {needs}'s SDK")
    with pytest.raises(TypeError, match="vault= takes what provo.vault") as refused:
        give(vault)
    assert "check_x402" in str(refused.value)  # what it lacks, named
