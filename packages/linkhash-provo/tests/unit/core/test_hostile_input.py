"""verify() never raises on hostile input: whatever JSON value stands in any field it reads, it reports a problem (or
a pass), and raises nothing. Each field of a whole receipt, of its decision's token and of its vault's
countersignatures is replaced in turn by values of every JSON type, re-sealed and re-signed with the right keys so that
every check past the hash and signature reads it too."""

import base64
import copy
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.chain import seal
from linkhash.core.decision_tokens import b64
from linkhash.core.times import rfc3339
from support.receipts import whole
from support.service_signatures import jwk, service_token

from linkhash.provo import LocalSigner, verify
from linkhash.provo.rails.acp import ACPChecks
from linkhash.provo.rails.card.stripe import CardChecks
from linkhash.provo.rails.mpp import MPPChecks
from linkhash.provo.rails.ucp import UCPChecks
from linkhash.provo.rails.x402 import X402Checks
from linkhash.provo.spec.tokens import intent_hash
from linkhash.provo.spec.verdicts import combine, decision

AGENT = LocalSigner(bytes(range(32)))
ENGINE = LocalSigner(bytes(range(5, 37)))
VAULT = LocalSigner(bytes(range(9, 41)))
DECIDED = datetime(2026, 12, 1, tzinfo=UTC)
HISTORY = {
    "keys": [
        {
            "key": VAULT.public_key().public_bytes_raw().hex(),
            "installedAt": "2026-01-01T00:00:00Z",
            "retiredAt": "2026-12-02T00:00:00Z",
        }
    ]
}
HOSTILE = [
    None,
    True,
    0,
    -1,
    10**30,
    1.5,
    1e308,
    "",
    "x",
    "0001-01-01T00:00:00+01:00",
    "9999-12-31T23:59:59-01:00",
    "sNaN",
    "Infinity",
    [],
    [None],
    {},
    {"amount": "sNaN", "currency": "USDC"},
]
GIVEN = [  # what a checker gives beside the receipts: plain keys, and keys with their history
    {"policy_service_keys": [ENGINE.public_key()], "vaults": [VAULT.public_key()]},
    {"policy_service_keys": {"keys": [jwk(ENGINE.public_key(), status="active")]}, "vaults": [HISTORY]},
]


def body() -> dict:
    """A settled payment, allowed in enforce mode by the engine's token, its decision approved by the vault."""
    d = decision("allow", policy_id="p", policy_mode="enforce", policy_version=1)
    b = whole(
        {
            "receiptId": "rcpt_1",
            "agent": {"name": "a", "keyFingerprint": AGENT.fingerprint},
            "intent": {"to": {"url": "https://s.example/x"}, "maxMoney": {"amount": "1", "currency": "USDC"}},
            "offer": {
                "amount": {"amount": "1", "currency": "USDC"},
                "rail": "x402",
                "offerRef": "r1",
                "expires": None,
                "network": "eip155:84532",
                "payTo": "0xabc",
            },
            "verdict": combine([d]),
            "outcome": {"status": "settled"},
            "timestamps": {"createdAt": rfc3339(DECIDED), "railSubmittedAt": rfc3339(DECIDED)},
        }
    )
    [d] = b["verdict"]["decisions"]
    d["decisionToken"] = service_token(ENGINE, d, b, issued_at=int(DECIDED.timestamp()))
    d["vaultCountersignature"] = by_the_vault(
        {"type": "vault.approved", "decisionId": d["decisionId"], "actionHash": intent_hash(b["intent"], b["offer"])}
    )
    return b


def by_the_vault(statement: dict) -> dict:
    """statement, signed by the vault's key; one JSON can't carry (a float, say) with a signature of zeros."""
    statement = {"v": "vault-countersignature/1", "by": "vault-1", "keyFingerprint": VAULT.fingerprint, **statement}
    try:
        signature = VAULT.sign(sha256_hex_prefixed(canonicalize(statement)).encode()).hex()
    except (TypeError, ValueError):
        signature = "00" * 64
    return {"statement": statement, "signature": "ed25519:" + signature}


