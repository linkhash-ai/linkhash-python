"""The tables this release of Provo reads the payment SDKs' words with, and the SDK versions it is tested with.

This module is public so that provo-sdk-check (the linkhash-provo-sdk-check package) can compare these tables with
the SDKs installed beside it; the two packages are released together at one version. It carries no stability
promise: any name here may change or go in any release, without notice or a deprecation period. Code other than
provo-sdk-check should not depend on it.
"""

from ._internal._install import PINS
from .mandates.ap2._check_chain import MONEY_LIMITS as AP2_MONEY_LIMITS
from .mandates.ap2._check_chain import SIGNED_LIMITS as AP2_SIGNED_LIMITS
from .mandates.ap2._check_chain import UNCHECKED_LIMITS as AP2_UNCHECKED_LIMITS
from .rails.acp._common import MESSAGE_CODES as ACP_MESSAGE_CODES
from .rails.acp._common import NOT_PLACED as ACP_NOT_PLACED
from .rails.acp._common import PENDING as ACP_PENDING
from .rails.card.lithic._issuer import DECLINES as LITHIC_DECLINES
from .rails.card.lithic._issuer import DETAILED as LITHIC_DETAILED
from .rails.card.lithic._issuer import DISPUTE_STATES as LITHIC_DISPUTE_STATES
from .rails.card.lithic._issuer import LOCKING_CONDITIONS as LITHIC_LOCKING_CONDITIONS
from .rails.card.lithic._issuer import LOCKING_TYPES as LITHIC_LOCKING_TYPES
from .rails.card.lithic._issuer import NARROWING_ATTRIBUTES as LITHIC_NARROWING_ATTRIBUTES
from .rails.card.lithic._issuer import REFUSED_KEY as LITHIC_REFUSED_KEY
from .rails.card.lithic._issuer import UNAVAILABLE as LITHIC_UNAVAILABLE
from .rails.card.stripe._issuer import DECLINES as STRIPE_DECLINES
from .rails.card.stripe._issuer import DISPUTE_STATES as STRIPE_DISPUTE_STATES
from .rails.card.stripe._issuer import INTERVALS as STRIPE_INTERVALS
from .rails.card.stripe._issuer import NARROWING as STRIPE_NARROWING
from .rails.card.stripe._issuer import REFUSED_KEY as STRIPE_REFUSED_KEY
from .rails.card.stripe._issuer import UNAVAILABLE as STRIPE_UNAVAILABLE
from .rails.mpp._outcome import PROBLEMS as MPP_PROBLEMS
from .rails.mpp._outcome import REFUSALS as MPP_REFUSALS
from .rails.mpp._outcome import refusal as mpp_refusal
from .rails.ucp._common import MESSAGE_CODES as UCP_MESSAGE_CODES
from .rails.ucp._common import NOT_PLACED as UCP_NOT_PLACED
from .rails.x402._outcome import MAY_HAVE_MOVED as X402_MAY_HAVE_MOVED
from .rails.x402._outcome import MISREAD as X402_MISREAD
from .rails.x402._outcome import SDK_REFUSALS as X402_SDK_REFUSALS
from .rails.x402._outcome import sdk_refusal as x402_sdk_refusal
from .rails.x402._outcome import settle_refusal as x402_settle_refusal


def tested_version(package: str) -> str:
    """Return the version of a package (a key of `PINS`) this release is tested with.

    That is the version, such as "2.28.0", for a release pin, or the commit's first 12 digits for one installed from
    git.

    Args:
        package: a distribution name, one of `PINS`' keys.
    """
    pin = PINS[package]
    if pin.startswith("=="):
        return pin.removeprefix("==")
    return pin.rpartition("@")[2][:12]


__all__ = [
    "ACP_MESSAGE_CODES",
    "ACP_NOT_PLACED",
    "ACP_PENDING",
    "AP2_MONEY_LIMITS",
    "AP2_SIGNED_LIMITS",
    "AP2_UNCHECKED_LIMITS",
    "LITHIC_DECLINES",
    "LITHIC_DETAILED",
    "LITHIC_DISPUTE_STATES",
    "LITHIC_LOCKING_CONDITIONS",
    "LITHIC_LOCKING_TYPES",
    "LITHIC_NARROWING_ATTRIBUTES",
    "LITHIC_REFUSED_KEY",
    "LITHIC_UNAVAILABLE",
    "MPP_PROBLEMS",
    "MPP_REFUSALS",
    "PINS",
    "STRIPE_DECLINES",
    "STRIPE_DISPUTE_STATES",
    "STRIPE_INTERVALS",
    "STRIPE_NARROWING",
    "STRIPE_REFUSED_KEY",
    "STRIPE_UNAVAILABLE",
    "UCP_MESSAGE_CODES",
    "UCP_NOT_PLACED",
    "X402_MAY_HAVE_MOVED",
    "X402_MISREAD",
    "X402_SDK_REFUSALS",
    "mpp_refusal",
    "tested_version",
    "x402_sdk_refusal",
    "x402_settle_refusal",
]
