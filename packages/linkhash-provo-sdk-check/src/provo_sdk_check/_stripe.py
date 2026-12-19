"""What Provo reads from stripe-python, for Stripe Issuing: the values its typed objects declare (an authorization's
status and decline reasons, a dispute's status, a card's limits), their fields (a card's controls too: what it's
locked to), its error classes, and its client's calls. And for the checkouts' Stripe tokens, the client calls Provo
issues them through."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import _imports, _read

if TYPE_CHECKING:
    import stripe

    from ._report import Checks, LiveReport

DIST = PACKAGE = "stripe"
ISSUING = "stripe.issuing"

# Decline reasons left to the outcome vocabulary's default (counterparty_rejected) on purpose: the issuer's or your
# program's own decision, or an approval's reason.
LEFT_TO_DEFAULT = frozenset(
    {"suspected_fraud", "not_allowed", "webhook_declined", "webhook_error", "card_active", "webhook_approved"}
)
# Decline reasons Provo maps that stripe-python doesn't declare, and the evidence Stripe still sends them
SEEN_LIVE = {
    "authorization_controls": "Stripe's test mode declined a purchase with it on 2026-11-07 (its program limits)",
}
STATUSES = frozenset(
    {"pending", "reversed", "expired", "closed"}
)  # an authorization's, as Provo's charge_of reads them
TRANSACTIONS = frozenset({"capture", "refund"})  # an authorization's transactions, as Provo reads them
CARD_STATUSES = frozenset({"active", "inactive", "canceled"})
FIELDS = {
    f"{ISSUING}.Authorization": ("id", "created", "approved", "status", "request_history", "transactions", "currency"),
    f"{ISSUING}.Authorization.RequestHistory": ("reason", "approved"),
    f"{ISSUING}.Authorization.MerchantData": ("name", "category", "network_id"),
    f"{ISSUING}.Card": (
        "id",
        "last4",
        "exp_month",
        "exp_year",
        "status",
        "currency",
        "spending_controls",
        "cardholder",
        "lifecycle_controls",
    ),
    f"{ISSUING}.Card.LifecycleControls": ("cancel_after",),  # single use: canceled after one payment
    f"{ISSUING}.Card.LifecycleControls.CancelAfter": ("payment_count",),
    f"{ISSUING}.Card.SpendingControls": ("spending_limits", "allowed_categories"),
    f"{ISSUING}.Card.SpendingControls.SpendingLimit": ("amount", "interval", "categories"),
    f"{ISSUING}.Transaction": ("id", "type", "amount"),
    f"{ISSUING}.Dispute": ("id", "status", "amount"),
}
CALLS = {"cards": ("retrieve", "create", "update"), "authorizations": ("list", "retrieve"), "disputes": ("list",)}
# The checkouts' Stripe tokens (ucp.issue_shared_payment_token, acp.issue_shared_payment_token): Provo issues each
# through stripe-python's client, on an HTTPX client of its own, with its raw_request, since Stripe's issued-token API
# (a preview) has no typed method yet. Each call, with the parameters Provo passes it by name
TOKEN_CALLS = {
    "stripe.StripeClient": ("http_client", "base_addresses"),
    "stripe.StripeClient.raw_request": ("method_", "url_"),
    "stripe.StripeClient.raw_request_async": ("method_", "url_"),
    "stripe.StripeClient.deserialize": ("api_mode",),
    "stripe.HTTPXClient": ("timeout", "allow_sync_methods"),
    "stripe.HTTPXClient.close": (),
    "stripe.HTTPXClient.close_async": (),
}
TOKEN_OPTIONS = ("stripe_version", "idempotency_key")  # what raw_request takes from its params as the request's own


def check(c: Checks) -> None:
    from linkhash.provo.sdk_tables import STRIPE_DECLINES as DECLINES
    from linkhash.provo.sdk_tables import STRIPE_DISPUTE_STATES as DISPUTE_STATES
    from linkhash.provo.sdk_tables import STRIPE_INTERVALS as INTERVALS
    from linkhash.provo.sdk_tables import STRIPE_NARROWING as NARROWING

    _imports.check(c, PACKAGE)
    controls = {f"{ISSUING}.Card.SpendingControls": NARROWING}  # the controls Provo reads as narrowing a card
    for path, fields in [*FIELDS.items(), *controls.items()]:
        model = _read.find(path)
        c.need(model is not None, path, "stripe-python", "Provo can't read Stripe's issuing objects")
        for name in fields if model is not None else ():
            c.need(
                _read.has_field(model, name), f"{path.removeprefix(ISSUING + '.')}.{name}", path, "Provo misreads it"
            )

    reasons = _read.declared(_read.find(f"{ISSUING}.Authorization.RequestHistory"), "reason")
    if reasons is None:
        c.skip("Authorization.RequestHistory.reason: this version declares no values for it")
    else:
        for reason in sorted(set(DECLINES) - set(SEEN_LIVE)):
            c.need(
                reason in reasons,
                f'the decline reason "{reason}"',
                "Authorization.RequestHistory.reason",
                "Provo's mapping for it no longer applies: check what replaced it",
            )
        c.review(
            reasons,
            set(DECLINES) | LEFT_TO_DEFAULT,
            'the decline reason "{value}"',
            "Authorization.RequestHistory.reason",
            "recorded as failed, counterparty_rejected (POV's default)",
        )

    for path, field, known, what, then in [
        (
            f"{ISSUING}.Authorization",
            "status",
            STATUSES,
            "authorization status",
            "read as closed: open until a capture shows",
        ),
        (f"{ISSUING}.Dispute", "status", set(DISPUTE_STATES), "dispute status", "read as an open dispute"),
        (
            f"{ISSUING}.Card.SpendingControls.SpendingLimit",
            "interval",
            set(INTERVALS),
            "limit interval",
            "its limit is ignored",
        ),
        (f"{ISSUING}.Transaction", "type", TRANSACTIONS, "transaction type", "neither a capture nor a refund"),
        (f"{ISSUING}.Card", "status", CARD_STATUSES, "card status", "read as not active"),
    ]:
        values = _read.declared(_read.find(path), field)
        if values is None:
            c.skip(f"{path}.{field}: this version declares no values for it")
            continue
        for value in sorted(known):
            c.need(
                value in values, f'the {what} "{value}"', f"{path}.{field}", "Provo's reading of it no longer applies"
            )
        c.review(values, known, f'the {what} "{{value}}"', f"{path}.{field}", then)

    from linkhash.provo.sdk_tables import STRIPE_REFUSED_KEY as REFUSED_KEY
    from linkhash.provo.sdk_tables import STRIPE_UNAVAILABLE as UNAVAILABLE

    for name in sorted(REFUSED_KEY | UNAVAILABLE):  # the error classes Provo reads, by name
        c.need(
            _read.find(f"stripe.{name}") is not None,
            f"stripe.{name}",
            "stripe-python's errors",
            "Provo can't tell a refused key or an outage from another failure",
        )

    for path, params in TOKEN_CALLS.items():
        found = _read.find(path)
        c.need(
            found is not None and _read.takes(found, *params),
            f"{path.removeprefix('stripe.')}({', '.join(params)})",
            "stripe-python's client",
            "Provo can't issue the checkouts' Stripe tokens",
        )
    options = _read.find("stripe.RequestOptions")
    keys = set(getattr(options, "__required_keys__", ())) | set(getattr(options, "__optional_keys__", ()))
    for name in TOKEN_OPTIONS:
        c.need(
            name in keys,
            f"RequestOptions.{name}",
            "stripe-python's request options",
            "raw_request would send it to Stripe as one of the token's fields, not as the request's own",
        )
    c.need(
        _read.find("stripe.APIError") is not None,
        "stripe.APIError",
        "stripe-python's errors",
        "Provo can't say Stripe issued no token",
    )

    client = _client()
    for service, methods in CALLS.items():
        found = getattr(getattr(getattr(client, "v1", None), "issuing", None), service, None)
        for method in methods:
            c.need(
                hasattr(found, method),
                f"StripeClient.v1.issuing.{service}.{method}",
                "stripe-python's client",
                "Provo can't make that call",
            )


def _client() -> stripe.StripeClient:
    """A client that never calls Stripe: only its services' names are read."""
    import stripe

    return stripe.StripeClient("sk_test_provo_sdk_check")


