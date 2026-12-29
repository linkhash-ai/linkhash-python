"""A stand-in for the user's bank: its key and the agent's, and open AP2 payment mandates it signs for
the agent, built with the official AP2 SDK."""

import json
import time
import warnings

from cryptography.hazmat.primitives.asymmetric import ec
from jwcrypto.jwk import JWK


def jwk(kid):
    d = json.loads(JWK.from_pyca(ec.generate_private_key(ec.SECP256R1())).export())
    d["kid"] = kid
    return JWK(**d)


BANK, AGENT = jwk("bank"), jwk("agent")


def issue(*constraints, exp_in=3600, holder=AGENT, bank=None):
    """The bank (BANK, or another issuer key) signs an open payment mandate for the agent's key, with these
    constraints."""
    from ap2.sdk.generated.open_payment_mandate import OpenPaymentMandate
    from ap2.sdk.mandate import MandateClient

    now = int(time.time())
    m = OpenPaymentMandate.model_construct(  # as is: recurrence() below is built as it reads back
        vct="mandate.payment.open.1",
        constraints=list(constraints),
        cnf={"jwk": json.loads(holder.export_public())},
        iat=now,
        exp=now + exp_in,
    )
    with warnings.catch_warnings():  # pydantic notes the plain-text frequency; it's what is wanted
        warnings.simplefilter("ignore", UserWarning)
        return MandateClient().create(payloads=[m], issuer_key=bank or BANK)


def amount_range(max_usd, min_usd=None, *, currency="USD", decimals=2):
    """AP2's AmountRange: the most (and least) per payment, in the currency's minor units."""
    from ap2.sdk.generated.open_payment_mandate import AmountRange

    scale = 10**decimals
    low = None if min_usd is None else int(min_usd * scale)
    return AmountRange(currency=currency, max=int(max_usd * scale), min=low)


def budget(max_usd, *, currency="USD"):
    from ap2.sdk.generated.open_payment_mandate import Budget

    return Budget(currency=currency, max=float(max_usd))


def recurrence(max_uses):
    from ap2.sdk.generated.open_payment_mandate import AgentRecurrence

    # AP2 0.2's SDK can't sign an enum (it dumps models without mode="json"): a bank's
    # real mandate arrives serialized, so build this one the way it reads back.
    return AgentRecurrence.model_construct(
        type="payment.agent_recurrence", frequency="ON_DEMAND", max_occurrences=max_uses
    )


def payees(*ids):
    from ap2.sdk.generated.open_payment_mandate import AllowedPayees
    from ap2.sdk.generated.types.merchant import Merchant as ApMerchant

    return AllowedPayees(allowed=[ApMerchant(id=i, name=i) for i in ids])


def reference(open_checkout_mandate):
    """AP2's PaymentReference: the payment is for the open checkout mandate this names by its hash, as AP2's own
    sample makes it."""
    from ap2.sdk.generated.open_payment_mandate import PaymentReference
    from ap2.sdk.sdjwt.common import compute_sd_hash, parse_token

    return PaymentReference(conditional_transaction_id=compute_sd_hash(parse_token(open_checkout_mandate)))
