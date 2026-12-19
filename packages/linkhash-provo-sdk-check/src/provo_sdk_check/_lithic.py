"""What Provo reads from Lithic's SDK: the values its typed objects declare (a transaction's status, result and
detailed results, a dispute's status, a card's state, limits and type, the auth rules that lock a card, the rules
that declined a charge), their fields, its error classes, and its client's calls."""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import _imports, _read

if TYPE_CHECKING:
    import lithic

    from ._report import Checks, LiveReport

DIST = PACKAGE = "lithic"
T = "lithic.types"

# A transaction's results left to the outcome vocabulary's default (counterparty_rejected) on purpose: Lithic's or the
# network's own decision, its catch-all (then its detailed results say why), a reversal's, or an approval.
LEFT_TO_DEFAULT = frozenset(
    {
        "ACCOUNT_STATE_TRANSACTION_FAIL",
        "APPROVED",
        "BANK_NOT_VERIFIED",
        "DECLINED",
        "FRAUD_ADVICE",
        "INVALID_TRANSACTION",
        "ORIGINAL_NOT_FOUND",
        "PREVIOUSLY_COMPLETED",
        "SUSPECTED_FRAUD",
    }
)
# ...and its events' detailed results, the same way
DETAILED_LEFT_TO_DEFAULT = frozenset(
    {
        "ACCOUNT_DELINQUENT",
        "ACCOUNT_UNDER_REVIEW",
        "APPROVED",
        "CARDHOLDER_CHALLENGED",
        "CARD_CRYPTOGRAM_VALIDATION_FAILURE",
        "CARD_RESTRICTED",
        "CONTACT_CARD_ISSUER",
        "CUSTOM_ASA_RESULT",
        "DECLINED",
        "DO_NOT_HONOR",
        "DRIVER_NUMBER_INVALID",
        "FORMAT_ERROR",
        "MALFORMED_ASA_RESPONSE",
        "MERCHANT_INVALID",
        "MERCHANT_NOT_PERMITTED",
        "OVER_REVERSAL_ATTEMPTED",
        "PROGRAM_SUSPENDED",
        "REVERSAL_UNMATCHED",
        "SECURITY_VIOLATION",
        "SUSPECTED_FRAUD",
        "TRANSACTION_INVALID",
        "TRANSACTION_NOT_PERMITTED_TO_ACQUIRER_OR_TERMINAL",
        "TRANSACTION_NOT_PERMITTED_TO_ISSUER_OR_CARDHOLDER",
        "TRANSACTION_PREVIOUSLY_COMPLETED",
        "VEHICLE_NUMBER_INVALID",
    }
)
OPEN_ON_PURPOSE = frozenset({"ARBITRATION", "NEW", "PENDING_CUSTOMER", "PREARBITRATION", "REPRESENTMENT", "SUBMITTED"})
STATUSES = frozenset({"PENDING", "SETTLED", "VOIDED", "EXPIRED", "DECLINED"})  # as Provo's charge_of reads them
CARD_STATES = frozenset({"OPEN", "PAUSED", "CLOSED", "PENDING_ACTIVATION", "PENDING_FULFILLMENT"})
# The values Provo sends: issue makes a VIRTUAL card limited FOREVER, use limits one per TRANSACTION, close CLOSES
SENT = {"type": {"VIRTUAL"}, "spend_limit_duration": {"FOREVER", "TRANSACTION"}, "state": {"OPEN", "CLOSED"}}
# Card types that lock nothing, on purpose: a card of one is ranked as locked to nothing but its limit and expiry
UNLOCKED_TYPES = frozenset({"VIRTUAL", "PHYSICAL", "UNLOCKED", "DIGITAL_WALLET"})
# Rule attributes not read as narrowing a card, on purpose: they're about the purchase (its amount, how it's made),
# the card's or account's own history and state, or a service location, not where the card pays
NOT_NARROWING = frozenset(
    {
        "ACCOUNT_AGE",
        "ADDRESS_MATCH",
        "AMOUNT_Z_SCORE",
        "AVG_TRANSACTION_AMOUNT",
        "CARD_AGE",
        "CARD_DECLINE_COUNT_15M",
        "CARD_DECLINE_COUNT_1H",
        "CARD_DECLINE_COUNT_24H",
        "CARD_STATE",
        "CARD_TRANSACTION_COUNT_15M",
        "CARD_TRANSACTION_COUNT_1H",
        "CARD_TRANSACTION_COUNT_24H",
        "CASH_AMOUNT",
        "CONSECUTIVE_DECLINES",
        "CURRENCY",
        "DISTANCE_FROM_LAST_TRANSACTION",
        "DISTINCT_COUNTRY_COUNT",
        "IS_FIRST_TRANSACTION",
        "IS_NEW_COUNTRY",
        "IS_NEW_MCC",
        "IS_NEW_MERCHANT",
        "LIABILITY_SHIFT",
        "PAN_ENTRY_MODE",
        "PIN_ENTERED",
        "PIN_STATUS",
        "RISK_SCORE",
        "SERVICE_LOCATION_POSTAL_CODE",
        "SERVICE_LOCATION_STATE",
        "STDEV_TRANSACTION_AMOUNT",
        "THREE_DS_SUCCESS_RATE",
        "TIME_SINCE_LAST_TRANSACTION",
        "TRANSACTION_AMOUNT",
        "TRANSACTION_INITIATOR",
        "TRAVEL_SPEED",
        "WALLET_TYPE",
    }
)
# The auth rules Provo reads as a card's locks, as its _card reads them: in force (ACTIVE, a current version), a
# MERCHANT_LOCK, or a CONDITIONAL_ACTION that DECLINEs AUTHORIZATIONs by a narrowing attribute (one condition, a
# merchant's ID or descriptor IS_NOT_ONE_OF a list, locks it: the library's LOCKING_CONDITIONS, checked below)
RULES = {
    "auth_rules.AuthRule": {
        "type": {"MERCHANT_LOCK", "CONDITIONAL_ACTION"},
        "state": {"ACTIVE"},
        "event_stream": {"AUTHORIZATION"},
    },
    "auth_rules.ConditionalAuthorizationActionParameters": {"action": {"DECLINE"}},
}
FIELDS = {
    f"{T}.Transaction": (
        "token",
        "created",
        "status",
        "result",
        "events",
        "merchant",
        "amounts",
        "settled_amount",
        "amount",
        "merchant_currency",
    ),
    f"{T}.transaction.Event": (
        "token",
        "type",
        "result",
        "detailed_results",
        "effective_polarity",
        "amount",
        "rule_results",
    ),
    f"{T}.transaction.EventRuleResult": ("auth_rule_token",),
    f"{T}.transaction.Merchant": ("descriptor", "mcc", "acceptor_id"),
    f"{T}.transaction.Amounts": ("settlement",),
    f"{T}.transaction.AmountsSettlement": ("currency",),
    f"{T}.Card": (
        "token",
        "state",
        "spend_limit",
        "spend_limit_duration",
        "last_four",
        "exp_month",
        "exp_year",
        "pan",
        "cvv",
        "type",
    ),
    f"{T}.Dispute": ("token", "status", "amount"),
    f"{T}.auth_rules.AuthRule": ("type", "state", "event_stream", "current_version"),
    f"{T}.auth_rules.auth_rule.CurrentVersion": ("parameters",),
    f"{T}.auth_rules.MerchantLockParameters": ("merchants",),
    f"{T}.auth_rules.ConditionalAuthorizationActionParameters": ("action", "conditions"),
    f"{T}.auth_rules.AuthRuleCondition": ("attribute", "operation", "value"),
}
CALLS = {
    "cards": ("retrieve", "create", "update"),
    "transactions": ("list", "retrieve"),
    "disputes": ("list",),
    "auth_rules.v2": ("list", "retrieve"),
}


