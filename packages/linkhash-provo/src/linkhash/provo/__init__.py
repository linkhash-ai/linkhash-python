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

from ._adapters._capabilities import RailCapabilities, capabilities
from ._adapters._caps import Cap
from ._adapters._ceiling import PriceExceeded
from ._adapters._channels import Channel, ChannelRefused, ChannelStore, MemoryChannels
from ._adapters._connections import SellerConnections
from ._adapters._discover import adiscover, discover
from ._adapters._keyed import receipt_signer, tempo_account, x402_signer
from ._adapters._keyed_tempo import KeyedTempoAccount
from ._adapters._money_back import MoneyBack, RefundReport, check_refunds
from ._adapters._onchain import OnChainChecks, OnChainReport, check_on_chain
from ._adapters._options import CardOption, CheckoutOption, CredentialStep, Http, PaymentOption, acp, card, http, ucp
from ._adapters._policy import NO_POLICY, Decider, Decision, DecisionRequest, Policies, Policy, policy
from ._adapters._publications_medium import Written
from ._adapters._publications_onchain import check_written
from ._adapters._receipt_store import ReceiptNotKept, ReceiptStore
from ._adapters._reply import Reply
from ._adapters._spt import TokenIssuer
from ._adapters._tempo_signing import SdkChanged
from ._adapters.block._errors import (
    ApprovalRequired,
    MandateViolation,
    NoPaymentBlock,
    OnePaymentPerBlock,
    PaymentNotSettled,
    PolicyBlocked,
    PolicyUnavailable,
)
from ._adapters.block._payment import Payment, payment
from ._adapters.block._state import Decided, decided
from ._adapters.config._keys import KeyRef, read_key
from ._adapters.paying._apay import apay
from ._adapters.paying._parts import QuoteNotPayable
from ._adapters.paying._pay import pay
from ._adapters.paying._quote import aquote, quote
from ._adapters.picking._marks import RailsGiven
from ._adapters.picking._offers import NoRailOffered, NotTaken, RailOffer, offered_rails
from ._adapters.setting_up._clients import X402Signer
from ._adapters.setting_up._rail_listing import RailListing
from ._adapters.setting_up._rails import Rails
from ._adapters.setting_up._setup import setup
from ._adapters.vault._payment import NotSent
from ._adapters.vault._vault import Vault, vault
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
