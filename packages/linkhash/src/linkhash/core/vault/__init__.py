"""Checking a vault's countersignatures.

A vault holds keys away from the agent, authorizes only what a policy engine approved, and countersigns what it
authorized and, later, what settled. Anyone holding the vault's public key can check what it signed. A vault's key
can be replaced, so checks take its key history, and what a retired key signed before its retirement still checks.

    problem = check_countersignature(countersignature, vault_key_hex, receipt_hash=record["receiptHash"])
    keys = vault_key_history(published_history)
"""

from ._countersignatures import by_one_of, check_countersignature, undated
from ._vault_keys import VaultKey, distinct, vault_key_history

__all__ = [
    "VaultKey",
    "by_one_of",
    "check_countersignature",
    "distinct",
    "undated",
    "vault_key_history",
]