def check(c: Checks) -> None:
    _imports.check(c, PACKAGE)
    _objects(c)
    _mapped_values(c)
    _values_sent(c)
    _locks(c)
    _errors(c)
    _calls(c)


def _objects(c: Checks) -> None:
    """Lithic's objects, and each field Provo reads of them."""
    for path, fields in FIELDS.items():
        model = _read.find(path)
        c.need(model is not None, path, "Lithic's SDK", "Provo can't read Lithic's objects")
        for name in fields if model is not None else ():
            c.need(_read.has_field(model, name), f"{path.removeprefix(T + '.')}.{name}", path, "Provo misreads it")


def _mapped_values(c: Checks) -> None:
    """Each value Provo maps (a transaction's result and status, a dispute's, a card's state and type, a rule's
    attribute) still declared, and any new one reviewed."""
    from linkhash.provo.sdk_tables import LITHIC_DECLINES as DECLINES
    from linkhash.provo.sdk_tables import LITHIC_DETAILED as DETAILED
    from linkhash.provo.sdk_tables import LITHIC_DISPUTE_STATES as DISPUTE_STATES
    from linkhash.provo.sdk_tables import LITHIC_LOCKING_TYPES as LOCKING_TYPES
    from linkhash.provo.sdk_tables import LITHIC_NARROWING_ATTRIBUTES as NARROWING_ATTRIBUTES

    for path, field, mapped, left, what, then in [
        (
            f"{T}.Transaction",
            "result",
            set(DECLINES),
            LEFT_TO_DEFAULT,
            "transaction result",
            "recorded as failed, counterparty_rejected (POV's default)",
        ),
        (
            f"{T}.transaction.Event",
            "detailed_results",
            set(DETAILED),
            DETAILED_LEFT_TO_DEFAULT,
            "detailed result",
            "recorded as failed, counterparty_rejected (POV's default)",
        ),
        (
            f"{T}.Transaction",
            "status",
            STATUSES,
            frozenset(),
            "transaction status",
            "read as closed: open until a clearing shows",
        ),
        (f"{T}.Dispute", "status", set(DISPUTE_STATES), OPEN_ON_PURPOSE, "dispute status", "read as an open dispute"),
        (f"{T}.Card", "state", CARD_STATES, frozenset(), "card state", "read as not open"),
        (f"{T}.Card", "type", set(LOCKING_TYPES), UNLOCKED_TYPES, "card type", "read as locked to nothing"),
        (
            f"{T}.auth_rules.AuthRuleCondition",
            "attribute",
            set(NARROWING_ATTRIBUTES),
            NOT_NARROWING,
            "rule attribute",
            "a rule on it isn't read as narrowing the card",
        ),
    ]:
        values = _read.declared(_read.find(path), field)
        if values is None:
            c.skip(f"{path}.{field}: this version declares no values for it")
            continue
        for value in sorted(mapped):
            c.need(
                value in values, f'the {what} "{value}"', f"{path}.{field}", "Provo's reading of it no longer applies"
            )
        c.review(values, set(mapped) | set(left), f'the {what} "{{value}}"', f"{path}.{field}", then)


