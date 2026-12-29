"""The config's checkout sections (ucp, acp) and the Stripe account they use."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ._fields import _ACP, _ISSUING, _KEY_FORMS, _SPT, _STRIPE, _UCP, TRANSPORTS
from ._keys import _api_key, _json, _say_if_live
from ._policy import _caps
from ._reading import _base_url, _only_keys, _seconds, _table, _timeout, _url
from ._records import _Checkout, _Stripe, _Token

if TYPE_CHECKING:
    pass


def _ucp(t: dict, base: Path, stripe: _Stripe | None) -> _Checkout:
    from ...spec.outcome import FinalityClass

    _only_keys(t, _UCP, "ucp")
    profile = t.get("platform_profile_url")
    if profile is not None:
        _url(profile, "ucp.platform_profile_url", "your platform's UCP profile")
    finality = t.get("finality_by_handler")
    if finality is not None:
        if not isinstance(finality, dict) or not finality:
            raise ValueError('ucp.finality_by_handler: an object of handler_id: "irreversible" (a POV finality class)')
        classes = [c.value for c in FinalityClass]
        for handler, value in finality.items():
            if value not in classes:
                raise ValueError(f"ucp.finality_by_handler.{handler}: one of {', '.join(classes)}")
    keys = None
    if "business_public_keys" in t:
        given = t["business_public_keys"]
        inline = isinstance(given, list) or (isinstance(given, dict) and ("keys" in given or "kty" in given))
        keys = given if inline else _json(given, "ucp.business_public_keys", base, kinds=(list, dict))  # public
        if isinstance(keys, dict):
            keys = keys["keys"] if isinstance(keys.get("keys"), list) else [keys]  # a JWK set (a profile), or a JWK
        if not keys or not all(isinstance(k, dict) and k.get("kty") for k in keys):
            raise ValueError("ucp.business_public_keys: the business's public keys, as JWKs (its profile's keys[])")
    transports = t.get("transports", ["rest"])
    if (
        not isinstance(transports, list)
        or not transports
        or not all(isinstance(x, str) and x in TRANSPORTS for x in transports)
        or len(set(transports)) != len(transports)
    ):
        raise ValueError(f"ucp.transports: some of {', '.join(TRANSPORTS)}, each once, in your order")
    step = stripe.tokens if stripe is not None else None
    caps = _caps(t, "ucp")
    return _Checkout("ucp", profile, _timeout(t, "ucp"), finality, keys, step, tuple(transports), caps)


def _acp(t: dict, stripe: _Stripe | None) -> _Checkout:
    _only_keys(t, _ACP, "acp")
    step = stripe.tokens if stripe is not None else None
    return _Checkout("acp", None, _timeout(t, "acp"), None, None, step, caps=_caps(t, "acp"))


def _stripe(value: object, base: Path) -> _Stripe:
    """The agent's Stripe account (stripe): its key, and what each rail uses of it."""
    t = _table(value, "stripe")
    _only_keys(t, _STRIPE, "stripe")
    key = _api_key(t, "stripe", base, "secret_key")
    if key is None:
        raise ValueError(f"stripe.secret_key: the agent's Stripe secret key, {_KEY_FORMS}")
    if not key.startswith(("sk_", "rk_")):
        raise ValueError("stripe.secret_key: a Stripe secret or restricted key (sk_... or rk_...)")
    _say_if_live(key, "stripe.secret_key")
    url = _base_url(t, "stripe")
    tokens = None
    if "shared_payment_tokens" in t:
        where = "stripe.shared_payment_tokens"
        spt = _table(t["shared_payment_tokens"], where)
        _only_keys(spt, _SPT, where)
        method = spt.get("payment_method_id")
        if not isinstance(method, str) or not method.startswith("pm_"):
            raise ValueError(f'{where}.payment_method_id: a PaymentMethod on the agent\'s Stripe account ("pm_...")')
        tokens = _Token(key, method, _seconds(spt, where), url)
    issuing = None
    if "issuing" in t:
        where = "stripe.issuing"
        sub = _table(t["issuing"], where)
        _only_keys(sub, _ISSUING, where)
        can_issue = sub.get("can_issue_cards", False)
        if not isinstance(can_issue, bool):
            raise ValueError(f"{where}.can_issue_cards: true lets provo.card(limit=...) issue and limit cards")
        issuing = {"issuing": can_issue}
        for field_, option, prefix in (
            ("cardholder_id", "cardholder", "ich_"),
            ("financial_account_id", "financial_account", "fa_"),
        ):
            if field_ in sub:
                if not isinstance(sub[field_], str) or not sub[field_].startswith(prefix):
                    raise ValueError(f'{where}.{field_}: a Stripe id ("{prefix}...")')
                issuing[option] = sub[field_]
        if can_issue and "cardholder" not in issuing:
            raise ValueError(
                f'{where}.cardholder_id: the cardholder issued cards go to ("ich_..."), with can_issue_cards'
            )
        if not can_issue and "cardholder" in issuing:
            raise ValueError(f"{where}.cardholder_id: set can_issue_cards: true too, to issue cards to this cardholder")
        if not can_issue and "financial_account" in issuing:
            raise ValueError(
                f"{where}.financial_account_id: set can_issue_cards: true too, to issue cards on this account"
            )
    return _Stripe(key, url, tokens, issuing)