def _why(e: Exception) -> str:
    """Why Stripe couldn't be read, from the error's class alone (its message may quote part of the key)."""
    return {
        "AuthenticationError": "Stripe refused the key",
        "PermissionError": "the key can't read Issuing: give it read access to Issuing",
        "APIConnectionError": "couldn't reach Stripe",
        "RateLimitError": "Stripe is limiting requests: try again later",
    }.get(type(e).__name__, f"Stripe answered with an error ({type(e).__name__})")


def live(client: stripe.StripeClient, limit: int) -> LiveReport:
    """Read what Stripe's test mode sent: the newest `limit` authorizations, disputes and cards, and each label in them
    that Provo doesn't know. `live()` has already checked that the client's key is a test-mode key."""
    from itertools import islice

    from linkhash.provo.sdk_tables import STRIPE_DECLINES as DECLINES
    from linkhash.provo.sdk_tables import STRIPE_DISPUTE_STATES as DISPUTE_STATES
    from linkhash.provo.sdk_tables import STRIPE_INTERVALS as INTERVALS

    from ._report import LiveReport, seen

    issuing = client.v1.issuing
    page: Any = {"limit": min(limit, 100)}  # each listing has its own params type in the SDK: all take limit
    counted: dict[str, dict[str, int]] = {f: {} for f in ("reason", "status", "type", "dispute", "card", "interval")}

    def count(field: str, label: object) -> None:
        if isinstance(label, str) and label:
            counted[field][label] = counted[field].get(label, 0) + 1

    read = []
    try:
        for kind, listing in (
            ("authorizations", issuing.authorizations),
            ("disputes", issuing.disputes),
            ("cards", issuing.cards),
        ):
            found = list(islice(listing.list(params=page).auto_paging_iter(), limit))
            read.append((kind, len(found)))
            for x in found:
                if kind == "authorizations":
                    count("status", _read.value(x, "status"))
                    for request in _read.value(x, "request_history") or []:
                        count("reason", _read.value(request, "reason"))
                    for t in _read.value(x, "transactions") or []:
                        count("type", _read.value(t, "type"))
                elif kind == "disputes":
                    count("dispute", _read.value(x, "status"))
                else:
                    count("card", _read.value(x, "status"))
                    for limit_ in _read.value(_read.value(x, "spending_controls"), "spending_limits") or []:
                        count("interval", _read.value(limit_, "interval"))
    except Exception as e:
        return LiveReport(source="stripe", account="test mode", read=tuple(read), new=(), error=_why(e))
    default = "recorded as failed, counterparty_rejected (POV's default)"
    known = {
        "reason": set(DECLINES) | LEFT_TO_DEFAULT | set(SEEN_LIVE),
        "status": set(STATUSES),
        "type": set(TRANSACTIONS),
        "dispute": set(DISPUTE_STATES),
        "card": set(CARD_STATUSES),
        "interval": set(INTERVALS),
    }
    about = {
        "reason": ("decline reason", "authorizations' request_history.reason", default),
        "status": ("authorization status", "authorizations' status", "read as closed: open until a capture shows"),
        "type": ("transaction type", "authorizations' transactions.type", "neither a capture nor a refund"),
        "dispute": ("dispute status", "disputes' status", "read as an open dispute"),
        "card": ("card status", "cards' status", "read as not active"),
        "interval": ("limit interval", "cards' spending_limits.interval", "its limit is ignored"),
    }
    new, every = seen(counted, known, about)
    return LiveReport(source="stripe", account="test mode", read=tuple(read), new=new, seen=every)
