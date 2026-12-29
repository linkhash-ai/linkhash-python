"""A vault's word on the receipt: through vault(url=…), a payment carries the vault's approved
countersignature on its decision, and, once settled, its settled countersignature in the receipt's countersignatures,
outside the receipt's hash. A vault that finds the rail shows otherwise has the receipt marked; one that can't tell yet,
or can't be reached, leaves nothing and never fails the payment, and countersign() asks it again later."""

import contextlib
from datetime import datetime, timedelta

import pytest

pytest.importorskip("eth_account", reason="install with: uv run --group x402 ...")

from linkhash.core import record_hash
from linkhash.core.vault import check_countersignature
from support.policy_engine_stand_in import PolicyEngine
from support.values import present
from support.vault_stand_in import StandInVault

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault, verify
from linkhash.provo.rails import x402
from linkhash.provo.spec.countersignatures import issued_at
from linkhash.provo.spec.tokens import intent_hash

SEED = bytes(range(32))
NET = "eip155:84532"


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=LocalSigner(SEED))
    yield e
    e.close()


@pytest.fixture
def stand_in():
    v = StandInVault()
    yield v
    v.close()


@pytest.fixture
def paying(engine, stand_in, seller, tmp_path, monkeypatch):
    """pay(): one payment through the engine's policy and the stand-in vault, set up from a config."""
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    monkeypatch.chdir(tmp_path)
    limits = policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )
    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet")
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    rails = provo.setup(config, x402_signers=keys.x402_signers([NET]), vault=keys, policy=limits)

    class Pay:
        """One payment, as pay() makes it; and the policy and config it was set up from, for a test's own setup()."""

        def __init__(self):
            self.limits, self.config = limits, config

        def __call__(self, key: str = "k-1") -> dict:
            p = provo.pay(seller.url, rails=rails, idempotency_key=key, prev_hash=None)
            assert p.receipt is not None and p.receipt.status == "settled"
            return p.receipt.to_dict()

    return Pay(), keys


def test_a_settled_payment_carries_both_countersignatures_and_still_verifies(paying, stand_in, engine):
    pay, _ = paying
    r = pay()
    decision = r["verdict"]["decisions"][-1]
    assert (
        check_countersignature(
            decision["vaultCountersignature"],
            stand_in.public_key,
            decision_id=decision["decisionId"],
            action_hash=intent_hash(r["intent"], r["offer"]),
        )
        is None
    )
    [settled] = r["countersignatures"]
    assert check_countersignature(settled, stand_in.public_key, receipt_hash=r["receiptHash"]) is None
    assert record_hash(r) == r["receiptHash"]  # kept outside the hash
    [asked] = stand_in.countersign
    assert (
        asked["kind"] == "x402-evm"
        and asked["token"] == decision["decisionToken"]
        and "countersignatures" not in asked["receipt"]
    )
    [authorized] = stand_in.authorized
    assert (authorized["kind"], authorized["typedData"]["primaryType"]) == ("x402-evm", "TransferWithAuthorization")
    assert verify([r], [LocalSigner(SEED).public_key()], policy_service_keys=[engine.public_key()]).ok


def test_verify_checks_the_countersignatures_against_the_vaults_given(paying, stand_in, engine):
    """With vaults=, each countersignature is the vault's, over what it is on, and the settled receipts that still
    carry the settled one are counted: removing it can't be seen in the hash, so the count is how it is seen. Catches
    a countersignature by another key, one moved from another receipt or decision, and a removed one passing as
    countersigned."""
    pay, _ = paying
    r = pay()
    keys, issuers = [LocalSigner(SEED).public_key()], [engine.public_key()]
    checked = verify([r], keys, policy_service_keys=issuers, vaults=[stand_in.public_key])
    assert checked.ok and checked.countersigned == 1
    assert (
        verify([r], keys, policy_service_keys=issuers).countersigned == 0
    )  # no vaults given: nothing checked, nothing counted
    stranger = LocalSigner(bytes(range(7, 39))).public_key().public_bytes_raw().hex()
    elsewhere = verify([r], keys, policy_service_keys=issuers, vaults=[stranger])
    assert not elsewhere.ok and "no vault key given" in str(elsewhere.error)  # it names a key that isn't given
    [settled] = r["countersignatures"]
    moved = {
        **r,
        "countersignatures": [{**settled, "statement": {**settled["statement"], "receiptHash": "sha256:" + "0" * 64}}],
    }
    assert not verify(
        [moved], keys, policy_service_keys=issuers, vaults=[stand_in.public_key]
    ).ok  # its signature no longer holds
    removed = {k: v for k, v in r.items() if k != "countersignatures"}
    stripped = verify([removed], keys, policy_service_keys=issuers, vaults=[stand_in.public_key])
    assert stripped.ok and stripped.countersigned == 0


