"""POV's registry as JSON (specs/pov-registry.json, POV §12) is the library's own tables, written out: the builder and
the verifier read the same terms the published registry lists."""

import json

from support.paths import SPECS

from linkhash.provo.spec.pov_registry import registry


def test_the_published_registry_is_the_library_s_tables():
    """Catches a code, an action or a status changed in the code and not in the registry (or the other way round).
    Regenerate it with: uv run python -m linkhash.provo.conformance --registry > ../../specs/pov-registry.json"""
    assert json.loads((SPECS / "pov-registry.json").read_text()) == registry()


def test_the_registry_says_what_pov_s_tables_say():
    """Spot checks against POV §7 and §8 as written: a table edited wrongly in both places is still caught."""
    r = registry()
    codes = {c["code"]: c for c in r["errorCodes"]}
    assert (
        codes["price_exceeded"]["retryAction"] == "raise_ceiling_or_abort" and not codes["price_exceeded"]["retryable"]
    )
    assert codes["rail_unavailable"] == {
        "code": "rail_unavailable",
        "stages": ["validate", "authorize"],
        "retryAction": "retry_same_key",
        "retryable": True,
    }
    assert codes["limit_exceeded"]["retryAction"] == "retry_after_window" and codes["limit_exceeded"]["retryable"]
    assert len(codes) == 13 and len(r["retryActions"]) == 10
    assert [s["status"] for s in r["statuses"] if not s["terminal"]] == ["pending", "settlement_unknown"]
