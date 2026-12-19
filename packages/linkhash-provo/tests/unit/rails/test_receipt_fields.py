"""What a receipt says beside the payment (PRF §3): the purpose, hashed as setup(personal=…) says (by default a plain
SHA-256; salted with the receipt key by SaltedPersonal; the caller's own), the principal the agent acts for, and
attempt.attemptNo, numbering one pay() call's tries. Offline, against the stub x402 seller and an in-memory Issuing."""

import hashlib
import json
import logging

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from eth_account import Account  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402
from x402 import x402ClientSync  # noqa: E402
from x402.mechanisms.evm.exact import register_exact_evm_client  # noqa: E402
from x402.mechanisms.evm.signers import EthAccountSigner  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, PlainPersonal, SaltedPersonal, payment, policy, verify  # noqa: E402
from linkhash.provo.rails import x402  # noqa: E402
from linkhash.provo.rails.card import CardChecks  # noqa: E402
from linkhash.provo.rails.card import stripe as card_stripe  # noqa: E402
from linkhash.provo.spec.personal_salted import salt_holds  # noqa: E402

SEED = bytes(range(32))
SIGNER = LocalSigner(SEED)
OTHER = LocalSigner(bytes(range(1, 33)))
EVM_KEY = "0x" + "4c" * 32
NET = "eip155:84532"
PURPOSE = "daily market brief"


@pytest.fixture
def config(tmp_path, monkeypatch):
    """A config as a dict, with x402 on Base Sepolia and the keys in files; more as given."""
    (tmp_path / "agent.seed").write_text(SEED.hex())
    (tmp_path / "evm.key").write_text(EVM_KEY)
    monkeypatch.chdir(tmp_path)

    def made(agent=None, **more):
        return {
            "agent": {"name": "trip-agent", "receipt_signing_key": "agent.seed", **(agent or {})},
            "x402": {"networks": [{"network": NET, "payer_key": "evm.key"}]},
            **more,
        }

    return made


def paid(url, rails, key="k1", **more):
    return present(provo.pay(url, rails=rails, idempotency_key=key, prev_hash=None, **more).receipt)


def x402_client(signer=SIGNER, policy=NO_POLICY):
    c = x402ClientSync()
    register_exact_evm_client(c, EthAccountSigner(Account.create()))
    return x402.attach(signer, c, policy=policy)


# ---- the purpose ---------------------------------------------------------------------------------------------------


def test_a_purpose_is_hashed_plainly_by_default_and_never_written_as_given(seller, config):
    """PRF §3.1: purposeHash is the SHA-256 of the purpose. Catches a null hash, the text in the receipt, or a
    hash a reader shown the purpose can't recompute."""
    rails = provo.setup(config(), policy=NO_POLICY)
    receipt = paid(seller.url, rails, purpose=PURPOSE)
    r = receipt.to_dict()
    assert r["intent"]["purposeHash"] == "sha256:" + hashlib.sha256(PURPOSE.encode()).hexdigest()
    assert r["intent"]["purposeHash"] == PlainPersonal.hash(PURPOSE)
    assert "purpose" not in r["intent"] and PURPOSE not in json.dumps(r) and receipt.beside is None
    assert verify([r], [SIGNER.public_key()]).ok
    assert paid(seller.url, rails, key="k2").to_dict()["intent"]["purposeHash"] is None  # none given: null


def test_the_salted_way_differs_from_the_plain_hash_and_between_signers(seller, config):
    """SaltedPersonal: HMAC-SHA256 under the receipt key's signature over a fixed text and the payment's idempotency
    key. Catches a hash anyone can compute from a guess, one that's the same for two agents, or a salt nobody can
    check."""
    salted = SaltedPersonal()
    mine = paid(seller.url, provo.setup(config(), policy=NO_POLICY, personal=salted), purpose=PURPOSE)
    theirs = paid(seller.url, provo.setup(config(), policy=NO_POLICY, personal=salted, signer=OTHER), purpose=PURPOSE)
    hashed = mine.to_dict()["intent"]["purposeHash"]
    assert hashed == salted.hash(PURPOSE, SIGNER, idempotency_key="k1") != PlainPersonal.hash(PURPOSE)
    assert theirs.to_dict()["intent"]["purposeHash"] == salted.hash(PURPOSE, OTHER, idempotency_key="k1") != hashed
    beside = present(mine.beside)["purpose"]  # beside the receipt, outside its hash: to prove the purpose later
    assert beside["purpose"] == PURPOSE and "salt" not in json.dumps(mine.to_dict())
    salt = bytes.fromhex(beside["salt"])
    assert salt_holds(salt, SIGNER.public_key(), "k1") and not salt_holds(salt, OTHER.public_key(), "k1")
    assert not salt_holds(salt, SIGNER.public_key(), "k2")  # another payment's salt is another signature
    assert salted.hash(PURPOSE, salt=salt) == hashed  # what a checker shown the purpose and salt computes
    assert verify([mine.to_dict()], [SIGNER.public_key()]).ok


