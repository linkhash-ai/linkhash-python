"""One of a policy engine's decision keys over time, and which of its decision tokens still count.

An engine publishes every decision key it has had, so tokens kept in receipts still check after a key is replaced.
A token's issue time (`iat`) is its signer's word, and whoever holds a retired key can write any `iat`. So a retired
key's token counts only if it was issued before the retirement and lasts no longer than `LONGEST_SECONDS`; a
backdated token is then good for at most that long after the retirement. A leaked key's tokens never count. A plain
public key, given with no history, counts for any token.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TypeGuard

from .webauthn import PublicKey

__all__ = [
    "LONGEST_SECONDS",
    "EngineKey",
]

# The longest a decision token may last (exp - iat). The engine refuses to be set to more, and a retired key's
# tokens are held to it.
LONGEST_SECONDS = 300


@dataclass(frozen=True)
class EngineKey:
    """One of a policy engine's decision keys, with its history.

    Attributes:
        kid: The key's fingerprint, which a token's `iss` names.
        key: The public key.
        retired_at: When the key was retired, or None.
        leaked_from: The earliest time the key may have been taken, if it leaked, or None.
    """

    kid: str
    key: PublicKey
    retired_at: datetime | None = None
    leaked_from: datetime | None = None

    @property
    def active(self) -> bool:
        """Whether the engine signs with this key now: it is neither retired nor leaked."""
        return self.retired_at is None and self.leaked_from is None

    def refuses_token(self, issued_at: object, expires_at: object, longest: int = LONGEST_SECONDS) -> str | None:
        """Return why this key doesn't vouch for a decision token it signed, or None if it does.

        A current key vouches for any token. A retired key vouches only for a token issued before its retirement
        that lasts no longer than `longest`. A leaked key vouches for none.

        Args:
            issued_at: The token's `iat`, in seconds since 1970.
            expires_at: The token's `exp`, in seconds since 1970.
            longest: The longest a token may last, in seconds.
        """
        if self.leaked_from is not None:
            return "the engine's key that signed the decision token leaked: none of its tokens count"
        if self.retired_at is None:
            return None
        if not _a_time(issued_at) or not _a_time(expires_at):
            return "the decision token's iat and exp aren't times"
        if expires_at - issued_at > longest:
            return f"the decision token lasts longer than {longest} s, and the engine's key that signed it was retired"
        if issued_at >= self.retired_at.timestamp():
            return "the decision token was issued after the engine's key that signed it was retired"
        return None


def _a_time(value: object) -> TypeGuard[int | float]:
    """Seconds since 1970: a number, not a bool."""
    return isinstance(value, int | float) and not isinstance(value, bool)