def _values_sent(c: Checks) -> None:
    """The card values Provo sends when it issues or limits a card."""
    card = _read.find(f"{T}.Card")
    for field, values in SENT.items():
        declared = _read.declared(card, field) or frozenset()
        for value in sorted(values):
            c.need(
                value in declared,
                f'the card {field} "{value}" Provo sends',
                f"{T}.Card.{field}",
                "Lithic may refuse it when Provo issues or limits a card",
            )


def _locks(c: Checks) -> None:
    """What Provo reads as a card's lock: the auth rules' values, and a conditional rule's merchants."""
    for path, fields in RULES.items():  # the auth rules' values Provo reads as a lock: each must still be declared
        model = _read.find(f"{T}.{path}")
        for field, values in fields.items():
            declared = _read.declared(model, field) or frozenset()
            for value in sorted(values):
                c.need(
                    value in declared,
                    f'the rule {field} "{value}"',
                    f"{path}.{field}",
                    "Provo no longer reads a card's lock from its auth rules",
                )

    from linkhash.provo.sdk_tables import LITHIC_LOCKING_CONDITIONS as LOCKING_CONDITIONS

    condition = _read.find(f"{T}.auth_rules.AuthRuleCondition")
    for attribute, operation in sorted(LOCKING_CONDITIONS):  # a conditional rule that locks a card to its merchants
        for field, value in (("attribute", attribute), ("operation", operation)):
            c.need(
                value in (_read.declared(condition, field) or frozenset()),
                f'the rule {field} "{value}"',
                f"auth_rules.AuthRuleCondition.{field}",
                "Provo no longer reads a conditional rule's merchant lock",
            )


