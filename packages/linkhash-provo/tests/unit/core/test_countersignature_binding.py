"""A vault's countersignature is bound to what it is on (PRF §2.1): a settled one to its receipt's hash, an approved
one to its decision's id and to the intent and offer it approved (actionHash). Each is signed by the vault, so moving
it is the only forgery left to someone without the vault's key, and each move is caught."""

import copy

from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.times import rfc3339
from support.receipts import whole
from support.service_signatures import service_token

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.spec.tokens import intent_hash
from linkhash.provo.spec.verdicts import combine, decision

AGENT = LocalSigner(bytes(range(32)))
ENGINE = LocalSigner(bytes(range(5, 37)))
VAULT = LocalSigner(bytes(range(9, 41)))
OFFER = {
    "amount": {"amount": "1", "currency": "USDC"},
    "rail": "x402",
    "offerRef": "r1",
    "expires": None,
    "network": "eip155:84532",
    "payTo": "0xabc",
}


def by_the_vault(statement: dict) -> dict:
    statement = {"v": "vault-countersignature/1", "by": "vault-1", "keyFingerprint": VAULT.fingerprint, **statement}
    signature = VAULT.sign(sha256_hex_prefixed(canonicalize(statement)).encode())
    return {"statement": statement, "signature": "ed25519:" + signature.hex()}


def body(n: int, url: str = "https://s.example/x") -> dict:
    """Payment n: settled, allowed in enforce mode by the engine, its decision approved by the vault."""
    d = decision("allow", decision_id=f"dec_{n}", policy_id="p", policy_mode="enforce", policy_version=1)
    b = whole(
        {
            "receiptId": f"rcpt_{n}",
            "idempotencyKey": f"k{n}",
            "agent": {"name": "a", "keyFingerprint": AGENT.fingerprint},
            "intent": {"to": {"url": url}, "maxMoney": {"amount": "1", "currency": "USDC"}},
            "offer": OFFER,
            "verdict": combine([d]),
            "outcome": {"status": "settled"},
            "timestamps": {"createdAt": rfc3339_at(n), "railSubmittedAt": rfc3339_at(n)},
        }
    )
    [d] = b["verdict"]["decisions"]
    d["decisionToken"] = service_token(ENGINE, d, b, issued_at=1_800_000_000 + n)
    d["vaultCountersignature"] = by_the_vault(
        {"type": "vault.approved", "decisionId": d["decisionId"], "actionHash": intent_hash(b["intent"], OFFER)}
    )
    return b


def rfc3339_at(n: int) -> str:
    from datetime import UTC, datetime

    return rfc3339(datetime.fromtimestamp(1_800_000_000 + n, UTC))


def chain(first: dict, second: dict) -> list[dict]:
    """Both payments sealed in one chain, each with the vault's settled countersignature over its own hash."""
    a = seal(first, None, AGENT)
    b = seal(second, a["receiptHash"], AGENT)
    for r in (a, b):
        r["countersignatures"] = [by_the_vault({"type": "vault.settled", "receiptHash": r["receiptHash"]})]
    return [a, b]


def checked(records: list[dict]):
    return verify(records, [AGENT.public_key()], policy_service_keys=[ENGINE.public_key()], vaults=[VAULT.public_key()])


def test_the_chain_as_the_vault_countersigned_it_holds():
    found = checked(chain(body(1), body(2)))
    assert found.ok and found.countersigned == 2, found.error


def test_a_settled_countersignature_moved_to_another_receipt_fails():
    """Catches a settled countersignature checked for its signature alone: copied onto a receipt that never settled
    as the vault saw it, it would count."""
    a, b = chain(body(1), body(2))
    b["countersignatures"] = copy.deepcopy(a["countersignatures"])  # outside the hash: b still seals
    found = checked([a, b])
    assert not found.ok and found.broken_at == "rcpt_2"
    assert found.error is not None and found.error.endswith("it is for another receiptHash"), found.error


def test_an_approved_countersignature_moved_to_another_decision_fails():
    """Catches an approval checked without its decisionId: one decision's approval carried to another payment's."""
    first, second = body(1), body(2)
    second["verdict"]["decisions"][0]["vaultCountersignature"] = copy.deepcopy(
        first["verdict"]["decisions"][0]["vaultCountersignature"]
    )
    found = checked(chain(first, second))
    assert not found.ok and found.broken_at == "rcpt_2"
    assert found.error is not None and found.error.endswith("it is for another decisionId"), found.error


def test_an_approved_countersignature_on_its_decision_but_another_intent_fails():
    """Catches an approval checked without its actionHash: the same decision id, approved for one payment, carried
    onto a receipt that pays somewhere else."""
    approved = body(1)
    elsewhere = body(1, url="https://elsewhere.example/x")  # the same decision id, another intent
    elsewhere["verdict"]["decisions"][0]["vaultCountersignature"] = copy.deepcopy(
        approved["verdict"]["decisions"][0]["vaultCountersignature"]
    )
    found = checked([seal(elsewhere, None, AGENT)])
    assert not found.ok and found.broken_at == "rcpt_1"
    assert found.error is not None and found.error.endswith("it is for another actionHash"), found.error


def test_a_countersignature_of_another_type_where_one_type_belongs_fails():
    """A decision carries the vault's approval, and beside a receipt sits its settled countersignature: a statement of
    another type naming the same ids (a settled one on a decision, an approval beside a receipt) says something else
    of the payment. Catches the type read only as one of the three a vault signs."""
    b = body(1)
    d = b["verdict"]["decisions"][0]
    d["vaultCountersignature"] = by_the_vault(
        {"type": "vault.settled", "decisionId": d["decisionId"], "actionHash": intent_hash(b["intent"], OFFER)}
    )
    found = checked([seal(b, None, AGENT)])
    assert not found.ok and found.broken_at == "rcpt_1"
    assert str(found.error).endswith("it is a vault.settled countersignature where a vault.approved one belongs")
    r = seal(body(1), None, AGENT)
    r["countersignatures"] = [by_the_vault({"type": "vault.approved", "receiptHash": r["receiptHash"]})]
    found = checked([r])
    assert not found.ok and found.broken_at == "rcpt_1"
    assert str(found.error).endswith("it is a vault.approved countersignature where a vault.settled one belongs")