def test_verify_takes_a_vault_s_key_history_a_retired_key_checks_what_its_decision_dates_before_its_retirement(
    paying, stand_in, engine
):
    """A vault's key replaced: given its key history, as its registry publishes it, the countersignatures its old key
    made check when the decision they answer was issued (its token's iat, the engine's word) before that key's
    retirement, whatever time the countersignatures give themselves; a leaked key is held to leakedFrom; a
    revoked key's check never."""
    pay, _ = paying
    r = pay()
    keys, issuers = [LocalSigner(SEED).public_key()], [engine.public_key()]
    [issued] = {at for at in (issued_at(d) for d in r["verdict"]["decisions"]) if at is not None}
    since = LocalSigner(bytes(range(9, 41))).public_key().public_bytes_raw().hex()  # the key that replaced it

    def history(ended: str, at: datetime, **more: str) -> dict:
        return {
            "service": "vault-1",
            "keys": [
                {"key": stand_in.public_key, "installedAt": "2026-01-01T00:00:00Z", ended: at.isoformat(), **more},
                {"key": since, "installedAt": at.isoformat()},
            ],
        }

    after = issued + timedelta(seconds=1)  # before the countersignatures say they were made: their word isn't asked
    retired_after = verify([r], keys, policy_service_keys=issuers, vaults=[history("retiredAt", after)])
    assert retired_after.ok and retired_after.countersigned == 1
    retired_before = verify([r], keys, policy_service_keys=issuers, vaults=[history("retiredAt", issued)])
    assert not retired_before.ok and "dated after the vault's key that signed it was retired" in str(
        retired_before.error
    )
    leaked = verify(
        [r], keys, policy_service_keys=issuers, vaults=[history("retiredAt", after, leakedFrom=issued.isoformat())]
    )
    assert not leaked.ok and "dated after the vault's key that signed it leaked" in str(leaked.error)
    revoked = verify([r], keys, policy_service_keys=issuers, vaults=[history("revokedAt", after)])
    assert not revoked.ok and "was revoked" in str(revoked.error)


def test_a_payment_the_rail_shows_otherwise_is_marked_and_never_countersigned(paying, stand_in, engine):
    stand_in.settles = "mismatch"
    pay, _ = paying
    r = pay()
    [mark] = r["countersignatures"]
    assert (mark["type"], mark["by"], mark["receiptHash"]) == ("vault.settled", "vault-1", r["receiptHash"])
    assert "9999" in mark["mismatch"] and "signature" not in mark
    found = verify(
        [r], [LocalSigner(SEED).public_key()], policy_service_keys=[engine.public_key()], vaults=[stand_in.public_key]
    )
    assert found.ok and found.countersigned == 0  # a mark is no signature: it checks, and counts as none


def test_a_rail_the_vault_can_t_read_is_marked_unsupported_and_not_asked_again(paying, stand_in):
    """Says nothing either way (no countersignature, no mismatch), and resolve() doesn't ask again."""
    stand_in.settles = "unsupported"
    pay, keys = paying
    r = pay()
    [mark] = r["countersignatures"]
    assert (mark["type"], mark["by"], mark["receiptHash"]) == ("vault.settled", "vault-1", r["receiptHash"])
    assert "can't be checked" in mark["unsupported"] and "signature" not in mark and "mismatch" not in mark
    stand_in.settles = "ok"
    assert keys.countersign(r) == r and len(stand_in.countersign) == 1  # its answer stands: not asked again


@pytest.mark.parametrize("answer", ["not_yet", "down"])
def test_a_vault_that_can_t_tell_yet_leaves_nothing_and_is_asked_again(paying, stand_in, answer):
    """Catches a payment failed, or a receipt marked, because the vault couldn't say yet."""
    stand_in.settles = answer
    pay, keys = paying
    r = pay()
    assert "countersignatures" not in r
    stand_in.settles = "ok"
    later = keys.countersign(r)
    assert [c["statement"]["type"] for c in later["countersignatures"]] == ["vault.settled"]
    assert keys.countersign(later)["countersignatures"] == later["countersignatures"]  # one from each vault, kept once


@pytest.mark.parametrize("code", ["receipt_unsigned", "receipt_key_not_approved", "receipt_signature_invalid"])
def test_a_receipt_not_signed_as_the_approval_allows_is_marked_and_not_asked_again(paying, stand_in, caplog, code):
    """The vault's 403 for a receipt not signed with a key the approval allows is final: the receipt is marked with
    the vault's reason and code, the warning says what is wrong, and countersign() doesn't ask again. Catches it
    taken for "ask again later", asked of the vault forever."""
    stand_in.settles = code
    pay, keys = paying
    r = pay()
    [mark] = r["countersignatures"]
    assert (mark["type"], mark["by"], mark["receiptHash"]) == ("vault.settled", "vault-1", r["receiptHash"])
    assert code in mark["mismatch"] and "signature" not in mark
    assert "isn't signed with a key the approval allows" in caplog.text
    stand_in.settles = "ok"
    assert keys.countersign(r) == r and len(stand_in.countersign) == 1


