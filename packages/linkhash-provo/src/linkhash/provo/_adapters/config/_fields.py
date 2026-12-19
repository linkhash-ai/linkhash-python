"""What a config may hold: each section's fields, the names it takes, and its defaults.

A project test checks these against specs/provo-config.schema.json."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ...spec.names import CardIssuer, Rail, Transport

if TYPE_CHECKING:
    pass


# an amount, as the config schema has it ($defs/amount): digits, more than 0
_AMOUNT = re.compile(r"(?:[0-9]*[1-9][0-9]*(?:\.[0-9]+)?|[0-9]+\.[0-9]*[1-9][0-9]*)(?:[eE][+-]?[0-9]+)?")


RAILS = (Rail.X402, Rail.MPP)  # what pay() picks between, from a seller's 402


CHECKOUTS = (Rail.UCP, Rail.ACP)  # the checkout rails


TRANSPORTS = tuple(Transport)  # UCP's transports Provo checks out over


ISSUERS = tuple(CardIssuer)  # the card issuers Provo has an adapter for


KNOWN = (Rail.X402, Rail.MPP, Rail.ACP, Rail.UCP, Rail.CARD)  # every rail Provo knows: list_rails() names each


KINDS = {"eip155": "evm", "solana": "svm", "tvm": "tvm"}  # a CAIP-2 namespace, and how x402 signs on it


_NAMED = {"evm": "an EVM", "svm": "a Solana", "tvm": "a TON"}


# $schema: for your editor; stripe and lithic: the providers, which the rails they take part in use; policy: the
# policy engine that policy(url=...) asks, which setup() only checks
_TOP = {
    "$schema",
    "agent",
    "receipts",
    "preferred_rails",
    "x402",
    "mpp",
    "ucp",
    "acp",
    "card",
    "stripe",
    "lithic",
    "policy",
}


YOURS = "x-"  # a top-level section whose name starts with this is yours (an app's own settings): setup() skips it


ENV = "PROVO_CONFIG"  # the config file's path, when setup() is given no config


DEFAULTS = ("provo.json", "~/.provo/config.json")  # where setup() looks then: here, then your home folder


_AGENT = {"name", "receipt_signing_key", "principal"}


_RECEIPTS = {"purpose"}  # what the receipts carry: purpose, "hash" (the default) or "raw"


PURPOSE_FORMS = ("hash", "raw")


_X402 = {"max_amount_per_payment", "networks"}


_NETWORK = {"network", "payer_key", "rpc_url", "assets", "toncenter_api_key", "toncenter_url", "batch_settlement"}


_ASSET = {"address", "symbol", "decimals", "max_amount_per_payment"}


_BATCH = {"deposit_multiplier", "channel_salt", "storage_folder"}


_MPP = {"tempo"}


_TEMPO = {
    "chain_id",
    "payer_key",
    "token_address",
    "decimals",
    "symbol",
    "max_amount_per_payment",
    "rpc_url",
    "session",
}


_SESSION = {"max_deposit", "top_up_amount"}


_UCP = {
    "platform_profile_url",
    "timeout_seconds",
    "finality_by_handler",
    "business_public_keys",
    "transports",
    "max_amount_per_payment",
}


_ACP = {"timeout_seconds", "max_amount_per_payment"}


_CARD = {"max_amount_per_payment"}


# the providers: an account each, which every rail it takes part in uses
_STRIPE = {"secret_key", "base_url", "shared_payment_tokens", "issuing"}


_SPT = {"payment_method_id", "expires_in_seconds"}  # Stripe's shared payment tokens: what UCP's and ACP's charge


_ISSUING = {"can_issue_cards", "cardholder_id", "financial_account_id"}  # Stripe Issuing, for the card rail


_LITHIC = {"api_key", "environment", "can_issue_cards", "account_token", "base_url"}


_KEY_FORMS = (
    'a file that holds it ("keys/evm.key"), {"file": ..., "field": ...} for a field of a JSON file, '
    '{"env": ...} for an environment variable, or {"file": {"env": ...}} for a file an environment variable names'
)


# the fields that may name a key the signer given as setup(keyed_signer=...) holds: {"signer": "<ref>"}
_HELD_FIELDS = "agent.receipt_signing_key, a payer_key and a toncenter_api_key"


_JSON_FORMS = (
    'a JSON file ("keys/card.json"), {"file": ..., "field": ...} for a field of one, {"file": {"env": ...}} for one '
    'an environment variable names, or {"env": ...} for JSON in a variable'
)