def test_one_payment_s_salt_shown_confirms_no_other_payment_s_purpose(seller, config):
    """Each payment has a salt of its own. Catches one salt per key: shown to prove one receipt's purpose, it would let
    whoever holds it test guesses against every other receipt the key signed, and tell which share a purpose."""
    salted = SaltedPersonal()
    rails = provo.setup(config(), policy=NO_POLICY, personal=salted)
    shown, other = (
        paid(seller.url, rails, key="k1", purpose=PURPOSE),
        paid(seller.url, rails, key="k2", purpose=PURPOSE),
    )
    shown_salt = bytes.fromhex(present(shown.beside)["purpose"]["salt"])
    other_hash = other.to_dict()["intent"]["purposeHash"]
    assert salted.hash(PURPOSE, salt=shown_salt) == shown.to_dict()["intent"]["purposeHash"]
    assert (
        salted.hash(PURPOSE, salt=shown_salt) != other_hash
    )  # the right guess, under the shown salt, confirms nothing
    assert other_hash != shown.to_dict()["intent"]["purposeHash"]  # nor do two payments with one purpose look alike
    assert salt_holds(shown_salt, SIGNER.public_key(), "k1") and not salt_holds(shown_salt, SIGNER.public_key(), "k2")


def test_apay_with_the_salted_way_gives_the_same_hash(seller, config):
    import asyncio

    salted = SaltedPersonal()
    rails = provo.setup(config(), policy=NO_POLICY, personal=salted)
    p = asyncio.run(provo.apay(seller.url, rails=rails, idempotency_key="k", prev_hash=None, purpose=PURPOSE))
    assert present(p.receipt).to_dict()["intent"]["purposeHash"] == salted.hash(PURPOSE, SIGNER, idempotency_key="k")


class Mine:
    """A caller's own way: a reference of its own in the receipt, the purpose kept beside it."""

    def __init__(self):
        self.asked = []

    def kept(self, kind, value, signer, *, idempotency_key):
        self.asked.append((kind, value, signer.fingerprint, idempotency_key))
        return {"purposeHash": "mine:ref-1"}, {"stored_as": "ref-1"}


def test_a_callers_own_way_is_used_when_given(seller, config):
    """setup(personal=…): the caller's implementation decides what the receipt carries. Catches the default used
    anyway, or what it keeps beside lost."""
    mine = Mine()
    receipt = paid(seller.url, provo.setup(config(), policy=NO_POLICY, personal=mine), purpose=PURPOSE)
    assert receipt.to_dict()["intent"]["purposeHash"] == "mine:ref-1"
    assert receipt.beside == {"purpose": {"stored_as": "ref-1"}}
    assert mine.asked == [("purpose", PURPOSE, SIGNER.fingerprint, "k1")]


def test_what_is_kept_beside_reaches_a_store_that_keeps_it(seller, config):
    """pay(store=…) and apay(store=…): a store with beside() is given each receipt's beside values once the receipt
    is kept; one without is never asked, and the values stay on the Receipt. Catches values lost on the way to a
    store, given before the receipt is kept, or a store without beside() refused."""
    import asyncio

    from support.receipt_store import BesideStore, MemoryStore

    rails = provo.setup(config(), policy=NO_POLICY, personal=SaltedPersonal())
    store = BesideStore()
    p = provo.pay(seller.url, rails=rails, idempotency_key="k1", store=store, purpose=PURPOSE)
    rid = present(p.receipt).receipt_id
    assert [(i, v["purpose"]["purpose"]) for i, v in store.beside_seen] == [(rid, PURPOSE)]
    later = asyncio.run(provo.apay(seller.url, rails=rails, idempotency_key="k2", store=store, purpose=PURPOSE))
    assert [i for i, _ in store.beside_seen] == [rid, present(later.receipt).receipt_id]
    plain = provo.pay(seller.url, rails=rails, idempotency_key="k3", store=MemoryStore(), purpose=PURPOSE)
    assert present(present(plain.receipt).beside)["purpose"]["purpose"] == PURPOSE