@pytest.mark.parametrize(
    ("method", "network", "kind"),
    [("evm", "evm:84532", "x402-evm"), ("stripe", "profile_1", "stripe-spt"), ("tempo", "tempo:42431", "tempo")],
)
def test_a_settled_mpp_payment_is_sent_to_be_countersigned_by_its_method(paying, stand_in, method, network, kind):
    """MPP through a vault: each method's settled payment is countersigned, by what the vault authorized it as (its
    EVM method: an EIP-3009 transfer, as x402's; its Stripe method: a Stripe token, which the vault says it can't
    read). Catches MPP's EVM and Stripe payments never sent to be countersigned."""
    stand_in.settles = "not_yet"
    pay, keys = paying
    r = pay()
    mpp = {
        **r,
        "railDetail": {**r["railDetail"], "rail": "mpp", "method": method},
        "offer": {**r["offer"], "network": network},
    }
    stand_in.settles = "ok"
    countersigned = keys.countersign(mpp)
    assert stand_in.countersign[-1]["kind"] == kind
    assert [c["statement"]["type"] for c in countersigned["countersignatures"]] == ["vault.settled"]


def unanswered(r: dict, **changed) -> dict:
    """The receipt as it was before any vault answered it, with some members changed."""
    return {**{k: v for k, v in r.items() if k != "countersignatures"}, **changed}


@pytest.mark.parametrize("status", ["failed", "pending", "settlement_unknown", "escrowed"])
def test_a_receipt_that_isn_t_settled_is_never_put_to_the_vault(paying, stand_in, status):
    """Catches a vault's word that a payment settled asked for, and kept, on a receipt that says it didn't."""
    pay, keys = paying
    r = unanswered(pay(), outcome={"status": status})
    asked = len(stand_in.countersign)
    assert keys.countersign(r) == r and len(stand_in.countersign) == asked


def test_a_second_vault_s_countersignature_is_kept_beside_the_first_s(paying, stand_in):
    """Catches one vault's word on a receipt lost when another's is added."""
    pay, _ = paying
    r = pay()
    other = StandInVault(vault_id="vault-2")
    try:
        both = vault(policy=pay.limits, countersign_url=other.url).countersign(r)
        assert [c["statement"]["by"] for c in both["countersignatures"]] == ["vault-1", "vault-2"]
        for c, key in zip(both["countersignatures"], (stand_in.public_key, other.public_key), strict=True):
            assert check_countersignature(c, key, receipt_hash=r["receiptHash"]) is None
    finally:
        other.close()


@pytest.mark.parametrize("changed", [{"kind": "deny"}, {"kind": "ask"}, {"policyMode": "observe"}])
def test_only_the_engine_s_enforced_allow_is_an_approval_to_countersign_under(paying, stand_in, changed):
    """Catches a refusal's token, an ask's, or one of a policy that only watches put to the vault as an approval."""
    pay, keys = paying
    r = pay()
    decisions = [{**d, **changed} for d in r["verdict"]["decisions"]]
    r = unanswered(r, verdict={**r["verdict"], "decisions": decisions})
    asked = len(stand_in.countersign)
    assert keys.countersign(r) == r and len(stand_in.countersign) == asked


def test_a_receipt_with_no_approval_of_its_own_is_countersigned_under_the_one_it_resolves(paying, stand_in):
    """As resolve() writes one: the vault is sent the receipt that carries the approval beside it. Catches the vault
    left to countersign a payment it can't tell was approved."""
    pay, keys = paying
    first = pay()
    later = unanswered(first, receiptId="rcpt_resolved", verdict=None)
    assert keys.countersign(later) == later  # nothing says it was approved
    found = keys.countersign(later, resolves=first)
    asked = stand_in.countersign[-1]
    assert asked["token"] == first["verdict"]["decisions"][-1]["decisionToken"]
    assert asked["receipt"] == later and asked["resolves"] == unanswered(first)
    assert [c["statement"]["type"] for c in found["countersignatures"]] == ["vault.settled"]


OWN_KEY = "0x" + "4c" * 32


@pytest.fixture
def limits(engine, tmp_path):
    """The engine's policy, for an agent that keeps its own key."""
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )


@pytest.fixture
def own_key(limits, stand_in, seller, tmp_path, monkeypatch):
    """pay(**vault_options): one payment by an agent that keeps its own key, checked by the stand-in vault."""
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    (tmp_path / "keys" / "evm.key").write_text(OWN_KEY + "\n")
    monkeypatch.chdir(tmp_path)
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET, "payer_key": "keys/evm.key"}]},  # the agent's own key, in its config
    }

    def pay(key="k", **options):
        keys = vault(policy=limits, countersign_url=stand_in.url, **options)
        rails = provo.setup(config, vault=keys, policy=limits)
        return provo.pay(seller.url, rails=rails, idempotency_key=key, prev_hash=None)

    return pay


