"""Provo's fixed names as StrEnums: each member is its own string, so a string works wherever a member does, and a
receipt is the same JSON either way. Provo hands members back on its objects (an engine's answer, a signer, an
offer), and plain strings in its data (receipts, list_rails() rows)."""

import json

import pytest
from linkhash.core.canonical import canonicalize

from linkhash import provo
from linkhash.provo import CardIssuer, Decision, LocalSigner, PolicyMode, Rail, SignerKind, Transport, VerdictKind
from linkhash.provo.spec.verdicts import KINDS, MODES, decision

NAMES = [
    (Rail, ["x402", "mpp", "ucp", "acp", "card"]),
    (Transport, ["rest", "mcp"]),
    (CardIssuer, ["stripe", "lithic"]),
    (VerdictKind, ["allow", "deny", "ask"]),
    (PolicyMode, ["local", "shadow", "enforce"]),
    (SignerKind, ["local", "remote"]),
]


@pytest.mark.parametrize("names, values", NAMES, ids=[n.__name__ for n, _ in NAMES])
def test_each_member_is_its_own_string(names, values):
    assert [m.value for m in names] == values
    assert all(m == v and str(m) == v and type(str(m)) is str for m, v in zip(names, values, strict=True))
    assert getattr(provo, names.__name__) is names  # from provo itself


def test_strings_still_work_wherever_a_member_does():
    assert (
        {"x402": 1}[Rail.X402] == 1 and "allow" in KINDS and "shadow" in MODES and VerdictKind("ask") is VerdictKind.ASK
    )


def test_a_member_and_its_string_make_the_same_canonical_json():
    assert canonicalize({"rail": Rail.X402, "kinds": list(VerdictKind)}, allow_floats=True) == canonicalize(
        {"rail": "x402", "kinds": ["allow", "deny", "ask"]}, allow_floats=True
    )
    assert json.dumps([Transport.MCP]) == '["mcp"]'


def test_a_decision_takes_either_and_keeps_plain_strings():
    d = decision(VerdictKind.DENY, ["over"], policy_mode=PolicyMode.ENFORCE)
    assert (d["kind"], d["policyMode"]) == ("deny", "enforce")
    assert type(d["kind"]) is str and type(d["policyMode"]) is str  # a receipt holds plain data
    with pytest.raises(ValueError, match="a decision is one of allow, deny, ask, not 'maybe'"):
        decision("maybe")


def test_an_engine_s_answer_and_a_signer_carry_members():
    answer = Decision("allow", policy_mode="shadow")
    assert answer.kind is VerdictKind.ALLOW and answer.policy_mode is PolicyMode.SHADOW
    assert Decision("maybe").kind == "maybe"  # not a kind: kept as given, refused when the answer is read
    assert LocalSigner(bytes(32)).kind is SignerKind.LOCAL