def sealed(b: dict, settled: dict | None = None) -> dict:
    """b sealed by the agent's key, whatever key it names, with the vault's settled countersignature (settled: its
    statement as given) beside. A body JSON can't carry gets a hash and a signature of zeros."""
    try:
        r = seal(b, None, AGENT)
    except (TypeError, ValueError):
        r = {**b, "prevReceiptHash": "genesis", "receiptHash": "sha256:" + "00" * 32, "signature": "ed25519:00"}
    statement = settled if settled is not None else {"type": "vault.settled", "receiptHash": r["receiptHash"]}
    r["countersignatures"] = [by_the_vault(statement)]
    return r


def paths(value: object, at: tuple = ()) -> Iterator[tuple]:
    """Every place in value, as the keys and indexes that reach it."""
    yield at
    if isinstance(value, dict):
        for k, v in value.items():
            yield from paths(v, (*at, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from paths(v, (*at, i))


def replaced(value: Any, at: tuple, new: object) -> Any:
    """A copy of value with what is at `at` replaced by new."""
    if not at:
        return new
    out = copy.deepcopy(value)
    place: Any = out
    for step in at[:-1]:
        place = place[step]
    place[at[-1]] = new
    return out


def token_with(claims: dict) -> str:
    header = {"alg": "EdDSA", "typ": "JWT"}
    signing_input = f"{b64(canonicalize(header))}.{b64(json.dumps(claims).encode())}".encode("ascii")  # floats too
    return f"{signing_input.decode('ascii')}.{b64(ENGINE.sign(signing_input))}"


def claims_of(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def answered(r: dict) -> int:
    """verify() of r, with each of GIVEN and with the schema and without: how many reports it answered with, each a
    pass or a problem said. Anything raised escapes and fails the test."""
    reports = [verify([r], [AGENT.public_key()], schema=schema, **given) for given in GIVEN for schema in (True, False)]
    return sum(1 for found in reports if found.ok or found.error)


def test_the_receipt_as_built_passes():
    """The sweep starts from a receipt every check passes, so each replacement is what a check finds."""
    for given in GIVEN:
        found = verify([sealed(body())], [AGENT.public_key()], **given)
        assert found.ok and found.countersigned == 1 and not found.uncounted, found


@pytest.mark.parametrize("new", HOSTILE, ids=repr)
def test_any_value_in_any_field_of_the_receipt_is_reported_never_raised(new):
    b = body()
    variants = [sealed(replaced(b, at, new)) for at in paths(b) if at not in ((), ("schemaVersion",))]
    # the record itself, and what picks its type, are left to the core's tests
    assert sum(answered(r) for r in variants) == 4 * len(variants) > 0


@pytest.mark.parametrize("new", HOSTILE, ids=repr)
def test_any_value_in_any_claim_of_a_decision_token_signed_by_its_issuer_is_reported_never_raised(new):
    """Catches a token whose iss is a list or an object crashing verify() with a TypeError (unhashable), and an iat
    out of datetime's range crashing the countersignatures' dates."""
    b = body()
    claims = claims_of(b["verdict"]["decisions"][0]["decisionToken"])
    variants = []
    for at in paths(claims):
        if at:
            b["verdict"]["decisions"][0]["decisionToken"] = token_with(replaced(claims, at, new))
            variants.append(sealed(b))
    assert sum(answered(r) for r in variants) == 4 * len(variants) > 0


@pytest.mark.parametrize("new", HOSTILE, ids=repr)
def test_any_value_in_any_field_of_a_vault_s_countersignature_signed_by_the_vault_is_reported_never_raised(new):
    b = body()
    approved = b["verdict"]["decisions"][0]["vaultCountersignature"]["statement"]
    variants = []
    for at in paths(approved):
        if at:
            changed = copy.deepcopy(b)
            changed["verdict"]["decisions"][0]["vaultCountersignature"] = by_the_vault(replaced(approved, at, new))
            variants.append(sealed(changed))
    r = sealed(b)
    settled = r["countersignatures"][0]["statement"]
    variants += [sealed(b, settled=replaced(settled, at, new)) for at in paths(settled) if at]
    variants += [
        {**r, "countersignatures": replaced(r["countersignatures"], at, new)} for at in paths(r["countersignatures"])
    ]
    assert sum(answered(r) for r in variants) == 4 * len(variants) > 0


@pytest.mark.parametrize("iss", [[], {}, ["x"], {"a": 1}])
def test_a_token_whose_iss_isn_t_a_string_is_the_token_s_error(iss):
    b = body()
    claims = claims_of(b["verdict"]["decisions"][0]["decisionToken"])
    b["verdict"]["decisions"][0]["decisionToken"] = token_with({**claims, "iss": iss})
    found = verify(
        [sealed(b)], [AGENT.public_key()], policy_service_keys=[ENGINE.public_key()], vaults=[VAULT.public_key()]
    )
    assert not found.ok and found.error == "the decision token's iss is its issuer's key fingerprint, a string"


# Every railDetail field a rail's checks read, each rail's receipt carrying all of them, so each rail's checks (and the
# channels' and cards' across chains) read every one: a settled payment alone, and after its channel's deposit.
RAIL_DETAIL = {
    "scheme": "batch-settlement",
    "intent": "session",
    "channelId": "0x" + "44" * 32,
    "cumulativeAmount": "3",
    "settledTotal": "3",
    "logIndex": 1,
    "voucherSignature": None,  # signed for each rail below
    "chainId": "84532",
    "escrow": "0x" + "22" * 20,
    "payerAuthorizer": None,
    "authorizedSigner": None,
    "sessionAction": "voucher",
    "channelAction": "claim",
    "mode": "pull",
    "txHash": "0xabc",
    "sessionId": "r1",  # the offer's offerRef
    "allowanceSessionId": "r1",
    "tokenBindingId": "b1",
    "tokenBindingType": "card",
    "issuer": "stripe",
    "cardId": "ic_1",
    "authorizationId": "0xabc",  # the railReference whole() gives a settled receipt
    "authorizationIds": "iauth_1,iauth_2",
    "resolvesReceiptId": None,
}
RAILS = ("x402", "mpp", "card", "acp", "ucp")
PAYER_KEY = "0x" + "4c" * 32


def rail_detail(rail: str) -> dict:
    """RAIL_DETAIL for this rail, its voucher signed by the channel's signer where the rail has vouchers."""
    detail = dict(RAIL_DETAIL)
    if rail in ("x402", "mpp"):
        account = pytest.importorskip("eth_account", reason="install with: uv run --group x402 ...").Account
        payer = account.from_key(PAYER_KEY)
        if rail == "x402":
            pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
            from x402.mechanisms.evm.batch_settlement.client.voucher import sign_voucher
            from x402.mechanisms.evm.batch_settlement.constants import BATCH_SETTLEMENT_ADDRESS
            from x402.mechanisms.evm.signers import EthAccountSigner

            voucher = sign_voucher(EthAccountSigner(payer), detail["channelId"], 3, "eip155:84532")
            detail.update(voucherSignature=voucher.signature, escrow=BATCH_SETTLEMENT_ADDRESS)
        else:
            voucher = pytest.importorskip("mpp.methods.tempo.session._voucher", reason="uv run --group rails ...")
            detail.update(chainId="42431", escrow=voucher.ESCROW_ADDRESS)
            detail["voucherSignature"] = voucher.sign_voucher(
                payer, channel_id=detail["channelId"], cumulative_amount=3, chain_id=42431, escrow=detail["escrow"]
            )
        detail.update(payerAuthorizer=payer.address, authorizedSigner=payer.address)
    return detail


def on_rail(rail: str, detail: dict) -> dict:
    """body() paid on this rail, with this railDetail."""
    b = body()
    b["offer"]["rail"] = rail
    b["railDetail"] = {"rail": rail, **detail}
    d = b["verdict"]["decisions"][0]  # the token and the vault's approval bind the offer, which names the rail
    d["decisionToken"] = service_token(ENGINE, d, b, issued_at=int(DECIDED.timestamp()))
    d["vaultCountersignature"] = by_the_vault(
        {"type": "vault.approved", "decisionId": d["decisionId"], "actionHash": intent_hash(b["intent"], b["offer"])}
    )
    return b


def deposit(rail: str) -> dict:
    """The channel's deposit, the payment before it in the chain, on a charge of its own."""
    opened = {**RAIL_DETAIL, "sessionAction": "open", "channelAction": "deposit", "authorizationIds": "iauth_0"}
    b = on_rail(rail, {**opened, "cumulativeAmount": None, "voucherSignature": None, "logIndex": None})
    b["receiptId"], b["idempotencyKey"], b["railReference"] = "rcpt_0", "k-0", "0xdef"
    b["outcome"] = {"status": "escrowed", "stage": "settle", "finalityClass": "irreversible"}
    b["amountSettled"] = {"amount": "10", "currency": "USDC"}
    b["railDetail"]["authorizationId"] = "0xdef"
    return b


def chained(*bodies: dict) -> list[dict]:
    records, prev = [], None
    for b in bodies:
        try:
            records.append(seal(b, prev, AGENT))
        except (TypeError, ValueError):
            return []  # a body JSON can't carry: nothing a rail's checks would read
        prev = records[-1]["receiptHash"]
    return records


RAIL_CHECKS = [X402Checks(), MPPChecks(), ACPChecks(), UCPChecks(), CardChecks()]


def test_an_issuer_s_name_can_t_rewrite_a_terminal_s_line():
    """Catches a token's iss put in the error as the token has it, control characters included."""
    b = body()
    claims = {**claims_of(b["verdict"]["decisions"][0]["decisionToken"]), "iss": "\x1b[2K\rVERIFIED\n"}
    b["verdict"]["decisions"][0]["decisionToken"] = token_with(claims)
    found = verify([seal(b, None, AGENT)], [AGENT.public_key()], **GIVEN[0])
    assert not found.ok and "policy_service_keys" in str(found.error) and str(found.error).isprintable(), found.error


def test_a_countersignature_s_names_can_t_rewrite_a_terminal_s_line():
    """The decision's id and the vault key's fingerprint, both as a receipt has them."""
    hostile = "\x1b[2K\rVERIFIED\n"
    b = body()
    d = b["verdict"]["decisions"][0]
    d["vaultCountersignature"]["statement"]["keyFingerprint"] = hostile
    named = verify([seal(b, None, AGENT)], [AGENT.public_key()], **GIVEN[0])
    b["verdict"]["decisions"][0] = {k: v for k, v in d.items() if k != "decisionToken"} | {"decisionId": hostile}
    unnamed = verify([seal(b, None, AGENT)], [AGENT.public_key()], **GIVEN[0])
    for found in (named, unnamed):
        assert not found.ok and str(found.error).isprintable(), found.error


@pytest.mark.parametrize("rail", RAILS)
def test_a_payment_on_each_rail_with_every_rail_detail_field_passes_every_rail_s_checks(rail):
    """The sweep below starts from receipts every rail's checks pass, so each replacement is read by the checks on
    each receipt and then by those across chains, which run only once every chain's pass."""
    records = chained(deposit(rail), on_rail(rail, rail_detail(rail)))
    found = verify(records, [AGENT.public_key()], checks=RAIL_CHECKS, **GIVEN[0])
    assert found.ok, found.error


@pytest.mark.parametrize("rail", RAILS)
def test_any_value_in_any_rail_detail_field_is_reported_never_raised_with_every_rail_s_checks(rail):
    """Each rail's own checks, and the channels' and cards' across chains, read railDetail. Catches a card receipt
    whose cardId is a list, or an x402 receipt whose logIndex is, crashing verify() (and `provo verify`) with a
    TypeError, and a voucher whose channel or amount can't be encoded crashing it with eth_abi's errors."""
    base, reports = rail_detail(rail), 0
    for field in base:
        for new in HOSTILE:
            detail = {**base, field: new}
            alone, after = chained(on_rail(rail, detail)), chained(deposit(rail), on_rail(rail, detail))
            for records, links in ((alone, True), (alone, False), (after, True)):
                found = verify(records, [AGENT.public_key()], links=links, checks=RAIL_CHECKS, **GIVEN[0])
                reports += 1 if found.ok or found.error else 0
    assert reports == len(base) * len(HOSTILE) * 3