def _errors(c: Checks) -> None:
    from linkhash.provo.sdk_tables import LITHIC_REFUSED_KEY as REFUSED_KEY
    from linkhash.provo.sdk_tables import LITHIC_UNAVAILABLE as UNAVAILABLE

    for name in sorted(REFUSED_KEY | UNAVAILABLE):  # the error classes Provo reads, by name
        c.need(
            _read.find(f"lithic.{name}") is not None,
            f"lithic.{name}",
            "Lithic's SDK errors",
            "Provo can't tell a refused key or an outage from another failure",
        )


def _calls(c: Checks) -> None:
    client = _client()
    for service, methods in CALLS.items():
        found = client
        for name in service.split("."):  # auth_rules.v2: a service's own service
            found = getattr(found, name, None)
        for method in methods:
            c.need(
                hasattr(found, method), f"Lithic.{service}.{method}", "Lithic's client", "Provo can't make that call"
            )


def _client() -> lithic.Lithic:
    """A client that never calls Lithic: only its services' names are read."""
    import lithic

    return lithic.Lithic(api_key="provo-sdk-check", environment="sandbox")


def _why(e: Exception) -> str:
    """Why Lithic couldn't be read, from the error's class alone."""
    return {
        "AuthenticationError": "Lithic's sandbox refused the key (a production key doesn't work there)",
        "PermissionDeniedError": "the key can't read this account's transactions",
        "APIConnectionError": "couldn't reach Lithic's sandbox",
        "APITimeoutError": "Lithic's sandbox didn't answer in time",
        "RateLimitError": "Lithic is limiting requests: try again later",
    }.get(type(e).__name__, f"Lithic answered with an error ({type(e).__name__})")


def live(client: lithic.Lithic, limit: int) -> LiveReport:
    """What Lithic's sandbox sent, read-only: the account's newest transactions, disputes and cards (limit of each),
    and each label in them that Provo doesn't know."""
    from itertools import islice

    from linkhash.provo.sdk_tables import LITHIC_DECLINES as DECLINES
    from linkhash.provo.sdk_tables import LITHIC_DETAILED as DETAILED
    from linkhash.provo.sdk_tables import LITHIC_DISPUTE_STATES as DISPUTE_STATES

    from ._report import LiveReport, seen

    size = min(limit, 100)
    counted: dict[str, dict[str, int]] = {
        f: {} for f in ("status", "result", "detailed", "polarity", "dispute", "card")
    }

    def count(field: str, label: object) -> None:
        if isinstance(label, str) and label:
            counted[field][label] = counted[field].get(label, 0) + 1

    read = []
    try:
        for kind, listing in (
            ("transactions", client.transactions),
            ("disputes", client.disputes),
            ("cards", client.cards),
        ):
            found = list(islice(listing.list(page_size=size), limit))
            read.append((kind, len(found)))
            for x in found:
                if kind == "transactions":
                    count("status", _read.value(x, "status"))
                    count("result", _read.value(x, "result"))
                    for event in _read.value(x, "events") or []:
                        count("polarity", _read.value(event, "effective_polarity"))
                        for detailed in _read.value(event, "detailed_results") or []:
                            count("detailed", detailed)
                elif kind == "disputes":
                    count("dispute", _read.value(x, "status"))
                else:
                    count("card", _read.value(x, "state"))
    except Exception as e:
        return LiveReport(source="lithic", account="sandbox", read=tuple(read), new=(), error=_why(e))
    default = "recorded as failed, counterparty_rejected (POV's default)"
    known = {
        "status": set(STATUSES),
        "result": set(DECLINES) | LEFT_TO_DEFAULT,
        "detailed": set(DETAILED) | DETAILED_LEFT_TO_DEFAULT,
        "polarity": {"DEBIT", "CREDIT"},
        "dispute": set(DISPUTE_STATES) | OPEN_ON_PURPOSE,
        "card": set(CARD_STATES),
    }
    about = {
        "status": ("transaction status", "transactions' status", "read as closed: open until a clearing shows"),
        "result": ("transaction result", "transactions' result", default),
        "detailed": ("detailed result", "transactions' events.detailed_results", default),
        "polarity": ("event polarity", "transactions' events.effective_polarity", "neither a charge nor a refund"),
        "dispute": ("dispute status", "disputes' status", "read as an open dispute"),
        "card": ("card state", "cards' state", "read as not open"),
    }
    new, every = seen(counted, known, about)
    return LiveReport(source="lithic", account="sandbox", read=tuple(read), new=new, seen=every)
