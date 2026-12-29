"""Provo: signed, linked receipts for an agent's payments, on every payment rail.

Each payment leaves a receipt, signed by the agent's key and linked to the one before it, so anyone with the public
key can check that none was edited, removed or reordered. The library keeps no state: you keep the receipts.

    from linkhash import provo

    rails = provo.setup("provo.json", policy=provo.NO_POLICY)
    p = provo.pay(url, rails=rails, idempotency_key="order-1", prev_hash=last_hash)
    last_hash = p.receipt.receipt_hash

Check receipts with only public keys; every rail's own checks run too:

    report = provo.verify(receipts, [provo.load_public_key("agent.pub")])
"""

from importlib.metadata import version

from linkhash.core.chain import GENESIS
from linkhash.core.errors import EngineUnavailable, IntegrationError, LinkHashError, PolicyServiceError
from linkhash.core.pem import load_public_key, public_key_pem
from linkhash.core.signers import KeyedSigner, SignerRefused, SignerUnavailable
from linkhash.core.signing import InvalidRecordSignature, LocalSigner, RecordSigner, SignerKind, fingerprint_of
from linkhash.core.verify import ChainChecks

from ._internal._capabilities import RailCapabilities, capabilities
from ._internal._caps import Cap
from ._internal._ceiling import PriceExceeded
from ._internal._channels import Channel, ChannelRefused, ChannelStore, MemoryChannels
from ._internal._connections import SellerConnections
from ._internal._discover import adiscover, discover
from ._internal._keyed import receipt_signer, tempo_account, x402_signer
from ._internal._keyed_tempo import KeyedTempoAccount
from ._internal._money_back import MoneyBack, RefundReport, check_refunds
from ._internal._onchain import OnChainChecks, OnChainReport, check_on_chain
from ._internal._options import CardOption, CheckoutOption, CredentialStep, Http, PaymentOption, acp, card, http, ucp
from ._internal._policy import NO_POLICY, Decider, Decision, DecisionRequest, Policies, Policy, policy
from ._internal._publications_medium import Written
from ._internal._publications_onchain import check_written
from ._internal._receipt_store import ReceiptNotKept, ReceiptStore
from ._internal._reply import Reply
from ._internal._spt import TokenIssuer
from ._internal._tempo_signing import SdkChanged
from ._internal.block._errors import (
    ApprovalRequired,
    MandateViolation,
    NoPaymentBlock,
    OnePaymentPerBlock,
    PaymentNotSettled,
    PolicyBlocked,
    PolicyUnavailable,
)
from ._internal.block._payment import Payment, payment
from ._internal.block._state import Decided, decided
from ._internal.config._keys import KeyRef, read_key
from ._internal.paying._apay import apay
from ._internal.paying._parts import QuoteNotPayable
from ._internal.paying._pay import pay
from ._internal.paying._quote import aquote, quote
from ._internal.picking._marks import RailsGiven
from ._internal.picking._offers import NoRailOffered, NotTaken, RailOffer, offered_rails
from ._internal.setting_up._clients import X402Signer
from ._internal.setting_up._rail_listing import RailListing
from ._internal.setting_up._rails import Rails
from ._internal.setting_up._setup import setup
from ._internal.vault._payment import NotSent
from ._internal.vault._vault import Vault, vault
from .spec.anchoring import anchor
from .spec.models import Money
from .spec.names import CardIssuer, PolicyMode, Rail, Transport, VerdictKind
from .spec.outcome import ErrorCode, FinalityClass, Outcome, OutcomeError, PendingReason, RetryAction, Stage, Status
from .spec.personal import Personal
from .spec.personal_plain import PlainPersonal
from .spec.personal_salted import SaltedPersonal
from .spec.quote import Quote, QuoteStatus
from .spec.receipt import SCHEMA_VERSION, Receipt, ReceiptTooLarge
from .spec.sealing import seal
from .spec.tokens import DecisionTokenFailed
from .spec.verify import Report, verify

__all__ = [
    "GENESIS",
    "NO_POLICY",
    "SCHEMA_VERSION",
    "ApprovalRequired",
    "Cap",
    "CardIssuer",
    "CardOption",
    "ChainChecks",
    "Channel",
    "ChannelRefused",
    "ChannelStore",
    "CheckoutOption",
    "CredentialStep",
    "Decided",
    "Decider",
    "Decision",
    "DecisionRequest",
    "DecisionTokenFailed",
    "EngineUnavailable",
    "ErrorCode",
    "FinalityClass",
    "Http",
    "IntegrationError",
    "InvalidRecordSignature",
    "KeyRef",
    "KeyedSigner",
    "KeyedTempoAccount",
    "LinkHashError",
    "LocalSigner",
    "MandateViolation",
    "MemoryChannels",
    "Money",
    "MoneyBack",
    "NoPaymentBlock",
    "NoRailOffered",
    "NotSent",
    "NotTaken",
    "OnChainChecks",
    "OnChainReport",
    "OnePaymentPerBlock",
    "Outcome",
    "OutcomeError",
    "Payment",
    "PaymentNotSettled",
    "PaymentOption",
    "PendingReason",
    "Personal",
    "PlainPersonal",
    "Policies",
    "Policy",
    "PolicyBlocked",
    "PolicyMode",
    "PolicyServiceError",
    "PolicyUnavailable",
    "PriceExceeded",
    "Quote",
    "QuoteNotPayable",
    "QuoteStatus",
    "Rail",
    "RailCapabilities",
    "RailListing",
    "RailOffer",
    "Rails",
    "RailsGiven",
    "Receipt",
    "ReceiptNotKept",
    "ReceiptStore",
    "ReceiptTooLarge",
    "RecordSigner",
    "RefundReport",
    "Reply",
    "Report",
    "RetryAction",
    "SaltedPersonal",
    "SdkChanged",
    "SellerConnections",
    "SignerKind",
    "SignerRefused",
    "SignerUnavailable",
    "Stage",
    "Status",
    "TokenIssuer",
    "Transport",
    "Vault",
    "VerdictKind",
    "Written",
    "X402Signer",
    "__version__",
    "acp",
    "adiscover",
    "anchor",
    "apay",
    "aquote",
    "capabilities",
    "card",
    "check_on_chain",
    "check_refunds",
    "check_written",
    "decided",
    "discover",
    "fingerprint_of",
    "http",
    "load_public_key",
    "offered_rails",
    "pay",
    "payment",
    "policy",
    "public_key_pem",
    "quote",
    "read_key",
    "receipt_signer",
    "seal",
    "setup",
    "tempo_account",
    "ucp",
    "vault",
    "verify",
    "x402_signer",
]

__version__ = version("linkhash-provo")  # the installed distribution's