def test_an_implementation_that_returns_the_wrong_shape_is_refused(seller, config):
    class Wrong:
        def kept(self, kind, value, signer, *, idempotency_key):
            return {"to": {"url": "elsewhere"}, "purposeHash": "x"}, None

    with pytest.raises(TypeError, match="personal: an object with kept"):
        provo.setup(config(), policy=NO_POLICY, personal=object())  # pyright: ignore[reportArgumentType]
    rails = provo.setup(config(), policy=NO_POLICY, personal=Wrong())
    with pytest.raises(ValueError, match="in_receipt can't set to"):
        provo.pay(seller.url, rails=rails, idempotency_key="k", prev_hash=None, purpose=PURPOSE)


def test_raw_purpose_only_when_the_config_asks_with_a_warning(seller, config, caplog):
    """receipts.purpose "raw": the purpose as written too, beside the hash, and a warning that it is. Catches raw
    written unasked, or written silently."""
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        rails = provo.setup(config(receipts={"purpose": "raw"}), policy=NO_POLICY)
    assert 'receipts.purpose is "raw"' in caplog.text
    intent = paid(seller.url, rails, purpose=PURPOSE).to_dict()["intent"]
    assert intent["purpose"] == PURPOSE and intent["purposeHash"] == PlainPersonal.hash(PURPOSE)
    with pytest.raises(ValueError, match=r'receipts.purpose: .*"hash" \(the default\) or "raw"'):
        provo.setup(config(receipts={"purpose": "plain"}), policy=NO_POLICY)
    with pytest.raises(ValueError, match="personal= decides what a receipt carries"):
        provo.setup(config(receipts={"purpose": "raw"}), policy=NO_POLICY, personal=SaltedPersonal())


def test_a_purpose_too_long_or_empty_is_refused_before_anything_is_sent(seller):
    bad_ones: list = ["", "x" * 1025, 7]
    for bad in bad_ones:
        with pytest.raises(ValueError, match="purpose: a non-empty string of at most 1024 characters"):
            provo.pay(
                seller.url, rails=[x402_client()], agent_name="a", idempotency_key="k", prev_hash=None, purpose=bad
            )
    assert seller.paid == 0


def test_a_decision_token_covers_the_purpose_and_still_checks(seller):
    """A local policy's token hashes the intent the receipt carries, purposeHash included: it verifies."""
    limits = policy(policy_id="trip", max_per_tx={"USDC": "1"})
    receipt = paid(seller.url, [x402_client(policy=limits)], agent_name="a", purpose=PURPOSE).to_dict()
    assert receipt["verdict"]["decisions"][-1]["decisionToken"] and receipt["intent"]["purposeHash"]
    assert verify([receipt], [SIGNER.public_key()]).ok


# ---- the principal -------------------------------------------------------------------------------------------------


def test_the_principal_comes_from_the_config_or_setup(seller, config):
    """Catches a principal left null, or one setup() was given lost."""
    from_config = paid(seller.url, provo.setup(config(agent={"principal": "org:acme"}), policy=NO_POLICY))
    from_setup = paid(seller.url, provo.setup(config(), policy=NO_POLICY, principal="org:acme"))
    assert from_config.to_dict()["principal"] == from_setup.to_dict()["principal"] == "org:acme"
    assert paid(seller.url, provo.setup(config(), policy=NO_POLICY)).to_dict()["principal"] is None


