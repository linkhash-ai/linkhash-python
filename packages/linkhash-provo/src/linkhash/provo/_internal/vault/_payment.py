"""The payment being made, as the vault's client reads and marks it inside a `payment()` block."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.errors import PolicyServiceError

from ..block._block_state import SettledCountersign
from ..block._refusing import refusal
from ..block._state import current

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ..block._block_state import BlockState
    from ._checks import VaultChecks


class NotSent(PolicyServiceError):
    """Raised when the vault doesn't countersign a signed payment, so it isn't sent. Says why, and what to do."""


class PaymentBeingMade:
    """The open `payment()` block, as a vault sees it. Get one from `being_made()`; it isn't made directly."""

    __slots__ = ("_state",)
    _state: BlockState

    def __init__(self) -> None:
        raise TypeError("the payment being made comes from being_made(), inside a payment() block")

    @classmethod
    def _of(cls, state: BlockState) -> PaymentBeingMade:
        made = object.__new__(cls)
        made._state = state
        return made

    def mark_decision(self, decision_id: object, mark: dict) -> None:
        """Put the vault's answer on the block's decision with this id, as its `vaultCountersignature`.

        Args:
            decision_id: The decision's id.
            mark: The vault's countersignature, or an unsigned mark saying why there is none.
        """
        for d in self._state.decisions or ():
            if d.get("decisionId") == decision_id:
                d["vaultCountersignature"] = mark

    def countersign_when_settled(
        self, ask: Callable[[dict], dict | None], aask: Callable[[dict], Awaitable[dict | None]]
    ) -> None:
        """Ask the vault for its settled countersignature once each of the block's receipts is made.

        Args:
            ask: Given the receipt, returns it with the vault's settled countersignature added, or None.
            aask: The same as an async function, for a payment made on an event loop.
        """
        self._state.countersign = SettledCountersign(ask, aask)

    def decide_deposit(self, atomic: int) -> None:
        """Have the block's policies decide a channel's deposit before the vault signs it.

        Does nothing when the block decides no deposit.

        Args:
            atomic: What the deposit moves, in the token's smallest unit.

        Raises:
            PolicyBlocked: A policy refuses the deposit. `ApprovalRequired` when a policy asks a person, and
                `PolicyUnavailable` when a policy's engine can't answer.
        """
        decide = self._state.decide_deposit
        if decide is not None and decide(atomic):
            raise refusal(self._state)

    @property
    def decides(self) -> bool:
        """Whether anything has decided this payment yet."""
        return bool(self._state.decisions)

    @property
    def deposit_decided(self) -> bool:
        """Whether a channel's deposit has been decided in this block."""
        return self._state.deposit_decided

    @property
    def deposit_channel(self) -> str | None:
        """The channel a deposit made in this block opens (lowercase), once known. Settable."""
        return self._state.deposit_channel

    @deposit_channel.setter
    def deposit_channel(self, channel_id: str) -> None:
        """Record the channel a deposit made in this block opens."""
        self._state.deposit_channel = str(channel_id).lower()

    @property
    def checking_vault(self) -> VaultChecks | None:
        """The vault that checks what is signed in this block before it is sent, if the rail was attached with one."""
        return self._state.tempo_vault


def being_made() -> PaymentBeingMade | None:
    """Return the payment being made where this runs, or None outside a `payment()` block."""
    state = current()
    return None if state is None else PaymentBeingMade._of(state)
