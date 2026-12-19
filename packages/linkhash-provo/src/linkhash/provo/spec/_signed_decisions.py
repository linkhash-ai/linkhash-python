"""Check that a policy service's decision carries its token, once the checker trusts that service's keys.

A decision in enforce or shadow mode that names its policy says a policy service decided the payment. The agent
writes and signs the receipt, so without the service's token that is the agent's word alone. With the services'
keys given (`issuers`), such a decision must carry a token, unless its policy is among those known not to sign
(`unsigned_policies`). A local decision is the agent's own, so none of this applies to it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

from linkhash.core.parse import dict_at


def unsigned_policies_given(given: Iterable[str] | None) -> frozenset[str]:
    """Return the policies known not to sign, as the checks take them.

    Raises:
        ValueError: `given` isn't a collection of policy ids, for example a single id on its own.
    """
    if given is None:
        return frozenset()
    if isinstance(given, str | bytes) or not all(isinstance(p, str) and p for p in given):
        raise ValueError("unsigned_policies is a collection of policy ids (non-empty strings), not one id alone")
    return frozenset(given)


def _a_service_s_unsigned(decision: object) -> bool:
    """Whether the decision says a policy service made it (enforce or shadow, naming its policy) and has no token."""
    return (
        isinstance(decision, dict)
        and decision.get("policyMode") not in (None, "local")
        and isinstance(decision.get("policyId"), str)
        and decision.get("decisionToken") is None
    )


def unsigned(receipt: dict) -> set[str]:
    """Return the policies named by a policy service's decision on the receipt that carries no token."""
    decisions = dict_at(receipt, "verdict").get("decisions")
    if not isinstance(decisions, list):
        return set()
    return {d["policyId"] for d in decisions if _a_service_s_unsigned(d)}


def problem(receipt: dict, issuers: Mapping, unsigned_policies: Collection[str]) -> str | None:
    """Return what is wrong when a policy service's decision has no token and its policy isn't known not to sign.

    None when there is no such decision, or no issuers were given."""
    missing = sorted(unsigned(receipt) - set(unsigned_policies)) if issuers else []
    if not missing:
        return None
    return (
        f"a decision by policy {missing[0][:80]!r} says a policy service made it, but carries no decision token: "
        "it is the agent's word alone (a policy known not to sign: unsigned_policies)"
    )