def test_a_principal_that_isnt_a_short_id_is_refused(config):
    for bad in ("Jane Doe", "x" * 201, "", "org:\x00acme"):
        with pytest.raises(ValueError, match="an opaque id of at most 200 characters with no spaces"):
            provo.setup(config(agent={"principal": bad}), policy=NO_POLICY)
    with pytest.raises(ValueError, match="principal= takes the place of agent.principal"):
        provo.setup(config(agent={"principal": "org:a"}), policy=NO_POLICY, principal="org:b")


def test_a_block_of_your_own_takes_a_purpose_and_a_principal(seller):
    session = x402_client()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None, purpose=PURPOSE, principal="org:acme") as p:
        session.get(seller.url)
    r = present(p.receipt).to_dict()
    assert (r["principal"], r["intent"]["purposeHash"], r["attempt"]["attemptNo"]) == (
        "org:acme",
        PlainPersonal.hash(PURPOSE),
        1,
    )


# ---- the attempts --------------------------------------------------------------------------------------------------


def cards(issuing):
    return card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_x", http_client=issuing), policy=NO_POLICY)


def charging(issuing, scripts):
    def charge(card_id):
        issuing.script = scripts[card_id]
        issuing.charge(card_id)

    return charge


def test_one_call_numbers_its_attempts_in_order_and_a_second_call_starts_again(seller):
    """A refusal, a decline, then a payment: attempts 1, 2, 3 under one key. A second call under the same key has no
    count from the first (the library keeps none): it starts at 1. Catches every receipt as attempt 1."""
    issuing = FakeIssuing()
    budget = policy(policy_id="trip", budget={"USDC": "0.001", "USD": "100"}, receipts=[])
    declined, good = issuing.own_card(5000), issuing.own_card(5000)
    charge = charging(issuing, {declined: "declined:insufficient_funds", good: "captured"})
    rails = [
        x402_client(policy=budget),
        card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_x", http_client=issuing), policy=budget),
    ]
    options = ["x402", provo.card(declined, charge=charge), provo.card(good, charge=charge)]
    p = provo.pay(seller.url, rails=rails, options=options, agent_name="a", idempotency_key="k1", prev_hash=None)
    made = [r.to_dict() for r in p.receipts]
    assert [(r["outcome"]["status"], r["attempt"]["attemptNo"]) for r in made] == [
        ("policy_blocked", 1),
        ("failed", 2),
        ("settled", 3),
    ]
    assert verify(made, [SIGNER.public_key()], checks=[CardChecks()]).ok
    again = provo.pay(seller.url, rails=[x402_client()], agent_name="a", idempotency_key="k1", prev_hash=None)
    assert present(again.receipt).to_dict()["attempt"]["attemptNo"] == 1


def test_a_resolution_keeps_the_attempt_and_purpose_of_the_receipt_it_resolves():
    """A held card (pending) on the second try, resolved later: the resolution is still attempt 2, with the same
    purpose. Catches a resolution counted as a new attempt, or its purpose dropped."""
    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_x", http_client=issuing)
    attached = card_stripe.attach(SIGNER, client, policy=NO_POLICY)
    declined, held = issuing.own_card(200000), issuing.own_card(200000)

    def charge(card_id):
        if card_id == declined:
            issuing.script = "declined:insufficient_funds"
            issuing.charge(card_id)
            return
        issuing.script = "captured"
        issuing.charge(card_id)  # the stay, captured
        issuing.script = "authorized"
        issuing.charge(card_id)  # an incidentals hold, still open
        issuing.auths[card_id][1]["created"] += 1

    options = [provo.card(declined, charge=charge), provo.card(held, charge=charge)]
    p = provo.pay(
        "https://shop.example",
        rails=[attached],
        options=options,
        agent_name="a",
        idempotency_key="k",
        prev_hash=None,
        purpose=PURPOSE,
    )
    pending = p.receipts[-1].to_dict()
    assert (pending["outcome"]["status"], pending["attempt"]["attemptNo"]) == ("pending", 2)
    issuing.auths[held][1]["status"] = "reversed"  # later, the hold is released
    done = present(card_stripe.resolve(pending, prev_hash=pending["receiptHash"], signer=SIGNER, stripe_client=client))
    d = done.to_dict()
    assert d["railDetail"]["resolvesReceiptId"] == pending["receiptId"]
    assert d["attempt"]["attemptNo"] == 2 and d["intent"]["purposeHash"] == pending["intent"]["purposeHash"]
