"""The checker stays in step with the library it ships with: the versions it calls tested are the library's pins,
it requires that library's own version, and what it lists as reviewed agrees with the library's tables and with
the tested SDKs (nothing both mapped and left to the default, nothing listed that the SDK doesn't declare)."""

import re
import tomllib
from pathlib import Path

import provo_sdk_check
from provo_sdk_check import _lithic, _mpp, _read, _refusals, _stripe, _x402
from provo_sdk_check._mpp_refusals import REVIEWED as MPP_REFUSALS
from provo_sdk_check._x402_reasons import REVIEWED, SEEN_LIVE
from provo_sdk_check._x402_refusals import REVIEWED as X402_REFUSALS

HERE = Path(__file__).resolve().parents[1]
LIBRARY = tomllib.loads((HERE.parent / "linkhash-provo" / "pyproject.toml").read_text())
OURS = tomllib.loads((HERE / "pyproject.toml").read_text())


def pins(groups) -> dict[str, str]:
    """{distribution: version} of every exact pin (name[extras]==version) in some dependency groups."""
    found = {}
    for group in groups.values():
        for spec in group:
            m = re.fullmatch(r"([A-Za-z0-9_.-]+)(\[[^\]]*\])?==([^;\s]+)", spec)
            if m:
                found[m.group(1)] = m.group(3)
    return found


def test_the_tested_versions_are_the_library_s_pins():
    library = pins(LIBRARY["dependency-groups"])
    for name, (dist, tested, _) in provo_sdk_check.SDKS.items():
        if name == "ap2":  # from git: the library pins a commit
            assert LIBRARY["tool"]["uv"]["sources"]["ap2"]["rev"].startswith(tested.split("(")[1].rstrip(")"))
        elif name == "web3":  # pinned by no one: the version the library's SDK pins resolve it to, as its lock has it
            locked = tomllib.loads((HERE.parent / "linkhash-provo" / "uv.lock").read_text())["package"]
            assert next(p["version"] for p in locked if p["name"] == "web3") == tested
        else:
            assert library[dist] == tested, name


def test_its_tests_run_on_the_library_s_pins_and_it_requires_that_library():
    assert pins({"sdks": OURS["dependency-groups"]["sdks"]}) == {
        d: v for d, v in pins(LIBRARY["dependency-groups"]).items() if d != "pytest"
    }
    assert OURS["tool"]["uv"]["sources"]["ap2"] == LIBRARY["tool"]["uv"]["sources"]["ap2"]
    assert OURS["project"]["dependencies"] == [f"linkhash-provo=={LIBRARY['project']['version']}"]
    assert OURS["project"]["version"] == LIBRARY["project"]["version"]


def test_the_x402_reasons_reviewed_are_the_tested_sdk_s():
    assert _read.constants("x402", "ERR_") == REVIEWED  # a new x402: review its new reasons, then regenerate


def test_the_x402_reasons_seen_live_are_undeclared_and_read_as_their_evidence_says():
    from linkhash.provo import ErrorCode
    from linkhash.provo.sdk_tables import x402_settle_refusal as settle_refusal

    assert not set(SEEN_LIVE) & REVIEWED  # a newer x402 declaring one: move it to REVIEWED
    for reason in SEEN_LIVE:
        assert settle_refusal(reason)[0] is ErrorCode.RAIL_UNAVAILABLE, reason


def test_the_card_lists_agree_with_the_library_and_the_sdks():
    from linkhash.provo import sdk_tables as tables
    from lithic.types import Dispute as LithicDispute
    from lithic.types import Transaction
    from lithic.types.transaction import Event
    from stripe.issuing import Authorization

    reasons = _read.declared(Authorization.RequestHistory, "reason")
    assert reasons is not None
    assert not _stripe.LEFT_TO_DEFAULT & set(tables.STRIPE_DECLINES) and reasons >= _stripe.LEFT_TO_DEFAULT
    assert set(_stripe.SEEN_LIVE) <= set(tables.STRIPE_DECLINES) and not set(_stripe.SEEN_LIVE) & reasons

    results, detailed = _read.declared(Transaction, "result"), _read.declared(Event, "detailed_results")
    assert results is not None
    assert not _lithic.LEFT_TO_DEFAULT & set(tables.LITHIC_DECLINES) and results >= _lithic.LEFT_TO_DEFAULT
    assert detailed is not None
    assert (
        not _lithic.DETAILED_LEFT_TO_DEFAULT & set(tables.LITHIC_DETAILED)
        and detailed >= _lithic.DETAILED_LEFT_TO_DEFAULT
    )
    assert not _lithic.OPEN_ON_PURPOSE & set(tables.LITHIC_DISPUTE_STATES)
    statuses = _read.declared(LithicDispute, "status")
    assert statuses is not None and statuses >= _lithic.OPEN_ON_PURPOSE

    from lithic.types import Card
    from lithic.types.auth_rules import AuthRuleCondition

    types, attributes = _read.declared(Card, "type"), _read.declared(AuthRuleCondition, "attribute")
    assert types is not None
    assert not _lithic.UNLOCKED_TYPES & set(tables.LITHIC_LOCKING_TYPES) and types >= _lithic.UNLOCKED_TYPES
    assert attributes is not None
    assert not _lithic.NOT_NARROWING & tables.LITHIC_NARROWING_ATTRIBUTES and attributes >= _lithic.NOT_NARROWING


def test_the_problem_types_left_to_the_default_are_pympp_s_and_unmapped():
    from linkhash.provo.sdk_tables import MPP_PROBLEMS as PROBLEMS

    assert not _mpp.LEFT_TO_DEFAULT & set(PROBLEMS) and _mpp.problem_types() >= _mpp.LEFT_TO_DEFAULT


def test_the_refusals_reviewed_are_the_tested_sdks_clients():
    """A new x402 or pympp: review the wordings it adds (map them in the library, or leave them to the default),
    then regenerate the snapshot."""
    assert _refusals.refusals("x402", _x402.CLIENT, ("NoMatchingRequirementsError",)) == X402_REFUSALS
    assert _refusals.refusals("mpp", _mpp.CLIENT) == MPP_REFUSALS


def test_every_x402_refusal_is_one_provo_words():
    from linkhash.provo.sdk_tables import X402_SDK_REFUSALS as SDK_REFUSALS

    for wording in X402_REFUSALS:
        assert any(text in wording for text, *_ in SDK_REFUSALS), wording