def test_an_agent_that_keeps_its_key_has_its_payment_checked_and_countersigned_by_a_vault_given_its_url(
    own_key, stand_in
):
    """Its signature is checked against the address the vault's file gives the instrument."""
    from eth_account import Account

    stand_in.own.add(Account.from_key(OWN_KEY).address)
    p = own_key()
    assert p.receipt is not None and p.receipt.status == "settled"
    r = p.receipt.to_dict()
    assert stand_in.authorized == [] and len(stand_in.checked) == 1  # signed here, checked there before it was sent
    assert r["verdict"]["decisions"][-1]["vaultCountersignature"]["statement"]["type"] == "vault.approved"
    assert [c["statement"]["type"] for c in r["countersignatures"]] == ["vault.settled"]


def test_a_payment_the_vault_won_t_countersign_isn_t_sent(own_key, stand_in, seller):
    """No approved countersignature, no payment: a key the vault doesn't know signed it."""
    p = own_key()
    assert p.receipt is not None and p.receipt.status != "settled"
    assert "vault didn't countersign" in p.receipt.to_dict()["outcome"]["error"]["message"]
    assert seller.paid == 0


def test_on_the_sdk_s_own_sync_client_a_payment_is_held_to_the_same_check(limits, stand_in, seller):
    """x402.attach() on an x402ClientSync, with a vault: its receipt would say "not sent" either way. Catches a payment
    the vault refused sent to the seller all the same."""
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    account = Account.from_key(OWN_KEY)
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(account))
    keys = vault(policy=limits, countersign_url=stand_in.url)
    session = x402.attach(LocalSigner(SEED), client, policy=limits, vault=keys)

    def pay(key: str) -> provo.Payment:
        with provo.payment(agent_name="a", idempotency_key=key, prev_hash=None) as p, contextlib.suppress(Exception):
            session.get(seller.url)
        return p

    refused = present(pay("k-1").receipt).to_dict()  # the vault doesn't know the key that signed it
    assert refused["outcome"]["status"] == "failed" and seller.paid == 0 and len(stand_in.checked) == 1
    stand_in.own.add(account.address)
    assert present(pay("k-2").receipt).status == "settled" and seller.paid == 1


def test_paying_while_the_vault_is_down_is_a_setting_with_a_warning(own_key, stand_in, seller, caplog):
    """Off by default, nothing is sent; on, the payment goes and its decision says the vault was unreachable."""
    from eth_account import Account

    stand_in.own.add(Account.from_key(OWN_KEY).address)
    stand_in.checks = "down"
    refused = own_key("k-1")
    assert refused.receipt is not None and refused.receipt.status != "settled" and seller.paid == 0
    p = own_key("k-2", pay_when_unreachable=True)
    assert p.receipt is not None and p.receipt.status == "settled"
    mark = p.receipt.to_dict()["verdict"]["decisions"][-1]["vaultCountersignature"]
    assert mark["type"] == "vault.approved" and "unreachable" in mark and "signature" not in mark
    assert "payments go without its countersignature" in caplog.text
    with pytest.raises(ValueError, match="pay_when_unreachable is for countersign_url"):
        vault(
            url=stand_in.url,
            policy=policy(policy_id="w", max_per_tx={"USDC": "1"}),
            instrument="w",
            pay_when_unreachable=True,
        )


def test_a_signer_the_vault_didn_t_give_pays_nothing_through_a_client_set_up_with_it(paying, stand_in, seller):
    """Through vault(url=…), a payment signed with any other key is refused before it is sent."""
    from eth_account import Account
    from x402.mechanisms.evm.signers import EthAccountSigner

    pay, keys = paying
    other = EthAccountSigner(Account.from_key(OWN_KEY))
    rails = provo.setup(pay.config, x402_signers={NET: other}, vault=keys, policy=pay.limits)
    p = provo.pay(seller.url, rails=rails, idempotency_key="k-x", prev_hash=None)
    assert p.receipt is not None and p.receipt.status == "failed"
    assert "vault didn't countersign" in p.receipt.to_dict()["outcome"]["error"]["message"]
    assert len(stand_in.checked) == 1 and stand_in.authorized == []  # checked once signed
    assert seller.paid == 0


def test_a_vault_countersigns_only_beside_the_engine_s_policy():
    with pytest.raises(ValueError, match="the engine's policy"):
        vault(
            policy=policy(policy_id="acme/local", max_per_tx={"USDC": "5"}),
            countersign_url="https://vault.example.com",
        )
